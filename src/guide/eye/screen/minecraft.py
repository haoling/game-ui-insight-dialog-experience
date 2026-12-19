"""Minecraft の画面の検出器(死亡画面と進捗のトースト)。

色や形の値は Minecraft 1.21.1 のクライアントの素材とコードから取った:

- 死亡画面(DeathScreen)は、ゲームの絵の上に縦のグラデーション
  ``fillGradient(0, 0, w, h, 0x60500000, 0xA0803030)`` を重ね、その上に白い題字
  (You Died! / 死んでしまった!)と、灰色のボタン2つ(幅200・高さ20、GUI座標)を描く
- トースト(進捗・レシピなど)は、右上から滑り込む 160x32 の箱。地は一色で塗られている

ゲームの言語やGUIの大きさに左右されないよう、文字は読まずに色と配置で決める。
何が書いてあるかは、``roi`` の切り抜きを頭(VLM)に見せて読ませる。死亡画面も死因の文を
切り抜いて渡す。
"""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray

from guide.eye.screen.frame import Image
from guide.eye.screen.scenes import Detection, Detector

DEATH = "minecraft.death"
TOAST = "minecraft.toast"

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
        # 題字・死因・点数のあたり(頭に見せて死因を読ませる)
        roi = None
        if ok:
            h0, w0 = image.shape[:2]
            roi = (int(w0 * 0.2), int(h0 * 0.05), int(w0 * 0.6), int(h0 * 0.4))
        return Detection(scene=self.scene, confidence=conf, cues=cues, roi=roi)


# ---- トースト ------------------------------------------------------------------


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


def _near(px: NDArray[np.int16], color: NDArray[np.int16], tol: int) -> _B:
    return np.all(np.abs(px - color) <= tol, axis=2)


class Toast:
    """右上のトースト(進捗・レシピ・チュートリアル・Modの通知など、種類は問わない)。

    何のトーストかは見分けない。「右端に貼りついた、一色で塗られた横長の箱があり、中に文字や絵が
    ある」ことだけを見て、箱の場所(``roi``)を返す。中身は切り抜きを頭(VLM)に見せて読ませる。

    バニラのトーストは 160x32(GUI座標)で、地は一色(進捗 33、レシピ 222 など)。
    Modのトーストも地が一色なら同じように拾える。
    """

    scene = TOAST
    threshold = 0.6
    auto_read = False
    notify = True

    def __init__(
        self,
        *,
        min_fill: float = 0.45,
        min_aspect: float = 3.0,
        max_aspect: float = 8.0,
        min_content: float = 0.02,
        candidates: int = 12,
    ) -> None:
        self.min_fill = min_fill
        self.min_aspect = min_aspect
        self.max_aspect = max_aspect
        self.min_content = min_content
        self.candidates = candidates

    def detect(self, image: Image) -> Detection:
        h0, w0 = image.shape[:2]
        x_off = w0 // 2
        region = image[: max(1, int(h0 * 0.3)), x_off:].astype(np.int16)
        rw = int(region.shape[1])
        # 地の色の候補: 右上の範囲でよく出る色(一色で塗られた箱なら上位に来る)。
        # 撮り方で少し揺れても同じ色とみなすよう、各色を上位5bitで数え、桶の平均色を使う
        # トーストは右端に貼りつくので、色を数えるのは右の端の帯だけでよい
        flat = region[:, -max(8, rw // 4) :].reshape(-1, 3)
        q = flat >> 3
        key = (q[:, 0].astype(np.int32) << 10) | (q[:, 1].astype(np.int32) << 5) | q[:, 2]
        counts = np.bincount(key, minlength=1 << 15)
        best: Detection = Detection(scene=self.scene, confidence=0.0)
        for k in np.argsort(-counts)[: self.candidates].tolist():
            if int(counts[k]) < 100:
                break
            color = np.round(flat[key == k].mean(axis=0)).astype(np.int16)
            det = self._box(region, color, x_off, rw)
            if det is not None and det.confidence > best.confidence:
                best = det
        return best

    def _box(
        self, region: NDArray[np.int16], color: NDArray[np.int16], x_off: int, rw: int
    ) -> Detection | None:
        bg = _near(region, color, 6)
        rows = _longest_run(bg.sum(axis=1) >= 3)
        if rows is None:
            return None
        y0, y1 = rows
        cols = _longest_run(bg[y0:y1].sum(axis=0) >= max(2, (y1 - y0) // 3))
        if cols is None:
            return None
        x0, x1 = cols
        bh, bw = y1 - y0, x1 - x0
        if bh < 12 or x0 == 0:
            return None  # 小さすぎる。範囲の左端まで続くのは空や地形
        aspect = bw / bh
        right_gap = rw - x1
        box = region[y0:y1, x0:x1]
        fill = float(bg[y0:y1, x0:x1].mean())
        content = float((np.abs(box - color).sum(axis=2) > 90).mean())
        # 箱の外: 左と下は地の色ではない(縁で区切られている)。雪原のように地と似た色が
        # 隣にあっても通るよう、半分までは許す
        left = float(bg[y0:y1, max(0, x0 - 3) : x0].mean())
        below = float(bg[y1 : y1 + 3, x0:x1].mean()) if y1 < region.shape[0] else 0.0
        cues = {
            "fill": fill,
            "aspect": aspect,
            "content": content,
            "right_gap": float(right_gap),
            "edge": max(left, below),
            "box_h": float(bh),
        }
        ok = (
            self.min_aspect <= aspect <= self.max_aspect
            and right_gap <= max(8, bh // 3)
            and fill >= self.min_fill
            and content >= self.min_content
            and left < 0.5
            and below < 0.5
        )
        if not ok:
            return Detection(scene=self.scene, confidence=0.3 * min(1.0, fill), cues=cues)
        conf = 0.6 + 0.4 * min(
            _clip01((fill - self.min_fill) / 0.3), _clip01(content / (self.min_content * 4))
        )
        r, g, b = (int(v) for v in color.tolist())
        return Detection(
            scene=self.scene,
            confidence=conf,
            data={"background": [r, g, b], "gui_scale": max(1, round(bh / 28))},
            roi=(x_off + x0, y0, bw, bh),
            cues=cues,
        )


def detectors() -> list[Detector]:
    return [DeathScreen(), Toast()]
