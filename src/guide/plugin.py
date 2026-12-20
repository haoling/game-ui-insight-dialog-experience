"""プラグインを Python で書くための小さな道具。仕様は docs/plugins.md。

神経のハブにWSでつなぎ、名乗り(plugin.hello)を送り、感覚器の出来事・目のフレームを送り、
頭からのツール呼び出し(tool.call)に答える。切れたら間隔を伸ばしながらつなぎ直し、
つなぎ直すたびに名乗り直す。封筒の細かい欄(id・時刻・trace)はハブが埋めるので送らない。

    plugin = Plugin("サイコロ", component="dice")

    @plugin.tool(description="サイコロを振る", parameters={...})
    def roll_dice(args: dict[str, Any]) -> Any:
        return {"value": random.randint(1, 6)}

    asyncio.run(plugin.run())

Python 以外で書くときも、同じJSONをWSで送ればよい(このファイルはその見本も兼ねる)。
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

from websockets.asyncio.client import ClientConnection, connect

from guide.protocol.tools import READ_SCREEN, READ_SCREEN_TOOL

log = logging.getLogger("guide.plugin")

ToolHandler = Callable[[dict[str, Any]], Any]
"""引数(dict)を受けて、JSONにできる結果を返す。async でもよい。例外は失敗として頭に伝わる。"""


@dataclass(frozen=True)
class _Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: ToolHandler


class Plugin:
    """1つのプラグイン。感覚器・目・ツールのどれを持ってもよい(いくつでも)。"""

    def __init__(
        self,
        name: str,
        *,
        component: str,
        hub: str = "ws://127.0.0.1:8765",
        session: str = "main",
        version: str = "",
        game_id: str | None = None,
        game_name: str | None = None,
        sense: bool = False,
        eye: str | None = None,
        queue_max: int = 256,
        token: str | None = None,
    ) -> None:
        """component はハブのWSのパス(``/ws/<component>``)。つないでいる中で一意にする。

        token は神経の合言葉。省くと環境変数 GUIDE_TOKEN を使う(どちらも無ければ付けない)。

        sense=True で感覚器、eye に呼び名を渡すと目(``frame`` で画像を送る)として名乗る。
        """
        self.name = name
        self.component = component
        self.hub = hub.rstrip("/")
        self.session = session
        self.token = token if token is not None else (os.environ.get("GUIDE_TOKEN") or None)
        self.version = version
        self.game_id = game_id
        self.game_name = game_name
        self.sense_enabled = sense
        self.eye = eye
        self._tools: dict[str, _Tool] = {}
        self._on_say: Callable[[str], Any] | None = None
        self._on_look: Callable[[], Any] | None = None
        self._look_for: str | None = None
        """頭の read_screen で頼まれている。値はその tool.call の id。
        次の manual の frame に付けて返す。"""
        self._on_speak: Callable[[int, str], Any] | None = None
        self._on_stop: Callable[[int | None], Any] | None = None
        self._speak_sessions: dict[int, str] = {}
        """読み上げ中の発話 → その tts.play が来たセッション(tts.done はそこへ返す)。"""
        self._on_heard: Callable[[dict[str, Any]], Any] | None = None
        self._queue: asyncio.Queue[dict[str, Any] | bytes] = asyncio.Queue(maxsize=queue_max)
        self.connected = asyncio.Event()

    # ---- 名乗る中身 ------------------------------------------------------

    def tool(
        self,
        name: str | None = None,
        *,
        description: str,
        parameters: dict[str, Any] | None = None,
    ) -> Callable[[ToolHandler], ToolHandler]:
        """頭が呼べるツールを足すデコレータ。name を省くと関数名。"""

        def deco(fn: ToolHandler) -> ToolHandler:
            tool_name = name or fn.__name__
            self._tools[tool_name] = _Tool(
                tool_name,
                description,
                parameters or {"type": "object", "properties": {}},
                fn,
            )
            return fn

        return deco

    def on_say(self, fn: Callable[[str], Any]) -> Callable[[str], Any]:
        """頭の返事を表示する(ゲームのチャット欄など)。これを付けると say を名乗る。"""
        self._on_say = fn
        return fn

    def on_speak(self, fn: Callable[[int, str], Any]) -> Callable[[int, str], Any]:
        """口として声に出す(utterance_id, 文)。これを付けると mouth を名乗る。

        読み終えたら ``speak_done(utterance_id)`` を呼ぶ。呼ばないと会話が先に進まない。
        """
        self._on_speak = fn
        return fn

    def on_stop(self, fn: Callable[[int | None], Any]) -> Callable[[int | None], Any]:
        """口の読み上げを止める(プレイヤーが話し始めた)。止めたら speak_done(..., True)。"""
        self._on_stop = fn
        return fn

    def speak_done(self, utterance_id: int, interrupted: bool = False) -> None:
        msg: dict[str, Any] = {
            "type": "tts.done",
            "payload": {"utterance_id": utterance_id, "interrupted": interrupted},
        }
        sid = self._speak_sessions.pop(utterance_id, None)
        if sid:
            msg["session_id"] = sid
        self._put(msg)

    def on_heard(self, fn: Callable[[dict[str, Any]], Any]) -> Callable[[dict[str, Any]], Any]:
        """耳として、聞き取った結果(stt.final の payload)を受け取る。これを付けると ear を名乗る。

        payload は text(聞き取った文字。空なら聞き取れなかった)と、error / skipped など。
        """
        self._on_heard = fn
        return fn

    def ptt_down(self, rate: int = 16000) -> None:
        """押して話し始めた。このあと audio() で送る音を、神経が1つの発話としてためる。"""
        self._put({"type": "ptt.down", "payload": {"origin": "ptt", "audio": {"rate": rate}}})

    def ptt_up(self) -> None:
        """離した。神経がためた音を聞き取って stt.final にする。"""
        self._put({"type": "ptt.up", "payload": {"origin": "ptt"}})

    def audio(self, pcm: bytes) -> None:
        """マイクの音(PCM 16bit リトルエンディアン、モノラル、ptt_down の rate)を送る。

        つながっていないときは捨てる(後から古い声を送っても意味がない)。
        """
        if self.connected.is_set() and pcm:
            self._put(pcm)

    def on_look(self, fn: Callable[[], Any]) -> Callable[[], Any]:
        """目が「今すぐ1枚」と頼まれたとき(capture.request か頭の read_screen)。
        reason="manual" で frame を送る。目でこれを付けると、頭のツール read_screen も名乗る。"""
        self._on_look = fn
        return fn

    def hello(self) -> dict[str, Any]:
        provides: dict[str, Any] = {}
        if self.sense_enabled:
            provides["sense"] = True
        if self._on_say is not None:
            provides["say"] = True
        if self._on_speak is not None:
            provides["mouth"] = True
        if self.eye is not None:
            provides["eye"] = {"label": self.eye}
        if self._on_heard is not None:
            provides["ear"] = True
        tools = [
            {"name": t.name, "description": t.description, "parameters": t.parameters}
            for t in self._tools.values()
        ]
        if self._reads_screen:
            tools.append(READ_SCREEN_TOOL)
        if tools:
            provides["tools"] = tools
        payload: dict[str, Any] = {"name": self.name, "version": self.version}
        if self.game_id:
            payload["game"] = {"id": self.game_id, "name": self.game_name or self.game_id}
        payload["provides"] = provides
        return {"type": "plugin.hello", "payload": payload}

    @property
    def _reads_screen(self) -> bool:
        """目として read_screen を引き受けるか(自分で同じ名前のツールを作っていなければ)。"""
        return self.eye is not None and self._on_look is not None and READ_SCREEN not in self._tools

    # ---- 送る ------------------------------------------------------------

    def sense(
        self,
        kind: str,
        text: str = "",
        *,
        notable: bool | None = None,
        quiet: bool | None = None,
        state: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        """感覚器の出来事を送る(game.log)。

        notable=True で頭が話すきっかけに、quiet=True で状態だけ更新(出来事の欄に残さない)。
        state はゲームの今の値(座標・体力など)で、状態ストアの facts.sensed[ゲーム名] に重ねる。
        """
        payload: dict[str, Any] = {"kind": kind}
        if text:
            payload["text"] = text
        if notable is not None:
            payload["notable"] = notable
        if quiet is not None:
            payload["quiet"] = quiet
        if state:
            payload["state"] = state
        if data:
            payload["data"] = data
        self._put({"type": "game.log", "payload": payload})

    def frame(self, image: str, reason: str = "change") -> None:
        """目のフレームを送る。image は ``data:image/jpeg;base64,...``(幅1280px程度に縮めて)。

        reason は change(変わった)/ keyframe(一定時間ごと)/ manual(頼まれた)。
        """
        payload = {"image": image, "reason": reason}
        msg: dict[str, Any] = {"type": "screen.frame", "payload": payload}
        if reason == "manual" and self._look_for is not None:
            msg["correlation_id"], self._look_for = self._look_for, None  # read_screen への答え
        self._put(msg)

    def _put(self, msg: dict[str, Any] | bytes) -> None:
        if isinstance(msg, dict):
            msg.setdefault("session_id", self.session)
        if self._queue.full():
            self._queue.get_nowait()  # 感覚器は「今」が分かればよい。古いものから捨てる
        self._queue.put_nowait(msg)

    # ---- つなぐ ----------------------------------------------------------

    async def run(self) -> None:
        """ハブにつなぎ続ける(止めるには task を cancel する)。"""
        delay = 1.0
        url = f"{self.hub}/ws/{self.component}?session={self.session}"
        while True:
            try:
                headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
                async with connect(url, additional_headers=headers) as ws:
                    log.info("connected to %s as %s", self.hub, self.component)
                    delay = 1.0
                    await ws.send(json.dumps({**self.hello(), "session_id": self.session}))
                    self.connected.set()
                    reader = asyncio.create_task(self._read(ws))
                    try:
                        while True:
                            msg = await self._queue.get()
                            if isinstance(msg, bytes):
                                await ws.send(msg)  # 耳の音はバイナリで
                            else:
                                await ws.send(json.dumps(msg, ensure_ascii=False))
                    finally:
                        self.connected.clear()
                        reader.cancel()
                        with contextlib.suppress(asyncio.CancelledError, Exception):
                            await reader
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("hub unavailable (%r); retry in %.0fs", e, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30.0)

    async def _read(self, ws: ClientConnection) -> None:
        async for raw in ws:
            try:
                env = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(env, dict):
                continue
            e = cast(dict[str, Any], env)
            if "error" in e:
                log.warning("hub rejected a message: %s", str(raw)[:300])
                continue
            match e.get("type"):
                case "tool.call":
                    p = cast(dict[str, Any], e.get("payload") or {})
                    if p.get("name") == READ_SCREEN and self._reads_screen:
                        # 答えは tool.result でなく、この id を付けた manual の frame
                        self._look_for = str(e.get("id") or "") or None
                        assert self._on_look is not None
                        await _maybe_await(self._on_look())
                    else:
                        asyncio.create_task(self._call_tool(e))  # noqa: RUF006
                case "tts.play":
                    p = cast(dict[str, Any], e.get("payload") or {})
                    text = str(p.get("text", ""))
                    if self._on_speak is not None:
                        utt = int(p.get("utterance_id", -1))
                        if e.get("session_id"):
                            self._speak_sessions[utt] = str(e["session_id"])
                        await _maybe_await(self._on_speak(utt, text))
                    elif self._on_say is not None:
                        await _maybe_await(self._on_say(text))
                case "tts.stop":
                    if self._on_stop is not None:
                        utt = cast(dict[str, Any], e.get("payload") or {}).get("utterance_id")
                        await _maybe_await(self._on_stop(None if utt is None else int(utt)))
                case "stt.final":
                    if self._on_heard is not None:
                        heard = cast(dict[str, Any], e.get("payload") or {})
                        await _maybe_await(self._on_heard(heard))
                case "capture.request":
                    if self._on_look is not None:
                        await _maybe_await(self._on_look())
                case _:
                    pass

    async def _call_tool(self, env: dict[str, Any]) -> None:
        p = cast(dict[str, Any], env.get("payload") or {})
        name = str(p.get("name", ""))
        args = p.get("arguments")
        out: dict[str, Any] = {"name": name}
        tool = self._tools.get(name)
        try:
            if tool is None:
                raise KeyError(f"unknown tool: {name}")
            arguments = cast(dict[str, Any], args) if isinstance(args, dict) else {}
            result = await _maybe_await(tool.handler(arguments))
            out |= {"ok": True, "result": result}
        except Exception as e:
            log.warning("tool %s failed: %r", name, e)
            out |= {"ok": False, "error": str(e) or repr(e)}
        self._put(
            {
                "type": "tool.result",
                "session_id": env.get("session_id") or self.session,
                "correlation_id": env.get("id"),
                "trace_id": env.get("trace_id"),
                "payload": out,
            }
        )


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value
