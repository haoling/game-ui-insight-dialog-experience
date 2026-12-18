"""Minecraft の画面の検出器(死亡画面・進捗のトースト)。合成した画面で確かめる。"""

import numpy as np
import pytest

from guide.eye.screen.minecraft import AdvancementToast, DeathScreen
from tests.screens import death_screen, pause_menu, toast, world

WORLDS = ["plains", "cave", "nether", "desert", "night", "stone_wall"]
SCALES = [1, 2, 3]


def is_death(img: np.ndarray) -> bool:
    d = DeathScreen()
    return d.detect(img).confidence >= d.threshold


def is_toast(img: np.ndarray) -> bool:
    t = AdvancementToast()
    return t.detect(img).confidence >= t.threshold


@pytest.mark.parametrize("kind", WORLDS)
@pytest.mark.parametrize("scale", SCALES)
@pytest.mark.parametrize("disabled", [False, True])
def test_death_screen_is_found_over_any_world(kind: str, scale: int, disabled: bool) -> None:
    # ボタンは出てから1秒は押せない(暗い灰色)。その間も死亡画面とみなす
    img = death_screen(world(kind, seed=scale), scale=scale, disabled=disabled)
    assert is_death(img)
    assert not is_toast(img)


@pytest.mark.parametrize("kind", WORLDS)
def test_plain_gameplay_is_not_death(kind: str) -> None:
    assert not is_death(world(kind))


@pytest.mark.parametrize("kind", WORLDS)
@pytest.mark.parametrize("scale", SCALES)
def test_pause_menu_is_not_death(kind: str, scale: int) -> None:
    assert not is_death(pause_menu(world(kind), scale=scale))


def test_nether_with_gray_basalt_in_the_middle_is_not_death() -> None:
    # ネザーは色域と赤みを通ってしまう。真ん中に灰色の行があっても、白い題字が無ければ違う
    img = world("nether").copy()
    img[200:260, :] = 90
    d = DeathScreen().detect(img)
    assert d.cues["ui_rows"] >= 0.03
    assert d.confidence < DeathScreen.threshold


def test_death_works_on_full_hd() -> None:
    img = death_screen(world("plains", w=1920, h=1080), scale=4)
    assert is_death(img)


@pytest.mark.parametrize("kind", WORLDS)
@pytest.mark.parametrize("scale", SCALES)
def test_advancement_toast_is_found(kind: str, scale: int) -> None:
    det = AdvancementToast().detect(toast(world(kind), scale=scale))
    assert det.confidence >= AdvancementToast.threshold
    assert det.data == {"category": "advancement", "gui_scale": scale}
    assert det.roi is not None
    x, y, w, _h = det.roi
    assert y <= 3 * scale and x + w >= 960 - 3 * scale  # 右上


def test_challenge_toast_is_pink() -> None:
    det = AdvancementToast().detect(toast(world("plains"), scale=2, kind="challenge"))
    assert det.data["category"] == "challenge"


def test_sliding_in_toast_is_found() -> None:
    assert is_toast(toast(world("cave"), scale=2, visible=0.6))


def test_second_slot_toast_is_found() -> None:
    assert is_toast(toast(world("plains"), scale=2, slot=1))


@pytest.mark.parametrize("kind", WORLDS)
def test_recipe_toast_and_plain_world_are_not_advancement(kind: str) -> None:
    assert not is_toast(world(kind))
    assert not is_toast(toast(world(kind), scale=2, kind="recipe"))
