# pyright: basic
from typing import Any

import anyio
from fastapi.testclient import TestClient

from guide.hub import Hub, create_app
from guide.hub.observe import ObserverQueue
from guide.protocol import Envelope


def env(type_: str = "game.log", **kw: object) -> Envelope:
    base: dict[str, object] = {"type": type_, "source": "eye@gamepc", "session_id": "s1"}
    base.update(kw)
    return Envelope.model_validate(base)


async def test_taps_see_in_out_and_components() -> None:
    hub = Hub()
    seen: list[dict[str, Any]] = []
    hub.add_tap(seen.append)

    async def sender(e: Envelope) -> None:
        pass

    hub.connect("mouth", sender)
    await hub.publish(env("ptt.down"))
    await hub.send_to("mouth", env("tts.stop", source="nerve@home"))
    hub.disconnect("mouth")
    kinds = [(e["kind"], e.get("dir") or e.get("status")) for e in seen]
    assert kinds == [
        ("component", "connected"),
        ("envelope", "in"),
        ("envelope", "out"),
        ("component", "disconnected"),
    ]
    assert seen[1]["envelope"]["type"] == "ptt.down"
    assert seen[2]["to"] == "mouth"


async def test_duplicates_are_not_tapped() -> None:
    hub = Hub()
    seen: list[dict[str, Any]] = []
    hub.add_tap(seen.append)
    e = env()
    await hub.publish(e)
    await hub.publish(e)
    assert len(seen) == 1


def test_observer_queue_drops_oldest() -> None:
    async def main() -> None:
        q = ObserverQueue(maxsize=2)
        for i in range(5):
            q.put({"i": i})
        assert q.dropped == 3
        assert (await q.get())["i"] == 3
        assert (await q.get())["i"] == 4

    anyio.run(main)


def test_dashboard_page_and_info() -> None:
    client = TestClient(create_app(Hub()))
    assert "GUIDE nerve" in client.get("/dashboard").text
    info = client.get("/api/info").json()
    assert info["debug"] is False
    assert info["known_components"] == []


def test_debug_publish_disabled_by_default() -> None:
    client = TestClient(create_app(Hub()))
    assert client.post("/debug/publish", json={"type": "ptt.down"}).status_code == 404


def test_debug_publish_goes_through_hub_and_observer() -> None:
    hub = Hub()
    got: list[Envelope] = []

    async def on_any(e: Envelope) -> None:
        got.append(e)

    hub.subscribe("", on_any)
    client = TestClient(create_app(hub, debug=True))
    with client.websocket_connect("/observe/ws") as obs:
        # デバッグ時はダッシュボード自体が debugger としてつながっている
        snap = obs.receive_json()
        snap.pop("usage")
        assert snap == {
            "kind": "snapshot",
            "components": ["debugger"],
            "plugins": [],
            "sessions": [],
        }
        res = client.post("/debug/publish", json={"type": "ptt.down", "payload": {"origin": "pc"}})
        assert res.status_code == 200
        ev = obs.receive_json()
    assert ev["kind"] == "envelope"
    assert ev["dir"] == "in"
    assert ev["envelope"]["source"] == "debugger@dashboard"
    assert ev["envelope"]["session_id"] == "debug"
    assert [e.type for e in got] == ["ptt.down"]
    assert got[0].source == "debugger@dashboard"


def test_debug_publish_rejects_unknown_type() -> None:
    client = TestClient(create_app(Hub(), debug=True))
    assert client.post("/debug/publish", json={"type": "nope"}).status_code == 422


def test_observer_sees_component_connect() -> None:
    client = TestClient(create_app(Hub()))
    with client.websocket_connect("/observe/ws") as obs:
        obs.receive_json()
        with client.websocket_connect("/ws/eye"):
            ev = obs.receive_json()
            assert ev["kind"] == "component"
            assert ev["component"] == "eye"
            assert ev["status"] == "connected"


def test_debugger_component_only_while_debug_dashboard_open() -> None:
    hub = Hub()
    client = TestClient(create_app(hub, debug=True))
    assert hub.components == frozenset()
    with client.websocket_connect("/observe/ws") as obs:
        obs.receive_json()
        assert hub.components == frozenset({"debugger"})
    client.get("/healthz")
    assert hub.components == frozenset()


def test_no_debugger_component_without_debug() -> None:
    hub = Hub()
    client = TestClient(create_app(hub))
    with client.websocket_connect("/observe/ws") as obs:
        snap = obs.receive_json()
        snap.pop("usage")
        assert snap == {"kind": "snapshot", "components": [], "plugins": [], "sessions": []}
        assert hub.components == frozenset()


async def test_disconnect_left_and_stale_sender() -> None:
    hub = Hub()
    seen: list[dict[str, Any]] = []
    hub.add_tap(seen.append)

    async def old(e: Envelope) -> None:
        pass

    async def new(e: Envelope) -> None:
        pass

    hub.connect("mouth-web-a", old)
    hub.connect("mouth-web-a", new)  # 同じ名前でつなぎ直した
    hub.disconnect("mouth-web-a", sender=old)  # 古い接続の後始末では外さない
    assert "mouth-web-a" in hub.components
    hub.disconnect("mouth-web-a", sender=new, left=True)
    assert "mouth-web-a" not in hub.components
    assert [e.get("status") for e in seen] == ["connected", "connected", "left"]


def test_websocket_graceful_close_is_left() -> None:
    hub = Hub()
    seen: list[dict[str, Any]] = []
    hub.add_tap(seen.append)
    c = TestClient(create_app(hub))
    with c.websocket_connect("/ws/mouth-web-b") as ws:
        ws.close(1000)
    with c.websocket_connect("/ws/eye") as ws:
        ws.close(1011)
    statuses = [(e["component"], e["status"]) for e in seen if e["kind"] == "component"]
    assert ("mouth-web-b", "left") in statuses
    assert ("eye", "disconnected") in statuses
