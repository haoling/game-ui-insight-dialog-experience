"""本物のuvicornで起動して、WSがつながることを確かめる。

TestClient はWSライブラリなしでも動くため、本番サーバでのWS対応はここで見る。
"""

import asyncio
import shutil
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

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


def test_minecraft_eye_sends_log_to_real_server(server: tuple[int, Hub], tmp_path: Path) -> None:
    from guide.eye.minecraft import parse_args, run

    port, hub = server
    got: list[Envelope] = []

    async def on_log(e: Envelope) -> None:
        got.append(e)

    hub.subscribe("game.log", on_log)
    log = tmp_path / "latest.log"
    shutil.copy(Path(__file__).parent / "fixtures" / "minecraft" / "vanilla-en.log", log)
    args = parse_args(
        ["--log", str(log), "--hub", f"ws://127.0.0.1:{port}", "--from-start", "--once"]
    )
    asyncio.run(asyncio.wait_for(run(args), timeout=10))
    deadline = time.monotonic() + 5
    while len(got) < 11 and time.monotonic() < deadline:
        time.sleep(0.05)
    assert [e.payload["kind"] for e in got][:3] == [
        "session.user",
        "server.connect",
        "player.joined",
    ]
    assert len(got) == 11
    assert all(e.game == "minecraft" and e.session_id == "main" for e in got)


def test_screen_eye_sends_classified_to_real_server(server: tuple[int, Hub]) -> None:
    from guide.eye.screen.main import parse_args, run
    from tests.screens import death_screen, world
    from tests.test_screen_eye import Frames

    port, hub = server
    got: list[Envelope] = []

    async def on_screen(e: Envelope) -> None:
        got.append(e)

    hub.subscribe("screen", on_screen)
    base = world("plains")
    dead = death_screen(base)
    args = parse_args(["--hub", f"ws://127.0.0.1:{port}", "--fps", "100"])
    capture = Frames([base, dead, dead.copy(), dead.copy()])
    asyncio.run(asyncio.wait_for(run(args, capture=capture), timeout=10))
    deadline = time.monotonic() + 5
    while not got and time.monotonic() < deadline:
        time.sleep(0.05)
    assert [e.payload["scene"] for e in got] == ["minecraft.death"]
    assert got[0].source.startswith("eye-screen@")
