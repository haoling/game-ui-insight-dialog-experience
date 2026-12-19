"""神経が意味を知っている、決まった名前のツール。

目のプラグインが ``read_screen`` を名乗ると、頭がそれを呼んだときに神経は ``tool.call`` を目に送る。
目は答え(``tool.result``)の代わりに、その ``tool.call`` の id を ``correlation_id`` に入れた
``screen.frame``(reason=manual)を返す。神経は観察係に頭の質問つきで見せ、その答えを
``tool.result`` にして頭に渡す。撮れないときだけ、目が自分で ``ok: false`` の
``tool.result`` を返す。
"""

from __future__ import annotations

from typing import Any

READ_SCREEN = "read_screen"

READ_SCREEN_TOOL: dict[str, Any] = {
    "name": READ_SCREEN,
    "description": (
        "いまの画面をその場で1枚撮り、観察係に question を添えて見てもらう。"
        "画面に何が出ているか、文字や数値を確かめたいときに使う。"
        "答えはあとのターンの「届いた結果」に answer として届く"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "description": "観察係に確かめてほしいこと(例: 体力はいくつ? 何が出ている?)",
            }
        },
        "required": ["question"],
    },
}
"""目が plugin.hello の tools に入れる定義。"""
