"""guide-consult: 攻略の相談役のプラグイン。頭の ``consult`` ツールとして名乗る。

    uv run guide-consult                          # 神経につなぐ
    uv run guide-consult --ask "テストの倒し方" --game "エンドフィールド"
                                                  # 神経につながず、1回だけ答えを出す

頭から consult が来たら、すぐ「受け付けた」と task_id を返し、作戦係・調査係が終わったら
task.done で答えを届ける(神経は見張りの知らせと同じに扱い、頭が必ず伝える)。

設定(起動したフォルダの .env も読む):
- GUIDE_STRATEGY_MODEL: 作戦係(何を調べるか決め、答えを作る賢いモデル)。空なら GUIDE_HEAD_MODEL
- GUIDE_STRATEGY_REASONING: 作戦係の考える量(既定 low)
- GUIDE_RESEARCH_MODEL: 調査係(検索して要点をまとめる)。空なら GUIDE_OBSERVER_MODEL、
  それも空なら作戦係と同じ
- GUIDE_RESEARCH_ENGINE: OpenRouter の検索エンジン(exa / parallel / perplexity / native、既定 exa)
- GUIDE_CONSULT_BUDGET: 1回の相談の上限(ドル、既定 0.20)。超えたらそれ以上調べない
- GUIDE_KNOWLEDGE_DIR: 知識メモの置き場所(既定 knowledge)
- 接続先とキーは頭と同じ(GUIDE_HEAD_BASE_URL、GUIDE_HEAD_API_KEY)
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import itertools
import json
import logging
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from guide.consult.knowledge import Knowledge
from guide.consult.strategist import Question, Strategist
from guide.dotenv import load_dotenv
from guide.plugin import Plugin

log = logging.getLogger("guide.consult")

COMPONENT = "consult"
TOOL = "consult"
TOOL_DESCRIPTION = (
    "攻略の相談役に頼む。ボスの倒し方、編成、育成の優先など、調べて考える必要がある質問に使う。"
    "すぐ分かる雑談には使わない。答えは1〜2分後に kind=task で届く"
)
TOOL_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "question": {"type": "string", "description": "プレイヤーの質問(具体的に)"},
        "game": {"type": "string", "description": "ゲームの名前"},
        "known_roster": {
            "type": "string",
            "description": "会話や画面で分かっている手持ち(キャラ・武器・レベルなど)。無ければ空",
        },
    },
    "required": ["question"],
}


def strategist_from_env(env: Mapping[str, str]) -> Strategist:
    from guide.head.client import DEFAULT_BASE_URL, OpenAICompatHead

    planner_model = env.get("GUIDE_STRATEGY_MODEL") or env.get("GUIDE_HEAD_MODEL")
    if not planner_model:
        raise SystemExit("GUIDE_STRATEGY_MODEL か GUIDE_HEAD_MODEL を設定してください")
    research_model = (
        env.get("GUIDE_RESEARCH_MODEL") or env.get("GUIDE_OBSERVER_MODEL") or planner_model
    )
    base = env.get("GUIDE_HEAD_BASE_URL") or DEFAULT_BASE_URL
    key = env.get("GUIDE_HEAD_API_KEY")
    planner = OpenAICompatHead(
        base_url=base,
        api_key=key,
        model=planner_model,
        name="strategy",
        role="strategy",
        timeout=120.0,
        reasoning=env.get("GUIDE_STRATEGY_REASONING") or "low",
    )
    researcher = OpenAICompatHead(
        base_url=base,
        api_key=key,
        model=research_model,
        structured=False,  # 検索ツールと一緒に使うので、文の中の JSON を読む
        name="research",
        role="research",
        timeout=180.0,
    )
    return Strategist(
        planner,
        researcher,
        Knowledge(Path(env.get("GUIDE_KNOWLEDGE_DIR") or "knowledge")),
        engine=env.get("GUIDE_RESEARCH_ENGINE") or "exa",
        budget=float(env.get("GUIDE_CONSULT_BUDGET") or 0.20),
    )


def question_from(args: Mapping[str, Any]) -> Question:
    q = str(args.get("question") or "").strip()
    if not q:
        raise ValueError("question が空です")
    return Question(
        question=q,
        game=str(args.get("game") or "").strip() or "general",
        known_roster=str(args.get("known_roster") or "").strip(),
    )


class Consult:
    """頭の consult を受け付け、裏で答えを作って task.done で返す。"""

    def __init__(self, plugin: Plugin, strategist: Strategist) -> None:
        self.plugin = plugin
        self.strategist = strategist
        self._ids = itertools.count(1)
        self._tasks: set[asyncio.Task[None]] = set()

    async def accept(self, args: Mapping[str, Any]) -> dict[str, Any]:
        q = question_from(args)
        task_id = f"c{next(self._ids)}"
        t = asyncio.create_task(self._work(task_id, q))
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
        return {"accepted": True, "task_id": task_id, "eta_sec": 60}

    async def _work(self, task_id: str, q: Question) -> None:
        try:
            answer = await self.strategist.answer(q)
        except Exception as e:
            log.exception("consult %s failed", task_id)
            self.plugin.task_done(task_id, name=TOOL, asked=q.question, ok=False, error=str(e))
            return
        log.info("consult %s: $%.4f %s", task_id, answer.cost, answer.summary[:80])
        self.plugin.task_done(task_id, answer.as_result(), name=TOOL, asked=q.question)


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="guide-consult", description=(__doc__ or "").splitlines()[0])
    p.add_argument("--hub", default=os.environ.get("GUIDE_HUB_URL", "ws://127.0.0.1:8765"))
    p.add_argument("--token", default=None)
    p.add_argument("--session", default="main")
    p.add_argument("--ask", default=None, help="神経につながず、この質問に1回だけ答える")
    p.add_argument("--game", default="general")
    p.add_argument("--roster", default="")
    return p.parse_args(argv)


async def run(args: argparse.Namespace) -> int:
    strategist = strategist_from_env(os.environ)
    if args.ask:
        answer = await strategist.answer(Question(args.ask, args.game, args.roster))
        print(json.dumps(answer.as_result(), ensure_ascii=False, indent=2))
        return 0
    plugin = Plugin(
        "GUIDE Consult", component=COMPONENT, hub=args.hub, session=args.session, token=args.token
    )
    consult = Consult(plugin, strategist)
    plugin.tool(TOOL, description=TOOL_DESCRIPTION, parameters=TOOL_PARAMETERS)(consult.accept)
    await plugin.run()
    return 0


def main(argv: Sequence[str] | None = None) -> None:
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    args = parse_args(argv)
    code = 0
    with contextlib.suppress(KeyboardInterrupt):
        code = asyncio.run(run(args))
    sys.exit(code)


if __name__ == "__main__":
    main()
