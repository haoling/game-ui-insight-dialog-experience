"""WAV をこのPCのスピーカーで鳴らす。追加の部品は使わない。

Windows は標準の winsound、mac は afplay、Linux は paplay / aplay / ffplay のどれか。
鳴らしている途中で止められる(プレイヤーが話し始めたとき)。
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import os
import shutil
import sys
import tempfile
import wave
from pathlib import Path
from typing import Protocol


class Player(Protocol):
    async def play(self, wav: bytes) -> None:
        """鳴らし終わるまで待つ。cancel されたらすぐ止める。"""
        ...


def wav_seconds(wav: bytes) -> float:
    with wave.open(io.BytesIO(wav)) as w:
        rate = w.getframerate()
        return w.getnframes() / rate if rate else 0.0


def _temp_wav(wav: bytes) -> Path:
    fd, name = tempfile.mkstemp(prefix="guide-mouth-", suffix=".wav")
    with os.fdopen(fd, "wb") as f:
        f.write(wav)
    return Path(name)


class WinsoundPlayer:
    """Windows の winsound。ファイルを裏で鳴らし、長さぶん待つ。止めるときは空で鳴らし直す。"""

    async def play(self, wav: bytes) -> None:
        if sys.platform != "win32":
            raise RuntimeError("winsound は Windows にしかありません")
        import winsound

        path = _temp_wav(wav)
        try:
            flags = winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
            winsound.PlaySound(str(path), flags)
            try:
                await asyncio.sleep(wav_seconds(wav) + 0.05)
            finally:
                winsound.PlaySound(None, 0)  # 止める(鳴り終わっていれば何もしない)
        finally:
            with contextlib.suppress(OSError):
                path.unlink()


class CommandPlayer:
    """afplay / paplay / aplay / ffplay にファイルを渡して鳴らす。止めるときはプロセスを止める。"""

    def __init__(self, command: list[str]) -> None:
        self.command = command

    async def play(self, wav: bytes) -> None:
        path = _temp_wav(wav)
        try:
            proc = await asyncio.create_subprocess_exec(
                *self.command,
                str(path),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                await proc.wait()
            finally:
                if proc.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        proc.kill()
                    await proc.wait()
        finally:
            with contextlib.suppress(OSError):
                path.unlink()


class SilentPlayer:
    """鳴らさず、声の長さだけ待つ(スピーカーの無い所での試し用)。"""

    async def play(self, wav: bytes) -> None:
        await asyncio.sleep(wav_seconds(wav))


_COMMANDS: tuple[list[str], ...] = (
    ["afplay"],
    ["paplay"],
    ["aplay", "-q"],
    ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet"],
)


def default_player() -> Player | None:
    """このPCで使えるもの。無ければ None。"""
    if sys.platform == "win32":
        return WinsoundPlayer()
    for cmd in _COMMANDS:
        if shutil.which(cmd[0]):
            return CommandPlayer(cmd)
    return None
