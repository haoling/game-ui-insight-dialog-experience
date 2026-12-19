"""ハブのWSエンドポイントとダッシュボード(FastAPI)。"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator
from importlib.resources import files
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ValidationError

from guide.hub.core import Hub
from guide.hub.observe import ObserverQueue, snapshot
from guide.protocol import Envelope, EventType
from guide.usage import METER

if TYPE_CHECKING:
    from guide.session import SessionManager

DEBUG_COMPONENT = "debugger"
DEBUG_SOURCE = f"{DEBUG_COMPONENT}@dashboard"
KNOWN_COMPONENTS = ("eye", "mouth")
"""常に図に出すコンポーネント。つながっていなければオフラインで表示する。"""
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


class Say(BaseModel):
    """文字で話しかける。PTT押下 → PTT離す → 文字起こし確定 の3つとして流す。"""

    text: str
    session_id: str | None = None
    game: str | None = None


def create_app(hub: Hub, *, debug: bool = False, sessions: SessionManager | None = None) -> FastAPI:
    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        yield
        if sessions is not None:
            await sessions.aclose()

    app = FastAPI(title="GUIDE nerve hub", lifespan=lifespan)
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

        async def send(env: Envelope) -> None:
            await websocket.send_text(env.model_dump_json())

        hub.connect(component, send)
        try:
            while True:
                raw = await websocket.receive_text()
                try:
                    env = Envelope.model_validate_json(raw)
                except ValidationError as e:
                    await websocket.send_json(
                        {
                            "error": "invalid_envelope",
                            "detail": e.errors(include_url=False, include_context=False),
                        }
                    )
                    continue
                await hub.publish(env)
        except WebSocketDisconnect:
            pass
        finally:
            with contextlib.suppress(Exception):
                hub.disconnect(component)

    return app
