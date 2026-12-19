"""セッション: 受信箱 + ターン制御(状態機械)+ 命令の実行。

1セッションに1つの受信箱(asyncio.Queue)を持ち、そのセッション宛てのイベントは1つのタスクが
順番に処理する。ロックなしで状態の整合が取れる。頭の呼び出しや外部の待ちは別タスクで動かし、
終わったら結果をハブ経由で受信箱に戻す(だからJSONLの記録に全部残り、再生テストに使える)。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from typing import Any, cast

from guide.games import rules_for
from guide.games.base import Reduced
from guide.head import Head, PromptLayers, build_messages, parse_head_output
from guide.head.output import SystemRepair
from guide.hub.core import Hub
from guide.protocol import Envelope, EventType
from guide.state import GameEventNote, StateStore
from guide.statedb import StateDB
from guide.turn import (
    ApplyStateUpdate,
    CancelHead,
    Command,
    FinalizeStt,
    GameEvent,
    HeadReply,
    Input,
    Interrupt,
    InvokeHead,
    Phase,
    RequestRead,
    ResultArrived,
    RunTools,
    ScreenClassified,
    Speak,
    SpeechEnd,
    SpeechStart,
    SttFinal,
    TtsDone,
    TurnState,
    step,
)

log = logging.getLogger(__name__)

NERVE_SOURCE = "nerve@hub"
MOUTH = "mouth"
SEER = "seer"
"""よく見える目のコンポーネント名。"""


def to_input(env: Envelope, now: float, *, notable: bool = False) -> Input | None:
    """封筒をターン制御の入力に変える。ターン制御に関係ないイベントは None。"""
    p = env.payload
    match env.type:
        case "ptt.down":
            return SpeechStart(origin="ptt")
        case "ptt.up":
            return SpeechEnd()
        case "stt.final":
            return SttFinal(text=str(p.get("text", "")))
        case "head.reply":
            return HeadReply(
                invocation_id=int(p.get("invocation_id", -1)),
                speak=bool(p.get("speak", False)),
                message=str(p.get("message", "")),
                tool_calls=tuple(p.get("tool_calls") or ()),
                state_update=dict(p.get("state_update") or {}),
            )
        case "tts.done":
            return TtsDone(
                utterance_id=int(p.get("utterance_id", -1)),
                interrupted=bool(p.get("interrupted", False)),
            )
        case "read.result":
            return ResultArrived(correlation_id=env.correlation_id or env.id, data=dict(p))
        case "game.log":
            return GameEvent(kind=str(p.get("kind", "log")), now=now, data=dict(p))
        case "screen.classified":
            data = p.get("data")
            return ScreenClassified(
                scene=str(p.get("scene", "")),
                frame_ref=str(p.get("frame_ref", "")),
                auto_read=bool(p.get("auto_read", False)),
                notable=notable,
                now=now,
                data=dict(cast(dict[str, Any], data)) if isinstance(data, dict) else {},
                image=str(p["image"]) if p.get("image") else None,
            )
        case _:
            return None


class Session:
    def __init__(
        self,
        session_id: str,
        hub: Hub,
        head: Head,
        *,
        system_repair: SystemRepair | None = None,
        layers: PromptLayers | None = None,
        game: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        db: StateDB | None = None,
    ) -> None:
        self.session_id = session_id
        self.hub = hub
        self.head = head
        self.system_repair = system_repair
        self.layers = layers or PromptLayers()
        self.clock = clock
        self.state = TurnState()
        self.db = db
        loaded = db.load(session_id) if db is not None else None
        self.store = loaded if loaded is not None else StateStore(game=game)
        self._dirty = False
        self.inbox: asyncio.Queue[Envelope] = asyncio.Queue()
        self._head_task: asyncio.Task[None] | None = None
        self._head_trigger: Envelope | None = None
        self._last: Envelope | None = None  # 最後に処理した封筒(trace をつなぐのに使う)
        self._task: asyncio.Task[None] | None = None

    # ---- 起動と停止 ------------------------------------------------------

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name=f"session:{self.session_id}")

    async def aclose(self) -> None:
        for t in (self._head_task, self._task):
            if t is not None:
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await t

    async def wait_idle(self) -> None:
        """受信箱が空になり、頭の呼び出しも終わるまで待つ(テスト用)。"""
        while True:
            await self.inbox.join()
            task = self._head_task
            if task is not None and not task.done():
                with contextlib.suppress(asyncio.CancelledError):
                    await task
                continue
            if self.inbox.empty():
                return

    # ---- 受信箱 ----------------------------------------------------------

    async def _run(self) -> None:
        while True:
            env = await self.inbox.get()
            try:
                await self.handle(env)
            except Exception:
                log.exception("session %s failed to handle %s", self.session_id, env.type)
            finally:
                self.inbox.task_done()

    async def handle(self, env: Envelope) -> None:
        try:
            await self._handle(env)
        finally:
            self._flush()

    async def _handle(self, env: Envelope) -> None:
        if env.game and self.store.game is None:
            self.store.game = env.game
            self._dirty = True
        notable = False
        if env.type == "game.log" and not await self._game_log(env):
            return
        if env.type == "screen.classified":
            seen = await self._screen(env)
            if seen is None:
                return
            notable = seen
        inp = to_input(env, self.clock(), notable=notable)
        if inp is None:
            return
        self._last = env
        prev = self.state.phase
        self.state, cmds = step(self.state, inp)
        self._emit_turn(prev, env, cmds)
        for cmd in cmds:
            await self._execute(cmd, env)

    # ---- ゲームのログ ----------------------------------------------------

    async def _game_log(self, env: Envelope) -> bool:
        """game.log を状態ストアに当てて記録する。ターン制御に渡すべきなら True。"""
        rules = rules_for(env.game or self.store.game)
        reduced = rules.reduce(self.store, env.payload, env.ts)
        kind = str(env.payload.get("kind", "log"))
        if reduced.quiet:
            changed = self.store.apply(reduced.update) if reduced.update else {}
            if changed:
                self._dirty = True
                await self._send_mouth(env, "state.changed", changed)
                self._emit_turn(self.state.phase, env, [])
            return False
        return bool(await self._record(env, kind, reduced))

    async def _screen(self, env: Envelope) -> bool | None:
        """screen.classified を状態ストアに当てて記録する。再送なら None、それ以外は notable。"""
        rules = rules_for(env.game or self.store.game)
        reduced = rules.reduce_screen(self.store, env.payload, env.ts)
        kind = f"screen:{env.payload.get('scene', '')}"
        # ターン制御には notable でなくても渡す(auto_read の判定と、ダッシュボードの表示のため)
        return await self._record(env, kind, reduced, report_quiet=False)

    async def _record(
        self, env: Envelope, kind: str, reduced: Reduced, *, report_quiet: bool = True
    ) -> bool | None:
        """観測を記録して状態ストアに当てる。notable を返す。記録済み(再送)なら None。

        game.log と screen.classified で共通。``report_quiet`` が True なら、ターン制御に
        渡さないときもダッシュボードに状態を出す。
        """
        db = self.db
        if db is not None and not db.add_event(env, kind, reduced.notable, reduced.summary):
            return None  # 記録済み(再送)なら二度当てない
        self.store.note_event(
            GameEventNote(
                ts=env.ts.isoformat(), kind=kind, text=reduced.summary, notable=reduced.notable
            )
        )
        self._dirty = True
        changed = self.store.apply(reduced.update) if reduced.update else {}
        if changed:
            await self._send_mouth(env, "state.changed", changed)
        if report_quiet and not reduced.notable:
            self._emit_turn(self.state.phase, env, [])
        return reduced.notable

    def _flush(self) -> None:
        if self._dirty and self.db is not None:
            self.db.save(self.session_id, self.store)
        self._dirty = False

    # ---- 命令の実行 ------------------------------------------------------

    async def _execute(self, cmd: Command, cause: Envelope) -> None:
        match cmd:
            case Interrupt(utterance_id=utt):
                await self._send_mouth(cause, "tts.stop", {"utterance_id": utt})
            case CancelHead():
                if self._head_task is not None:
                    self._head_task.cancel()
                    self._head_task = None
            case FinalizeStt():
                # STT(Pipecat)をつないだら、ここで確定を要求する。文字入力では stt.final が直接来る
                pass
            case InvokeHead():
                await self._invoke_head(cmd, cause)
            case Speak(utterance_id=utt, message=message):
                self.store.remember("companion", message)
                self._dirty = True
                delivered = await self._send_mouth(
                    cause, "tts.play", {"utterance_id": utt, "text": message}
                )
                if not delivered:
                    # 口がつながっていなければ文字だけで返したことにし、すぐ再生完了にする
                    await self.hub.publish(
                        cause.child(
                            "tts.done",
                            NERVE_SOURCE,
                            payload={"utterance_id": utt, "interrupted": False, "text_only": True},
                        )
                    )
            case RunTools(invocation_id=inv, tool_calls=calls):
                # ツールはまだ無い。結果を返すと頭が呼ばれ続けかねないので、記録だけして捨てる
                for call in calls:
                    self.hub.emit(
                        {
                            "kind": "note",
                            "session_id": self.session_id,
                            "text": f"未知のツール呼び出しを捨てました: {call.get('name')}",
                            "invocation_id": inv,
                        }
                    )
            case ApplyStateUpdate(update=update):
                changed = self.store.apply(update)
                if changed:
                    self._dirty = True
                    await self._send_mouth(cause, "state.changed", changed)
                    self._emit_turn(self.state.phase, cause, [])
            case RequestRead(scene=scene, frame_ref=frame_ref):
                await self.hub.send_to(
                    SEER,
                    cause.child(
                        "read.request",
                        NERVE_SOURCE,
                        payload={"scene": scene, "frame_ref": frame_ref},
                    ),
                )

    async def _send_mouth(self, cause: Envelope, type_: EventType, payload: dict[str, Any]) -> bool:
        return await self.hub.send_to(MOUTH, cause.child(type_, NERVE_SOURCE, payload=payload))

    async def _invoke_head(self, cmd: InvokeHead, cause: Envelope) -> None:
        if cmd.trigger == "utterance" and cmd.utterance:
            self.store.remember("player", cmd.utterance)
            self._dirty = True
        messages = build_messages(self.layers, self.store, cmd)
        images = [cmd.event.image] if cmd.event is not None and cmd.event.image else []
        invoke = cause.child(
            "head.invoke",
            NERVE_SOURCE,
            payload={
                "invocation_id": cmd.invocation_id,
                "trigger": cmd.trigger,
                "utterance": cmd.utterance,
                "results": len(cmd.results),
                "model": self.head.model,
                "messages": messages,
                "images": len(images),
            },
        )
        await self.hub.publish(invoke)
        self._head_task = asyncio.create_task(
            self._call_head(cmd.invocation_id, messages, invoke, images),
            name=f"head:{self.session_id}:{cmd.invocation_id}",
        )

    async def _call_head(
        self,
        invocation_id: int,
        messages: list[dict[str, str]],
        invoke: Envelope,
        images: list[str] | None = None,
    ) -> None:
        started = time.monotonic()
        payload: dict[str, Any] = {"invocation_id": invocation_id}
        try:
            completion = await self.head.complete(messages, images or ())
            parsed = await parse_head_output(completion.text, self.system_repair)
            payload |= {"model": completion.model, "usage": completion.usage}
            if parsed.output is not None:
                payload |= {"ok": True, "repair_stage": parsed.stage}
                payload |= parsed.output.model_dump(mode="json")
            else:
                # 直せなかったら、そのターンは話さない。壊れた出力は画面と記録に残す
                payload |= {
                    "ok": False,
                    "speak": False,
                    "error": parsed.error,
                    "raw": completion.text,
                }
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("head call failed: %r", e)
            payload |= {"ok": False, "speak": False, "error": repr(e)}
        payload["latency_ms"] = round((time.monotonic() - started) * 1000)
        reply = invoke.child(
            "head.reply",
            f"head@{self.head.name}",
            correlation_id=invoke.id,
            payload=payload,
        )
        await self.hub.publish(reply)

    # ---- 観測 ------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        s = self.state
        return {
            "kind": "turn",
            "session_id": self.session_id,
            "phase": s.phase.value,
            "queue": len(s.queue),
            "in_flight": s.in_flight,
            "speaking": s.speaking,
            "head": {"name": self.head.name, "model": self.head.model},
            "store": self.store.to_json(),
        }

    def _emit_turn(self, prev: Phase, env: Envelope, cmds: list[Command]) -> None:
        self.hub.emit(
            {
                **self.snapshot(),
                "prev": prev.value,
                "input": env.type,
                "input_id": env.id,
                "commands": [type(c).__name__ for c in cmds],
            }
        )
