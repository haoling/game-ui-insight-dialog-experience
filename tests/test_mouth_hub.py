# pyright: basic
"""神経の声の窓口(/api/tts)と、ブラウザの口のページ(/mouth)、guide-mouth --engine hub。"""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from guide.hub import Hub, create_app
from guide.mouth.hubtts import HubTts, http_base
from guide.mouth.voicevox import EngineError, Voice

TOKEN = "dummy-token"


class FakeTts:
    url = "http://fake-tts"

    def __init__(self, down: bool = False) -> None:
        self.down = down
        self.calls: list[tuple[str, Voice]] = []
        self.closed = False

    async def synthesize(self, text: str, voice: Voice) -> bytes:
        if self.down:
            raise EngineError("つながりません")
        self.calls.append((text, voice))
        return b"RIFFwav"

    async def speakers(self) -> list[tuple[int, str]]:
        if self.down:
            raise EngineError("つながりません")
        return [(3, "ずんだもん(ノーマル)")]

    async def aclose(self) -> None:
        self.closed = True


def client(tts: FakeTts | None, token: str | None = None) -> TestClient:
    return TestClient(create_app(Hub(), tts=tts, voice=Voice(speaker=8, speed=1.1), token=token))


def test_voice_but_overrides_only_given() -> None:
    v = Voice(speaker=3, speed=1.2)
    assert v.but(speaker=None, speed=None) == v
    assert v.but(speaker=5.0, volume=0.5) == Voice(speaker=5, speed=1.2, volume=0.5)


def test_api_tts_uses_nerve_voice_and_query_overrides() -> None:
    tts = FakeTts()
    c = client(tts)
    r = c.get("/api/tts", params={"text": "こんにちは"})
    assert r.status_code == 200
    assert r.headers["content-type"] == "audio/wav"
    assert r.content == b"RIFFwav"
    r = c.get("/api/tts", params={"text": "やあ", "speaker": 2, "volume": 0.5})
    assert r.status_code == 200
    assert tts.calls == [
        ("こんにちは", Voice(speaker=8, speed=1.1)),
        ("やあ", Voice(speaker=2, speed=1.1, volume=0.5)),
    ]


def test_api_tts_rejects_bad_input_and_reports_engine_down() -> None:
    c = client(FakeTts())
    assert c.get("/api/tts", params={"text": " "}).status_code == 422
    assert c.get("/api/tts", params={"text": "あ" * 1001}).status_code == 422
    assert c.get("/api/tts", params={"text": "あ", "speed": 9}).status_code == 422
    down = client(FakeTts(down=True))
    r = down.get("/api/tts", params={"text": "あ"})
    assert r.status_code == 503
    assert "つながりません" in r.json()["detail"]
    assert down.get("/api/tts/speakers").status_code == 503


def test_tts_info_chunks_speakers_and_page() -> None:
    c = client(FakeTts())
    assert c.get("/api/tts/info").json() == {
        "available": True,
        "engine": "http://fake-tts",
        "speaker": 8,
        "speed": 1.1,
    }
    chunks = c.get(
        "/api/tts/chunks", params={"text": "夜になったのでベッドで寝よう。ゾンビに気をつけて。"}
    )
    assert chunks.json() == {"chunks": ["夜になったのでベッドで寝よう。ゾンビに気をつけて。"]}
    assert c.get("/api/tts/speakers").json() == [[3, "ずんだもん(ノーマル)"]]
    page = c.get("/mouth")
    assert page.status_code == 200
    assert "plugin.hello" in page.text


def test_without_tts() -> None:
    c = client(None)
    assert c.get("/api/tts/info").json() == {"available": False}
    assert c.get("/api/tts", params={"text": "あ"}).status_code == 404


def test_mouth_page_with_query_token_sets_cookie() -> None:
    c = client(FakeTts(), token=TOKEN)
    assert c.get("/mouth").status_code == 401
    assert c.get("/api/tts", params={"text": "あ"}).status_code == 401
    r = c.get("/mouth", params={"token": TOKEN}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/mouth"
    assert c.get("/mouth").status_code == 200
    assert c.get("/api/tts", params={"text": "あ"}).status_code == 200


def test_http_base() -> None:
    assert http_base("ws://192.168.1.10:8765") == "http://192.168.1.10:8765"
    assert http_base("wss://guide.example/") == "https://guide.example"
    assert http_base("http://x:1") == "http://x:1"


async def test_hub_tts_calls_nerve_with_token() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.url.path == "/api/tts/speakers":
            return httpx.Response(200, json=[[3, "ずんだもん(ノーマル)"]])
        return httpx.Response(200, content=b"RIFF")

    hub = HubTts("http://nerve:8765", token=TOKEN, transport=httpx.MockTransport(handler))
    assert await hub.synthesize("やあ", Voice(speaker=3, speed=1.2)) == b"RIFF"
    assert await hub.speakers() == [(3, "ずんだもん(ノーマル)")]
    await hub.aclose()
    assert seen[0].headers["authorization"] == f"Bearer {TOKEN}"
    assert seen[0].url.params["text"] == "やあ"
    assert seen[0].url.params["speed"] == "1.2"


async def test_hub_tts_errors() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"detail": "VOICEVOX につながりません"})

    hub = HubTts("http://nerve:8765", transport=httpx.MockTransport(handler))
    with pytest.raises(EngineError, match="503"):
        await hub.synthesize("やあ", Voice(speaker=3))
    await hub.aclose()
