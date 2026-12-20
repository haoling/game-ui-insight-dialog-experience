"""神経に声を作ってもらう(神経の /api/tts)。

VOICEVOX は神経から届く所に1つ置けばよく、口を動かす別のPCやスマホには要らない。
"""

from __future__ import annotations

from typing import Any, cast

import httpx

from guide.mouth.voicevox import EngineError, Voice


def http_base(hub: str) -> str:
    """ws://host:8765 → http://host:8765(wss は https)。"""
    hub = hub.rstrip("/")
    if hub.startswith("wss://"):
        return "https://" + hub[6:]
    if hub.startswith("ws://"):
        return "http://" + hub[5:]
    return hub


class HubTts:
    def __init__(
        self,
        base: str,
        *,
        token: str | None = None,
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.url = base.rstrip("/") + "/api/tts"
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        self._client = httpx.AsyncClient(
            base_url=base.rstrip("/"), headers=headers, timeout=timeout, transport=transport
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> httpx.Response:
        try:
            r = await self._client.get(path, params=params)
        except httpx.HTTPError as e:
            raise EngineError(f"神経 {self.url} につながりません({e!r})") from e
        if r.status_code != 200:
            raise EngineError(f"神経が {r.status_code} を返しました: {r.text[:200]}")
        return r

    async def synthesize(self, text: str, voice: Voice) -> bytes:
        params = {
            "text": text,
            "speaker": voice.speaker,
            "speed": voice.speed,
            "pitch": voice.pitch,
            "intonation": voice.intonation,
            "volume": voice.volume,
        }
        return (await self._get("/api/tts", params)).content

    async def speakers(self) -> list[tuple[int, str]]:
        data = cast(list[list[Any]], (await self._get("/api/tts/speakers")).json())
        return [(int(i), str(n)) for i, n in data]
