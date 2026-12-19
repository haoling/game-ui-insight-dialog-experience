# pyright: basic
"""Windows の一番手前のウィンドウを調べる(ctypes で user32 / kernel32 を呼ぶ)。

Windows でだけ import する。

ウィンドウの名前やクラスで探さないので、どのゲームでも、別のクライアントやランチャーでも同じに扱える。
画素は読まない。タイトル・プロセス名・中身(枠を除く)の画面上の位置だけ。
"""

from __future__ import annotations

import contextlib
import ctypes
from ctypes import wintypes
from pathlib import PureWindowsPath
from typing import Any

from guide.eye.screen.capture import ForegroundWindow

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class Win32Foreground:
    def __init__(self) -> None:
        windll: Any = getattr(ctypes, "windll")  # noqa: B009 (Windowsにしかない)
        self._user32: Any = windll.user32
        self._kernel32: Any = windll.kernel32
        self._user32.GetForegroundWindow.restype = wintypes.HWND
        self._kernel32.OpenProcess.restype = wintypes.HANDLE
        # 拡大率(125%など)でも本物の画素で座標を取る
        with contextlib.suppress(Exception):
            windll.shcore.SetProcessDpiAwareness(2)
        self._process_names: dict[int, str] = {}

    def _title(self, hwnd: int) -> str:
        n = int(self._user32.GetWindowTextLengthW(hwnd))
        buf = ctypes.create_unicode_buffer(n + 1)
        self._user32.GetWindowTextW(hwnd, buf, n + 1)
        return str(buf.value)

    def _process(self, hwnd: int) -> str:
        pid = wintypes.DWORD()
        self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in self._process_names:
            return self._process_names[pid.value]
        name = ""
        h = self._kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if h:
            try:
                size = wintypes.DWORD(1024)
                buf = ctypes.create_unicode_buffer(size.value)
                if self._kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                    name = PureWindowsPath(buf.value).name
            finally:
                self._kernel32.CloseHandle(h)
        if len(self._process_names) > 256:
            self._process_names.clear()
        self._process_names[pid.value] = name
        return name

    def foreground(self) -> ForegroundWindow | None:
        u = self._user32
        hwnd = u.GetForegroundWindow()
        if not hwnd:
            return None
        rect = wintypes.RECT()
        u.GetClientRect(hwnd, ctypes.byref(rect))
        origin = wintypes.POINT(0, 0)
        u.ClientToScreen(hwnd, ctypes.byref(origin))
        return ForegroundWindow(
            handle=int(hwnd),
            title=self._title(hwnd),
            process=self._process(hwnd),
            left=int(origin.x),
            top=int(origin.y),
            width=int(rect.right - rect.left),
            height=int(rect.bottom - rect.top),
            minimized=bool(u.IsIconic(hwnd)),
        )
