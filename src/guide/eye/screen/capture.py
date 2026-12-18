"""画面のキャプチャ。

- ``MssCapture``: 本物の画面(mss。Windows / macOS / Linux)。モニター全体か、その一部を撮る
- ``ImageFiles``: フォルダの画像を名前順に1枚ずつ返す(録画の再生とテスト用)

Minecraft を排他フルスクリーンにすると、Windows では真っ黒に撮れることがある。
ウィンドウか、ボーダーレス(ビデオ設定のフルスクリーンをオフにして最大化)で遊ぶ。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any, Protocol

import numpy as np
from PIL import Image as PILImage

from guide.eye.screen.frame import Image

IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".webp"})


class Capture(Protocol):
    def grab(self) -> Image | None:
        """1枚撮る。もう無ければ None(ファイルの再生の終わり)。"""
        ...

    def close(self) -> None: ...


def load_image(path: str | Path) -> Image:
    with PILImage.open(path) as im:
        return np.asarray(im.convert("RGB"), dtype=np.uint8)


class MssCapture:
    def __init__(self, monitor: int = 1, region: tuple[int, int, int, int] | None = None) -> None:
        import mss  # ゲームPCでだけ要る

        self._sct: Any = mss.mss()
        monitors: list[dict[str, int]] = self._sct.monitors
        if not 0 <= monitor < len(monitors):
            raise ValueError(f"monitor {monitor} not found (have 0..{len(monitors) - 1})")
        mon = monitors[monitor]
        if region is not None:
            x, y, w, h = region
            self.area = {"left": mon["left"] + x, "top": mon["top"] + y, "width": w, "height": h}
        else:
            self.area = {k: mon[k] for k in ("left", "top", "width", "height")}

    def grab(self) -> Image:
        shot: Any = self._sct.grab(self.area)
        bgra = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)
        return np.ascontiguousarray(bgra[:, :, 2::-1])

    def close(self) -> None:
        self._sct.close()


def image_files(folder: str | Path) -> list[Path]:
    return sorted(
        p for p in Path(folder).iterdir() if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES
    )


class ImageFiles:
    def __init__(self, paths: list[Path]) -> None:
        self.paths = paths
        self._it: Iterator[Path] = iter(paths)
        self.current: Path | None = None

    def grab(self) -> Image | None:
        self.current = next(self._it, None)
        return None if self.current is None else load_image(self.current)

    def close(self) -> None:
        pass
