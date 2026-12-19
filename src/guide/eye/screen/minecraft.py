"""Minecraft の画面の検出器(死亡画面と進捗のトースト)。

色や形の値は Minecraft 1.21.1 のクライアントの素材とコードから取った:

- 死亡画面(DeathScreen)は、ゲームの絵の上に縦のグラデーション
  ``fillGradient(0, 0, w, h, 0x60500000, 0xA0803030)`` を重ね、その上に白い題字
  (You Died! / 死んでしまった!)と、灰色のボタン2つ(幅200・高さ20、GUI座標)を描く
- 進捗のトースト(``toast/advancement.png``、160x32)は、地が (33,33,33)、縁が (85,85,85)、
  外周が黒。題字は進捗・目標が黄 0xFFFF00、挑戦が桃 0xFF88FF、名前は白。右上から滑り込む
- 新レシピ解禁のトースト(``toast/recipe.png``)は、形は同じで地が (222,222,222)、縁が
  (170,170,170)。題字は紫 0x500050、説明は黒

どちらもゲームの言語やGUIの大きさに左右されないよう、文字は読まずに色と配置で決める。
進捗の名前を読むのは、よく見える目(VLM)の仕事にする(``roi`` を添える)。
"""

from __future__ import annotations

from typing import Any

import numpy as np
from numpy.typing import NDArray

from guide.eye.screen.frame import Image
from guide.eye.screen.scenes import Detection, Detector

DEATH = "minecraft.death"
ADVANCEMENT = "minecraft.advancement"
RECIPE = "minecraft.recipe"

_F = NDArray[np.float32]
_B = NDArray[np.bool_]


def _clip01(x: float) -> float:
    return float(min(1.0, max(0.0, x)))


# ---- 死亡画面 ----------------------------------------------------------------


class DeathScreen:
    """死亡画面。手がかりは3つで、全部そろったときだけ死亡画面とみなす。

    1. 色域: 左右の端(UIの無いところ)のどの画素も「何かの絵に死亡画面の赤い幕を重ねた色」の
       範囲に入っている。幕の不透明度は上で38%、下で63%あるので、下のほうは R が80未満にも、
       G・B が125超にもならない。普段のゲーム画面(空・草・砂・暗い洞窟)はここで落ちる
    2. 赤み: 下半分の画素の「R - (G+B)/2」の平均が十分に正。灰色の石の洞窟は色域を
       すり抜けることがあるが、ここで落ちる
    3. ボタン: 真ん中の縦の帯に、無彩色(灰・白・黒)がほぼ埋める行がある。幕の上の画素は
       必ず赤みを帯びるので、無彩色の行はUI(ボタン)しかありえない。ネザーで普通に
       遊んでいる画面は1と2を通ることがあるが、ここで落ちる
    4. 題字: 上の真ん中に真っ白な画素がある。幕の上では G・B が160を超えないので、
       白はUIの文字しかありえない。ネザーで灰色の玄武岩を見ているときの3の誤りを、ここで落とす
    """

    scene = DEATH
    threshold = 0.6
    auto_read = False
    notify = True

    def __init__(
        self,
        *,
        tolerance: float = 10.0,
        min_gamut: float = 0.85,
        min_redness: float = 12.0,
        min_ui_rows: float = 0.03,
        min_title_px: int = 8,
    ) -> None:
        self.tolerance = tolerance
        self.min_gamut = min_gamut
        self.min_redness = min_redness
        self.min_ui_rows = min_ui_rows
        self.min_title_px = min_title_px

    def detect(self, image: Image) -> Detection:
        step = max(1, int(image.shape[1]) // 320)
        px = image[::step, ::step].astype(np.float32)
        h, w = px.shape[:2]
        r, g, b = px[..., 0], px[..., 1], px[..., 2]

        # 1. 色域(行ごとに幕の色と不透明度が変わる)
        y: _F = ((np.arange(h, dtype=np.float32) + 0.5) / h)[:, None]
        a = (0x60 + (0xA0 - 0x60) * y) / 255.0
        lo_r = (0x50 + (0x80 - 0x50) * y) * a
        lo_gb = (0x30 * y) * a
        hi_r = 255.0 * (1 - a) + lo_r
        hi_gb = 255.0 * (1 - a) + lo_gb
        t = self.tolerance
        inside: _B = (
            (r >= lo_r - t)
            & (r <= hi_r + t)
            & (g >= lo_gb - t)
            & (g <= hi_gb + t)
            & (b >= lo_gb - t)
            & (b <= hi_gb + t)
        )
        side = np.zeros(w, dtype=np.bool_)
        side[: int(w * 0.2)] = True
        side[int(w * 0.8) :] = True
        gamut = float(inside[:, side].mean())

        # 2. 赤み(下半分の左右の端)
        lower = px[h // 2 :, side]
        redness = float((lower[..., 0] - (lower[..., 1] + lower[..., 2]) / 2).mean())

        # 3. 真ん中の帯の無彩色の行
        strip = px[:, int(w * 0.46) : max(int(w * 0.54), int(w * 0.46) + 1)]
        neutral: _B = (strip.max(axis=2) - strip.min(axis=2)) <= 12
        rows = neutral.mean(axis=1) >= 0.85
        ui_rows = float(rows.mean())

        # 4. 上の真ん中の真っ白な画素
        top = px[int(h * 0.03) : int(h * 0.45), int(w * 0.3) : int(w * 0.7)]
        title_px = int((top.min(axis=2) >= 235).sum())

        cues = {
            "gamut": gamut,
            "redness": redness,
            "ui_rows": ui_rows,
            "title_px": float(title_px),
        }
        ok = (
            gamut >= self.min_gamut
            and redness >= self.min_redness
            and ui_rows >= self.min_ui_rows
            and title_px >= self.min_title_px
        )
        if not ok:
            # どれか1つでも欠けたら閾値の下に置く(どれが欠けたかは cues で分かる)
            conf = 0.5 * min(
                _clip01(gamut / self.min_gamut),
                _clip01(redness / self.min_redness),
                _clip01(ui_rows / self.min_ui_rows),
                _clip01(title_px / self.min_title_px),
            )
        else:
            conf = 0.6 + 0.4 * min(
                _clip01((gamut - self.min_gamut) / (1 - self.min_gamut + 1e-6)),
                _clip01((redness - self.min_redness) / 30.0),
                _clip01((ui_rows - self.min_ui_rows) / 0.05),
            )
        return Detection(scene=self.scene, confidence=conf, cues=cues)


# ---- 進捗のトースト ------------------------------------------------------------

_YELLOW = (255, 255, 0)
_PINK = (255, 136, 255)
_PURPLE = (80, 0, 80)


def _longest_run(mask: _B) -> tuple[int, int] | None:
    """True が一番長く続く区間 [start, end)。"""
    best: tuple[int, int] | None = None
    start = -1
    for i, v in enumerate([*mask.tolist(), False]):
        if v and start < 0:
            start = i
        elif not v and start >= 0:
            if best is None or i - start > best[1] - best[0]:
                best = (start, i)
            start = -1
    return best


def _near(px: NDArray[np.int16], color: tuple[int, int, int], tol: int) -> _B:
    c = np.array(color, dtype=np.int16)
    return np.all(np.abs(px - c) <= tol, axis=2)


class Toast:
    """右上のトースト。「地が決まった色の横長の箱」と「その中の上半分にある題字の色」を探す。

    箱の高さからGUIの大きさも分かる(32ピクセル x GUIの倍率)。種類ごとに地と題字の色を変えて使う。
    """

    scene: str
    background: int
    titles: dict[str, tuple[int, int, int]]
    """題字の色 → data.category。"""
    threshold = 0.6
    auto_read = False
    notify = True

    def __init__(self, *, min_fill: float = 0.45, min_title_px: int = 6) -> None:
        self.min_fill = min_fill
        self.min_title_px = min_title_px

    def detect(self, image: Image) -> Detection:
        h0, w0 = image.shape[:2]
        x_off = w0 // 2
        region = image[: max(1, int(h0 * 0.3)), x_off:].astype(np.int16)
        c = self.background
        bg = _near(region, (c, c, c), 4)
        none = Detection(scene=self.scene, confidence=0.0, cues={"bg_px": float(bg.sum())})
        if bg.sum() < 50:
            return none
        rows = _longest_run(bg.sum(axis=1) >= 3)
        cols = _longest_run(bg.sum(axis=0) >= 3)
        if rows is None or cols is None:
            return none
        (y0, y1), (x0, x1) = rows, cols
        bh, bw = y1 - y0, x1 - x0
        if bh < 12 or bw < 2 * bh:
            return Detection(
                scene=self.scene, confidence=0.0, cues={"box_h": float(bh), "box_w": float(bw)}
            )
        box = region[y0:y1, x0:x1]
        fill = float(bg[y0:y1, x0:x1].mean())
        upper = box[: max(1, bh // 2)]
        counts = {cat: int(_near(upper, color, 40).sum()) for cat, color in self.titles.items()}
        title_px = sum(counts.values())
        cues: dict[str, float] = {
            "fill": fill,
            "title_px": float(title_px),
            "aspect": bw / bh,
            "box_h": float(bh),
        }
        if fill < self.min_fill or title_px < self.min_title_px:
            conf = 0.5 * min(_clip01(fill / self.min_fill), _clip01(title_px / self.min_title_px))
            return Detection(scene=self.scene, confidence=conf, cues=cues)
        conf = 0.6 + 0.4 * min(
            _clip01((fill - self.min_fill) / 0.25),
            _clip01(title_px / (self.min_title_px * 5)),
        )
        data: dict[str, Any] = {
            "category": max(counts, key=lambda k: counts[k]),
            # 地の箱は外周と縁の分だけ32より少し低い
            "gui_scale": max(1, round(bh / 28)),
        }
        return Detection(
            scene=self.scene,
            confidence=conf,
            data=data,
            roi=(x_off + x0, y0, bw, bh),
            cues=cues,
        )


class AdvancementToast(Toast):
    """進捗のトースト。地 (33,33,33)、題字は黄(進捗・目標)か桃(挑戦)。"""

    scene = ADVANCEMENT
    background = 33
    titles = {"advancement": _YELLOW, "challenge": _PINK}  # noqa: RUF012
    auto_read = False  # よく見える目をつないだら True にして、進捗の名前を読ませる


class RecipeToast(Toast):
    """新レシピ解禁のトースト。地 (222,222,222)、題字は紫。

    レシピはよく解禁されるので、状態ストアに数えるだけで頭には知らせない。
    """

    scene = RECIPE
    background = 222
    titles = {"recipe": _PURPLE}  # noqa: RUF012
    notify = False


def detectors() -> list[Detector]:
    return [DeathScreen(), AdvancementToast(), RecipeToast()]
