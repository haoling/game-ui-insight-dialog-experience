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


def tap(x: float, y: float, screen: str = "", target: str = "") -> dict[str, Any]:
    return {
        "screen": screen,
        "plan": "",
        "risky": False,
        "action": "tap",
        "target": target,
        "x": x,
        "y": y,
        "reason": "押す",
    }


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
    assert Decision.parse("").action == "stop"
    assert Decision.parse("[1, 2]").action == "stop"
    assert Decision.parse('{"action": "jump", "reason": "x"}').action == "stop"
    off = Decision.parse('{"action": "tap", "x": 0.79, "y": 923.0, "reason": "x"}')
    assert off.action == "stop"
    assert off.problem
    thousand = Decision.parse('{"action": "tap", "x": 790, "y": 830, "reason": "x"}')
    assert (thousand.action, thousand.x, thousand.y) == ("tap", 0.79, 0.83)
    assert Decision.parse('{"action": "tap", "x": 1200, "y": 500}').action == "stop"
    ok = Decision.parse('{"action": "tap", "x": "0.25", "y": 0.5, "risky": false}')
    assert (ok.action, ok.x, ok.y) == ("tap", 0.25, 0.5)


async def test_runs_until_done_and_logs(tmp_path: Path) -> None:
    screen = game()
    asker = ScriptedAsker(
        [tap(0.5, 0.5, "ホーム", "ボーナス"), tap(0.5, 0.5, "ボーナス"), end("done")]
    )
    outcome = await operator(screen, asker, log_dir=tmp_path / "run").run()
    assert outcome.status == "done"
    assert outcome.steps == 3
    assert outcome.cost == pytest.approx(0.003)
    assert screen.clicks == [(0.5, 0.5), (0.5, 0.5)]
    lines = (tmp_path / "run" / "steps.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["action"] for line in lines] == ["tap", "tap", "done"]
    assert (tmp_path / "run" / "0001.jpg").exists()
    # 2手目には「押したら画面が変わった」が伝わっている
    second_prompt = asker.calls[1][0][1]["content"]
    assert "画面が変わった" in second_prompt
    assert "ボーナスを受け取る" in second_prompt


async def test_risky_screen_is_never_tapped() -> None:
    screen = game()
    answer = tap(0.9, 0.9, "ショップ", "購入") | {"risky": True}
    outcome = await operator(screen, ScriptedAsker([answer])).run()
    assert outcome.status == "risky"
    assert screen.clicks == []


async def test_dry_run_does_not_click() -> None:
    screen = game()
    outcome = await operator(screen, ScriptedAsker([tap(0.5, 0.5)]), dry_run=True).run()
    assert outcome.status == "dry_run"
    assert screen.clicks == []


async def test_stops_when_tapping_changes_nothing() -> None:
    screen = game()
    asker = ScriptedAsker([tap(0.1, 0.1)])
    outcome = await operator(screen, asker, limits=Limits(stuck_after=3)).run()
    assert outcome.status == "stuck"
    assert len(screen.clicks) == 3
    assert "画面は変わらなかった" in asker.calls[-1][0][1]["content"]


async def test_limits_on_steps_and_cost() -> None:
    # 押すたびに行き来して画面は変わるが、終わらない
    asker = ScriptedAsker([tap(0.5, 0.5)])
    outcome = await operator(game(), asker, limits=Limits(max_steps=5)).run()
    assert (outcome.status, outcome.steps) == ("max_steps", 5)

    asker = ScriptedAsker([tap(0.5, 0.5)])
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


async def test_bad_coordinates_are_asked_again_once() -> None:
    screen = game()
    bad = tap(0.79, 923.0)
    asker = ScriptedAsker([bad, tap(500, 500), end("done")])
    outcome = await operator(screen, asker).run()
    assert outcome.status == "done"
    assert screen.clicks == [(0.5, 0.5)]
    assert outcome.steps == 2
    retry = asker.calls[1][0]
    assert retry[-1]["role"] == "user" and "0〜1000" in retry[-1]["content"]

    # 聞き直しても直らなければ押さずに止まる
    screen = game()
    outcome = await operator(screen, ScriptedAsker([bad])).run()
    assert outcome.status == "stop"
    assert screen.clicks == []
