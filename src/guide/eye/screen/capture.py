"""画面のキャプチャ。

- ``WindowCapture``: ゲームのウィンドウの中身だけを撮る(Windows)。ゲームが手前に無いときは撮らない
- ``MssCapture``: 本物の画面(mss。Windows / macOS / Linux)。モニター全体か、その一部を撮る
- ``ImageFiles``: フォルダの画像を名前順に1枚ずつ返す(録画の再生とテスト用)

Minecraft を排他フルスクリーンにすると、Windows では真っ黒に撮れることがある。
ウィンドウか、ボーダーレス(ビデオ設定のフルスクリーンをオフにして最大化)で遊ぶ。
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import numpy as np
from PIL import Image as PILImage

from guide.eye.screen.frame import Image

log = logging.getLogger("guide.eye.screen")

IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".webp"})

NOTHING: Image = np.zeros((0, 0, 3), dtype=np.uint8)
"""今は見るものが無い(ゲームが手前に無い、撮るのに失敗した)。終わりではないので次も撮る。"""


class Capture(Protocol):
    def grab(self) -> Image | None:
        """1枚撮る。もう無ければ None(ファイルの再生の終わり)。今は見るものが無ければ NOTHING。"""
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
        try:
            shot: Any = self._sct.grab(self.area)
        except Exception as e:  # BitBlt のタイムアウトなど。落ちずに次の回へ
            log.warning("capture failed: %r", e)
            return NOTHING
        bgra = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)
        return np.ascontiguousarray(bgra[:, :, 2::-1])

    def close(self) -> None:
        self._sct.close()


# ---- ゲームのウィンドウだけを撮る(Windows) ------------------------------------

MINECRAFT_WINDOW_CLASS = "GLFW30"
"""Minecraft(Java版)のウィンドウのクラス名。ブラウザの「Minecraft 管理…」などと区別する。"""


@dataclass(frozen=True)
class WindowInfo:
    handle: int
    title: str
    left: int
    top: int
    width: int
    height: int
    foreground: bool
    minimized: bool


class WindowFinder(Protocol):
    def find(self) -> WindowInfo | None: ...


class WindowCapture:
    """ゲームのウィンドウの中身だけを撮る。

    ほかのウィンドウ(ブラウザなど)を見間違えないよう、ゲームが一番手前にあるときだけ撮る。
    見つからない・最小化・裏にいる・撮るのに失敗したときは NOTHING を返して、次の回にまた試す。
    """

    def __init__(self, finder: WindowFinder, grabber: Callable[[dict[str, int]], Image]) -> None:
        self.finder = finder
        self._grab = grabber
        self.state = "starting"

    def _set(self, state: str, detail: str = "") -> None:
        if state != self.state:
            log.info("window: %s %s", state, detail)
            self.state = state

    def grab(self) -> Image:
        win = self.finder.find()
        if win is None:
            self._set("not found")
            return NOTHING
        if win.minimized or win.width < 64 or win.height < 64:
            self._set("minimized", win.title)
            return NOTHING
        if not win.foreground:
            self._set("in background", win.title)
            return NOTHING
        self._set("watching", f"{win.title} {win.width}x{win.height}")
        area = {"left": win.left, "top": win.top, "width": win.width, "height": win.height}
        try:
            return self._grab(area)
        except Exception as e:  # BitBlt のタイムアウトなど。落ちずに次の回へ
            log.warning("capture failed: %r", e)
            return NOTHING

    def close(self) -> None:
        pass


def mss_grabber() -> tuple[Callable[[dict[str, int]], Image], Callable[[], None]]:
    import mss

    sct: Any = mss.mss()

    def grab(area: dict[str, int]) -> Image:
        shot: Any = sct.grab(area)
        bgra = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)
        return np.ascontiguousarray(bgra[:, :, 2::-1])

    return grab, sct.close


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
