# pyright: basic
from pathlib import Path

import anyio
from fastapi.testclient import TestClient

from guide.hub import Hub, JsonlRecorder, create_app, read_jsonl
from guide.protocol import Envelope


def env(type_: str = "game.log", **kw: object) -> Envelope:
    base: dict[str, object] = {"type": type_, "source": "eye@gamepc", "session_id": "s1"}
    base.update(kw)
    return Envelope.model_validate(base)


async def test_publish_routes_by_prefix_and_dedupes() -> None:
    hub = Hub()
    got: list[str] = []

    async def on_screen(e: Envelope) -> None:
        got.append(e.type)

    hub.subscribe("screen", on_screen)
    e1 = env("screen.changed")
    assert await hub.publish(e1)
    assert not await hub.publish(e1)  # 同じidは捨てる
    await hub.publish(env("game.log"))
    await hub.publish(env("screen.classified"))
    assert got == ["screen.changed", "screen.classified"]


async def test_empty_prefix_receives_everything() -> None:
    hub = Hub()
    got: list[str] = []

    async def on_any(e: Envelope) -> None:
        got.append(e.type)

    hub.subscribe("", on_any)
    await hub.publish(env("ptt.down"))
    await hub.publish(env("tts.done"))
    assert got == ["ptt.down", "tts.done"]


async def test_recorder_roundtrip(tmp_path: Path) -> None:
    rec = JsonlRecorder(tmp_path / "rec" / "s1.jsonl")
    hub = Hub(recorder=rec)
    sent = [env("game.log", payload={"kind": "join"}), env("screen.changed")]
    for e in sent:
        await hub.publish(e)
    rec.close()
    assert list(read_jsonl(rec.path)) == sent


def test_websocket_publish_and_invalid_envelope() -> None:
    hub = Hub()
    got: list[Envelope] = []

    async def on_any(e: Envelope) -> None:
        got.append(e)

    hub.subscribe("", on_any)
    client = TestClient(create_app(hub))
    with client.websocket_connect("/ws/eye") as ws:
        assert client.get("/healthz").json()["components"] == ["eye"]
        ws.send_text('{"type": "nope"}')
        err = ws.receive_json()
        assert err["error"] == "invalid_envelope"
        e = env("screen.changed")
        ws.send_text(e.model_dump_json())
        ws.send_text('{"type": "nope"}')  # 処理順を確かめるための区切り
        ws.receive_json()
    assert got == [e]
    assert client.get("/healthz").json()["components"] == []


def test_send_to_component() -> None:
    hub = Hub()
    client = TestClient(create_app(hub))
    with client.websocket_connect("/ws/mouth") as ws:
        client.get("/healthz")  # 接続の登録を待つ
        out = env("tts.stop", source="nerve@home", payload={"utterance_id": 1})
        assert anyio.run(hub.send_to, "mouth", out)
        assert Envelope.model_validate_json(ws.receive_text()) == out
