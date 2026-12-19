# pyright: basic
"""Windows のウィンドウを探す(ctypes で user32 を呼ぶ)。Windows でだけ import する。"""

from __future__ import annotations

import contextlib
import ctypes
from ctypes import wintypes
from typing import Any

from guide.eye.screen.capture import MINECRAFT_WINDOW_CLASS, WindowInfo


class Win32WindowFinder:
    """タイトルの一部とクラス名でウィンドウを探し、中身(枠を除く)の画面上の位置を返す。"""

    def __init__(self, title: str = "Minecraft", window_class: str | None = MINECRAFT_WINDOW_CLASS):
        self.title = title.lower()
        self.window_class = window_class
        windll: Any = getattr(ctypes, "windll")  # noqa: B009 (Windowsにしかない)
        self._user32: Any = windll.user32
        self._user32.GetForegroundWindow.restype = wintypes.HWND
        # 拡大率(125%など)でも本物の画素で座標を取る
        with contextlib.suppress(Exception):
            windll.shcore.SetProcessDpiAwareness(2)
        self._handle: int | None = None

    def _text(self, fn: Any, hwnd: int, size: int = 512) -> str:
        buf = ctypes.create_unicode_buffer(size)
        fn(hwnd, buf, size)
        return str(buf.value)

    def _matches(self, hwnd: int) -> bool:
        u = self._user32
        if not u.IsWindowVisible(hwnd):
            return False
        if self.window_class and self._text(u.GetClassNameW, hwnd) != self.window_class:
            return False
        return self.title in self._text(u.GetWindowTextW, hwnd).lower()

    def _search(self) -> int | None:
        found: list[int] = []
        winfunctype: Any = getattr(ctypes, "WINFUNCTYPE")  # noqa: B009 (Windowsにしかない)
        proto: Any = winfunctype(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def cb(hwnd: int, _: int) -> bool:
            if self._matches(hwnd):
                found.append(hwnd)
                return False
            return True

        self._user32.EnumWindows(proto(cb), 0)
        return found[0] if found else None

    def find(self) -> WindowInfo | None:
        u = self._user32
        if self._handle is None or not u.IsWindow(self._handle) or not self._matches(self._handle):
            self._handle = self._search()
        hwnd = self._handle
        if hwnd is None:
            return None
        rect = wintypes.RECT()
        u.GetClientRect(hwnd, ctypes.byref(rect))
        origin = wintypes.POINT(0, 0)
        u.ClientToScreen(hwnd, ctypes.byref(origin))
        return WindowInfo(
            handle=int(hwnd),
            title=self._text(u.GetWindowTextW, hwnd),
            left=int(origin.x),
            top=int(origin.y),
            width=int(rect.right - rect.left),
            height=int(rect.bottom - rect.top),
            foreground=int(u.GetForegroundWindow() or 0) == int(hwnd),
            minimized=bool(u.IsIconic(hwnd)),
        )
