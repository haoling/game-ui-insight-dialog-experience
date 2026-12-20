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
    Decision,
    Limits,
    Operator,
    difference,
    load_examples,
    nearest,
    thumbnail,
)


def picture(color: tuple[int, int, int], box: tuple[int, int, int, int] | None = None) -> bytes:
    img = Image.new("RGB", (320, 180), color)
    if box is not None:
        ImageDraw.Draw(img).rectangle(box, fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


HOME = picture((20, 40, 160))
BONUS = picture((160, 40, 20), (100, 60, 220, 120))
SHOP = picture((20, 140, 40))


@dataclass
class FakeScreen:
    """押した場所に応じて画面が変わる偽のゲーム。"""

    screens: dict[str, bytes]
    moves: dict[str, list[tuple[tuple[float, float, float, float], str]]]
    current: str
    clicks: list[tuple[float, float]] = field(default_factory=list[tuple[float, float]])

    async def shot(self, *, quality: int = 85) -> bytes:
        return self.screens[self.current]

    async def click(self, nx: float, ny: float) -> tuple[float, float]:
        self.clicks.append((nx, ny))
        for (x0, y0, x1, y1), to in self.moves.get(self.current, []):
            if x0 <= nx <= x1 and y0 <= ny <= y1:
                self.current = to
        return nx * 320, ny * 180


@dataclass
class Reply:
    text: str
    usage: dict[str, Any]
    model: str = "fake-vlm"


@dataclass
class ScriptedAsker:
    answers: list[dict[str, Any]]
    model: str = "fake-vlm"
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
        return Reply(json.dumps(answer, ensure_ascii=False), {"cost": 0.001})


async def no_sleep(_s: float) -> None:
    return None


def tap(cell: str, screen: str = "", target: str = "ボタン") -> dict[str, Any]:
    return {
        "screen": screen,
        "plan": "",
        "risky": False,
        "action": "tap",
        "target": target,
        "cell": cell,
        "reason": "押す",
    }


GRID = Grid.for_size(320, 180)  # 16 x 9。H5 の真ん中は (0.46875, 0.5)
H5 = (7.5 / 16, 0.5)


def end(action: str, risky: bool = False) -> dict[str, Any]:
    return {"screen": "", "plan": "", "risky": risky, "action": action, "reason": action}


def game() -> FakeScreen:
    return FakeScreen(
        screens={"home": HOME, "bonus": BONUS, "shop": SHOP},
        moves={
            "home": [((0.4, 0.4, 0.6, 0.6), "bonus"), ((0.8, 0.8, 1.0, 1.0), "shop")],
            "bonus": [((0.3, 0.3, 0.7, 0.7), "home")],
        },
        current="home",
    )


def operator(screen: FakeScreen, asker: ScriptedAsker, **kw: Any) -> Operator:
    return Operator(screen=screen, asker=asker, goal="ボーナスを受け取る", sleep=no_sleep, **kw)


def test_decision_parse_falls_back_to_stop() -> None:
    assert (GRID.cols, GRID.rows) == (16, 9)
    assert Decision.parse("", GRID).action == "stop"
    assert Decision.parse("[1, 2]", GRID).action == "stop"
    assert Decision.parse('{"action": "jump", "reason": "x"}', GRID).action == "stop"
    off = Decision.parse('{"action": "tap", "cell": "Z12", "reason": "x"}', GRID)
    assert off.action == "stop"
    assert off.problem
    ok = Decision.parse('{"action": "tap", "cell": "h-5", "risky": false}', GRID)
    assert (ok.action, ok.cell) == ("tap", (7, 4))


def test_grid_labels() -> None:
    assert GRID.label_at(*H5) == "H5"
    assert GRID.center(7, 4) == H5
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


async def test_runs_until_done_and_logs(tmp_path: Path) -> None:
    screen = game()
    asker = ScriptedAsker([tap("H5", "ホーム", "ボーナス"), tap("H5", "ボーナス"), end("done")])
    outcome = await operator(screen, asker, log_dir=tmp_path / "run").run()
    assert outcome.status == "done"
    assert outcome.steps == 3
    assert outcome.cost == pytest.approx(0.003)
    assert screen.clicks == [H5, H5]
    lines = (tmp_path / "run" / "steps.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["action"] for line in lines] == ["tap", "tap", "done"]
    assert (tmp_path / "run" / "0001.jpg").exists()
    # 2手目には「押したら画面が変わった」が伝わっている
    second_prompt = asker.calls[1][0][1]["content"]
    assert "画面が変わった" in second_prompt
    assert "ボーナスを受け取る" in second_prompt


async def test_risky_screen_is_never_tapped() -> None:
    screen = game()
    answer = tap("P9", "ショップ", "購入") | {"risky": True}
    outcome = await operator(screen, ScriptedAsker([answer])).run()
    assert outcome.status == "risky"
    assert screen.clicks == []


async def test_dry_run_does_not_click() -> None:
    screen = game()
    outcome = await operator(screen, ScriptedAsker([tap("H5")]), dry_run=True).run()
    assert outcome.status == "dry_run"
    assert screen.clicks == []


async def test_stops_when_tapping_changes_nothing() -> None:
    screen = game()
    asker = ScriptedAsker([tap("A1")])
    outcome = await operator(screen, asker, limits=Limits(stuck_after=3)).run()
    assert outcome.status == "stuck"
    assert len(screen.clicks) == 3
    assert "画面は変わらなかった" in asker.calls[-1][0][1]["content"]


async def test_limits_on_steps_and_cost() -> None:
    # 押すたびに行き来して画面は変わるが、終わらない
    asker = ScriptedAsker([tap("H5")])
    outcome = await operator(game(), asker, limits=Limits(max_steps=5)).run()
    assert (outcome.status, outcome.steps) == ("max_steps", 5)

    asker = ScriptedAsker([tap("H5")])
    outcome = await operator(game(), asker, limits=Limits(max_cost=0.0025)).run()
    assert (outcome.status, outcome.steps) == ("max_cost", 3)


async def test_model_error_stops() -> None:
    class Broken(ScriptedAsker):
        async def ask(self, *a: Any, **k: Any) -> Reply:
            raise RuntimeError("boom")

    outcome = await operator(game(), Broken([])).run()
    assert outcome.status == "error"


def write_record(folder: Path, steps: list[tuple[bytes, float, float]]) -> None:
    folder.mkdir()
    with (folder / "steps.jsonl").open("w", encoding="utf-8") as f:
        for i, (image, x, y) in enumerate(steps, 1):
            (folder / f"{i:04d}-before.jpg").write_bytes(image)
            f.write(json.dumps({"step": i, "x": x, "y": y, "before": f"{i:04d}-before.jpg"}) + "\n")
        f.write("壊れた行\n")


def test_examples_nearest_screen(tmp_path: Path) -> None:
    write_record(tmp_path / "rec", [(HOME, 0.5, 0.5), (BONUS, 0.5, 0.5), (SHOP, 0.1, 0.1)])
    examples = load_examples(tmp_path / "rec")
    assert len(examples) == 3
    found = nearest(examples, thumbnail(BONUS))
    assert found[0].before == BONUS
    assert difference(thumbnail(HOME), thumbnail(HOME)) == 0
    assert load_examples(tmp_path / "missing") == []


async def test_examples_are_shown_with_current_screen_last(tmp_path: Path) -> None:
    write_record(tmp_path / "rec", [(HOME, 0.5, 0.5)])
    asker = ScriptedAsker([end("done")])
    await operator(game(), asker, examples=load_examples(tmp_path / "rec")).run()
    messages, images = asker.calls[0]
    assert len(images) == 2
    assert "見本1" in messages[1]["content"]
    assert images[-1].startswith("data:image/jpeg;base64,")


async def test_bad_cell_is_asked_again_once() -> None:
    screen = game()
    bad = tap("Z99")
    asker = ScriptedAsker([bad, tap("H5"), end("done")])
    outcome = await operator(screen, asker).run()
    assert outcome.status == "done"
    assert screen.clicks == [H5]
    assert outcome.steps == 2
    retry = asker.calls[1][0]
    assert retry[-1]["role"] == "user" and "cell" in retry[-1]["content"]

    # 聞き直しても直らなければ押さずに止まる
    screen = game()
    outcome = await operator(screen, ScriptedAsker([bad])).run()
    assert outcome.status == "stop"
    assert screen.clicks == []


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
    # UI-TARS は 28 の倍数(320x180 → 308x168)にそろえた画像の画素で答える
    screen = game()
    ground = Grounder(TextAsker(["click(start_box='(154,84)')"]), style_for("ui-tars-1.5"))
    asker = ScriptedAsker([tap("H5", target="ボーナスのボタン"), end("done")])
    outcome = await operator(screen, asker, grounder=ground).run()
    assert outcome.status == "done"
    assert screen.clicks == [(pytest.approx(0.5), pytest.approx(0.5))]
    assert "ボーナスのボタン" in ground.asker.prompts[0]  # type: ignore[attr-defined]
    assert outcome.cost == pytest.approx(0.0021)


async def test_grounder_far_from_cell_is_not_tapped(tmp_path: Path) -> None:
    screen = game()
    ground = Grounder(TextAsker(['{"found": true, "x": 5, "y": 5}']), style_for("x", "pixel"))
    asker = ScriptedAsker([tap("H5")])
    outcome = await operator(screen, asker, grounder=ground, log_dir=tmp_path / "r").run()
    assert outcome.status == "stuck"
    assert screen.clicks == []
    plans = [c for c in asker.calls if len(c[0]) > 1]  # 確かめの問い合わせを除く
    assert "A1で見つけ" in plans[-1][0][1]["content"]
    line = json.loads((tmp_path / "r" / "steps.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert line["ground"]["off"] == "A1" and line["x"] is None


async def test_grounder_not_found_goes_back_to_planner() -> None:
    screen = game()
    ground = Grounder(TextAsker(['{"found": false}']), style_for("qwen3-vl"))
    asker = ScriptedAsker([tap("H5"), end("stop")])
    outcome = await operator(screen, asker, grounder=ground).run()
    assert outcome.status == "stop"
    assert screen.clicks == []
    assert "見つけられなかった" in asker.calls[1][0][1]["content"]


@dataclass
class FakeHuman:
    """指示を受けて、決めておいた場所を押す本人。"""

    screen: FakeScreen
    presses: list[tuple[float, float] | None]
    told: list[str] = field(default_factory=list[str])

    def clear(self) -> None:
        pass

    async def wait_click(self, timeout: float) -> tuple[float, float] | None:
        press = self.presses.pop(0) if self.presses else None
        if press is not None:
            await self.screen.click(*press)
        return press


async def test_dry_run_asks_the_player_and_keeps_going(tmp_path: Path) -> None:
    screen = game()
    human = FakeHuman(screen, [(0.5, 0.5), (0.05, 0.05)])
    asker = ScriptedAsker([tap("H5", target="ボーナス"), tap("H5"), end("done")])
    op = operator(
        screen,
        asker,
        dry_run=True,
        human=human,
        on_instruct=human.told.append,
        log_dir=tmp_path / "r",
    )
    outcome = await op.run()
    assert outcome.status == "done"
    assert outcome.steps == 3
    assert "H5 の ボーナス を押してください" in human.told[0]
    lines = [
        json.loads(x)
        for x in (tmp_path / "r" / "steps.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert lines[0]["human"] == {"x": 0.5, "y": 0.5, "cell": "I5", "match": False, "off_px": 10}
    assert lines[1]["human"]["cell"] == "A1"
    # 本人がAIと違う場所を押しても、画面が変わったかどうかで続ける
    assert "画面が変わった" in asker.calls[1][0][1]["content"]


async def test_dry_run_stops_when_the_player_does_not_press() -> None:
    screen = game()
    human = FakeHuman(screen, [])
    outcome = await operator(screen, ScriptedAsker([tap("H5")]), dry_run=True, human=human).run()
    assert outcome.status == "stop"


async def test_grounder_far_from_cell_is_confirmed_by_planner(tmp_path: Path) -> None:
    # 考える係のマス(A1)の読み違いでも、場所の係が見つけた物を見て「合っている」なら押す
    screen = game()
    ground = Grounder(TextAsker(['{"found": true, "x": 160, "y": 90}']), style_for("x", "pixel"))
    asker = ScriptedAsker([tap("A1"), {"ok": True, "reason": "ボーナスのボタン"}, end("done")])
    outcome = await operator(screen, asker, grounder=ground, log_dir=tmp_path / "r").run()
    assert outcome.status == "done"
    assert screen.clicks == [(0.5, 0.5)]
    assert len(asker.calls[1][1]) == 1  # 確かめには赤い丸の画像1枚
    line = json.loads((tmp_path / "r" / "steps.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert line["ground"]["confirm"]["ok"] is True


async def test_unchanged_tap_warns_the_planner() -> None:
    asker = ScriptedAsker([tap("A1"), end("stop")])
    await operator(game(), asker).run()
    assert "まだ押せない状態かもしれない" in asker.calls[1][0][1]["content"]
