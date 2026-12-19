"""ゲームごとの知識。ログの読み方と、game.log を状態ストアへ反映する規則。"""

from guide.games.base import GameRules, declared, game_key, rules_for, same_game

__all__ = ["GameRules", "declared", "game_key", "rules_for", "same_game"]
