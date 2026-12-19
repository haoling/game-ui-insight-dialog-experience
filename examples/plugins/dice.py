"""いちばん小さいプラグインの例: 頭が呼べるツール1つと、感覚器の出来事。

    uv run python examples/plugins/dice.py --hub ws://127.0.0.1:8765

神経に合言葉(GUIDE_TOKEN)を設定しているなら、同じ GUIDE_TOKEN を環境変数で渡す。

頭に「サイコロ振って」と話しかけると、頭が roll_dice を呼び、結果をあとのターンで話す。
返事はこのプラグインの標準出力にも出る(say を名乗っているため)。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import random
from typing import Any

from guide.plugin import Plugin


def build(hub: str) -> Plugin:
    plugin = Plugin(
        "サイコロ",
        component="dice",
        hub=hub,
        version="0.1.0",
        game_id="tabletop",
        game_name="卓ゲー",
        sense=True,
    )

    @plugin.tool(
        description="サイコロを振る。sides は面の数(省略時6)、count は個数(省略時1)",
        parameters={
            "type": "object",
            "properties": {
                "sides": {"type": "integer", "minimum": 2, "maximum": 100},
                "count": {"type": "integer", "minimum": 1, "maximum": 10},
            },
        },
    )
    def roll_dice(args: dict[str, Any]) -> Any:
        sides = int(args.get("sides") or 6)
        count = int(args.get("count") or 1)
        values = [random.randint(1, sides) for _ in range(count)]
        # 振った結果は感覚器の出来事としても残す(状態ストアの facts.sensed["卓ゲー"] に入る)
        plugin.sense(
            "dice.rolled", f"{count}d{sides} → {values}", quiet=True, state={"last_roll": values}
        )
        return {"values": values, "total": sum(values)}

    @plugin.on_say
    def show(text: str) -> None:
        print(f"[GUIDE] {text}")

    return plugin


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hub", default="ws://127.0.0.1:8765")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(build(args.hub).run())


if __name__ == "__main__":
    main()
