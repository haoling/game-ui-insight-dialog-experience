"""観察係と「撮ってよいか」の判定(神経の中で動く)。

画面の目は手前のウィンドウの情報と画像を送るだけで、何が写っているかは判断しない。
- ``policy``: ウィンドウのタイトルとプロセス名から、撮ってよいかを決める
- ``observer``: 画像を見る係(VLM、頭とは別)。何をしているかと、何が変わったかを書く
- ``budget``: 観察係の予算(1時間あたりのドル)
"""

from guide.observe.budget import Budget
from guide.observe.observer import (
    OBSERVATION_SCHEMA,
    Asker,
    Observer,
    app_of,
    frame_window_key,
    is_news,
    parse_observation,
)
from guide.observe.policy import CapturePolicy, Decision, window_key

__all__ = [
    "OBSERVATION_SCHEMA",
    "Asker",
    "Budget",
    "CapturePolicy",
    "Decision",
    "Observer",
    "app_of",
    "frame_window_key",
    "is_news",
    "parse_observation",
    "window_key",
]
