"""VOICEVOX 互換のエンジン(VOICEVOX・AivisSpeech・COEIROINK v1 など)に文を声にしてもらう。

audio_query で読み方を作り、話す速さなどを書き換えて synthesis に渡すと WAV が返る。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

import httpx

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
            raise EngineError(
                f"{self.url} が {e.response.status_code} を返しました: {e.response.text[:200]}"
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
