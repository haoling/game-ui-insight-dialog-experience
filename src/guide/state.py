"""状態ストア(session_id 単位)。頭はステートレスなので、記憶はここに置く。

今はメモリ上だけに持つ。recent の要約(システムモデル)や永続化は後で足す。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, cast

Role = Literal["player", "companion"]


@dataclass(frozen=True)
class Exchange:
    role: Role
    text: str


@dataclass
class StateStore:
    game: str | None = None
    goal: str | None = None
    facts: dict[str, Any] = field(default_factory=dict[str, Any])
    progress: dict[str, Any] = field(default_factory=dict[str, Any])
    recent: list[Exchange] = field(default_factory=list[Exchange])
    recent_limit: int = 20

    def remember(self, role: Role, text: str) -> None:
        self.recent.append(Exchange(role, text))
        if len(self.recent) > self.recent_limit:
            del self.recent[: len(self.recent) - self.recent_limit]

    def apply(self, update: dict[str, Any]) -> dict[str, Any]:
        """頭の state_update を当てる。実際に変わったキーだけを返す(state.changed に載せる)。

        goal は置き換え、facts と progress は浅くマージする。知らないキーは facts に入れる。
        """
        changed: dict[str, Any] = {}
        for key, value in update.items():
            if key == "goal":
                goal = None if value is None else str(value)
                if goal != self.goal:
                    self.goal = goal
                    changed["goal"] = goal
            elif key in ("facts", "progress") and isinstance(value, dict):
                target = self.facts if key == "facts" else self.progress
                src = cast(dict[Any, Any], value)
                items = {str(k): v for k, v in src.items()}
                diff = {k: v for k, v in items.items() if target.get(k) != v}
                if diff:
                    target.update(diff)
                    changed[key] = diff
            elif self.facts.get(key) != value:
                self.facts[key] = value
                changed.setdefault("facts", {})[key] = value
        return changed

    def to_json(self) -> dict[str, Any]:
        return {
            "game": self.game,
            "goal": self.goal,
            "facts": self.facts,
            "progress": self.progress,
            "recent": [{"role": e.role, "text": e.text} for e in self.recent],
        }
