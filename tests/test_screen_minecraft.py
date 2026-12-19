"""Minecraft の画面の検出器(死亡画面・進捗のトースト)。合成した画面で確かめる。"""

from pathlib import Path

import numpy as np
import pytest

from guide.eye.screen.capture import load_image
from guide.eye.screen.main import classify
from guide.eye.screen.minecraft import DEATH, TOAST, DeathScreen, Toast, detectors
from tests.screens import death_screen, pause_menu, toast, world

WORLDS = ["plains", "cave", "nether", "desert", "night", "stone_wall"]
SCALES = [1, 2, 3]


def is_death(img: np.ndarray) -> bool:
    d = DeathScreen()
    return d.detect(img).confidence >= d.threshold


def is_toast(img: np.ndarray) -> bool:
    t = Toast()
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
@pytest.mark.parametrize(
    ("toast_kind", "background"),
    [("advancement", 33), ("challenge", 33), ("recipe", 222)],
)
def test_any_toast_is_found(kind: str, scale: int, toast_kind: str, background: int) -> None:
    # 何のトーストかは見分けない。地の色と場所だけ返す
    det = Toast().detect(toast(world(kind), scale=scale, kind=toast_kind))
    assert det.confidence >= Toast.threshold
    assert det.data == {"background": [background] * 3, "gui_scale": scale}
    assert det.roi is not None
    x, y, w, _h = det.roi
    assert y <= 3 * scale and x + w >= 960 - 3 * scale  # 右上


def test_mod_toast_with_unknown_colours_is_found() -> None:
    img = toast(world("plains"), scale=2, kind="advancement")
    # 地と縁の色を、バニラに無い色(紺)に塗り替える
    top = img[:64, 640:]
    top[(top == 33).all(axis=2)] = (8, 44, 76)
    top[(top == 85).all(axis=2)] = (40, 100, 133)
    det = Toast().detect(img)
    assert det.confidence >= Toast.threshold
    assert det.data["background"] == [8, 44, 76]


def test_sliding_in_toast_is_found() -> None:
    assert is_toast(toast(world("cave"), scale=2, visible=0.7))


def test_second_slot_toast_is_found() -> None:
    assert is_toast(toast(world("plains"), scale=2, slot=1))


@pytest.mark.parametrize("kind", WORLDS)
def test_plain_world_has_no_toast(kind: str) -> None:
    assert not is_toast(world(kind))


def test_flat_sky_is_not_a_toast() -> None:
    # 一色の空が右上に広がっていても、左端まで続くのでトーストではない
    img = world("plains").copy()
    img[:80, :] = (120, 165, 255)
    assert not is_toast(img)


def test_death_screen_gives_the_place_of_the_cause() -> None:
    det = DeathScreen().detect(death_screen(world("plains")))
    assert det.roi == (192, 27, 576, 216)


# ---- 本物のスクリーンショット(はおりんの Minecraft、3440x1351、GUI倍率5、日本語)----

REAL = Path(__file__).parent / "fixtures" / "minecraft" / "screens"


@pytest.mark.parametrize(
    ("name", "scenes"),
    [
        ("advancement-nether", [TOAST]),
        ("recipe-snow", [TOAST]),
        ("death-nether", [DEATH]),
        ("recipe-night", [TOAST]),
    ],
)
def test_real_screenshots(name: str, scenes: list[str]) -> None:
    hits = classify(detectors(), load_image(REAL / f"{name}.png"))
    assert [det.scene for det, hit in hits if hit] == scenes
    for det, hit in hits:
        if hit:
            assert det.data.get("gui_scale", 5) == 5
