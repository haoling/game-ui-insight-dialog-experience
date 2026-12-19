# pyright: basic
"""神経の合言葉(GUIDE_TOKEN)。別のPCからつなぐときに、知っているものだけを通す。"""

import asyncio
import socket
import threading
import time
from collections.abc import Iterator
from urllib.parse import quote

import pytest
import uvicorn
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from websockets.exceptions import InvalidStatus
from websockets.sync.client import connect

from guide.__main__ import announce
from guide.eye.link import send_forever
from guide.hub import Hub, create_app
from guide.hub.auth import COOKIE
from guide.plugin import Plugin
from guide.protocol import Envelope

TOKEN = "dummy token/+"  # テスト用の値。空白や記号も通ることを確かめる


def client(token: str | None = TOKEN) -> TestClient:
    return TestClient(create_app(Hub(), token=token))


def test_without_token_everything_is_open() -> None:
    c = client(None)
    assert c.get("/api/info").status_code == 200
    assert c.get("/dashboard").status_code == 200
    with c.websocket_connect("/ws/eye"):
        pass


def test_healthz_is_always_open() -> None:
    assert client().get("/healthz").json()["ok"] is True


def test_http_without_or_with_wrong_token_is_refused() -> None:
    c = client()
    assert c.get("/api/info").status_code == 401
    assert "GUIDE_TOKEN" in c.get("/dashboard").text
    r = c.get("/api/info", headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401
    assert c.post("/api/say", json={"text": "こんにちは"}).status_code == 401


def test_http_with_bearer_header() -> None:
    r = client().get("/api/info", headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200


def test_dashboard_with_query_token_sets_a_cookie_and_hides_it() -> None:
    c = client()
    r = c.get("/dashboard", params={"token": TOKEN}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/dashboard"
    set_cookie = r.headers["set-cookie"]
    assert set_cookie.startswith(f"{COOKIE}=")
    assert "HttpOnly" in set_cookie
    # クッキーが付いたので、次からは合言葉なしで開ける(fetch や WS も同じ)
    assert c.get("/dashboard").status_code == 200
    assert c.get("/api/info").status_code == 200
    with c.websocket_connect("/observe/ws") as ws:
        assert "components" in ws.receive_json()


def test_dashboard_redirect_keeps_other_query() -> None:
    r = client().get(
        "/dashboard", params={"token": TOKEN, "session": "main"}, follow_redirects=False
    )
    assert r.headers["location"] == "/dashboard?session=main"


def test_websocket_needs_the_token() -> None:
    c = client()
    with pytest.raises(WebSocketDisconnect), c.websocket_connect("/ws/eye"):
        pass
    with pytest.raises(WebSocketDisconnect), c.websocket_connect("/observe/ws"):
        pass
    with c.websocket_connect("/ws/eye", headers={"Authorization": f"Bearer {TOKEN}"}):
        pass
    with c.websocket_connect(f"/ws/eye?token={quote(TOKEN, safe='')}"):
        pass


# ---- 本物のサーバで、目とプラグインが合言葉を付けてつなぐ ----------------------------------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def server() -> Iterator[tuple[str, Hub]]:
    hub = Hub()
    port = _free_port()
    config = uvicorn.Config(
        create_app(hub, token=TOKEN), host="127.0.0.1", port=port, log_level="warning"
    )
    srv = uvicorn.Server(config)
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    deadline = time.monotonic() + 10
    while not srv.started:
        if time.monotonic() > deadline:
            raise RuntimeError("server did not start")
        time.sleep(0.05)
    yield f"ws://127.0.0.1:{port}", hub
    srv.should_exit = True
    th.join(timeout=5)


def test_real_server_refuses_websocket_without_token(server: tuple[str, Hub]) -> None:
    url, _ = server
    with pytest.raises(InvalidStatus), connect(f"{url}/ws/eye"):
        pass


async def _wait_for(cond: object, timeout: float = 5) -> None:
    deadline = time.monotonic() + timeout
    while not cond():  # type: ignore[operator]
        if time.monotonic() > deadline:
            raise AssertionError("timed out")
        await asyncio.sleep(0.02)


def test_eye_link_sends_with_token(server: tuple[str, Hub]) -> None:
    url, hub = server
    got: list[Envelope] = []

    async def on_any(e: Envelope) -> None:
        got.append(e)

    hub.subscribe("", on_any)

    async def go() -> None:
        queue: asyncio.Queue[Envelope] = asyncio.Queue()
        e = Envelope(type="game.log", source="eye@gamepc", session_id="main", payload={})
        queue.put_nowait(e)
        task = asyncio.create_task(send_forever(url, "eye", queue, token=TOKEN))
        try:
            await _wait_for(lambda: got)
        finally:
            task.cancel()
        assert got[0].id == e.id

    asyncio.run(go())


def test_plugin_uses_guide_token_from_env(
    server: tuple[str, Hub], monkeypatch: pytest.MonkeyPatch
) -> None:
    url, _ = server
    monkeypatch.setenv("GUIDE_TOKEN", TOKEN)
    plugin = Plugin("テスト", component="tester", hub=url)
    assert plugin.token == TOKEN

    async def go() -> None:
        task = asyncio.create_task(plugin.run())
        try:
            await asyncio.wait_for(plugin.connected.wait(), 5)
        finally:
            task.cancel()

    asyncio.run(go())  # 合言葉が違えば断られ続け、connected が立たずに時間切れになる


def test_announce_warns_when_open_without_token(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO", logger="guide")
    announce("0.0.0.0", 8765, None)
    assert any("GUIDE_TOKEN" in r.message and r.levelname == "WARNING" for r in caplog.records)
    caplog.clear()
    announce("0.0.0.0", 8765, "x")
    assert not any(r.levelname == "WARNING" for r in caplog.records)
    caplog.clear()
    announce("127.0.0.1", 8765, None)
    assert not any(r.levelname == "WARNING" for r in caplog.records)
