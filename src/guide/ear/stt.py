"""声を文字にする係(STT)。設定で1つ選ぶ。フォールバックは持たない。

- OpenAICompatStt: OpenAI 互換の ``/audio/transcriptions``。既定は OpenRouter で、
  頭と同じAPIキーで Deepgram Nova-3 などを使える(使った分は usage.cost でドルが返る)。
  OpenAI・Groq・ローカルの Whisper 互換サーバ(speaches など)にも同じ形でつながる
- FakeStt: 決まった文字を返す偽物(テストとお試し用)

押して話す(PTT)なので、離してから音をまとめて送る「ターン型」だけを持つ。
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from guide.usage import METER, UsageMeter

log = logging.getLogger("guide.ear")

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "deepgram/nova-3"
"""設計で決めた Deepgram を、OpenRouter 経由で使う(キーを増やさないため)。"""
DEFAULT_LANG = "ja"
ROLE = "ear"


class SttError(Exception):
    pass


@dataclass(frozen=True)
class Transcript:
    text: str
    model: str
    usage: dict[str, Any] = field(default_factory=dict[str, Any])


class Transcriber(Protocol):
    model: str

    async def transcribe(
        self, wav: bytes, *, lang: str | None = None, keyterms: Sequence[str] = ()
    ) -> Transcript: ...

    async def aclose(self) -> None: ...


class FakeStt:
    """いつも同じ文字を返す。text が空なら「聞き取れなかった」になる。"""

    model = "fake"

    def __init__(self, text: str = "テストです") -> None:
        self.text = text
        self.calls: list[tuple[bytes, str | None, tuple[str, ...]]] = []

    async def transcribe(
        self, wav: bytes, *, lang: str | None = None, keyterms: Sequence[str] = ()
    ) -> Transcript:
        self.calls.append((wav, lang, tuple(keyterms)))
        return Transcript(text=self.text, model=self.model)

    async def aclose(self) -> None:
        return None


class OpenAICompatStt:
    def __init__(
        self,
        *,
        base_url: str = DEFAULT_BASE_URL,
        api_key: str | None,
        model: str = DEFAULT_MODEL,
        timeout: float = 30.0,
        client: httpx.AsyncClient | None = None,
        meter: UsageMeter | None = None,
    ) -> None:
        self.model = model
        self._url = base_url.rstrip("/") + "/audio/transcriptions"
        self._api_key = api_key
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self.meter = meter if meter is not None else METER

    async def transcribe(
        self, wav: bytes, *, lang: str | None = None, keyterms: Sequence[str] = ()
    ) -> Transcript:
        # OpenAI と同じ multipart にする(OpenRouter・Groq・ローカルの互換サーバも受け付ける)
        data: dict[str, Any] = {"model": self.model}
        if lang:
            data["language"] = lang
        if keyterms:
            data["keyterms[]"] = list(keyterms)  # OpenRouter の Deepgram などの語彙のヒント
        headers = {"authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        started = time.monotonic()
        usage: dict[str, Any] = {}
        ok = False
        try:
            try:
                res = await self._client.post(
                    self._url,
                    headers=headers,
                    data=data,
                    files={"file": ("speech.wav", wav, "audio/wav")},
                )
            except httpx.HTTPError as e:
                raise SttError(f"聞き取りの係につながりません: {e!r}") from e
            if res.status_code >= 400:
                raise SttError(f"HTTP {res.status_code}: {res.text[:300]}")
            try:
                body = res.json()
                text = str(body.get("text") or "")
            except (ValueError, AttributeError) as e:
                raise SttError(f"unexpected response: {res.text[:300]}") from e
            usage = dict(body.get("usage") or {})
            ok = True
            return Transcript(text=text.strip(), model=self.model, usage=usage)
        finally:
            ms = round((time.monotonic() - started) * 1000)
            self.meter.record(ROLE, self.model, usage, ms, error=not ok)

    async def aclose(self) -> None:
        await self._client.aclose()


@dataclass(frozen=True)
class SttConfig:
    lang: str | None = DEFAULT_LANG
    keyterms: tuple[str, ...] = ()
    """聞き取りやすくする言葉(ゲームの固有名詞など)。対応するモデルだけが使う。"""


def stt_from_env(env: Mapping[str, str] | None = None) -> tuple[Transcriber | None, SttConfig]:
    """環境変数から聞き取りの係を作る。

    - GUIDE_STT: auto(既定) / openai / fake / off。auto はAPIキーがあれば openai、無ければ off
    - GUIDE_STT_MODEL: 既定 deepgram/nova-3(OpenRouter のモデル名)
    - GUIDE_STT_BASE_URL: 既定は GUIDE_HEAD_BASE_URL、それも無ければ OpenRouter
    - GUIDE_STT_API_KEY: 既定は GUIDE_HEAD_API_KEY(頭と同じキー)
    - GUIDE_STT_LANG: 既定 ja。空にすると自動判定
    - GUIDE_STT_KEYTERMS: 聞き取りやすくする言葉をカンマ区切りで(例 Mekanism,エンドフィールド)
    """
    e = os.environ if env is None else env
    kind = (e.get("GUIDE_STT") or "auto").strip().lower()
    key = e.get("GUIDE_STT_API_KEY") or e.get("GUIDE_HEAD_API_KEY") or None
    lang = e.get("GUIDE_STT_LANG", DEFAULT_LANG).strip() or None
    keyterms = tuple(t.strip() for t in (e.get("GUIDE_STT_KEYTERMS") or "").split(",") if t.strip())
    config = SttConfig(lang=lang, keyterms=keyterms)
    if kind == "auto":
        kind = "openai" if key else "off"
    if kind in ("off", "none", ""):
        return None, config
    if kind == "fake":
        return FakeStt(e.get("GUIDE_STT_FAKE_TEXT") or "テストです"), config
    if kind != "openai":
        raise ValueError(f"GUIDE_STT must be auto, openai, fake or off, got {kind!r}")
    base_url = e.get("GUIDE_STT_BASE_URL") or e.get("GUIDE_HEAD_BASE_URL") or DEFAULT_BASE_URL
    model = (e.get("GUIDE_STT_MODEL") or "").strip() or DEFAULT_MODEL
    return OpenAICompatStt(base_url=base_url, api_key=key, model=model), config
