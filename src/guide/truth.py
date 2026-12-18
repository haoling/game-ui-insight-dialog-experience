"""正解の記録(ground truth)を読む。

クライアントMod(mods/minecraft-neoforge)は、評価用に ``guide/truth/*.jsonl`` へ封筒を1行ずつ書く。
ts はゲームPCの時計で、目が画面キャプチャに付ける ts と同じ時計なので、フレームの時刻で
「そのとき画面に何が出ていたはずか」を引ける。画面分類の例画像へのラベル付けと、VLMの採点・
回帰テストに使う。

- ``state_at(ts)``: その時刻の直前に書かれた詳しい状態(player.state)
- ``screen_at(ts)``: その時刻に開いていた画面(screen.open / screen.close から復元)
- ``events_between(t0, t1)``: その間に起きた出来事(死亡・進捗・チャットなど。状態と画面は除く)
"""

from __future__ import annotations

import bisect
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from guide.protocol import Envelope

STATE_KIND = "player.state"
SCREEN_KINDS = frozenset({"screen.open", "screen.close"})
NO_SCREEN: dict[str, Any] = {"class": "none"}


@dataclass
class Truth:
    """1回分の正解の記録。封筒は ts 順に並べ直して持つ。"""

    envelopes: list[Envelope] = field(default_factory=list[Envelope])

    def __post_init__(self) -> None:
        self.envelopes.sort(key=lambda e: e.ts)
        self._states = [e for e in self.envelopes if _kind(e) == STATE_KIND]
        self._state_ts = [e.ts for e in self._states]
        self._screens = [e for e in self.envelopes if _kind(e) in SCREEN_KINDS]
        self._screen_ts = [e.ts for e in self._screens]

    @classmethod
    def load(cls, path: str | Path) -> Truth:
        with Path(path).open(encoding="utf-8") as f:
            return cls.parse(f)

    @classmethod
    def parse(cls, lines: Iterable[str]) -> Truth:
        return cls([Envelope.model_validate_json(line) for line in lines if line.strip()])

    def state_at(
        self, ts: datetime, max_age: timedelta | None = timedelta(seconds=2)
    ) -> dict[str, Any] | None:
        """ts 以前で最も新しい詳しい状態。max_age より古ければ None(記録が途切れていた)。"""
        i = bisect.bisect_right(self._state_ts, ts) - 1
        if i < 0:
            return None
        env = self._states[i]
        if max_age is not None and ts - env.ts > max_age:
            return None
        return _data(env)

    def screen_at(self, ts: datetime) -> dict[str, Any]:
        """ts の時点で開いていた画面。何も開いていなければ {"class": "none"}。"""
        i = bisect.bisect_right(self._screen_ts, ts) - 1
        if i < 0 or _kind(self._screens[i]) == "screen.close":
            return dict(NO_SCREEN)
        return _data(self._screens[i])

    def events_between(self, start: datetime, end: datetime) -> list[Envelope]:
        """start 以上 end 未満に起きた出来事(状態と画面の出入りは含めない)。"""
        return [
            e
            for e in self.envelopes
            if start <= e.ts < end and _kind(e) != STATE_KIND and _kind(e) not in SCREEN_KINDS
        ]


def _kind(env: Envelope) -> str:
    return str(env.payload.get("kind", ""))


def _data(env: Envelope) -> dict[str, Any]:
    data = env.payload.get("data")
    return dict(data) if isinstance(data, dict) else {}  # pyright: ignore[reportUnknownArgumentType]
