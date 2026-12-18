"""ハブのWSエンドポイントとダッシュボード(FastAPI)。"""

from __future__ import annotations

import contextlib
from importlib.resources import files
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ValidationError

from guide.hub.core import Hub
from guide.hub.observe import ObserverQueue, snapshot
from guide.protocol import Envelope, EventType

DEBUG_SOURCE = "debug@dashboard"
DEBUG_SESSION = "debug"


class DebugPublish(BaseModel):
    """ダッシュボードから発行するイベント。source は必ず debug@dashboard になる。"""

    type: EventType
    session_id: str = DEBUG_SESSION
    game: str | None = None
    correlation_id: str | None = None
    payload: dict[str, Any] = {}


def create_app(hub: Hub, *, debug: bool = False) -> FastAPI:
    app = FastAPI(title="GUIDE nerve hub")

    @app.get("/healthz")
    async def healthz() -> dict[str, object]:  # pyright: ignore[reportUnusedFunction]
        return {"ok": True, "components": sorted(hub.components)}

    @app.get("/api/info")
    async def info() -> dict[str, object]:  # pyright: ignore[reportUnusedFunction]
        return {"debug": debug, "debug_session": DEBUG_SESSION}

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
        await websocket.accept()
        queue = ObserverQueue()
        hub.add_tap(queue.put)
        try:
            await websocket.send_json(snapshot(hub))
            while True:
                ev = await queue.get()
                await websocket.send_json({**ev, "dropped": queue.dropped})
        except WebSocketDisconnect:
            pass
        finally:
            hub.remove_tap(queue.put)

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
