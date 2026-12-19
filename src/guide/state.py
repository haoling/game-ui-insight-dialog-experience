"""状態ストア(session_id 単位)。頭はステートレスなので、記憶はここに置く。

中身はメモリ上に持ち、変わるたびに ``guide.statedb.StateDB``(SQLite)へ書く。
recent の要約(システムモデル)は後で足す。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, cast

from guide.watch import Watches

Role = Literal["player", "companion"]


@dataclass(frozen=True)
class Exchange:
    role: Role
    text: str


@dataclass(frozen=True)
class GameEventNote:
    """最近のゲームの出来事(game.log)。頭とダッシュボードに見せる。"""

    ts: str
    kind: str
    text: str
    notable: bool = False


@dataclass
class StateStore:
    game: str | None = None
    goal: str | None = None
    facts: dict[str, Any] = field(default_factory=dict[str, Any])
    progress: dict[str, Any] = field(default_factory=dict[str, Any])
    recent: list[Exchange] = field(default_factory=list[Exchange])
    recent_limit: int = 24
    recent_keep: int = 16
    events: list[GameEventNote] = field(default_factory=list[GameEventNote])
    events_limit: int = 24
    events_keep: int = 12
    watches: Watches = field(default_factory=Watches)
    """プレイヤーに頼まれた見張り(guide.watch)。"""

    # 上限を超えたら keep 件までまとめて捨てる。1件ずつずらすと頭のプロンプトの先頭が毎回変わり、
    # プロンプトキャッシュに乗らないため(guide.head.prompt.history_text)。

    def remember(self, role: Role, text: str) -> None:
        self.recent.append(Exchange(role, text))
        if len(self.recent) > self.recent_limit:
            del self.recent[: len(self.recent) - self.recent_keep]

    def note_event(self, note: GameEventNote) -> None:
        self.events.append(note)
        if len(self.events) > self.events_limit:
            del self.events[: len(self.events) - self.events_keep]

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
            "events": [
                {"ts": n.ts, "kind": n.kind, "text": n.text, "notable": n.notable}
                for n in self.events
            ],
            "watches": self.watches.to_json(),
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> StateStore:
        store = cls(
            game=data.get("game"),
            goal=data.get("goal"),
            facts=dict(data.get("facts") or {}),
            progress=dict(data.get("progress") or {}),
            watches=Watches.from_json(data.get("watches")),
        )
        recent = cast(list[dict[str, Any]], data.get("recent") or [])
        for r in recent:
            role = r.get("role")
            if role == "player" or role == "companion":
                store.remember(role, str(r.get("text", "")))
        events = cast(list[dict[str, Any]], data.get("events") or [])
        for n in events:
            store.note_event(
                GameEventNote(
                    ts=str(n.get("ts", "")),
                    kind=str(n.get("kind", "")),
                    text=str(n.get("text", "")),
                    notable=bool(n.get("notable", False)),
                )
            )
        return store
