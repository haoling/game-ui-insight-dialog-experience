"""game.log を状態ストアに当てる規則の共通部分。"""

from __future__ import annotations

from dataclasses import dataclass, field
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
    quiet: bool = False
    """True なら状態ストアの更新だけして、最近の出来事と game_events には残さない。
    数秒おきに届く状態(Modの player.state など)で、出来事の欄を埋めないため。"""


class GameRules(Protocol):
    def reduce(self, store: StateStore, payload: dict[str, Any]) -> Reduced: ...


class GenericRules:
    """規則を知らないゲーム。状態は変えず、payload の notable をそのまま使う。"""

    def reduce(self, store: StateStore, payload: dict[str, Any]) -> Reduced:
        kind = str(payload.get("kind", "log"))
        return Reduced(
            notable=bool(payload.get("notable", False)), summary=str(payload.get("text") or kind)
        )


def rules_for(game: str | None) -> GameRules:
    if game == "minecraft":
        from guide.games.minecraft import MinecraftRules

        return MinecraftRules()
    return GenericRules()
