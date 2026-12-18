"""game.log を状態ストアに当てる規則の共通部分。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from guide.state import StateStore


@dataclass(frozen=True)
class Reduced:
    """game.log 1件を当てた結果。"""

    update: dict[str, Any] = field(default_factory=dict[str, Any])
    """StateStore.apply に渡す更新(facts / progress)。"""
    notable: bool = False
    """True ならターン制御に渡し、頭が自分から話すかを決める。"""
    summary: str = ""
    """ダッシュボードと頭に見せる一行の要約。"""
    marks: dict[str, str] = field(default_factory=dict[str, str])
    """StateStore.marks に書く印(感覚器どうしの重複を見分けるための時刻など)。"""


class GameRules(Protocol):
    def reduce(
        self, store: StateStore, payload: dict[str, Any], ts: datetime | None = None
    ) -> Reduced:
        """game.log 1件を当てる。"""
        ...

    def reduce_screen(self, store: StateStore, payload: dict[str, Any], ts: datetime) -> Reduced:
        """screen.classified 1件を当てる。"""
        ...


class GenericRules:
    """規則を知らないゲーム。状態は変えず、payload の notable をそのまま使う。"""

    def reduce(
        self, store: StateStore, payload: dict[str, Any], ts: datetime | None = None
    ) -> Reduced:
        kind = str(payload.get("kind", "log"))
        return Reduced(
            notable=bool(payload.get("notable", False)), summary=str(payload.get("text") or kind)
        )

    def reduce_screen(self, store: StateStore, payload: dict[str, Any], ts: datetime) -> Reduced:
        scene = str(payload.get("scene", ""))
        return Reduced(notable=bool(payload.get("notify", False)), summary=f"画面: {scene}")


def seconds_since(store: StateStore, mark: str, ts: datetime | None) -> float | None:
    """``store.marks[mark]`` の時刻から ts までの秒数。印が無いか時刻が分からなければ None。"""
    if ts is None or mark not in store.marks:
        return None
    try:
        then = datetime.fromisoformat(store.marks[mark])
    except ValueError:
        return None
    return abs((ts - then).total_seconds())


def rules_for(game: str | None) -> GameRules:
    if game == "minecraft":
        from guide.games.minecraft import MinecraftRules

        return MinecraftRules()
    return GenericRules()
