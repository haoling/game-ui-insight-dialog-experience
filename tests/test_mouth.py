from __future__ import annotations

import asyncio
import io
import json
import wave
from typing import Any

import httpx
import pytest

from guide.mouth.main import Mouth
from guide.mouth.player import wav_seconds
from guide.mouth.text import MAX_CHUNK, chunks, clean
from guide.mouth.voicevox import EngineError, Voice, VoicevoxEngine
from guide.plugin import Plugin


def make_wav(seconds: float = 0.01, rate: int = 24000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\0\0" * int(rate * seconds))
    return buf.getvalue()


# ---- 文の下ごしらえ ----


def test_clean_drops_urls_markdown_emoji() -> None:
    assert clean("**見て** https://example.com/a?b=1 だよ😊✨") == "見て リンク だよ"


def test_chunks_split_on_sentences_and_merge_short() -> None:
    text = "うん。今は夜なので、ゾンビが出やすいです!ベッドで寝ましょう?\n了解"
    assert chunks(text) == ["うん。今は夜なので、ゾンビが出やすいです!", "ベッドで寝ましょう?了解"]


def test_chunks_cut_long_sentence() -> None:
    text = "あ" * 100 + "、" + "い" * 100
    parts = chunks(text)
    assert all(len(p) <= MAX_CHUNK for p in parts)
    assert "".join(parts) == text
    assert parts[0].endswith("、")


def test_chunks_empty() -> None:
    assert chunks("  😊 ") == []


def test_wav_seconds() -> None:
    assert wav_seconds(make_wav(0.5)) == pytest.approx(0.5)


# ---- エンジン ----


async def test_engine_synthesize_passes_voice() -> None:
    seen: list[tuple[str, dict[str, str], Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        params = dict(req.url.params)
        if req.url.path == "/audio_query":
            seen.append(("q", params, None))
            return httpx.Response(200, json={"speedScale": 1.0, "accent_phrases": []})
        seen.append(("s", params, json.loads(req.content)))
        return httpx.Response(200, content=b"RIFF...")

    engine = VoicevoxEngine("http://tts", transport=httpx.MockTransport(handler))
    wav = await engine.synthesize("こんにちは", Voice(speaker=8, speed=1.2, volume=0.5))
    await engine.aclose()
    assert wav == b"RIFF..."
    assert seen[0] == ("q", {"text": "こんにちは", "speaker": "8"}, None)
    assert seen[1][1] == {"speaker": "8"}
    assert seen[1][2]["speedScale"] == 1.2
    assert seen[1][2]["volumeScale"] == 0.5
    assert seen[1][2]["accent_phrases"] == []


async def test_engine_errors_and_speakers() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/speakers":
            body = [{"name": "ずんだもん", "styles": [{"name": "ノーマル", "id": 3}]}]
            return httpx.Response(200, json=body)
        return httpx.Response(422, text="bad speaker")

    engine = VoicevoxEngine("http://tts", transport=httpx.MockTransport(handler))
    assert await engine.speakers() == [(3, "ずんだもん(ノーマル)")]
    with pytest.raises(EngineError, match="422"):
        await engine.synthesize("x", Voice(speaker=999))
    await engine.aclose()

    def down(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    engine = VoicevoxEngine("http://tts", transport=httpx.MockTransport(down))
    with pytest.raises(EngineError, match="つながりません"):
        await engine.synthesize("x", Voice(speaker=3))
    await engine.aclose()


# ---- 口 ----


class FakeEngine:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.log: list[str] = []

    async def synthesize(self, text: str, voice: Voice) -> bytes:
        self.log.append(f"synth:{text}")
        await asyncio.sleep(0)
        if self.fail:
            raise EngineError("down")
        return text.encode()


class FakePlayer:
    def __init__(self, engine: FakeEngine, hold: asyncio.Event | None = None) -> None:
        self.engine = engine
        self.hold = hold
        self.started = asyncio.Event()

    async def play(self, wav: bytes) -> None:
        self.engine.log.append(f"play:{wav.decode()}")
        self.started.set()
        if self.hold is not None:
            await self.hold.wait()
        await asyncio.sleep(0)
        self.engine.log.append(f"end:{wav.decode()}")


def sent(plugin: Plugin) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    while not plugin._queue.empty():  # pyright: ignore[reportPrivateUsage]
        msg = plugin._queue.get_nowait()  # pyright: ignore[reportPrivateUsage]
        assert isinstance(msg, dict)
        out.append(msg)
    return out


def make(engine: FakeEngine, player: FakePlayer) -> tuple[Plugin, Mouth]:
    plugin = Plugin("声", component="mouth")
    mouth = Mouth(plugin, engine, Voice(speaker=3), player)  # type: ignore[arg-type]
    return plugin, mouth


async def test_mouth_names_itself_mouth() -> None:
    engine = FakeEngine()
    plugin, _ = make(engine, FakePlayer(engine))
    assert plugin.hello()["payload"]["provides"]["mouth"] is True


async def test_mouth_reads_sentences_in_order_and_reports_done() -> None:
    engine = FakeEngine()
    plugin, mouth = make(engine, FakePlayer(engine))
    mouth.speak(7, "夜になったのでベッドで寝よう。ゾンビが近くにいるから気をつけて。")
    await mouth.wait()
    plays = [x for x in engine.log if x.startswith("play:")]
    assert plays == [
        "play:夜になったのでベッドで寝よう。",
        "play:ゾンビが近くにいるから気をつけて。",
    ]
    # 2文目は1文目を鳴らしているあいだに作っている
    second = engine.log.index("synth:ゾンビが近くにいるから気をつけて。")
    assert second < engine.log.index("end:夜になったのでベッドで寝よう。")
    assert sent(plugin) == [
        {
            "type": "tts.done",
            "payload": {"utterance_id": 7, "interrupted": False},
            "session_id": "main",
        }
    ]


async def test_mouth_stop_interrupts() -> None:
    engine = FakeEngine()
    player = FakePlayer(engine, hold=asyncio.Event())
    plugin, mouth = make(engine, player)
    mouth.speak(1, "長い返事のはじまりです。まだまだ続きますよ。")
    await player.started.wait()
    mouth.stop(99)  # 別の発話の stop は無視
    await asyncio.sleep(0)
    assert sent(plugin) == []
    mouth.stop(1)
    await mouth.wait()
    assert [m["payload"] for m in sent(plugin)] == [{"utterance_id": 1, "interrupted": True}]


async def test_mouth_engine_down_still_reports_done() -> None:
    engine = FakeEngine(fail=True)
    plugin, mouth = make(engine, FakePlayer(engine))
    mouth.speak(2, "こんにちは。")
    await mouth.wait()
    assert [m["payload"] for m in sent(plugin)] == [{"utterance_id": 2, "interrupted": False}]


async def test_mouth_new_utterance_replaces_old() -> None:
    engine = FakeEngine()
    player = FakePlayer(engine, hold=asyncio.Event())
    plugin, mouth = make(engine, player)
    mouth.speak(1, "ひとつめの返事です。")
    await player.started.wait()
    assert player.hold is not None
    player.hold.set()
    mouth.speak(2, "ふたつめの返事です。")
    await mouth.wait()
    await asyncio.sleep(0)
    payloads = sorted(
        (m["payload"]["utterance_id"], m["payload"]["interrupted"]) for m in sent(plugin)
    )
    assert payloads == [(1, True), (2, False)]


def test_chunks_split_on_fullwidth_marks() -> None:
    assert chunks("夜はゾンビが出やすいです\uff01ベッドで寝て朝を待ちましょう\uff1f") == [
        "夜はゾンビが出やすいです\uff01",
        "ベッドで寝て朝を待ちましょう\uff1f",
    ]


async def test_tts_done_goes_back_to_the_session_of_tts_play() -> None:
    engine = FakeEngine()
    plugin, mouth = make(engine, FakePlayer(engine))  # このプラグインのセッションは main

    class FakeWs:
        def __aiter__(self) -> FakeWs:
            self.sent = False
            return self

        async def __anext__(self) -> str:
            if self.sent:
                raise StopAsyncIteration
            self.sent = True
            return json.dumps(
                {
                    "type": "tts.play",
                    "session_id": "other",
                    "payload": {"utterance_id": 5, "text": "べつのセッションの返事です。"},
                }
            )

    await plugin._read(FakeWs())  # type: ignore[arg-type]  # pyright: ignore[reportPrivateUsage]
    await mouth.wait()
    assert sent(plugin) == [
        {
            "type": "tts.done",
            "payload": {"utterance_id": 5, "interrupted": False},
            "session_id": "other",
        }
    ]
