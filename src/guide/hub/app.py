"""ハブのWSエンドポイント(FastAPI)。"""

from __future__ import annotations

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from guide.hub.core import Hub
from guide.protocol import Envelope


def create_app(hub: Hub) -> FastAPI:
    app = FastAPI(title="GUIDE nerve hub")

    @app.get("/healthz")
    async def healthz() -> dict[str, object]:  # pyright: ignore[reportUnusedFunction]
        return {"ok": True, "components": sorted(hub.components)}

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
            hub.disconnect(component)

    return app
