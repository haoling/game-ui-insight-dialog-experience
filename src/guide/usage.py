"""モデル呼び出しの使用量を係ごとに数える(回数・実費・トークン・待ち時間)。

頭・観察係・システムモデルはどれも OpenAICompatHead を通るので、そこで1回ごとに記録する。
実費は API が返す ``usage.cost``(OpenRouter、ドル)。返さないAPIでは費用不明として数える。
入力のうちプロンプトキャッシュから読んだ分(``usage.prompt_tokens_details.cached_tokens``)も数え、
入力トークンに占める割合を cache_ratio として出す。
ダッシュボードには ``listener`` 経由で kind="usage" の出来事として流す。
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, cast

ROLE_LABELS = {
    "head": "頭",
    "observer": "観察係",
    "system": "システムモデル",
    "hand": "操作係",
    "strategy": "作戦係",
    "research": "調査係",
}


@dataclass
class _Line:
    role: str
    model: str
    calls: int = 0
    errors: int = 0
    cost: float = 0.0
    cost_unknown: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    tokens_cached: int = 0
    tokens_cache_write: int = 0
    latency_ms: int = 0
    recent: deque[tuple[float, float]] = field(default_factory=deque[tuple[float, float]])


class UsageMeter:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self._lines: dict[tuple[str, str], _Line] = {}
        self.listener: Callable[[dict[str, Any]], None] | None = None

    def record(
        self,
        role: str,
        model: str,
        usage: dict[str, Any] | None,
        latency_ms: int,
        *,
        error: bool = False,
    ) -> None:
        line = self._lines.setdefault((role, model), _Line(role, model))
        line.calls += 1
        line.latency_ms += latency_ms
        if error:
            line.errors += 1
        u = usage or {}
        cost = u.get("cost")
        if isinstance(cost, int | float):
            line.cost += float(cost)
            line.recent.append((self.clock(), float(cost)))
        elif not error:
            line.cost_unknown += 1
        line.tokens_in += int(u.get("prompt_tokens") or 0)
        line.tokens_out += int(u.get("completion_tokens") or 0)
        details = u.get("prompt_tokens_details")
        if isinstance(details, dict):
            d = cast(dict[str, Any], details)
            line.tokens_cached += int(d.get("cached_tokens") or 0)
            line.tokens_cache_write += int(d.get("cache_write_tokens") or 0)
        if self.listener is not None:
            self.listener({"kind": "usage", "usage": self.snapshot()})

    def snapshot(self) -> list[dict[str, Any]]:
        now = self.clock()
        out: list[dict[str, Any]] = []
        for line in self._lines.values():
            while line.recent and now - line.recent[0][0] > 3600:
                line.recent.popleft()
            out.append(
                {
                    "role": line.role,
                    "label": ROLE_LABELS.get(line.role, line.role),
                    "model": line.model,
                    "calls": line.calls,
                    "errors": line.errors,
                    "cost_total": round(line.cost, 6),
                    "cost_last_hour": round(sum(c for _, c in line.recent), 6),
                    "cost_unknown_calls": line.cost_unknown,
                    "tokens_in": line.tokens_in,
                    "tokens_out": line.tokens_out,
                    "tokens_cached": line.tokens_cached,
                    "tokens_cache_write": line.tokens_cache_write,
                    "cache_ratio": (
                        round(line.tokens_cached / line.tokens_in, 3) if line.tokens_in else 0.0
                    ),
                    "avg_latency_ms": round(line.latency_ms / line.calls) if line.calls else 0,
                }
            )
        return out


METER = UsageMeter()
"""神経の中で1つ。OpenAICompatHead は既定でここに記録する。"""
