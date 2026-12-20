"""VOICEVOX 互換のエンジン(VOICEVOX・AivisSpeech・COEIROINK v1 など)に文を声にしてもらう。

audio_query で読み方を作り、話す速さなどを書き換えて synthesis に渡すと WAV が返る。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, Protocol, cast

import httpx

log = logging.getLogger("guide.mouth")

DEFAULT_URL = "http://127.0.0.1:50021"
"""VOICEVOX を起動すると、このPCのここでエンジンが待っている。AivisSpeech は :10101。"""


class EngineError(Exception):
    pass


@dataclass(frozen=True)
class Voice:
    speaker: int
    """話者(スタイル)の番号。--list-speakers で一覧が出る。"""
    speed: float = 1.0
    pitch: float = 0.0
    intonation: float = 1.0
    volume: float = 1.0

    def but(self, **changes: float | None) -> Voice:
        """None でない値だけ差し替える(ページの ?speaker= などで端末ごとに声を変える)。"""
        given = {k: v for k, v in changes.items() if v is not None}
        if "speaker" in given:
            given["speaker"] = int(given["speaker"])
        return replace(self, **given)  # pyright: ignore[reportArgumentType]


class Synthesizer(Protocol):
    url: str

    async def synthesize(self, text: str, voice: Voice) -> bytes: ...
    async def speakers(self) -> list[tuple[int, str]]: ...
    async def aclose(self) -> None: ...


class VoicevoxEngine:
    def __init__(
        self,
        url: str = DEFAULT_URL,
        *,
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.url = url.rstrip("/")
        self._client = httpx.AsyncClient(base_url=self.url, timeout=timeout, transport=transport)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def synthesize(self, text: str, voice: Voice) -> bytes:
        """文を WAV にする。"""
        try:
            q = await self._client.post(
                "/audio_query", params={"text": text, "speaker": voice.speaker}
            )
            q.raise_for_status()
            query = cast(dict[str, Any], q.json())
            query["speedScale"] = voice.speed
            query["pitchScale"] = voice.pitch
            query["intonationScale"] = voice.intonation
            query["volumeScale"] = voice.volume
            s = await self._client.post("/synthesis", params={"speaker": voice.speaker}, json=query)
            s.raise_for_status()
        except httpx.HTTPStatusError as e:
            code = e.response.status_code
            hint = (
                f"(声の番号 {voice.speaker} がこのエンジンに無いようです。声を選び直してください)"
                if code in (404, 422)
                else ""
            )
            raise EngineError(
                f"{self.url} が {code} を返しました{hint}: {e.response.text[:200]}"
            ) from e
        except httpx.HTTPError as e:
            raise EngineError(f"{self.url} につながりません({e!r})") from e
        return s.content

    async def speakers(self) -> list[tuple[int, str]]:
        """(番号, 「キャラ名(スタイル名)」)の一覧。"""
        try:
            r = await self._client.get("/speakers")
            r.raise_for_status()
        except httpx.HTTPError as e:
            raise EngineError(f"{self.url} につながりません({e!r})") from e
        out: list[tuple[int, str]] = []
        for sp in cast(list[dict[str, Any]], r.json()):
            for st in cast(list[dict[str, Any]], sp.get("styles") or []):
                out.append((int(st["id"]), f"{sp.get('name', '')}({st.get('name', '')})"))
        return out


DEFAULT_SPEAKER = 3
"""VOICEVOX のずんだもん(ノーマル)。AivisSpeech などでは番号が違うので --list-speakers で探す。"""


def env_float(environ: Mapping[str, str], name: str, default: float) -> float:
    raw = environ.get(name, "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        log.warning("%s=%r は数ではないので %s を使います", name, raw, default)
        return default


def voice_from_env(environ: Mapping[str, str]) -> Voice:
    """GUIDE_TTS_SPEAKER / SPEED / PITCH / INTONATION / VOLUME。"""
    return Voice(
        speaker=int(env_float(environ, "GUIDE_TTS_SPEAKER", DEFAULT_SPEAKER)),
        speed=env_float(environ, "GUIDE_TTS_SPEED", 1.0),
        pitch=env_float(environ, "GUIDE_TTS_PITCH", 0.0),
        intonation=env_float(environ, "GUIDE_TTS_INTONATION", 1.0),
        volume=env_float(environ, "GUIDE_TTS_VOLUME", 1.0),
    )
