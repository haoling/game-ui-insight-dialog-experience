"""フレームの差分。観察係に送るかどうかの目安にする(何が変わったかは判断しない)。

画面を 16x9 のマスに分け、マスごとの平均の明るさの差を見る。全体の平均でなく
「一番変わったマス」で判定するので、右上に小さく出るトーストのような変化も拾える。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from guide.eye.screen.frame import Image

GRID_W = 16
GRID_H = 9


@dataclass(frozen=True)
class Change:
    score: float
    """一番変わったマスの差(0〜1)。"""
    roi: tuple[float, float, float, float] | None
    """変わったマスを囲む範囲(x, y, w, h。画面に対する割合)。"""

    @property
    def changed(self) -> bool:
        return self.roi is not None


def _cells(image: Image) -> NDArray[np.float32]:
    h, w = image.shape[:2]
    step = max(1, min(h // (GRID_H * 8), w // (GRID_W * 8)))
    small = image[::step, ::step].astype(np.float32).mean(axis=2)
    sh, sw = small.shape
    ys = [i * sh // GRID_H for i in range(GRID_H + 1)]
    xs = [j * sw // GRID_W for j in range(GRID_W + 1)]
    out = np.zeros((GRID_H, GRID_W), dtype=np.float32)
    for i in range(GRID_H):
        for j in range(GRID_W):
            out[i, j] = small[ys[i] : ys[i + 1], xs[j] : xs[j + 1]].mean() / 255.0
    return out


class FrameDiff:
    def __init__(self, threshold: float = 0.02) -> None:
        self.threshold = threshold
        self._prev: NDArray[np.float32] | None = None
        self._shape: tuple[int, ...] | None = None

    def reset(self) -> None:
        self._prev = None
        self._shape = None

    def update(self, image: Image) -> Change:
        """前の画像と比べ、この画像を次の比べる相手にする。"""
        change = self.against(image)
        self.accept(image)
        return change

    def accept(self, image: Image) -> None:
        """比べる相手をこの画像にする(送ったフレームだけを相手にすれば、ゆっくりした変化もたまる)。"""
        self._prev = _cells(image)
        self._shape = image.shape

    def against(self, image: Image) -> Change:
        """比べる相手を変えずに比べる。"""
        cells = _cells(image)
        prev = self._prev
        if prev is None or self._shape != image.shape:
            return Change(score=1.0, roi=(0.0, 0.0, 1.0, 1.0))
        d = np.abs(cells - prev)
        score = float(d.max())
        hit = np.argwhere(d >= self.threshold)
        if hit.size == 0:
            return Change(score=score, roi=None)
        (y0, x0), (y1, x1) = hit.min(axis=0), hit.max(axis=0)
        return Change(
            score=score,
            roi=(
                x0 / GRID_W,
                y0 / GRID_H,
                (x1 - x0 + 1) / GRID_W,
                (y1 - y0 + 1) / GRID_H,
            ),
        )
