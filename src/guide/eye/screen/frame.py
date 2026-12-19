"""フレームとリングバッファ。"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime

import numpy as np
from numpy.typing import NDArray

Image = NDArray[np.uint8]
"""高さx幅x3(RGB)の画像。"""


@dataclass(frozen=True)
class Frame:
    seq: int
    ts: datetime
    image: Image

    @property
    def height(self) -> int:
        return int(self.image.shape[0])

    @property
    def width(self) -> int:
        return int(self.image.shape[1])


class RingBuffer:
    """直近のフレームを ``size`` 枚だけ持つ。古いものから捨てる。

    フルHDのRGBは1枚約6MBなので、既定は12枚(約75MB)にしている。
    """

    def __init__(self, host: str, size: int = 12) -> None:
        self.host = host
        self.size = max(1, size)
        self._frames: OrderedDict[int, Frame] = OrderedDict()
        self._next = 1

    def add(self, ts: datetime, image: Image) -> Frame:
        frame = Frame(seq=self._next, ts=ts, image=image)
        self._next += 1
        self._frames[frame.seq] = frame
        while len(self._frames) > self.size:
            self._frames.popitem(last=False)
        return frame

    def ref(self, frame: Frame) -> str:
        return f"{self.host}:ring:{frame.seq}"

    def get(self, ref: str) -> Frame | None:
        host, _, seq = ref.rpartition(":ring:")
        if host != self.host or not seq.isdigit():
            return None
        return self._frames.get(int(seq))

    def __len__(self) -> int:
        return len(self._frames)
