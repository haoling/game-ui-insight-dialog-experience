"""本物のuvicornで起動して、WSがつながることを確かめる。

TestClient はWSライブラリなしでも動くため、本番サーバでのWS対応はここで見る。
"""

import socket
import threading
import time
from collections.abc import Iterator

import pytest
import uvicorn
from websockets.sync.client import connect

from guide.hub import Hub, create_app
from guide.protocol import Envelope


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def server() -> Iterator[tuple[int, Hub]]:
    hub = Hub()
    port = _free_port()
    config = uvicorn.Config(create_app(hub), host="127.0.0.1", port=port, log_level="warning")
    srv = uvicorn.Server(config)
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    deadline = time.monotonic() + 10
    while not srv.started:
        if time.monotonic() > deadline:
            raise RuntimeError("server did not start")
        time.sleep(0.05)
    yield port, hub
    srv.should_exit = True
    th.join(timeout=5)


def test_websocket_over_real_server(server: tuple[int, Hub]) -> None:
    port, hub = server
    got: list[Envelope] = []

    async def on_any(e: Envelope) -> None:
        got.append(e)

    hub.subscribe("", on_any)
    env = Envelope(type="ptt.down", source="mouth@phone", session_id="s1")
    with connect(f"ws://127.0.0.1:{port}/ws/mouth") as ws:
        ws.send(env.model_dump_json())
        ws.send('{"type": "nope"}')
        assert "invalid_envelope" in str(ws.recv(timeout=5))
    assert got == [env]
