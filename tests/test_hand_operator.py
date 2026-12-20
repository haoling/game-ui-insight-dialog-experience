"""操作係(guide.hand.operator)のテスト。画面とモデルは偽物。"""

from __future__ import annotations

import io
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("PIL")

from PIL import Image, ImageDraw

from guide.hand.ground import Grid, Grounder, read_point, style_for, to_ratio
from guide.hand.operator import (
    Limits,
    Notes,
    Operator,
    Plan,
    difference,
    load_examples,
    nearest,
    planner_head,
    thumbnail,
)


def picture(color: tuple[int, int, int], box: tuple[int, int, int, int] | None = None) -> bytes:
    img = Image.new("RGB", (320, 180), color)
    if box is not None:
        ImageDraw.Draw(img).rectangle(box, fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


# 掘り出し物の一括購入をまねた偽のゲーム(320x180、マス目は 16x9)
HOME = picture((20, 40, 160))
SHOP_OFF = picture((160, 40, 20))
SHOP_ON = picture((160, 40, 20), (10, 140, 70, 160))
SHOP_SELECTED = picture((160, 40, 20), (30, 30, 100, 80))
BOUGHT = picture((20, 140, 40))

R_DIG = (0.70, 0.78, 0.85, 0.90)  # M8: 掘り出し物
R_SWITCH = (0.05, 0.78, 0.20, 0.90)  # B8: 一括購入
R_ITEM = (0.10, 0.20, 0.30, 0.40)  # C3: 品物
R_BUY = (0.80, 0.78, 0.95, 0.90)  # O8: 購入(品物を選ぶまで灰色)


@dataclass
class FakeScreen:
    """押した場所に応じて画面が変わる偽のゲーム。"""

    screens: dict[str, bytes]
    moves: dict[str, list[tuple[tuple[float, float, float, float], str]]]
    current: str
    clicks: list[tuple[float, float]] = field(default_factory=list[tuple[float, float]])
    drags: list[tuple[float, float, float, float]] = field(
        default_factory=list[tuple[float, float, float, float]]
    )

    async def shot(self, *, quality: int = 85) -> bytes:
        return self.screens[self.current]

    async def click(self, nx: float, ny: float) -> tuple[float, float]:
        self.clicks.append((nx, ny))
        for (x0, y0, x1, y1), to in self.moves.get(self.current, []):
            if x0 <= nx <= x1 and y0 <= ny <= y1:
                self.current = to
                break
        return nx * 320, ny * 180

    async def drag(self, nx0: float, ny0: float, nx1: float, ny1: float) -> None:
        self.drags.append((nx0, ny0, nx1, ny1))


def game() -> FakeScreen:
    return FakeScreen(
        screens={
            "home": HOME,
            "off": SHOP_OFF,
            "on": SHOP_ON,
            "selected": SHOP_SELECTED,
            "bought": BOUGHT,
        },
        moves={
            "home": [(R_DIG, "off")],
            "off": [(R_SWITCH, "on")],
            "on": [(R_ITEM, "selected")],
            "selected": [(R_BUY, "bought")],
        },
        current="home",
    )


@dataclass
class Reply:
    text: str
    usage: dict[str, Any]
    model: str = "fake-vlm"


@dataclass
class ScriptedAsker:
    answers: list[dict[str, Any]]
    model: str = "fake-vlm"
    cost: float = 0.001
    calls: list[tuple[list[Mapping[str, Any]], list[str]]] = field(
        default_factory=list[tuple[list[Mapping[str, Any]], list[str]]]
    )

    async def ask(
        self,
        messages: Sequence[Mapping[str, Any]],
        images: Sequence[str] = (),
        schema: Mapping[str, Any] | None = None,
        schema_name: str = "reply",
    ) -> Reply:
        self.calls.append((list(messages), list(images)))
        answer = self.answers[min(len(self.calls) - 1, len(self.answers) - 1)]
        return Reply(json.dumps(answer, ensure_ascii=False), {"cost": self.cost})

    def prompt(self, i: int) -> str:
        return str(self.calls[i][0][-1]["content"])


def checker(*answers: dict[str, Any]) -> ScriptedAsker:
    return ScriptedAsker(list(answers) or [ok()], model="cheap-vlm", cost=0.0001)


def ok(note: str = "") -> dict[str, Any]:
    return {"ok": True, "risky": False, "note": note}


async def no_sleep(_s: float) -> None:
    return None


def tap(cell: str, target: str = "ボタン", expect: str = "画面が変わる") -> dict[str, Any]:
    return {"action": "tap", "target": target, "cell": cell, "expect": expect}


def plan(*steps: dict[str, Any], screen: str = "", status: str = "plan") -> dict[str, Any]:
    return {
        "screen": screen,
        "situation": "",
        "risky": False,
        "status": status,
        "steps": list(steps),
        "reason": "",
    }


def end(status: str) -> dict[str, Any]:
    return plan(status=status) | {"reason": status}


GRID = Grid.for_size(320, 180)
M8, B8, C3, O8 = GRID.center(12, 7), GRID.center(1, 7), GRID.center(2, 2), GRID.center(14, 7)


def operator(
    screen: FakeScreen, planner: ScriptedAsker, hand: ScriptedAsker | None = None, **kw: Any
) -> Operator:
    return Operator(
        screen=screen,
        asker=hand or checker(),
        planner=planner,
        goal="掘り出し物を一括購入で全部買う",
        sleep=no_sleep,
        **kw,
    )


# ---- 頭の答え ----


def test_plan_parse_falls_back_to_stop() -> None:
    assert (GRID.cols, GRID.rows) == (16, 9)
    assert Plan.parse("", GRID).status == "stop"
    assert Plan.parse("[1, 2]", GRID).status == "stop"
    bad = Plan.parse(json.dumps(plan(tap("Z12"))), GRID)
    assert bad.status == "stop" and "Z12" in bad.problem
    empty = Plan.parse(json.dumps(plan()), GRID)
    assert empty.status == "stop" and empty.problem
    drag = Plan.parse(
        json.dumps(
            plan({"action": "drag", "target": "一覧", "cell": "h7", "expect": "下が見える"})
        ),
        GRID,
    )
    assert drag.status == "stop" and "to_cell" in drag.problem
    good = Plan.parse(
        json.dumps(plan(tap("h-5"), {"action": "wait", "target": "", "cell": "", "expect": ""})),
        GRID,
    )
    assert good.status == "plan"
    assert [s.action for s in good.steps] == ["tap", "wait"]
    assert good.steps[0].cell == (7, 4)


def test_grid_labels() -> None:
    assert GRID.label_at(*GRID.center(7, 4)) == "H5"
    assert GRID.near((7, 4), 0.5, 0.5)
    assert not GRID.near((7, 4), 0.05, 0.05)
    assert GRID.parse("P9") == (15, 8)
    assert GRID.parse("Q1") is None


def test_coordinate_styles() -> None:
    assert style_for("bytedance/ui-tars-1.5-7b").coords == "pixel"
    assert style_for("bytedance/ui-tars-1.5-7b").multiple == 28
    assert style_for("qwen/qwen3-vl-8b-instruct").coords == "thousand"
    assert style_for("someone/new-model").coords == "pixel"
    assert style_for("someone/new-model", "ratio").coords == "ratio"
    with pytest.raises(ValueError):
        style_for("x", "inch")
    assert to_ratio(500, 250, "thousand", (320, 180)) == (0.5, 0.25)
    assert to_ratio(160, 90, "pixel", (320, 180)) == (0.5, 0.5)
    assert to_ratio(400, 90, "pixel", (320, 180)) is None
    assert read_point('{"found": false}') == (False, None, None)
    assert read_point('{"found": true, "x": 12, "y": 34}') == (True, 12.0, 34.0)
    assert read_point("click(start_box='(560,322)')") == (True, 560.0, 322.0)
    assert read_point("(12.5, 7)") == (True, 12.5, 7.0)
    assert read_point("わかりません")[0] is False


# ---- 頭・手・座標係の流れ ----


async def test_plans_per_screen_and_replans_when_the_button_is_grey(tmp_path: Path) -> None:
    screen = game()
    planner = ScriptedAsker(
        [
            plan(tap("M8", "掘り出し物"), screen="ホーム"),
            plan(tap("B8", "一括購入"), tap("O8", "購入"), screen="掘り出し物"),
            plan(tap("C3", "品物"), tap("O8", "購入"), screen="掘り出し物"),
            end("done"),
        ]
    )
    hand = checker()
    outcome = await operator(screen, planner, hand, log_dir=tmp_path / "r").run()
    assert outcome.status == "done"
    assert (outcome.plans, outcome.steps) == (4, 5)
    assert screen.clicks == [M8, B8, O8, C3, O8]
    assert screen.current == "bought"
    # 灰色の購入を押して変わらなかったことが、次の計画に伝わる
    assert "画面が変わらなかった" in planner.prompt(2)
    assert "2手中1手が期待どおり" in planner.prompt(2)
    # 手が確かめたのは画面が変わった4手だけ(変わらなかった手はモデルを呼ばない)
    assert len(hand.calls) == 4
    assert all(len(images) == 2 for _, images in hand.calls)
    assert outcome.cost == pytest.approx(4 * 0.001 + 4 * 0.0001)
    lines = [
        json.loads(x)
        for x in (tmp_path / "r" / "steps.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [x["kind"] for x in lines] == [
        "plan",
        "act",
        "plan",
        "act",
        "act",
        "plan",
        "act",
        "act",
        "plan",
    ]
    assert lines[4]["ok"] is False and lines[4]["changed"] is False
    assert (tmp_path / "r" / "0001-plan.jpg").exists()


async def test_unexpected_result_goes_back_to_the_planner() -> None:
    screen = game()
    planner = ScriptedAsker([plan(tap("M8"), tap("B8")), end("stop")])
    hand = checker({"ok": False, "risky": False, "note": "お知らせが出た"})
    outcome = await operator(screen, planner, hand).run()
    assert outcome.status == "stop"
    assert screen.clicks == [M8]  # 2手目は押さない
    assert "お知らせが出た" in planner.prompt(1)


async def test_risky_plan_is_never_tapped() -> None:
    screen = game()
    planner = ScriptedAsker([plan(tap("M8")) | {"risky": True}])
    outcome = await operator(screen, planner).run()
    assert outcome.status == "risky"
    assert screen.clicks == []


async def test_risky_screen_found_by_the_hand_stops() -> None:
    screen = game()
    planner = ScriptedAsker([plan(tap("M8"), tap("B8"))])
    hand = checker({"ok": False, "risky": True, "note": "有償の石の確認"})
    outcome = await operator(screen, planner, hand).run()
    assert outcome.status == "risky"
    assert screen.clicks == [M8]


async def test_stuck_after_plans_that_do_nothing() -> None:
    screen = game()
    # 頭が新しい画面を見て「進んでいない(retry)」と言うのが3回続いたら止まる
    planner = ScriptedAsker([plan(tap("A1")), plan(tap("A1")) | {"progress": "retry"}])
    outcome = await operator(screen, planner, limits=Limits(stuck_after=3)).run()
    assert outcome.status == "stuck"
    assert len(screen.clicks) == 3


async def test_head_overrules_the_hand_when_it_did_advance() -> None:
    # 手は毎回「期待どおりでない」と言うが、頭は新しい画面で「進んでいた」と判断する
    screen = game()
    screen.moves = {
        "home": [(R_DIG, "off")],
        "off": [(R_SWITCH, "on")],
        "on": [(R_ITEM, "selected")],
    }
    planner = ScriptedAsker(
        [plan(tap("M8"), tap("B8")), plan(tap("B8"), tap("C3")), plan(tap("C3")), end("done")]
    )
    hand = checker({"ok": False, "risky": False, "note": "よく分からない"})
    outcome = await operator(screen, planner, hand, limits=Limits(stuck_after=2)).run()
    assert outcome.status == "done"
    assert screen.current == "selected"
    assert "実際は進んでいた" in planner.prompt(2)


async def test_limits_on_plans_steps_and_cost() -> None:
    def loop() -> FakeScreen:
        s = game()
        s.moves = {"home": [(R_DIG, "off")], "off": [(R_SWITCH, "home")]}
        return s

    planner = ScriptedAsker([plan(tap("M8"), tap("B8"))])
    outcome = await operator(loop(), planner, limits=Limits(max_plans=3)).run()
    assert (outcome.status, outcome.plans) == ("max_plans", 3)

    planner = ScriptedAsker([plan(tap("M8"), tap("B8"))])
    outcome = await operator(loop(), planner, limits=Limits(max_steps=5)).run()
    assert (outcome.status, outcome.steps) == ("max_steps", 5)

    planner = ScriptedAsker([plan(tap("M8"), tap("B8"))])
    outcome = await operator(loop(), planner, limits=Limits(max_cost=0.0025)).run()
    assert outcome.status == "max_cost"


async def test_model_error_stops() -> None:
    class Broken(ScriptedAsker):
        async def ask(self, *a: Any, **k: Any) -> Reply:
            raise RuntimeError("boom")

    outcome = await operator(game(), Broken([])).run()
    assert outcome.status == "error"


async def test_bad_plan_is_asked_again_once() -> None:
    screen = game()
    planner = ScriptedAsker([plan(tap("Z99")), plan(tap("M8")), end("done")])
    outcome = await operator(screen, planner).run()
    assert outcome.status == "done"
    assert screen.clicks == [M8]
    retry = planner.calls[1][0]
    assert retry[-1]["role"] == "user" and "Z99" in retry[-1]["content"]

    screen = game()
    outcome = await operator(screen, ScriptedAsker([plan(tap("Z99"))])).run()
    assert outcome.status == "stop"
    assert screen.clicks == []


async def test_drag_scrolls() -> None:
    screen = game()
    step = {
        "action": "drag",
        "target": "品物の一覧",
        "cell": "H7",
        "to_cell": "H3",
        "expect": "下の段が見える",
    }
    planner = ScriptedAsker([plan(step), end("stop")])
    await operator(screen, planner).run()
    assert screen.drags == [(*GRID.center(7, 6), *GRID.center(7, 2))]


async def test_without_planner_the_hand_model_plans() -> None:
    screen = game()
    single = ScriptedAsker([plan(tap("M8")), ok(), end("done")])
    op = Operator(screen=screen, asker=single, goal="x", sleep=no_sleep)
    outcome = await op.run()
    assert outcome.status == "done"
    assert screen.clicks == [M8]


# ---- 座標係 ----


@dataclass
class TextAsker:
    replies: list[str]
    model: str = "bytedance/ui-tars-1.5-7b"
    prompts: list[str] = field(default_factory=list[str])

    async def ask(
        self,
        messages: Sequence[Mapping[str, Any]],
        images: Sequence[str] = (),
        schema: Mapping[str, Any] | None = None,
        schema_name: str = "reply",
    ) -> Reply:
        self.prompts.append(str(messages[-1]["content"]))
        return Reply(
            self.replies[min(len(self.prompts) - 1, len(self.replies) - 1)], {"cost": 0.0001}
        )


async def test_grounder_gives_exact_point() -> None:
    # UI-TARS は 28 の倍数(320x180 → 308x168)にそろえた画像の画素で答える。M8 の中の (0.75, 0.85)
    screen = game()
    ground = Grounder(TextAsker(["click(start_box='(231,143)')"]), style_for("ui-tars-1.5"))
    planner = ScriptedAsker([plan(tap("M8", "掘り出し物のアイコン")), end("done")])
    outcome = await operator(screen, planner, grounder=ground).run()
    assert outcome.status == "done"
    assert screen.clicks == [(pytest.approx(0.75), pytest.approx(143 / 168))]
    assert "掘り出し物のアイコン" in ground.asker.prompts[0]  # type: ignore[attr-defined]


async def test_grounder_far_from_cell_is_confirmed_by_the_hand(tmp_path: Path) -> None:
    # 頭のマス(A1)の読み違いでも、手が赤い丸の画面を見て「合っている」なら押す
    screen = game()
    # 切り抜いて探し直しても A1 の近くには無い → 手が赤い丸で確かめる
    ground = Grounder(
        TextAsker(['{"found": true, "x": 240, "y": 150}', '{"found": false}']),
        style_for("x", "pixel"),
    )
    planner = ScriptedAsker([plan(tap("A1")), end("done")])
    hand = checker({"ok": True, "reason": "掘り出し物"}, ok())
    outcome = await operator(screen, planner, hand, grounder=ground, log_dir=tmp_path / "r").run()
    assert outcome.status == "done"
    assert screen.clicks == [(0.75, 150 / 180)]
    assert len(hand.calls[0][1]) == 1  # 確かめには赤い丸の画像1枚
    act = json.loads((tmp_path / "r" / "steps.jsonl").read_text(encoding="utf-8").splitlines()[1])
    assert act["ground"]["confirm"]["ok"] is True


async def test_grounder_far_and_wrong_goes_back_to_the_planner() -> None:
    screen = game()
    ground = Grounder(TextAsker(['{"found": true, "x": 5, "y": 5}']), style_for("x", "pixel"))
    planner = ScriptedAsker([plan(tap("M8")), end("stop")])
    hand = checker({"ok": False, "reason": "別の物"})
    outcome = await operator(screen, planner, hand, grounder=ground).run()
    assert outcome.status == "stop"
    assert screen.clicks == []
    assert "A1で見つけた" in planner.prompt(1)


async def test_grounder_far_retries_inside_the_planners_cell() -> None:
    # 同じ文字の物が並ぶと、座標係が隣(A1)を答える。頭のマス(M8)の周りを切り抜いて探し直し、
    # そこで見つけた場所を押す。手の確かめは呼ばない
    screen = game()
    asker = TextAsker(['{"found": true, "x": 5, "y": 5}', '{"found": true, "x": 50, "y": 50}'])
    ground = Grounder(asker, style_for("x", "pixel"))
    planner = ScriptedAsker([plan(tap("M8")), end("done")])
    hand = checker(ok())
    outcome = await operator(screen, planner, hand, grounder=ground).run()
    assert outcome.status == "done"
    # M8 の周り(K〜O 列、6〜9 段)= 横 0.625〜0.9375、縦 5/9〜1 の枠。切り抜きは 100x80 画素
    (x, y) = screen.clicks[0]
    assert x == pytest.approx(0.625 + 50 / 100 * 0.3125, abs=0.01)
    assert y == pytest.approx(5 / 9 + 50 / 80 * 4 / 9, abs=0.01)
    assert len(hand.calls) == 1  # 押した後の確かめだけ


async def test_grounder_busy_is_retried() -> None:
    calls: list[int] = []

    class Busy:
        model = "bytedance/ui-tars-1.5-7b"

        async def ask(
            self, messages: Any, images: Any = (), schema: Any = None, schema_name: str = "reply"
        ) -> Reply:
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("HTTP 429: rate-limited upstream")
            return Reply("click(start_box='(231,143)')", {"cost": 0.0001})

    screen = game()
    ground = Grounder(Busy(), style_for("ui-tars-1.5"))
    planner = ScriptedAsker([plan(tap("M8")), end("done")])
    outcome = await operator(screen, planner, grounder=ground).run()
    assert outcome.status == "done"
    assert len(calls) == 2
    assert screen.clicks == [(pytest.approx(0.75), pytest.approx(143 / 168))]


async def test_grounder_not_found_goes_back_to_the_planner() -> None:
    screen = game()
    ground = Grounder(TextAsker(['{"found": false}']), style_for("qwen3-vl"))
    planner = ScriptedAsker([plan(tap("M8")), end("stop")])
    outcome = await operator(screen, planner, grounder=ground).run()
    assert outcome.status == "stop"
    assert screen.clicks == []
    assert "見つけられなかった" in planner.prompt(1)


# ---- 試し(本人が押す) ----


@dataclass
class FakeHuman:
    """指示を受けて、決めておいた場所を押す本人。"""

    screen: FakeScreen
    presses: list[tuple[float, float] | None]
    told: list[str] = field(default_factory=list[str])
    answers: list[str] = field(default_factory=list[str])

    def clear(self) -> None:
        pass

    async def answer(self, question: str, timeout: float) -> str | None:
        self.told.append(question)
        return self.answers.pop(0) if self.answers else None

    async def wait_click(self, timeout: float) -> tuple[float, float] | None:
        press = self.presses.pop(0) if self.presses else None
        if press is not None:
            await self.screen.click(*press)
        return press


async def test_dry_run_without_player_stops_after_the_first_plan() -> None:
    screen = game()
    outcome = await operator(screen, ScriptedAsker([plan(tap("M8"))]), dry_run=True).run()
    assert outcome.status == "dry_run"
    assert screen.clicks == []


async def test_dry_run_asks_the_player_and_keeps_going(tmp_path: Path) -> None:
    screen = game()
    human = FakeHuman(screen, [(0.78, 0.85)])
    planner = ScriptedAsker([plan(tap("M8", "掘り出し物", "掘り出し物の画面になる")), end("done")])
    op = operator(
        screen,
        planner,
        dry_run=True,
        human=human,
        on_instruct=human.told.append,
        log_dir=tmp_path / "r",
    )
    outcome = await op.run()
    assert outcome.status == "done"
    assert "M8の掘り出し物を押す" in human.told[0] and "掘り出し物の画面になる" in human.told[0]
    act = json.loads((tmp_path / "r" / "steps.jsonl").read_text(encoding="utf-8").splitlines()[1])
    assert act["human"]["cell"] == "M8"
    assert act["ok"] is True


async def test_dry_run_stops_when_the_player_does_not_press() -> None:
    screen = game()
    human = FakeHuman(screen, [])
    outcome = await operator(
        screen, ScriptedAsker([plan(tap("M8"))]), dry_run=True, human=human
    ).run()
    assert outcome.status == "stop"


# ---- 本人の見本 ----


def write_record(folder: Path, steps: list[tuple[bytes, float, float]]) -> None:
    folder.mkdir()
    with (folder / "steps.jsonl").open("w", encoding="utf-8") as f:
        for i, (image, x, y) in enumerate(steps, 1):
            (folder / f"{i:04d}-before.jpg").write_bytes(image)
            f.write(json.dumps({"step": i, "x": x, "y": y, "before": f"{i:04d}-before.jpg"}) + "\n")
        f.write("壊れた行\n")


def test_examples_nearest_screen(tmp_path: Path) -> None:
    write_record(tmp_path / "rec", [(HOME, 0.78, 0.85), (SHOP_OFF, 0.1, 0.85), (BOUGHT, 0.1, 0.1)])
    examples = load_examples(tmp_path / "rec")
    assert len(examples) == 3
    found = nearest(examples, thumbnail(SHOP_OFF))
    assert found[0].before == SHOP_OFF
    assert difference(thumbnail(HOME), thumbnail(HOME)) == 0
    assert load_examples(tmp_path / "missing") == []


async def test_examples_are_shown_to_the_planner(tmp_path: Path) -> None:
    write_record(tmp_path / "rec", [(HOME, 0.78, 0.85)])
    planner = ScriptedAsker([end("done")])
    await operator(game(), planner, examples=load_examples(tmp_path / "rec")).run()
    messages, images = planner.calls[0]
    assert len(images) == 2
    assert "見本1" in messages[1]["content"] and "M8" in messages[1]["content"]
    assert images[-1].startswith("data:image/jpeg;base64,")


# ---- 本人に聞いて覚える ----


def ask(question: str, by: str) -> dict[str, Any]:
    return plan(screen="ホーム", status="ask") | {"question": question, "ask_by": by}


async def test_asks_the_player_to_point_and_remembers(tmp_path: Path) -> None:
    screen = game()
    human = FakeHuman(screen, [(0.78, 0.85)])
    planner = ScriptedAsker([ask("掘り出し物の入口はどれ", "point"), end("done")])
    hand = checker({"name": "右下の『掘り出し物』アイコン"})
    notes = Notes(tmp_path / "notes" / "game.md")
    op = operator(screen, planner, hand, human=human, notes=notes, on_instruct=human.told.append)
    outcome = await op.run()
    assert outcome.status == "done"
    assert screen.current == "off"  # 本人が押した操作はそのまま進む
    assert "押して見せて" in human.told[0]
    memo = notes.read()
    assert (
        "掘り出し物の入口はどれ" in memo
        and "『右下の『掘り出し物』アイコン』(M8あたり)を押す" in memo
    )
    second = planner.prompt(1)
    assert "本人から教わったこと" in second and "M8あたり" in second


async def test_asks_the_player_in_words(tmp_path: Path) -> None:
    human = FakeHuman(game(), [], answers=["スイッチをONにしてから品物のカードを押して選び、購入"])
    planner = ScriptedAsker([ask("一括購入はどう使うのか", "text"), end("done")])
    notes = Notes(tmp_path / "game.md")
    await operator(game(), planner, human=human, notes=notes).run()
    assert "品物のカードを押して選び" in notes.read()
    assert "品物のカードを押して選び" in planner.prompt(1)
    # 次に動かすときは最初からメモを読む
    again = ScriptedAsker([end("done")])
    await operator(game(), again, notes=notes).run()
    assert "品物のカードを押して選び" in again.prompt(0)


async def test_without_player_asking_stops() -> None:
    planner = ScriptedAsker([ask("掘り出し物の入口はどれ", "point")])
    outcome = await operator(game(), planner).run()
    assert outcome.status == "stop"
    assert "掘り出し物の入口はどれ" in outcome.message
    assert "ask は使わない" in planner.prompt(0)


async def test_unanswered_question_stops(tmp_path: Path) -> None:
    human = FakeHuman(game(), [])
    planner = ScriptedAsker([ask("一括購入はどう使うのか", "text")])
    outcome = await operator(game(), planner, human=human, notes=Notes(tmp_path / "n.md")).run()
    assert outcome.status == "stop"
    assert not (tmp_path / "n.md").exists()


def test_planner_defaults_to_the_guide_head_model() -> None:
    assert planner_head({}) is None
    assert (
        planner_head({"GUIDE_HEAD_MODEL": "google/gemini-helium"}).model == "google/gemini-helium"
    )
    env = {"GUIDE_HEAD_MODEL": "a", "GUIDE_HAND_PLANNER_MODEL": "b"}
    assert planner_head(env).model == "b"


def test_planner_thinks_little_by_default() -> None:
    assert planner_head({"GUIDE_HEAD_MODEL": "m"}).reasoning == "low"
    env = {"GUIDE_HEAD_MODEL": "m", "GUIDE_HAND_PLANNER_REASONING": "minimal"}
    assert planner_head(env).reasoning == "minimal"
    assert (
        planner_head({"GUIDE_HEAD_MODEL": "m", "GUIDE_HAND_PLANNER_REASONING": "default"}).reasoning
        is None
    )


async def test_small_change_like_a_select_badge_counts() -> None:
    from guide.hand.operator import changed_ratio

    badge = picture((160, 40, 20), (40, 40, 52, 48))  # 12x8 画素の小さな印
    assert difference(thumbnail(SHOP_OFF), thumbnail(badge)) < 0.01  # 平均の差では埋もれる
    assert changed_ratio(SHOP_OFF, badge) > 0.0005
    assert changed_ratio(SHOP_OFF, SHOP_OFF) == 0

    screen = game()
    screen.current = "off"
    screen.screens["badge"] = badge
    screen.moves = {"off": [(R_ITEM, "badge")]}
    planner = ScriptedAsker([plan(tap("C3", "品物", "SELECT の印が付く")), end("done")])
    hand = checker()
    outcome = await operator(screen, planner, hand).run()
    assert outcome.status == "done"
    assert len(hand.calls) == 1  # 小さな変化でも手が確かめた
    assert "1手中1手が期待どおり" in planner.prompt(1)


async def test_small_change_doubted_by_the_hand_keeps_going() -> None:
    # 安い手は選択の印を見落としがち。画面が切り替わっていなければ計画を続け、頭に確かめさせる
    badge = picture((160, 40, 20), (40, 40, 52, 48))
    screen = game()
    screen.current = "off"
    screen.screens["badge"] = badge
    screen.moves = {"off": [(R_ITEM, "badge")], "badge": [(R_SWITCH, "on")]}
    planner = ScriptedAsker(
        [plan(tap("C3", "品物", "SELECT の印が付く"), tap("B8", "スイッチ")), end("done")]
    )
    hand = checker({"ok": False, "risky": False, "note": "選択されていない"}, ok())
    outcome = await operator(screen, planner, hand).run()
    assert outcome.status == "done"
    assert len(screen.clicks) == 2  # 2手目も押した
    assert "2手中2手が期待どおり" in planner.prompt(1)
    assert "自信を持てなかった" in planner.prompt(1)
    assert "選択されていない" in planner.prompt(1)
