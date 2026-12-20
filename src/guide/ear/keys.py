"""押して話すキー(PTT)。

Windows ではゲームが手前にあっても分かるよう、キーの今の状態(GetAsyncKeyState)を見る。
キーを横取りしないので、同じキーはゲームにもそのまま届く(ゲームで使っていないキーを選ぶ)。
ほかのOSでは、この窓で Enter を押すたびに話す/やめるを切り替える(試し用)。
"""

from __future__ import annotations

import asyncio
import sys
import threading
from collections.abc import Callable
from typing import Any, cast

ENTER = "enter"
"""Windows 以外の既定。窓で Enter を押すたびに切り替える。"""
DEFAULT_KEY = "rctrl" if sys.platform == "win32" else ENTER
POLL_SEC = 0.015

_NAMED: dict[str, int] = {
    "mouse3": 0x04,
    "mouse4": 0x05,
    "mouse5": 0x06,
    "backspace": 0x08,
    "tab": 0x09,
    "shift": 0x10,
    "ctrl": 0x11,
    "alt": 0x12,
    "pause": 0x13,
    "capslock": 0x14,
    "space": 0x20,
    "insert": 0x2D,
    "delete": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "lshift": 0xA0,
    "rshift": 0xA1,
    "lctrl": 0xA2,
    "rctrl": 0xA3,
    "lalt": 0xA4,
    "ralt": 0xA5,
    "scrolllock": 0x91,
    "numlock": 0x90,
    "backquote": 0xC0,
    "muhenkan": 0x1D,
    "henkan": 0x1C,
}
for _i in range(1, 25):
    _NAMED[f"f{_i}"] = 0x6F + _i
for _i in range(10):
    _NAMED[str(_i)] = 0x30 + _i
    _NAMED[f"num{_i}"] = 0x60 + _i
for _c in "abcdefghijklmnopqrstuvwxyz":
    _NAMED[_c] = ord(_c.upper())

KEY_NAMES: tuple[str, ...] = tuple(_NAMED)


class KeyNameError(ValueError):
    pass


def parse_key(text: str) -> tuple[int, ...]:
    """``rctrl`` や ``ctrl+f9``、``mouse4`` を仮想キーコードの組にする。"""
    parts = [p.strip().lower() for p in text.split("+") if p.strip()]
    if not parts:
        raise KeyNameError("キーが空です")
    codes: list[int] = []
    for p in parts:
        if p not in _NAMED:
            raise KeyNameError(
                f"知らないキーです: {p}(使える名前: rctrl, mouse4, f9, ctrl+f9 など)"
            )
        codes.append(_NAMED[p])
    return tuple(codes)


class WindowsKey:
    """キーの組がすべて押されているか。"""

    def __init__(self, codes: tuple[int, ...]) -> None:
        import ctypes

        self.codes = codes
        windll: Any = getattr(ctypes, "windll")  # noqa: B009  # Windows にしか無い
        self._get = cast(Callable[[int], int], windll.user32.GetAsyncKeyState)

    def pressed(self) -> bool:
        return all(self._get(c) & 0x8000 for c in self.codes)


async def watch_key(
    pressed: Callable[[], bool], on_change: Callable[[bool], None], poll: float = POLL_SEC
) -> None:
    """押した・離したときに on_change(True/False) を呼び続ける。"""
    was = False
    while True:
        now = pressed()
        if now != was:
            was = now
            on_change(now)
        await asyncio.sleep(poll)


async def watch_enter(on_change: Callable[[bool], None]) -> None:
    """Enter を押すたびに話す/やめるを切り替える(Windows 以外の試し用)。"""
    loop = asyncio.get_running_loop()
    lines: asyncio.Queue[str] = asyncio.Queue()

    def read() -> None:
        for line in sys.stdin:
            loop.call_soon_threadsafe(lines.put_nowait, line)

    threading.Thread(target=read, daemon=True).start()
    talking = False
    while True:
        await lines.get()
        talking = not talking
        on_change(talking)
