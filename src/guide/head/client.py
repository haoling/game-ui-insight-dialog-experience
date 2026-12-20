"""頭(LLM)の呼び出し口。設定で1つ選ぶ。フォールバックは持たない。

- FakeHead: 決まった返事をする偽物。テストとオフラインの動作確認用
- OpenAICompatHead: OpenAI互換の chat.completions(OpenRouter、OpenAI、ローカルの互換サーバなど)
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, cast

import httpx

from guide.head.output import HEAD_OUTPUT_SCHEMA, SYSTEM_REPAIR_PROMPT, SystemRepair
from guide.head.prompt import CACHE_SPLIT
from guide.usage import METER, UsageMeter

log = logging.getLogger(__name__)

Messages = Sequence[Mapping[str, Any]]


@dataclass(frozen=True)
class Completion:
    text: str
    model: str
    usage: dict[str, Any] = field(default_factory=dict[str, Any])


class Head(Protocol):
    name: str
    """head.reply の source に使う(head@<name>)。"""
    model: str

    async def complete(self, messages: Messages, images: Sequence[str] = ()) -> Completion:
        """images は最後の user メッセージに添える画像(data URI か URL)。"""
        ...


_UTTERANCE_RE = re.compile(r"^プレイヤーに話しかけられた: (.*)$", re.MULTILINE)


def fake_reply(messages: Messages) -> str:
    """プロンプトから今回のきっかけを読み、決まった返事のJSONを作る。"""
    user = messages[-1]["content"] if messages else ""
    m = _UTTERANCE_RE.search(user)
    if m:
        return json.dumps(
            {
                "speak": True,
                "message": f"「{m.group(1)}」って言ったね。",
                "tool_calls": [],
                "state_update": {},
            },
            ensure_ascii=False,
        )
    if "# 届いた結果" in user:
        return json.dumps(
            {"speak": True, "message": "結果が届いたよ。", "tool_calls": [], "state_update": {}},
            ensure_ascii=False,
        )
    return json.dumps({"speak": False, "message": "", "tool_calls": [], "state_update": {}})


def with_images(messages: Messages, images: Sequence[str]) -> list[dict[str, Any]]:
    """最後の user メッセージを、文字と画像の組(OpenAI互換の content parts)にする。"""
    out: list[dict[str, Any]] = [dict(m) for m in messages]
    if not images:
        return out
    for m in reversed(out):
        if m.get("role") == "user":
            content = m.get("content", "")
            parts: list[dict[str, Any]] = (
                list(cast(list[dict[str, Any]], content))
                if isinstance(content, list)
                else [{"type": "text", "text": content}]
            )
            parts += [{"type": "image_url", "image_url": {"url": url}} for url in images]
            m["content"] = parts
            break
    return out


CacheMode = Literal["auto", "on", "off"]
"""auto / on / off。auto は明示の指定が要るモデル(Claude)にだけ cache_control を付ける。"""

_CACHE_CONTROL: dict[str, Any] = {"type": "ephemeral"}


def needs_cache_control(model: str, mode: CacheMode = "auto") -> bool:
    """cache_control(明示のキャッシュ区切り)を付けるか。

    Claude は付けないとキャッシュされない。Gemini・OpenAI などは先頭が前回と同じなら
    暗黙にキャッシュされるので、auto では付けない(Gemini に付けると書き込み代がかかる)。
    """
    if mode == "on":
        return True
    if mode == "off":
        return False
    m = model.lower()
    return m.startswith("anthropic/") or m.startswith("claude")


def mark_cache(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """system の末尾と、user のうち CACHE_SPLIT より上(やりとりと出来事)に cache_control を付ける。

    文字列の content は文字の部品(content parts)に分ける。区切りは最大4つまでなので2つだけ使う。
    """
    out: list[dict[str, Any]] = []
    for m in messages:
        m2 = dict(m)
        content = m2.get("content")
        if m2.get("role") == "system" and isinstance(content, str) and content:
            m2["content"] = [{"type": "text", "text": content, "cache_control": _CACHE_CONTROL}]
        elif m2.get("role") == "user" and isinstance(content, str):
            head, sep, tail = content.partition("\n\n" + CACHE_SPLIT)
            if sep and head:
                m2["content"] = [
                    {"type": "text", "text": head, "cache_control": _CACHE_CONTROL},
                    {"type": "text", "text": sep.lstrip("\n") + tail},
                ]
        out.append(m2)
    return out


class FakeHead:
    """偽物の頭。replies を渡すとその順に返し、尽きたら fake_reply に戻る。"""

    name = "fake"

    def __init__(
        self,
        replies: Sequence[str] = (),
        responder: Callable[[Messages], str] = fake_reply,
    ) -> None:
        self.model = "fake"
        self._replies = list(replies)
        self._responder = responder
        self.calls: list[list[dict[str, str]]] = []
        self.images: list[list[str]] = []

    async def complete(self, messages: Messages, images: Sequence[str] = ()) -> Completion:
        self.calls.append([dict(m) for m in messages])
        self.images.append(list(images))
        text = self._replies.pop(0) if self._replies else self._responder(messages)
        return Completion(text=text, model=self.model)


class HeadError(RuntimeError):
    pass


class OpenAICompatHead:
    """OpenAI互換API。structured=True なら response_format に JSONスキーマを渡す。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None,
        model: str,
        structured: bool = True,
        timeout: float = 30.0,
        name: str = "openai",
        role: str = "head",
        client: httpx.AsyncClient | None = None,
        meter: UsageMeter | None = None,
        cache: CacheMode = "auto",
        reasoning: str | None = None,
    ) -> None:
        self.name = name
        self.reasoning = reasoning
        """考える量(OpenRouter の reasoning.effort。none / minimal / low / medium / high)。
        None ならモデルの既定のまま。"""
        self.cache: CacheMode = cache
        """プロンプトキャッシュの指定(needs_cache_control)。"""
        self.session_id: str | None = (
            f"guide-{role}-{uuid.uuid4().hex[:12]}" if "openrouter.ai" in base_url else None
        )
        """OpenRouter に渡す session_id。同じ値の呼び出しは同じ提供元に回され、
        キャッシュが効きやすい。起動ごとに変わる乱数で、個人を表す値は入れない。"""
        self.role = role
        """使用量を数えるときの係(head / observer / system)。"""
        self.meter = meter if meter is not None else METER
        self.model = model
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._api_key = api_key
        self._structured = structured
        self._client = client or httpx.AsyncClient(timeout=timeout)

    def _headers(self) -> dict[str, str]:
        h = {"content-type": "application/json"}
        if self._api_key:
            h["authorization"] = f"Bearer {self._api_key}"
        return h

    async def _post(self, body: dict[str, Any]) -> Completion:
        started = time.monotonic()
        usage: dict[str, Any] = {}
        ok = False
        try:
            try:
                res = await self._client.post(self._url, headers=self._headers(), json=body)
            except (httpx.ReadError, httpx.RemoteProtocolError, httpx.ConnectError) as e:
                # 使い回した接続が向こうで切られていることがある(実機で ReadError)。1回だけやり直す
                log.warning("%s: 接続が切れたのでやり直します(%r)", self.role, e)
                res = await self._client.post(self._url, headers=self._headers(), json=body)
            if res.status_code >= 400:
                raise HeadError(f"HTTP {res.status_code}: {res.text[:500]}")
            data = res.json()
            usage = data.get("usage") or {}
            try:
                text = data["choices"][0]["message"]["content"] or ""
            except (KeyError, IndexError, TypeError) as e:
                raise HeadError(f"unexpected response: {str(data)[:500]}") from e
            ok = True
            return Completion(text=text, model=data.get("model", self.model), usage=usage)
        finally:
            # 取り消し(タイムアウト)や失敗も1回として数える
            ms = round((time.monotonic() - started) * 1000)
            self.meter.record(self.role, self.model, usage, ms, error=not ok)

    async def complete(self, messages: Messages, images: Sequence[str] = ()) -> Completion:
        return await self.ask(messages, images, HEAD_OUTPUT_SCHEMA, "head_reply")

    async def ask(
        self,
        messages: Messages,
        images: Sequence[str] = (),
        schema: Mapping[str, Any] | None = None,
        schema_name: str = "reply",
        extra: Mapping[str, Any] | None = None,
    ) -> Completion:
        """schema を渡すと(structured のとき)その JSONスキーマで答えさせる。

        観察係や「撮ってよいか」の判定など、頭以外の係も同じ接続で使う。
        OpenRouter なら usage に実際の費用(cost、ドル)が入る。
        extra は本文にそのまま足す欄(調査係の検索ツール ``tools`` など)。
        """
        if needs_cache_control(self.model, self.cache):
            messages = mark_cache(messages)
        body: dict[str, Any] = {"model": self.model, "messages": with_images(messages, images)}
        if self.session_id:
            body["session_id"] = self.session_id
        if self.reasoning:
            body["reasoning"] = {"effort": self.reasoning}
        if self._structured and schema is not None:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "strict": False, "schema": dict(schema)},
            }
        if extra:
            body.update(extra)
        return await self._post(body)

    def as_system_repair(self) -> SystemRepair:
        """このクライアントをシステムモデル(出力の補正)として使う。"""

        async def repair(raw: str) -> str:
            c = await self.complete(
                [
                    {"role": "system", "content": SYSTEM_REPAIR_PROMPT},
                    {"role": "user", "content": raw},
                ]
            )
            return c.text

        return repair

    async def aclose(self) -> None:
        await self._client.aclose()


DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"

REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh")


def _reasoning(value: str | None) -> str | None:
    v = (value or "").strip().lower()
    if not v:
        return None
    if v not in REASONING_EFFORTS:
        raise ValueError(f"GUIDE_HEAD_REASONING must be one of {REASONING_EFFORTS}, got {value!r}")
    return v


def _flag(value: str | None, default: bool) -> bool:
    if value is None or value == "":
        return default
    return value.lower() in ("1", "true", "yes", "on")


def _cache_mode(value: str | None) -> CacheMode:
    v = (value or "auto").lower()
    if v not in ("auto", "on", "off"):
        raise ValueError(f"GUIDE_HEAD_CACHE must be auto, on or off, got {value!r}")
    return v


def head_from_env(env: Mapping[str, str] | None = None) -> tuple[Head, SystemRepair | None]:
    """環境変数から頭とシステムモデルを作る。

    - GUIDE_HEAD: fake(既定) / openai
    - GUIDE_HEAD_BASE_URL: 既定は OpenRouter
    - GUIDE_HEAD_API_KEY
    - GUIDE_HEAD_MODEL: openai のとき必須
    - GUIDE_HEAD_STRUCTURED: 1(既定)で構造化出力を使う
    - GUIDE_SYSTEM_MODEL: 指定すると、同じ接続先のそのモデルを出力の補正に使う
    - GUIDE_HEAD_CACHE: auto(既定) / on / off。on で cache_control を必ず付ける(auto は Claude だけ)
    - GUIDE_HEAD_REASONING: 頭の考える量(none / minimal / low / medium / high)。
      空ならモデルの既定。OpenRouter の reasoning.effort として送る
    """
    e = os.environ if env is None else env
    kind = e.get("GUIDE_HEAD", "fake").lower()
    if kind == "fake":
        return FakeHead(), None
    if kind != "openai":
        raise ValueError(f"GUIDE_HEAD must be fake or openai, got {kind!r}")
    model = e.get("GUIDE_HEAD_MODEL")
    if not model:
        raise ValueError("GUIDE_HEAD_MODEL is required when GUIDE_HEAD=openai")
    base_url = e.get("GUIDE_HEAD_BASE_URL") or DEFAULT_BASE_URL
    api_key = e.get("GUIDE_HEAD_API_KEY")
    head = OpenAICompatHead(
        base_url=base_url,
        api_key=api_key,
        model=model,
        structured=_flag(e.get("GUIDE_HEAD_STRUCTURED"), True),
        cache=_cache_mode(e.get("GUIDE_HEAD_CACHE")),
        reasoning=_reasoning(e.get("GUIDE_HEAD_REASONING")),
    )
    repair: SystemRepair | None = None
    system_model = e.get("GUIDE_SYSTEM_MODEL")
    if system_model:
        repair = OpenAICompatHead(
            base_url=base_url, api_key=api_key, model=system_model, name="system", role="system"
        ).as_system_repair()
    return head, repair
