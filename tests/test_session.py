# pyright: basic
import asyncio
from collections.abc import Sequence
from typing import Any

from fastapi.testclient import TestClient

from guide.head import FakeHead
from guide.head.client import Completion, Messages
from guide.hub import Hub, create_app
from guide.protocol import Envelope
from guide.session import SessionManager


def env(type_: str, payload: dict[str, Any] | None = None, **kw: Any) -> Envelope:
    base: dict[str, Any] = {
        "type": type_,
        "source": "test@local",
        "session_id": "s1",
        "payload": payload or {},
    }
    base.update(kw)
    return Envelope.model_validate(base)


class Rig:
    def __init__(self, head: Any = None, mouth: bool = False) -> None:
        self.hub = Hub()
        self.head = head or FakeHead()
        self.sessions = SessionManager(self.hub, self.head, clock=lambda: 100.0)
        self.seen: list[Envelope] = []
        self.to_mouth: list[Envelope] = []
        self.taps: list[dict[str, Any]] = []
        self.hub.add_tap(self.taps.append)

        async def on_any(e: Envelope) -> None:
            self.seen.append(e)

        self.hub.subscribe("", on_any)
        if mouth:

            async def mouth_send(e: Envelope) -> None:
                self.to_mouth.append(e)

            self.hub.connect("mouth", mouth_send)

    async def say(self, text: str, session: str = "s1") -> None:
        for t, p in (("ptt.down", {}), ("ptt.up", {}), ("stt.final", {"text": text})):
            await self.hub.publish(env(t, p, session_id=session))
        await self.sessions.wait_idle()

    def phase(self, session: str = "s1") -> str:
        return self.sessions.sessions[session].state.phase.value

    def types(self) -> list[str]:
        return [e.type for e in self.seen]

    async def close(self) -> None:
        await self.sessions.aclose()


async def test_text_conversation_without_mouth_returns_to_idle() -> None:
    rig = Rig()
    await rig.say("こんにちは")
    assert rig.types() == [
        "ptt.down",
        "ptt.up",
        "stt.final",
        "head.invoke",
        "head.reply",
        "tts.done",  # 口がいないので文字だけで返して、すぐ再生完了にする
    ]
    reply = rig.seen[4]
    assert reply.payload["message"] == "「こんにちは」って言ったね。"
    assert reply.payload["ok"] is True
    assert reply.payload["repair_stage"] == 0
    assert reply.source == "head@fake"
    assert reply.correlation_id == rig.seen[3].id
    assert reply.trace_id == rig.seen[2].trace_id  # 文字起こしの trace を引き継ぐ
    assert rig.seen[5].payload["text_only"] is True
    assert rig.phase() == "idle"
    s = rig.sessions.sessions["s1"]
    assert [(e.role, e.text) for e in s.store.recent] == [
        ("player", "こんにちは"),
        ("companion", "「こんにちは」って言ったね。"),
    ]
    await rig.close()


async def test_recent_is_in_the_next_prompt() -> None:
    head = FakeHead()
    rig = Rig(head)
    await rig.say("一回目")
    await rig.say("二回目")
    second_prompt = head.calls[1][1]["content"]
    assert "プレイヤー: 一回目" in second_prompt
    assert "あなた: 「一回目」って言ったね。" in second_prompt
    await rig.close()


async def test_with_mouth_waits_for_tts_done() -> None:
    rig = Rig(mouth=True)
    await rig.say("やあ")
    assert [e.type for e in rig.to_mouth] == ["tts.play"]
    play = rig.to_mouth[0]
    assert play.payload == {"utterance_id": 1, "text": "「やあ」って言ったね。"}
    assert rig.phase() == "speaking"
    await rig.hub.publish(env("tts.done", {"utterance_id": 1}))
    await rig.sessions.wait_idle()
    assert rig.phase() == "idle"
    await rig.close()


async def test_barge_in_while_speaking_sends_tts_stop() -> None:
    rig = Rig(mouth=True)
    await rig.say("やあ")
    await rig.hub.publish(env("ptt.down"))
    await rig.sessions.wait_idle()
    assert [e.type for e in rig.to_mouth] == ["tts.play", "tts.stop"]
    assert rig.to_mouth[1].payload == {"utterance_id": 1}
    assert rig.phase() == "listening"
    await rig.close()


class SlowHead:
    name = "slow"
    model = "slow"

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = False

    async def complete(self, messages: Messages, images: Sequence[str] = ()) -> Completion:
        self.started.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return Completion("{}", "slow")


async def test_barge_in_while_thinking_cancels_head() -> None:
    head = SlowHead()
    rig = Rig(head)
    for t, p in (("ptt.down", {}), ("ptt.up", {}), ("stt.final", {"text": "考えて"})):
        await rig.hub.publish(env(t, p))
    await head.started.wait()
    assert rig.phase() == "thinking"
    await rig.hub.publish(env("ptt.down"))
    await rig.sessions.wait_idle()
    assert head.cancelled
    assert rig.phase() == "listening"
    assert "head.reply" not in rig.types()
    await rig.close()


async def test_broken_output_is_repaired_or_stays_silent() -> None:
    head = FakeHead(replies=['```json\n{"speak": true, "message": "直った"}\n```', "JSONじゃない"])
    rig = Rig(head)
    await rig.say("一回目")
    replies = [e for e in rig.seen if e.type == "head.reply"]
    assert replies[0].payload["repair_stage"] == 3
    assert replies[0].payload["message"] == "直った"
    await rig.say("二回目")
    replies = [e for e in rig.seen if e.type == "head.reply"]
    assert replies[1].payload["ok"] is False
    assert replies[1].payload["speak"] is False
    assert replies[1].payload["raw"] == "JSONじゃない"
    # 話さずに待機へ戻る(tts.done は1回目の分だけ)
    assert rig.types().count("tts.done") == 1
    assert rig.phase() == "idle"
    await rig.close()


async def test_head_exception_becomes_silent_reply() -> None:
    class Broken:
        name = "broken"
        model = "broken"

        async def complete(self, messages: Messages, images: Sequence[str] = ()) -> Completion:
            raise RuntimeError("network down")

    rig = Rig(Broken())
    await rig.say("やあ")
    reply = next(e for e in rig.seen if e.type == "head.reply")
    assert reply.payload["ok"] is False
    assert "network down" in reply.payload["error"]
    assert rig.phase() == "idle"
    await rig.close()


async def test_state_update_goes_to_store_and_mouth() -> None:
    head = FakeHead(
        replies=[
            '{"speak": true, "message": "了解", "state_update": '
            '{"goal": "鉄を集める", "progress": {"iron": 3}}}'
        ]
    )
    rig = Rig(head, mouth=True)
    await rig.say("鉄を集めたい")
    s = rig.sessions.sessions["s1"]
    assert s.store.goal == "鉄を集める"
    assert s.store.progress == {"iron": 3}
    assert [e.type for e in rig.to_mouth] == ["state.changed", "tts.play"]
    assert rig.to_mouth[0].payload == {"goal": "鉄を集める", "progress": {"iron": 3}}
    await rig.close()


async def test_read_result_while_idle_invokes_head_with_result() -> None:
    rig = Rig()
    await rig.hub.publish(env("read.result", {"mob": "スライム"}, correlation_id="c1"))
    await rig.sessions.wait_idle()
    inv = next(e for e in rig.seen if e.type == "head.invoke")
    assert inv.payload["trigger"] == "result"
    assert inv.payload["results"] == 1
    assert "スライム" in inv.payload["messages"][1]["content"]
    await rig.close()


async def test_sessions_are_separate() -> None:
    rig = Rig()
    await rig.say("A", session="a")
    await rig.hub.publish(env("ptt.down", session_id="b"))
    await rig.sessions.wait_idle()
    assert rig.phase("a") == "idle"
    assert rig.phase("b") == "listening"
    await rig.close()


async def test_turn_taps_show_transitions() -> None:
    rig = Rig()
    await rig.say("やあ")
    turns = [(t["prev"], t["phase"]) for t in rig.taps if t["kind"] == "turn"]
    assert turns == [
        ("idle", "listening"),
        ("listening", "finalizing"),
        ("finalizing", "thinking"),
        ("thinking", "speaking"),
        ("speaking", "idle"),
    ]
    await rig.close()


async def test_unknown_tool_calls_are_dropped_with_a_note() -> None:
    head = FakeHead(
        replies=['{"speak": false, "tool_calls": [{"name": "fly_to_the_moon", "arguments": {}}]}']
    )
    rig = Rig(head)
    await rig.say("画面読んで")
    notes = [t for t in rig.taps if t["kind"] == "note"]
    assert "fly_to_the_moon" in notes[0]["text"]
    assert rig.types().count("head.invoke") == 1
    assert rig.phase() == "idle"
    await rig.close()


def test_say_endpoint_and_snapshot() -> None:
    hub = Hub()
    sessions = SessionManager(hub, FakeHead())
    with TestClient(create_app(hub, debug=True, sessions=sessions)) as client:
        info = client.get("/api/info").json()
        assert info["default_session"] == "debug"
        assert info["head"] == {"name": "fake", "model": "fake"}
        assert info["observer"] is None
        with client.websocket_connect("/observe/ws") as obs:
            assert obs.receive_json()["sessions"] == []
            res = client.post("/api/say", json={"text": "やあ"})
            assert res.status_code == 200
            assert res.json()["session_id"] == "debug"
            got: list[dict[str, Any]] = []
            while not any(
                g["kind"] == "turn" and g["phase"] == "idle" and g["prev"] == "speaking"
                for g in got
            ):
                got.append(obs.receive_json())
        reply = next(
            g for g in got if g["kind"] == "envelope" and g["envelope"]["type"] == "head.reply"
        )
        assert reply["envelope"]["payload"]["message"] == "「やあ」って言ったね。"
        sources = [g["envelope"]["source"] for g in got if g["kind"] == "envelope"]
        assert sources[:3] == ["keyboard@dashboard"] * 3
        assert client.post("/api/say", json={"text": "  "}).status_code == 422


def test_say_defaults_to_main_session_without_debug() -> None:
    hub = Hub()
    with TestClient(create_app(hub, sessions=SessionManager(hub, FakeHead()))) as client:
        assert client.post("/api/say", json={"text": "やあ"}).json()["session_id"] == "main"


async def test_mouth_that_reconnects_soon_reads_the_missed_reply() -> None:
    now = [100.0]
    rig = Rig()
    rig.sessions._clock = lambda: now[0]  # pyright: ignore[reportPrivateUsage]
    await rig.say("こんにちは")  # 口がいないので文字だけ
    got: list[Envelope] = []

    async def web_mouth(e: Envelope) -> None:
        got.append(e)

    rig.hub.connect("mouth-web-x", web_mouth)
    hello = {"name": "声(ブラウザ)", "provides": {"mouth": True}}
    now[0] = 130.0
    await rig.hub.publish(
        env("plugin.hello", hello, source="mouth-web-x@plugin", session_id="debug")
    )
    await rig.sessions.wait_idle()
    plays = [e for e in got if e.type == "tts.play"]
    assert [e.payload for e in plays] == [
        {"utterance_id": 1, "text": "「こんにちは」って言ったね。", "replay": True}
    ]
    assert plays[0].session_id == "s1"
    # 一度読んだら、もう読み直さない
    await rig.hub.publish(
        env("plugin.hello", hello, source="mouth-web-x@plugin", session_id="debug")
    )
    await rig.sessions.wait_idle()
    assert len([e for e in got if e.type == "tts.play"]) == 1
    await rig.close()


async def test_missed_reply_is_not_replayed_after_a_while() -> None:
    now = [100.0]
    rig = Rig()
    rig.sessions._clock = lambda: now[0]  # pyright: ignore[reportPrivateUsage]
    await rig.say("こんにちは")
    got: list[Envelope] = []

    async def web_mouth(e: Envelope) -> None:
        got.append(e)

    rig.hub.connect("mouth-web-x", web_mouth)
    now[0] = 200.0
    await rig.hub.publish(
        env("plugin.hello", {"provides": {"mouth": True}}, source="mouth-web-x@plugin")
    )
    await rig.sessions.wait_idle()
    assert [e for e in got if e.type == "tts.play"] == []
    await rig.close()
