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


def test_screen_eye_asks_then_sends_frames_to_real_server(server: tuple[int, Hub]) -> None:
    """目 → 神経(window.focus)→ 目(capture.permit)→ 神経(screen.frame)を本物のWSで回す。"""
    from guide.eye.screen.capture import ScriptedWatcher
    from guide.eye.screen.main import parse_args, run
    from tests.test_screen_eye import GAME, Grab

    port, hub = server
    got: list[Envelope] = []

    async def on_focus(e: Envelope) -> None:
        got.append(e)
        if e.type == "window.focus":
            await hub.send_to(
                "eye-screen",
                e.child(
                    "capture.permit",
                    "nerve@hub",
                    payload={"key": e.payload["key"], "allow": True, "reason": "test"},
                ),
            )

    hub.subscribe("window", on_focus)
    hub.subscribe("screen", on_focus)
    args = parse_args(["--hub", f"ws://127.0.0.1:{port}", "--fps", "20"])
    grab = Grab()
    asyncio.run(asyncio.wait_for(run(args, ScriptedWatcher([GAME]), grab, ticks=40), timeout=15))
    deadline = time.monotonic() + 5
    while len(got) < 2 and time.monotonic() < deadline:
        time.sleep(0.05)
    assert [e.type for e in got][:2] == ["window.focus", "screen.frame"]
    assert got[0].source.startswith("eye-screen@")
    assert got[1].payload["reason"] == "new_window"


def test_shutdown_with_dashboard_open() -> None:
    """ダッシュボード(観測WS)を開いたままでも、停止がすぐ終わる(Ctrl+Cで固まらない)。"""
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
    with connect(f"ws://127.0.0.1:{port}/observe/ws") as obs:
        assert "snapshot" in str(obs.recv(timeout=5))
        srv.should_exit = True
        th.join(timeout=5)
        assert not th.is_alive(), "server hung waiting for the observer task"


def test_quick_exit_server_does_not_wait_for_stuck_handlers() -> None:
    """切断に気づかないハンドラが残っていても、神経はすぐ止まる。"""
    from fastapi import FastAPI, WebSocket

    from guide.__main__ import QuickExitServer

    app = FastAPI()

    @app.websocket("/stuck")
    async def stuck(websocket: WebSocket) -> None:  # pyright: ignore[reportUnusedFunction]
        await websocket.accept()
        await websocket.send_text("hi")
        await asyncio.Event().wait()

    port = _free_port()
    srv = QuickExitServer(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="critical"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    deadline = time.monotonic() + 10
    while not srv.started:
        if time.monotonic() > deadline:
            raise RuntimeError("server did not start")
        time.sleep(0.05)
    with connect(f"ws://127.0.0.1:{port}/stuck") as ws:
        assert ws.recv(timeout=5) == "hi"
        start = time.monotonic()
        srv.should_exit = True
        th.join(timeout=5)
        assert not th.is_alive()
        assert time.monotonic() - start < 3
