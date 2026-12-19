"""観察係と「撮ってよいか」を環境変数から作る。

- GUIDE_OBSERVER_MODEL: 観察係のVLM(例 google/gemini-2.5-flash)。空なら観察係はいない
  (画面の目が送ってきたフレームは見ずに捨てる)
- GUIDE_READ_MODEL: 頭の read_screen の質問に答えるVLM。空なら観察係と同じモデル。
  数を数える・細かい文字を読むなど、ふだんの観察より難しい頼みなので、強いモデルを選べる
- GUIDE_OBSERVER_BUDGET: 観察係の予算(1時間あたりのドル。既定 1.0)。APIが返す実際の費用で数える
- GUIDE_SYSTEM_MODEL: 撮ってよいか迷ったときに文字だけで聞くモデル(出力の補正と同じもの)
- GUIDE_CAPTURE_ALLOW / GUIDE_CAPTURE_DENY: 撮る/撮らないウィンドウ
  (プロセス名かタイトルの一部、カンマ区切り)
- GUIDE_CAPTURE_UNKNOWN: 決められなかったウィンドウを撮るか(deny が既定 / allow)

接続先とキーは頭と同じ(GUIDE_HEAD_BASE_URL、GUIDE_HEAD_API_KEY)。
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from guide.head.client import DEFAULT_BASE_URL, OpenAICompatHead
from guide.observe.budget import DEFAULT_PER_HOUR, Budget
from guide.observe.policy import Asker, CapturePolicy
from guide.statedb import StateDB


def observe_from_env(
    env: Mapping[str, str] | None = None, *, db: StateDB | None = None
) -> tuple[CapturePolicy, Asker | None, Budget]:
    e = os.environ if env is None else env
    base_url = e.get("GUIDE_HEAD_BASE_URL") or DEFAULT_BASE_URL
    api_key = e.get("GUIDE_HEAD_API_KEY")
    system: Asker | None = None
    if e.get("GUIDE_SYSTEM_MODEL"):
        system = OpenAICompatHead(
            base_url=base_url,
            api_key=api_key,
            model=e["GUIDE_SYSTEM_MODEL"],
            name="system",
            role="system",
        )
    observer: Asker | None = None
    if e.get("GUIDE_OBSERVER_MODEL"):
        observer = OpenAICompatHead(
            base_url=base_url,
            api_key=api_key,
            model=e["GUIDE_OBSERVER_MODEL"],
            name="observer",
            role="observer",
            timeout=60.0,
        )
    budget = Budget(float(e.get("GUIDE_OBSERVER_BUDGET") or DEFAULT_PER_HOUR))
    return CapturePolicy.from_env(e, db=db, model=system), observer, budget


def read_model_from_env(env: Mapping[str, str] | None = None) -> Asker | None:
    """頭の read_screen に答えるモデル(GUIDE_READ_MODEL)。空なら None(観察係が答える)。"""
    e = os.environ if env is None else env
    if not e.get("GUIDE_READ_MODEL"):
        return None
    return OpenAICompatHead(
        base_url=e.get("GUIDE_HEAD_BASE_URL") or DEFAULT_BASE_URL,
        api_key=e.get("GUIDE_HEAD_API_KEY"),
        model=e["GUIDE_READ_MODEL"],
        name="reader",
        role="observer",
        timeout=60.0,
    )
