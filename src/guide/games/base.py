"""game.log を状態ストアに当てる規則の共通部分。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any, Protocol, cast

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
    display_name: str | None
    """人が呼ぶゲームの名前。観察係(撮影可否のシステムモデル)が付けた名前と名寄せするのに使う。"""

    def reduce(self, store: StateStore, payload: dict[str, Any]) -> Reduced: ...


class GenericRules:
    """規則を知らないゲーム。状態は変えず、payload の notable をそのまま使う。"""

    display_name: str | None = None

    def reduce(self, store: StateStore, payload: dict[str, Any]) -> Reduced:
        kind = str(payload.get("kind", "log"))
        if kind == "look.request":
            # 「見て」の合図。観察の結果のほうを出来事に残す
            return Reduced(quiet=True, summary=kind)
        return Reduced(
            notable=bool(payload.get("notable", False)), summary=str(payload.get("text") or kind)
        )


def declared(reduced: Reduced, payload: dict[str, Any]) -> Reduced:
    """感覚器が封筒に書いた申告(notable・quiet・state・text)を、規則の結果に重ねる。

    申告があればそちらが勝つ。規則を持たないゲームは申告だけで状態ストアに入る(docs/plugins.md)。
    """
    out = reduced
    state = payload.get("state")
    if isinstance(state, dict) and state:
        update = dict(out.update)
        old = update.get("facts")
        facts = dict(cast(dict[str, Any], old)) if isinstance(old, dict) else {}
        facts.update({str(k): v for k, v in cast(dict[Any, Any], state).items()})
        update["facts"] = facts
        out = replace(out, update=update)
    if "quiet" in payload:
        out = replace(out, quiet=bool(payload["quiet"]))
    if "notable" in payload:
        out = replace(out, notable=bool(payload["notable"]))
    if out.quiet:
        out = replace(out, notable=False)
    text = payload.get("text")
    if isinstance(text, str) and text:
        out = replace(out, summary=text)
    return out


def rules_for(game: str | None) -> GameRules:
    if game == "minecraft":
        from guide.games.minecraft import MinecraftRules

        return MinecraftRules()
    return GenericRules()


_NOT_WORD = re.compile(r"[\W_]+")


def game_key(name: str) -> str:
    """名寄せ用に、大文字小文字・空白・記号の違いを消す。

    「Minecraft: Java Edition」→「minecraftjavaedition」
    """
    return _NOT_WORD.sub("", name.casefold())


def same_game(a: str | None, b: str | None) -> bool:
    """同じゲームの名前か。片方がもう片方を含んでいれば同じとみなす。

    「Minecraft」と「Minecraft Java」は同じ。
    """
    if not a or not b:
        return False
    ka, kb = game_key(a), game_key(b)
    if not ka or not kb:
        return False
    if ka == kb:
        return True
    short, long_ = sorted((ka, kb), key=len)
    return len(short) >= 3 and short in long_
