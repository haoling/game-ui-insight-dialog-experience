"""ハブのWSエンドポイントとダッシュボード(FastAPI)。"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from collections.abc import AsyncGenerator
from importlib.resources import files
from typing import TYPE_CHECKING, Any, cast

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, ValidationError

from guide.ear.audio import audio_format
from guide.hub.auth import TokenGuard
from guide.hub.core import Hub
from guide.hub.observe import ObserverQueue, snapshot
from guide.mouth.text import chunks
from guide.mouth.voicevox import EngineError, Synthesizer, Voice
from guide.protocol import Envelope, EventType
from guide.usage import METER

if TYPE_CHECKING:
    from guide.session import SessionManager

DEBUG_COMPONENT = "debugger"
DEBUG_SOURCE = f"{DEBUG_COMPONENT}@dashboard"
KNOWN_COMPONENTS: tuple[str, ...] = ()
"""常に図に出すコンポーネント。口・目・感覚器はどれもプラグインなので、つないだものだけ出す
(使わないものが「受信なし」で並ばないように)。"""
DEBUG_SESSION = "debug"
MAIN_SESSION = "main"
KEYBOARD_SOURCE = "keyboard@dashboard"
"""ダッシュボードの「話しかける」欄から打った文字の source。"""


class DebugPublish(BaseModel):
    """ダッシュボードから発行するイベント。source は必ず debugger@dashboard になる。"""

    type: EventType
    session_id: str = DEBUG_SESSION
    game: str | None = None
    correlation_id: str | None = None
    payload: dict[str, Any] = {}


GRACEFUL_CLOSE = frozenset({1000, 1001})
"""自分から閉じた(正常終了・ページを閉じた)ときのWSの閉じ方。落ちたときは 1006 など。"""
TTS_MAX_TEXT = 1000
"""/api/tts で1回に声にできる文字数。"""


class Say(BaseModel):
    """文字で話しかける。PTT押下 → PTT離す → 文字起こし確定 の3つとして流す。"""

    text: str
    session_id: str | None = None
    game: str | None = None


def create_app(
    hub: Hub,
    *,
    debug: bool = False,
    sessions: SessionManager | None = None,
    token: str | None = None,
    tts: Synthesizer | None = None,
    voice: Voice | None = None,
) -> FastAPI:
    """token を渡すと、/healthz 以外は合言葉を知っているものだけがつなげる(guide.hub.auth)。

    tts を渡すと、声を作る窓口(/api/tts)と、ブラウザで開く口のページ(/mouth)が使える。
    """

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        yield
        if sessions is not None:
            await sessions.aclose()
        if tts is not None:
            await tts.aclose()

    app = FastAPI(title="GUIDE nerve hub", lifespan=lifespan)
    if token:
        app.add_middleware(TokenGuard, token=token)
    default_session = DEBUG_SESSION if debug else MAIN_SESSION

    METER.listener = hub.emit

    def _snapshot() -> dict[str, Any]:
        snap = snapshot(hub)
        snap["sessions"] = sessions.snapshot() if sessions is not None else []
        snap["usage"] = METER.snapshot()
        return snap

    debuggers = 0  # デバッグモードで開いているダッシュボードの数

    async def _to_debugger(env: Envelope) -> None:
        # 送られた封筒はタップ経由でダッシュボードに見えるので、ここでは何もしない
        return None

    @app.get("/healthz")
    async def healthz() -> dict[str, object]:  # pyright: ignore[reportUnusedFunction]
        return {"ok": True, "components": sorted(hub.components)}

    @app.get("/api/info")
    async def info() -> dict[str, object]:  # pyright: ignore[reportUnusedFunction]
        return {
            "debug": debug,
            "debug_session": DEBUG_SESSION,
            "debug_component": DEBUG_COMPONENT,
            "known_components": list(KNOWN_COMPONENTS),
            "default_session": default_session,
            "head": (
                {"name": sessions.head.name, "model": sessions.head.model}
                if sessions is not None
                else None
            ),
            "observer": (
                {"model": sessions.observer_model.model}
                if sessions is not None and sessions.observer_model is not None
                else None
            ),
        }

    @app.post("/api/say")
    async def say(req: Say) -> dict[str, object]:  # pyright: ignore[reportUnusedFunction]
        text = req.text.strip()
        if not text:
            raise HTTPException(status_code=422, detail="text is empty")
        session_id = req.session_id or default_session
        down = Envelope(
            type="ptt.down",
            source=KEYBOARD_SOURCE,
            session_id=session_id,
            game=req.game,
            payload={"origin": "keyboard"},
        )
        up = down.child("ptt.up", KEYBOARD_SOURCE, payload={"origin": "keyboard"})
        final = down.child(
            "stt.final", KEYBOARD_SOURCE, payload={"text": text, "lang": "ja", "confidence": 1.0}
        )
        for env in (down, up, final):
            await hub.publish(env)
        return {"session_id": session_id, "trace_id": down.trace_id}

    @app.get("/api/game-events")
    async def game_events(  # pyright: ignore[reportUnusedFunction]
        session_id: str | None = None, limit: int = 50
    ) -> dict[str, object]:
        """状態ストア(SQLite)に入った game.log を新しい順に返す。"""
        db = sessions.db if sessions is not None else None
        if db is None:
            raise HTTPException(status_code=404, detail="state db is not configured")
        sid = session_id or MAIN_SESSION
        return {"session_id": sid, "events": db.events(sid, max(1, min(limit, 500)))}

    @app.get("/dashboard", response_class=HTMLResponse)
    async def dashboard() -> str:  # pyright: ignore[reportUnusedFunction]
        return files("guide.hub").joinpath("static/dashboard.html").read_text(encoding="utf-8")

    @app.get("/mouth", response_class=HTMLResponse)
    async def mouth_page() -> str:  # pyright: ignore[reportUnusedFunction]
        return files("guide.hub").joinpath("static/mouth.html").read_text(encoding="utf-8")

    def _tts() -> Synthesizer:
        if tts is None:
            raise HTTPException(status_code=404, detail="tts is not configured")
        return tts

    @app.get("/api/tts")
    async def tts_audio(  # pyright: ignore[reportUnusedFunction]
        text: str = Query(max_length=TTS_MAX_TEXT),
        speaker: int | None = None,
        speed: float | None = Query(default=None, ge=0.5, le=2.0),
        pitch: float | None = Query(default=None, ge=-0.15, le=0.15),
        intonation: float | None = Query(default=None, ge=0.0, le=2.0),
        volume: float | None = Query(default=None, ge=0.0, le=2.0),
    ) -> Response:
        """文を声(WAV)にする。声の番号などを省くと神経の GUIDE_TTS_* の値。"""
        engine = _tts()
        if not text.strip():
            raise HTTPException(status_code=422, detail="text is empty")
        v = (voice or Voice(speaker=3)).but(
            speaker=speaker, speed=speed, pitch=pitch, intonation=intonation, volume=volume
        )
        try:
            wav = await engine.synthesize(text, v)
        except EngineError as e:
            raise HTTPException(status_code=503, detail=str(e)) from e
        return Response(wav, media_type="audio/wav", headers={"Cache-Control": "no-store"})

    @app.get("/api/tts/chunks")
    async def tts_chunks(  # pyright: ignore[reportUnusedFunction]
        text: str = Query(max_length=TTS_MAX_TEXT * 4),
    ) -> dict[str, object]:
        """読み上げる単位(文ごと)に分ける。口のページは1文ずつ /api/tts で声にする。"""
        return {"chunks": chunks(text)}

    @app.get("/api/tts/speakers")
    async def tts_speakers() -> list[tuple[int, str]]:  # pyright: ignore[reportUnusedFunction]
        try:
            return await _tts().speakers()
        except EngineError as e:
            raise HTTPException(status_code=503, detail=str(e)) from e

    @app.get("/api/tts/info")
    async def tts_info() -> dict[str, object]:  # pyright: ignore[reportUnusedFunction]
        if tts is None:
            return {"available": False}
        v = voice or Voice(speaker=3)
        return {"available": True, "engine": tts.url, "speaker": v.speaker, "speed": v.speed}

    @app.post("/debug/publish")
    async def debug_publish(req: DebugPublish) -> dict[str, object]:  # pyright: ignore[reportUnusedFunction]
        if not debug:
            raise HTTPException(status_code=404)
        env = Envelope(
            type=req.type,
            source=DEBUG_SOURCE,
            session_id=req.session_id,
            game=req.game,
            correlation_id=req.correlation_id,
            payload=req.payload,
        )
        await hub.publish(env)
        return {"id": env.id, "trace_id": env.trace_id}

    @app.websocket("/observe/ws")
    async def observe(websocket: WebSocket) -> None:  # pyright: ignore[reportUnusedFunction]
        nonlocal debuggers
        await websocket.accept()
        if debug:
            # デバッグモードのダッシュボードは、それ自体が「デバッガ」というコンポーネントになる
            debuggers += 1
            if debuggers == 1:
                hub.connect(DEBUG_COMPONENT, _to_debugger)
        queue = ObserverQueue()
        hub.add_tap(queue.put)

        async def _pump() -> None:
            await websocket.send_json(_snapshot())
            while True:
                ev = await queue.get()
                await websocket.send_json({**ev, "dropped": queue.dropped})

        async def _wait_disconnect() -> None:
            # 送るだけだと切断(ブラウザを閉じた・サーバ停止)に気づけず queue.get() で
            # 永遠に待ってしまい、Ctrl+C で止まらなくなる。受信側で切断を見張る。
            while True:
                msg = await websocket.receive()
                if msg["type"] == "websocket.disconnect":
                    return

        pump = asyncio.create_task(_pump())
        watch = asyncio.create_task(_wait_disconnect())
        try:
            await asyncio.wait({pump, watch}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in (pump, watch):
                t.cancel()
            for t in (pump, watch):
                with contextlib.suppress(asyncio.CancelledError, WebSocketDisconnect, Exception):
                    await t
            hub.remove_tap(queue.put)
            if debug:
                debuggers -= 1
                if debuggers == 0:
                    hub.disconnect(DEBUG_COMPONENT)

    @app.websocket("/ws/{component}")
    async def ws(websocket: WebSocket, component: str) -> None:  # pyright: ignore[reportUnusedFunction]
        await websocket.accept()
        # 省いた欄を埋める既定値(プラグインは type と payload だけ送ればよい)
        conn_session = websocket.query_params.get("session") or default_session
        conn_game: str | None = None

        async def send(env: Envelope) -> None:
            await websocket.send_text(env.model_dump_json())

        hub.connect(component, send)
        left = False
        last_down: Envelope | None = None
        try:
            while True:
                msg = await websocket.receive()
                if msg["type"] == "websocket.disconnect":
                    raise WebSocketDisconnect(int(msg.get("code") or 1000))
                chunk = msg.get("bytes")
                if chunk is not None:
                    # 耳のマイクの音(PCM 16bit)。押して話しているあいだだけためる
                    hub.clips.feed(component, chunk)
                    continue
                raw = msg.get("text") or ""
                try:
                    data = json.loads(raw)
                    if not isinstance(data, dict):
                        raise ValueError("an envelope must be a JSON object")
                    filled = fill_defaults(
                        cast(dict[str, Any], data), component, conn_session, conn_game
                    )
                    env = Envelope.model_validate(filled)
                except ValidationError as e:
                    await websocket.send_json(
                        {
                            "error": "invalid_envelope",
                            "detail": e.errors(include_url=False, include_context=False),
                        }
                    )
                    continue
                except ValueError as e:
                    await websocket.send_json({"error": "invalid_json", "detail": str(e)})
                    continue
                if env.type == "plugin.hello":
                    g = env.payload.get("game")
                    if isinstance(g, dict) and cast(dict[str, Any], g).get("id"):
                        conn_game = str(cast(dict[str, Any], g)["id"])
                elif env.type == "ptt.down":
                    # 音を送ると言った ptt.down なら、ここからの音を1つのクリップにためる
                    rate = audio_format(env.payload)
                    if rate is not None:
                        hub.clips.start(component, env.id, env.session_id, rate)
                        last_down = env
                elif env.type == "ptt.up":
                    hub.clips.stop(component)
                    last_down = None
                await hub.publish(env)
        except WebSocketDisconnect as e:
            left = e.code in GRACEFUL_CLOSE
        finally:
            if last_down is not None and hub.clips.recording(component):
                # 押したまま切れた。そこまでの声で聞き取る(話し中のまま止まらないように)
                hub.clips.stop(component)
                with contextlib.suppress(Exception):
                    await hub.publish(
                        last_down.child(
                            "ptt.up", last_down.source, payload={"origin": "disconnected"}
                        )
                    )
            with contextlib.suppress(Exception):
                hub.disconnect(component, sender=send, left=left)

    return app


_NOT_SOURCE = re.compile(r"[^a-z0-9_-]+")


def fill_defaults(
    data: dict[str, Any], component: str, session_id: str, game: str | None
) -> dict[str, Any]:
    """プラグインが省いた封筒の欄を埋める。

    id・ts・trace_id・span_id は Envelope の既定値で、source は ``<component>@plugin``、
    session_id は接続のクエリ ``?session=``(無ければ既定のセッション)、game は名乗りのゲーム。
    """
    out = dict(data)
    if "source" not in out:
        name = _NOT_SOURCE.sub("-", component.lower()).strip("-") or "plugin"
        if not name[0].isalpha():
            name = f"p{name}"
        out["source"] = f"{name}@plugin"
    out.setdefault("session_id", session_id)
    if game is not None:
        out.setdefault("game", game)
    return out
