"""観察の頻度(低/高)。頭が ``set_observe_mode`` ツールで切り替える。

ふだん(低)は観察係がゆっくり見て、頭も自分からはたまにしか呼ばれない。ボス戦や時間制限のある
戦いなど、すぐ反応したい場面だけ頭が高に切り替える。どの場面が高かはゲームごとに書かない。
頭が観察係の文を読んで決める。

高は戻し忘れても費用が膨らまないよう、時間が来たら低に戻る(頭は呼び直せばのばせる)。

- GUIDE_PACE_LOW_GAP / GUIDE_PACE_HIGH_GAP: 観察係が次に見るまで空ける秒数(既定 10 / 0)。
  0 なら予算(GUIDE_OBSERVER_BUDGET)の許すかぎり見る
- GUIDE_PACE_LOW_COOLDOWN / GUIDE_PACE_HIGH_COOLDOWN: 頭が自分から話すきっかけの間隔
  (秒、既定 60 / 60。戦闘中は頭が話さないので、高でも速くするのは観察だけ)
- GUIDE_PACE_HIGH_MINUTES: 高の長さの既定(分、既定 10)。頭が minutes で決めてもよい(最長 30)

ウィンドウが変わった、プレイヤーが「見て」と頼んだ、頭の read_screen、見張りの知らせは、
低でも待たない。
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

SET_OBSERVE_MODE = "set_observe_mode"

Mode = Literal["low", "high"]
LOW: Mode = "low"
HIGH: Mode = "high"

MAX_HIGH_MINUTES = 30.0

SET_OBSERVE_MODE_TOOL: dict[str, Any] = {
    "name": SET_OBSERVE_MODE,
    "description": (
        "画面を観察する頻度を切り替える。ふだんは low(省エネ。観察はゆっくりで、"
        "あなたが自分から呼ばれるのも1分に1回ほど)。"
        "ボス戦、時間制限のある戦い、大きなイベント戦など、展開が速くてすぐ反応したい場面が"
        "始まったら high にする(観察係が数秒おきに細かく見て記録する。"
        "あなたが自分から呼ばれる間隔は変わらない)。"
        "メニュー、会話、移動、ふつうの雑魚戦は low のまま。"
        "その場面が終わったら low に戻す。high は minutes 分たつと自動で low に戻るので、"
        "まだ続いていればもう一度呼んでのばす。結果は返らない。いまの頻度は「観察の頻度」に出る"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "mode": {"type": "string", "enum": [LOW, HIGH]},
            "reason": {
                "type": "string",
                "description": "切り替える理由(例: ボス戦が始まった、ボス戦が終わった)",
            },
            "minutes": {
                "type": "number",
                "description": f"high を続ける分(既定 10、最長 {MAX_HIGH_MINUTES:.0f})",
            },
        },
        "required": ["mode", "reason"],
    },
}


class PaceError(ValueError):
    pass


@dataclass(frozen=True)
class PaceConfig:
    low_gap: float = 10.0
    high_gap: float = 0.0
    low_cooldown: float = 60.0
    high_cooldown: float = 60.0
    high_minutes: float = 10.0

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PaceConfig:
        e = os.environ if env is None else env
        d = cls()

        def num(name: str, default: float) -> float:
            v = e.get(name)
            return float(v) if v else default

        return cls(
            low_gap=num("GUIDE_PACE_LOW_GAP", d.low_gap),
            high_gap=num("GUIDE_PACE_HIGH_GAP", d.high_gap),
            low_cooldown=num("GUIDE_PACE_LOW_COOLDOWN", d.low_cooldown),
            high_cooldown=num("GUIDE_PACE_HIGH_COOLDOWN", d.high_cooldown),
            high_minutes=min(MAX_HIGH_MINUTES, num("GUIDE_PACE_HIGH_MINUTES", d.high_minutes)),
        )


class Pace:
    """いまの観察の頻度。時計は呼び出し側が渡す(秒、単調増加)。"""

    def __init__(self, config: PaceConfig | None = None) -> None:
        self.config = config or PaceConfig()
        self.mode: Mode = LOW
        self.reason = ""
        self.until: float | None = None
        """high が低に戻る時刻。"""

    @property
    def gap(self) -> float:
        return self.config.high_gap if self.mode == HIGH else self.config.low_gap

    @property
    def cooldown(self) -> float:
        return self.config.high_cooldown if self.mode == HIGH else self.config.low_cooldown

    def set(self, args: Mapping[str, Any], now: float) -> dict[str, Any]:
        """頭の set_observe_mode の引数で切り替える。記録に残す中身を返す。"""
        mode = str(args.get("mode") or "").strip().lower()
        if mode not in (LOW, HIGH):
            raise PaceError(f"mode は low か high(届いたのは {args.get('mode')!r})")
        reason = str(args.get("reason") or "").strip()
        prev = self.mode
        if mode == HIGH:
            raw = args.get("minutes")
            try:
                minutes = float(raw) if raw not in (None, "") else self.config.high_minutes
            except (TypeError, ValueError):
                raise PaceError(f"minutes は数で書く(届いたのは {raw!r})") from None
            minutes = max(1.0, min(MAX_HIGH_MINUTES, minutes))
            self.mode, self.until = HIGH, now + minutes * 60
        else:
            self.mode, self.until = LOW, None
        self.reason = reason
        return {"mode": self.mode, "prev": prev, "reason": reason, "by": "head", **self._left(now)}

    def expire(self, now: float) -> dict[str, Any] | None:
        """high の時間が過ぎていたら low に戻し、記録に残す中身を返す。"""
        if self.mode != HIGH or self.until is None or now < self.until:
            return None
        self.mode, self.until = LOW, None
        reason, self.reason = self.reason, "high の時間が過ぎた"
        return {"mode": LOW, "prev": HIGH, "reason": self.reason, "by": "timeout", "was": reason}

    def _left(self, now: float) -> dict[str, Any]:
        if self.until is None:
            return {}
        return {"minutes_left": round(max(0.0, self.until - now) / 60, 1)}

    def to_json(self, now: float) -> dict[str, Any]:
        return {"mode": self.mode, "reason": self.reason, **self._left(now)}

    def head_text(self, now: float) -> str:
        """頭のプロンプトに出す一行。"""
        if self.mode == HIGH:
            left = self._left(now).get("minutes_left", 0)
            return f"観察の頻度: high(理由: {self.reason or '不明'}、あと約{left}分で low に戻る)"
        return "観察の頻度: low(ふだん。すぐ反応したい場面が始まったら set_observe_mode で high)"

    def observer_text(self) -> str:
        """観察係に添える一行。"""
        if self.mode == HIGH:
            return "観察の頻度: high(相棒がすぐ反応したい場面。ふだんどおり細かく見る)"
        return "観察の頻度: low(省エネ中)"
