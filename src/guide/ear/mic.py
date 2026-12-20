"""マイクの音を取る(sounddevice。extra "ear" で入る)。

16kHz・16bit・モノラルの PCM を少しずつ(既定 50ms ごと)渡す。マイクが 16kHz で開けなければ、
マイクの周波数で開いて 16kHz に直す。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

log = logging.getLogger("guide.ear")

RATE = 16000
BLOCK_SEC = 0.05


def resample(pcm: bytes, src: int, dst: int) -> bytes:
    """PCM 16bit モノラルの周波数を直線補間で変える(声の聞き取りには十分)。"""
    import numpy as np

    if src == dst or not pcm:
        return pcm
    x = np.frombuffer(pcm[: len(pcm) - len(pcm) % 2], dtype="<i2").astype(np.float32)
    n = max(1, round(len(x) * dst / src))
    t = np.linspace(0, len(x) - 1, n, dtype=np.float32)
    y = np.interp(t, np.arange(len(x), dtype=np.float32), x)
    return np.clip(np.round(y), -32768, 32767).astype("<i2").tobytes()


def level(pcm: bytes) -> float:
    """音の大きさ(0〜1、RMS)。マイクの確かめ用。"""
    import numpy as np

    if len(pcm) < 2:
        return 0.0
    x = np.frombuffer(pcm[: len(pcm) - len(pcm) % 2], dtype="<i2").astype(np.float32) / 32768.0
    return float(np.sqrt(np.mean(x * x)))


def list_devices() -> list[tuple[int, str, bool]]:
    """(番号, 名前, 既定か) の並び。入力できるものだけ。"""
    import sounddevice as sd  # pyright: ignore[reportMissingImports]

    default = sd.default.device[0]  # pyright: ignore[reportUnknownMemberType]
    out: list[tuple[int, str, bool]] = []
    for i, d in enumerate(sd.query_devices()):  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType, reportUnknownVariableType]
        dev: dict[str, Any] = d  # pyright: ignore[reportUnknownVariableType]
        if int(dev.get("max_input_channels", 0)) > 0:
            out.append((i, str(dev.get("name", "")), i == default))
    return out


def _device(name: str | None) -> int | str | None:
    if not name:
        return None
    return int(name) if name.isdigit() else name


class Microphone:
    """開いているあいだ、on_chunk(PCM 16kHz) をイベントループで呼び続ける。"""

    def __init__(self, on_chunk: Callable[[bytes], None], device: str | None = None) -> None:
        self.on_chunk = on_chunk
        self.device = _device(device)
        self._stream: Any = None

    def open(self, loop: asyncio.AbstractEventLoop) -> None:
        import sounddevice as sd  # pyright: ignore[reportMissingImports]

        def opener(rate: int) -> Any:
            def callback(indata: Any, frames: int, time: Any, status: Any) -> None:
                data = bytes(indata)
                if rate != RATE:
                    data = resample(data, rate, RATE)
                loop.call_soon_threadsafe(self.on_chunk, data)

            stream = sd.RawInputStream(  # pyright: ignore[reportUnknownMemberType]
                samplerate=rate,
                blocksize=round(rate * BLOCK_SEC),
                channels=1,
                dtype="int16",
                device=self.device,
                callback=callback,
            )
            stream.start()  # pyright: ignore[reportUnknownMemberType]
            return stream

        try:
            self._stream = opener(RATE)
        except Exception as e:
            info: Any = sd.query_devices(self.device, "input")  # pyright: ignore[reportUnknownMemberType]
            rate = int(info["default_samplerate"])
            log.info("マイクを %dHz で開けなかったので %dHz で開きます(%r)", RATE, rate, e)
            self._stream = opener(rate)

    def close(self) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None
