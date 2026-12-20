"""イベント共通エンベロープ。

神経を通るメッセージはすべてこの封筒に入れる。本文の型は ``type`` で振り分ける。
画像や音声の本体は封筒に入れない(フレームは frame_ref で参照し、音声は別のバイナリWSで流す)。
"""

from __future__ import annotations

import os
import re
import time
from datetime import UTC, datetime
from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, field_validator

EventType = Literal[
    "ptt.down",
    "ptt.up",
    "audio.capture.start",
    "audio.capture.stop",
    "audio.chunk",
    "stt.final",
    "window.focus",
    "capture.permit",
    "capture.request",
    "screen.frame",
    "screen.observed",
    "screen.changed",
    "screen.classified",
    "game.log",
    "sheet.request",
    "sheet.ready",
    "read.request",
    "read.result",
    "head.invoke",
    "head.reply",
    "tts.play",
    "tts.stop",
    "tts.done",
    "state.changed",
    "turn.gather",
    "plugin.hello",
    "tool.call",
    "tool.result",
    "task.done",
    "watch.changed",
    "watch.fired",
    "pace.changed",
]

EVENT_TYPES: frozenset[str] = frozenset(get_args(EventType))

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_ULID_RE = re.compile(r"^[0-9A-HJKMNP-TV-Z]{26}$")
_HEX32_RE = re.compile(r"^[0-9a-f]{32}$")
_HEX16_RE = re.compile(r"^[0-9a-f]{16}$")
_SOURCE_RE = re.compile(r"^[a-z][a-z0-9_-]*@[A-Za-z0-9_.-]+$")


def new_ulid(now_ms: int | None = None, randomness: bytes | None = None) -> str:
    """ULID(時刻48bit + 乱数80bit、Crockford base32)を作る。"""
    ms = int(time.time() * 1000) if now_ms is None else now_ms
    rnd = os.urandom(10) if randomness is None else randomness
    if len(rnd) != 10:
        raise ValueError("randomness must be 10 bytes")
    value = (ms << 80) | int.from_bytes(rnd, "big")
    chars: list[str] = []
    for _ in range(26):
        chars.append(_CROCKFORD[value & 0x1F])
        value >>= 5
    return "".join(reversed(chars))


def new_trace_id() -> str:
    return os.urandom(16).hex()


def new_span_id() -> str:
    return os.urandom(8).hex()


class Envelope(BaseModel):
    """神経を通るすべてのメッセージの封筒。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(default_factory=new_ulid, description="ULID。冪等処理と重複排除に使う")
    type: EventType
    ts: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="発生時刻(送信元の時計)",
    )
    source: str = Field(description="コンポーネント@ホスト(例 eye@gamepc)")
    session_id: str
    game: str | None = Field(default=None, description="ゲームプロファイルのID")
    trace_id: str = Field(default_factory=new_trace_id)
    span_id: str = Field(default_factory=new_span_id)
    correlation_id: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def _check_id(cls, v: str) -> str:
        if not _ULID_RE.match(v):
            raise ValueError("id must be a ULID")
        return v

    @field_validator("trace_id")
    @classmethod
    def _check_trace_id(cls, v: str) -> str:
        if not _HEX32_RE.match(v) or v == "0" * 32:
            raise ValueError("trace_id must be 32 lowercase hex chars and not all zero")
        return v

    @field_validator("span_id")
    @classmethod
    def _check_span_id(cls, v: str) -> str:
        if not _HEX16_RE.match(v) or v == "0" * 16:
            raise ValueError("span_id must be 16 lowercase hex chars and not all zero")
        return v

    @field_validator("source")
    @classmethod
    def _check_source(cls, v: str) -> str:
        if not _SOURCE_RE.match(v):
            raise ValueError("source must look like component@host")
        return v

    @field_validator("ts")
    @classmethod
    def _check_ts(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("ts must be timezone-aware")
        return v

    def child(self, type: EventType, source: str, **kwargs: Any) -> Envelope:
        """同じtraceで続くイベントを作る(span_idは新しく発番)。"""
        return Envelope(
            type=type,
            source=source,
            session_id=self.session_id,
            game=self.game,
            trace_id=self.trace_id,
            **kwargs,
        )
