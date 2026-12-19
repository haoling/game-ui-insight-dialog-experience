"""観察係の予算。1時間あたりのドルを、APIが返す実際の費用で数える。

トークンバケツ: 1秒に ``per_hour / 3600`` ドルずつ貯まり、``burst_sec`` 秒分まで貯めておける。
次の呼び出しにかかりそうな額(これまでの費用の移動平均)が貯まっていれば呼んでよい。
足りないあいだに届いたフレームは、観察係が変化の大きいものだけ残して待たせる。
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable

DEFAULT_PER_HOUR = 1.0
DEFAULT_GUESS = 0.002
"""費用がまだ分からないとき(最初の1回、費用を返さないAPI)の1回あたりの見積もり(ドル)。"""


class Budget:
    def __init__(
        self,
        per_hour: float = DEFAULT_PER_HOUR,
        *,
        burst_sec: float = 120.0,
        guess: float = DEFAULT_GUESS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.per_hour = per_hour
        self.rate = per_hour / 3600.0
        self.capacity = self.rate * burst_sec
        self.expected = guess
        self.clock = clock
        self._tokens = self.capacity
        self._at = clock()
        self._spent: deque[tuple[float, float]] = deque()
        self.calls = 0

    def _refill(self, now: float) -> None:
        self._tokens = min(self.capacity, self._tokens + (now - self._at) * self.rate)
        self._at = now

    def wait(self) -> float:
        """次の1回を呼べるまでの秒数(0 なら今すぐ呼んでよい)。予算が 0 なら inf。"""
        if self.rate <= 0:
            return float("inf")
        now = self.clock()
        self._refill(now)
        need = min(self.expected, self.capacity)
        if self._tokens >= need:
            return 0.0
        return (need - self._tokens) / self.rate

    def spend(self, cost: float | None) -> float:
        """1回分の費用を引く。cost が分からなければ見積もりで引く。引いた額を返す。"""
        now = self.clock()
        self._refill(now)
        used = self.expected if cost is None or cost < 0 else float(cost)
        self._tokens -= used
        if cost is not None and cost >= 0:
            self.expected = cost if self.calls == 0 else 0.7 * self.expected + 0.3 * cost
        self.calls += 1
        self._spent.append((now, used))
        return used

    def spent_last_hour(self) -> float:
        now = self.clock()
        while self._spent and now - self._spent[0][0] > 3600:
            self._spent.popleft()
        return sum(c for _, c in self._spent)

    def snapshot(self) -> dict[str, float]:
        return {
            "per_hour": self.per_hour,
            "spent_last_hour": round(self.spent_last_hour(), 5),
            "expected_per_call": round(self.expected, 5),
        }
