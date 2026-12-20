# pyright: basic
"""相談役: 作戦係が何を調べるか決め、調査係が出典付きでメモに残し、作戦係が答える。"""

import asyncio
import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from guide.consult.knowledge import Knowledge, Point, safe_name
from guide.consult.main import Consult, question_from
from guide.consult.strategist import Question, Strategist, parse_json, parse_points
from guide.plugin import Plugin

GAME = "アークナイツ：エンドフィールド"  # noqa: RUF001
TODAY = date(2026, 12, 21)


@dataclass
class Reply:
    text: str
    usage: dict = field(default_factory=lambda: {"cost": 0.01})


class FakeAsker:
    def __init__(self, model: str, replies: list) -> None:
        self.model = model
        self.replies = list(replies)
        self.calls: list[dict] = []

    async def ask(self, messages, images=(), schema=None, schema_name="reply", extra=None):
        self.calls.append({"messages": messages, "schema": schema, "extra": extra})
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return Reply(r if isinstance(r, str) else json.dumps(r, ensure_ascii=False))


def plan(use=(), research=()):
    return {"use_notes": list(use), "research": [{"topic": t, "query": q} for t, q in research]}


ANSWER = {
    "summary": "炎が弱点なので炎の術師を2人入れる",
    "steps": ["盾で正面を受ける", "炎で削る"],
    "team": [{"name": "A", "role": "盾", "why": "正面を受ける"}],
    "confidence": "sourced",
    "missing": ["手持ちの炎キャラは?"],
    "sources": ["https://example.com/boss"],
}


def test_knowledge_notes_round_trip(tmp_path: Path) -> None:
    k = Knowledge(tmp_path)
    assert k.notes(GAME) == []
    k.write(GAME, "ボス/テスト", [Point("炎が弱点", ("https://example.com/a",))], TODAY)
    notes = k.notes(GAME)
    assert [n.topic for n in notes] == ["ボス-テスト"]  # / はファイル名に使えないので直す
    assert notes[0].updated == TODAY
    body = k.read(GAME, "ボス/テスト")
    assert body is not None
    assert "- 炎が弱点 [出典1](https://example.com/a)" in body
    assert (tmp_path / safe_name(GAME)).is_dir()


def test_points_without_sources_are_dropped() -> None:
    pts = parse_points(
        {
            "points": [
                {"text": "出典あり", "sources": ["https://x.example/1"]},
                {"text": "出典なし", "sources": []},
                {"text": "変なURL", "sources": ["javascript:alert(1)"]},
            ]
        }
    )
    assert [p.text for p in pts] == ["出典あり"]


def test_parse_json_reads_fenced_answers() -> None:
    assert parse_json('```json\n{"a": 1}\n```') == {"a": 1}


async def test_strategist_researches_missing_topics_then_answers(tmp_path: Path) -> None:
    k = Knowledge(tmp_path)
    planner = FakeAsker("smart", [plan(research=[("ボス-テスト", "テスト 攻略 弱点")]), ANSWER])
    researcher = FakeAsker(
        "cheap",
        ['調べました。{"points": [{"text": "炎が弱点", "sources": ["https://example.com/boss"]}]}'],
    )
    s = Strategist(planner, researcher, k, engine="exa", today=lambda: TODAY)
    ans = await s.answer(Question("テストの倒し方", GAME, "A, B"))
    assert ans.summary.startswith("炎が弱点")
    assert ans.researched == ["ボス-テスト"]
    assert ans.cost == 0.03
    # 調査係は OpenRouter の検索ツール付きで呼ばれる
    tool = researcher.calls[0]["extra"]["tools"][0]
    assert tool["type"] == "openrouter:web_search" and tool["parameters"]["engine"] == "exa"
    # 作戦係の答えの入力に、調べたメモと手持ちが入る
    final = planner.calls[1]["messages"][1]["content"]
    assert "炎が弱点" in final and "A, B" in final
    assert k.notes(GAME)[0].topic == "ボス-テスト"
    assert ans.as_result()["team"][0]["why"] == "正面を受ける"


async def test_strategist_uses_existing_notes_without_searching(tmp_path: Path) -> None:
    k = Knowledge(tmp_path)
    k.write(GAME, "属性", [Point("炎は氷に強い", ("https://example.com/e",))], TODAY)
    planner = FakeAsker("smart", [plan(use=["属性"]), ANSWER])
    researcher = FakeAsker("cheap", [])
    s = Strategist(planner, researcher, k, today=lambda: TODAY)
    ans = await s.answer(Question("属性の相性は?", GAME))
    assert researcher.calls == []
    assert ans.researched == []
    assert "属性(調べた日: 2026-12-21)" in planner.calls[0]["messages"][1]["content"]
    assert "炎は氷に強い" in planner.calls[1]["messages"][1]["content"]


async def test_a_failed_search_still_gives_an_answer(tmp_path: Path) -> None:
    planner = FakeAsker(
        "smart", [plan(research=[("ボス", "q")]), {**ANSWER, "confidence": "guess"}]
    )
    researcher = FakeAsker("cheap", [RuntimeError("HTTP 500")])
    s = Strategist(planner, researcher, Knowledge(tmp_path), today=lambda: TODAY)
    ans = await s.answer(Question("倒し方", GAME))
    assert ans.researched == []
    assert ans.confidence == "guess"
    assert "使える知識メモが無い" in planner.calls[1]["messages"][1]["content"]


async def test_no_research_once_the_budget_is_spent(tmp_path: Path) -> None:
    planner = FakeAsker("smart", [plan(research=[("ボス", "q")]), ANSWER])
    researcher = FakeAsker("cheap", [])
    s = Strategist(planner, researcher, Knowledge(tmp_path), budget=0.005, today=lambda: TODAY)
    await s.answer(Question("倒し方", GAME))
    assert researcher.calls == []  # 計画だけで上限($0.005)を超えた


async def test_consult_accepts_at_once_and_reports_with_task_done(tmp_path: Path) -> None:
    planner = FakeAsker("smart", [plan(), ANSWER])
    s = Strategist(planner, FakeAsker("cheap", []), Knowledge(tmp_path), today=lambda: TODAY)
    plugin = Plugin("Consult", component="consult")
    c = Consult(plugin, s)
    got = await c.accept({"question": "倒し方", "game": GAME})
    assert got == {"accepted": True, "task_id": "c1", "eta_sec": 60}
    while c._tasks:
        await asyncio.sleep(0)
    msg = plugin._queue.get_nowait()
    assert msg["type"] == "task.done"
    assert msg["payload"]["task_id"] == "c1"
    assert msg["payload"]["asked"] == "倒し方"
    assert msg["payload"]["result"]["summary"].startswith("炎が弱点")


def test_question_needs_text() -> None:
    try:
        question_from({"question": "  "})
    except ValueError:
        pass
    else:
        raise AssertionError("empty question accepted")
    assert question_from({"question": "x"}).game == "general"
