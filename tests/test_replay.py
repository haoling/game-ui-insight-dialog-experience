from pathlib import Path

from guide.head import FakeHead
from guide.hub import Hub, JsonlRecorder, read_jsonl
from guide.protocol import Envelope
from guide.replay import is_external, replay, summarize
from guide.session import SessionManager


async def record_conversation(path: Path) -> None:
    rec = JsonlRecorder(path)
    hub = Hub(recorder=rec)
    sessions = SessionManager(hub, FakeHead(), clock=lambda: 0.0)
    for text in ("こんにちは", "鉄はどこ?"):
        first = Envelope(type="ptt.down", source="keyboard@dashboard", session_id="s1")
        await hub.publish(first)
        await hub.publish(first.child("ptt.up", "keyboard@dashboard"))
        await hub.publish(first.child("stt.final", "keyboard@dashboard", payload={"text": text}))
        await sessions.wait_idle()
    await sessions.aclose()
    rec.close()


async def test_replaying_a_recording_reproduces_the_same_flow(tmp_path: Path) -> None:
    path = tmp_path / "rec.jsonl"
    await record_conversation(path)
    recorded = list(read_jsonl(path))
    assert [e.type for e in recorded].count("head.reply") == 2
    assert any(not is_external(e) for e in recorded)

    again = await replay(recorded)
    assert summarize(again) == summarize(recorded)
