# pyright: basic
"""耳: 押して話した音を神経がためて聞き取り、stt.final にしてターンを進める。"""

from __future__ import annotations

import io
import time
import wave
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from guide.ear.audio import MAX_CLIP_SEC, ClipStore, audio_format, pcm16_to_wav
from guide.ear.keys import KeyNameError, parse_key
from guide.ear.main import Ear
from guide.ear.stt import (
    DEFAULT_MODEL,
    FakeStt,
    OpenAICompatStt,
    SttConfig,
    SttError,
    stt_from_env,
)
from guide.head import FakeHead
from guide.hub import Hub, create_app
from guide.plugin import Plugin
from guide.protocol import Envelope
from guide.session import SessionManager
from guide.usage import UsageMeter

RATE = 16000


def silence(sec: float) -> bytes:
    return b"\x00\x00" * int(RATE * sec)


# ---- クリップ -------------------------------------------------------------


def test_audio_format_reads_rate_or_none() -> None:
    assert audio_format({"audio": {"rate": 16000}}) == 16000
    assert audio_format({"audio": True}) == 16000
    assert audio_format({"origin": "keyboard"}) is None
    assert audio_format({"audio": {"rate": 1}}) is None
    assert audio_format({"audio": {"rate": "x"}}) is None


def test_clip_store_collects_between_down_and_up() -> None:
    clips = ClipStore()
    assert not clips.feed("ear", b"\x01\x00")  # 押す前の音は捨てる
    clips.start("ear", "D1", "main", RATE)
    clips.feed("ear", silence(0.5))
    clips.feed("other", silence(1.0))  # ほかの耳の音は混ぜない
    clip = clips.stop("ear")
    assert clip is not None and clip.seconds == pytest.approx(0.5)
    assert clips.take("D1") is clip
    assert clips.take("D1") is None  # 1回だけ


def test_clip_store_caps_length_and_takes_open_clip() -> None:
    clips = ClipStore()
    clips.start("ear", "D1", "main", RATE)
    for _ in range(int(MAX_CLIP_SEC) + 5):
        clips.feed("ear", silence(1.0))
    clip = clips.take("D1")  # ptt.up の前でも、そこまでの音で受け取れる
    assert clip is not None
    assert clip.seconds == pytest.approx(MAX_CLIP_SEC)
    assert clip.dropped == 5 * RATE * 2
    assert not clips.recording("ear")


def test_wav_header() -> None:
    wav = pcm16_to_wav(silence(0.25) + b"\x01", RATE)
    with wave.open(io.BytesIO(wav)) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, RATE)
        assert w.getnframes() == RATE // 4


# ---- 聞き取りの係 ---------------------------------------------------------


async def test_openai_compat_stt_posts_multipart_and_counts_cost() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(
            200, json={"text": " こんにちは ", "usage": {"seconds": 1, "cost": 0.0001}}
        )

    meter = UsageMeter()
    stt = OpenAICompatStt(
        base_url="https://example.test/api/v1/",
        api_key="dummy",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        meter=meter,
    )
    t = await stt.transcribe(b"RIFFwav", lang="ja", keyterms=["Mekanism", "ネザー"])
    assert t.text == "こんにちは"
    req = seen[0]
    assert str(req.url) == "https://example.test/api/v1/audio/transcriptions"
    assert req.headers["authorization"] == "Bearer dummy"
    body = req.content.decode("utf-8", "replace")
    assert f'name="model"\r\n\r\n{DEFAULT_MODEL}' in body
    assert 'name="language"\r\n\r\nja' in body
    assert body.count('name="keyterms[]"') == 2
    assert 'filename="speech.wav"' in body
    [line] = meter.snapshot()
    assert (line["role"], line["label"], line["cost_total"]) == ("ear", "耳", 0.0001)
    await stt.aclose()


async def test_openai_compat_stt_raises_on_http_error() -> None:
    stt = OpenAICompatStt(
        api_key=None,
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r: httpx.Response(401, text="no key"))
        ),
        meter=UsageMeter(),
    )
    with pytest.raises(SttError, match="401"):
        await stt.transcribe(b"x")


def test_stt_from_env() -> None:
    stt, cfg = stt_from_env({})
    assert stt is None and cfg.lang == "ja"
    stt, _ = stt_from_env({"GUIDE_HEAD_API_KEY": "k"})
    assert isinstance(stt, OpenAICompatStt) and stt.model == DEFAULT_MODEL
    stt, _ = stt_from_env({"GUIDE_HEAD_API_KEY": "k", "GUIDE_STT": "off"})
    assert stt is None
    stt, cfg = stt_from_env(
        {"GUIDE_STT": "fake", "GUIDE_STT_LANG": "", "GUIDE_STT_KEYTERMS": "a, b ,,"}
    )
    assert isinstance(stt, FakeStt)
    assert cfg == SttConfig(lang=None, keyterms=("a", "b"))
    with pytest.raises(ValueError):
        stt_from_env({"GUIDE_STT": "whisper"})


# ---- 神経: WSで届いた音を聞き取り、ターンを進める ------------------------


class Rig:
    def __init__(self, stt: Any = None, *, no_stt: bool = False) -> None:
        self.hub = Hub()
        self.stt = stt if stt is not None else FakeStt("こんにちは")
        self.sessions = SessionManager(
            self.hub,
            FakeHead(),
            stt=None if no_stt else self.stt,
            stt_config=SttConfig(keyterms=("Mekanism",)),
        )
        self.seen: list[Envelope] = []

        async def on_any(e: Envelope) -> None:
            self.seen.append(e)

        self.hub.subscribe("", on_any)
        self.client = TestClient(create_app(self.hub, sessions=self.sessions))

    def wait_for(self, pred: Any, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while not pred():
            if time.monotonic() > deadline:
                raise AssertionError(f"timeout; seen={[e.type for e in self.seen]}")
            time.sleep(0.02)

    def idle(self) -> None:
        s = self.sessions.sessions.get("main")
        self.wait_for(lambda: s is not None and s.state.phase.value == "idle" and s.inbox.empty())

    def of(self, type_: str) -> list[Envelope]:
        return [e for e in self.seen if e.type == type_]


def talk(ws: Any, pcm: bytes, up: bool = True) -> None:
    ws.send_json({"type": "ptt.down", "payload": {"origin": "ptt", "audio": {"rate": RATE}}})
    for i in range(0, len(pcm), 1600):
        ws.send_bytes(pcm[i : i + 1600])
    if up:
        ws.send_json({"type": "ptt.up", "payload": {"origin": "ptt"}})


def test_voice_reaches_head_and_ear_hears_back() -> None:
    rig = Rig()
    with rig.client as c, c.websocket_connect("/ws/ear?session=main") as ws:
        ws.send_json({"type": "plugin.hello", "payload": {"name": "耳", "provides": {"ear": True}}})
        talk(ws, silence(0.6))
        back = ws.receive_json()
        assert back["type"] == "stt.final"
        assert back["payload"]["text"] == "こんにちは"
        rig.wait_for(lambda: rig.of("head.reply"))
    final = rig.of("stt.final")[0]
    assert final.source == "stt@hub"
    assert final.payload["audio_sec"] == pytest.approx(0.6)
    assert "「こんにちは」" in rig.of("head.reply")[0].payload["message"]
    wav, lang, keyterms = rig.stt.calls[0]
    assert wav.startswith(b"RIFF") and lang == "ja" and keyterms == ("Mekanism",)
    # 音は封筒に入れない
    assert all(b"RIFF" not in e.model_dump_json().encode() for e in rig.seen)


def test_short_press_is_not_transcribed_and_turn_returns_to_idle() -> None:
    rig = Rig()
    with rig.client as c, c.websocket_connect("/ws/ear?session=main") as ws:
        talk(ws, silence(0.1))
        back = ws.receive_json()
        assert back["payload"] == {
            "text": "",
            "lang": "ja",
            "audio_sec": 0.1,
            "skipped": "too_short",
        }
        rig.idle()
    assert rig.stt.calls == []
    assert not rig.of("head.reply")


def test_no_stt_says_so() -> None:
    rig = Rig(no_stt=True)
    with rig.client as c, c.websocket_connect("/ws/ear?session=main") as ws:
        talk(ws, silence(0.5))
        assert "GUIDE_STT" in ws.receive_json()["payload"]["error"]
        rig.idle()


def test_stt_error_still_finishes_the_turn() -> None:
    class Broken(FakeStt):
        async def transcribe(self, wav: bytes, **kw: Any) -> Any:
            raise SttError("HTTP 500")

    rig = Rig(stt=Broken())
    with rig.client as c, c.websocket_connect("/ws/ear?session=main") as ws:
        talk(ws, silence(0.5))
        assert ws.receive_json()["payload"]["error"] == "HTTP 500"
        rig.idle()


def test_ear_disconnecting_while_pressed_still_ends_the_utterance() -> None:
    rig = Rig()
    with rig.client as c:
        with c.websocket_connect("/ws/ear?session=main") as ws:
            talk(ws, silence(0.5), up=False)
        rig.wait_for(lambda: rig.of("head.reply"))
    assert rig.of("ptt.up")[0].payload == {"origin": "disconnected"}


def test_keyboard_say_does_not_wait_for_audio() -> None:
    rig = Rig()
    with rig.client as c:
        c.post("/api/say", json={"text": "やあ", "session_id": "main"})
        rig.wait_for(lambda: rig.of("head.reply"))
    assert rig.stt.calls == []
    assert len(rig.of("stt.final")) == 1


# ---- 耳のプラグイン(デバイスなし) -------------------------------------


class FakePlugin(Plugin):
    def __init__(self) -> None:
        super().__init__("耳", component="ear")
        self.sent: list[Any] = []
        self.connected.set()

    def _put(self, msg: dict[str, Any] | bytes) -> None:
        self.sent.append(msg)


def kinds(sent: list[Any]) -> list[str]:
    return [m["type"] if isinstance(m, dict) else f"audio{len(m)}" for m in sent]


def test_ear_sends_preroll_audio_and_tail() -> None:
    p = FakePlugin()
    ear = Ear(p, preroll_sec=0.1, tail_sec=0.1)
    assert p.hello()["payload"]["provides"] == {"ear": True}
    chunk = silence(0.05)  # 1600 バイト
    for _ in range(5):
        ear.chunk(chunk)  # 押す前: 直前の 0.1 秒ぶんだけ覚えておく
    ear.press()
    ear.chunk(chunk)
    ear.release()
    ear.chunk(chunk)
    assert ear.open
    ear.chunk(chunk)
    assert not ear.open
    ear.chunk(chunk)  # 終わったあとの音は送らない
    assert kinds(p.sent) == ["ptt.down", *["audio1600"] * 5, "ptt.up"]
    assert p.sent[0]["payload"]["audio"] == {"rate": RATE}


def test_ear_press_again_during_tail_continues_the_same_utterance() -> None:
    p = FakePlugin()
    ear = Ear(p, preroll_sec=0, tail_sec=0.2)
    ear.press()
    ear.release()
    ear.chunk(silence(0.05))
    ear.press()
    ear.chunk(silence(0.05))
    ear.release()
    for _ in range(4):
        ear.chunk(silence(0.05))
    assert kinds(p.sent).count("ptt.down") == 1
    assert kinds(p.sent)[-1] == "ptt.up"


def test_parse_key() -> None:
    assert parse_key("rctrl") == (0xA3,)
    assert parse_key("Ctrl+F9") == (0x11, 0x78)
    assert parse_key("mouse4") == (0x05,)
    with pytest.raises(KeyNameError):
        parse_key("hyper")
