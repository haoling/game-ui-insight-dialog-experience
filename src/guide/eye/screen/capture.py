"""手前のウィンドウを見張り、撮ってよいと言われたウィンドウの中身だけを撮る。

- ``ForegroundWindow``: 一番手前にあるウィンドウの情報(タイトル・プロセス名・位置)。画素は含まない
- ``Watcher``: 手前のウィンドウを調べるもの。Windows では ``win32.Win32Foreground``
- ``mss_grabber``: 画面の指定した範囲だけを撮る(mss)

モニター全体は撮らない。ゲームを排他フルスクリーンにすると Windows では真っ黒に撮れることが
あるので、ウィンドウかボーダーレス(フルスクリーンをオフにして最大化)で遊ぶ。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import numpy as np
from PIL import Image as PILImage

from guide.eye.screen.frame import Image

IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".webp"})

Grabber = Callable[[dict[str, int]], Image]
"""画面の範囲(left, top, width, height)を撮る。"""


@dataclass(frozen=True)
class ForegroundWindow:
    handle: int
    title: str
    process: str
    """実行ファイル名(javaw.exe など)。分からなければ空。"""
    left: int
    top: int
    width: int
    height: int
    minimized: bool = False

    @property
    def key(self) -> str:
        """目が「同じウィンドウ」とみなす単位。タイトルが変われば(ブラウザのタブなど)別物。"""
        return f"{self.handle}|{self.process}|{self.title}"

    @property
    def area(self) -> dict[str, int]:
        return {"left": self.left, "top": self.top, "width": self.width, "height": self.height}

    @property
    def visible(self) -> bool:
        return not self.minimized and self.width >= 64 and self.height >= 64


class Watcher(Protocol):
    def foreground(self) -> ForegroundWindow | None:
        """一番手前のウィンドウ。分からなければ None。"""
        ...


class ScriptedWatcher:
    """決まった順にウィンドウを返す偽物(テストと、画像ファイルでの試運転用)。最後のものを返し続ける。"""

    def __init__(self, windows: Sequence[ForegroundWindow | None]) -> None:
        self._windows = list(windows)
        self.calls = 0

    def foreground(self) -> ForegroundWindow | None:
        i = min(self.calls, len(self._windows) - 1)
        self.calls += 1
        return self._windows[i] if self._windows else None


def load_image(path: str | Path) -> Image:
    with PILImage.open(path) as im:
        return np.asarray(im.convert("RGB"), dtype=np.uint8)


def image_files(folder: str | Path) -> list[Path]:
    return sorted(
        p for p in Path(folder).iterdir() if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES
    )


def mss_grabber() -> tuple[Grabber, Callable[[], None]]:
    import mss  # ゲームPCでだけ要る

    sct: Any = mss.mss()

    def grab(area: dict[str, int]) -> Image:
        shot: Any = sct.grab(area)
        bgra = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)
        return np.ascontiguousarray(bgra[:, :, 2::-1])

    return grab, sct.close
