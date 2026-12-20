"""押して話しているあいだの音(クリップ)をためる。

音は封筒に入れない(JSONLの記録が膨らむ)。耳はハブのWSにバイナリで送り、ハブがここにためる。
ptt.down で始めて ptt.up で閉じ、セッションが ptt.down の id で受け取る。
"""

from __future__ import annotations

import io
import time
import wave
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, cast

DEFAULT_RATE = 16000
"""耳が送る音の既定のサンプリング周波数(Hz)。PCM 16bit リトルエンディアン、モノラル。"""
MAX_CLIP_SEC = 60.0
"""1回に押して話せる長さ。これより長い分は捨てる(押しっぱなしの事故でメモリを食わない)。"""
KEEP_DONE = 8
"""聞き取りに回す前のクリップをいくつ覚えておくか。"""


@dataclass
class Clip:
    down_id: str
    """始めた ptt.down の封筒の id。"""
    component: str
    session_id: str
    rate: int = DEFAULT_RATE
    data: bytearray = field(default_factory=bytearray)
    started: float = 0.0
    dropped: int = 0
    """長すぎて捨てたバイト数。"""

    @property
    def seconds(self) -> float:
        return len(self.data) / 2 / self.rate if self.rate > 0 else 0.0

    def wav(self) -> bytes:
        return pcm16_to_wav(bytes(self.data), self.rate)


def pcm16_to_wav(pcm: bytes, rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm[: len(pcm) - len(pcm) % 2])
    return buf.getvalue()


def audio_format(payload: dict[str, Any]) -> int | None:
    """ptt.down の payload に音の形(``{"audio": {"rate": 16000}}``)があれば、その周波数。

    無ければ None(ダッシュボードの文字入力など、音を送らない ptt)。
    """
    a = payload.get("audio")
    if a is True:
        return DEFAULT_RATE
    if not isinstance(a, dict):
        return None
    rate = cast(dict[str, Any], a).get("rate", DEFAULT_RATE)
    try:
        r = int(rate)
    except (TypeError, ValueError):
        return None
    return r if 8000 <= r <= 48000 else None


class ClipStore:
    """耳ごとの録音中のクリップと、聞き取り待ちのクリップ。"""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self._open: dict[str, Clip] = {}
        self._done: OrderedDict[str, Clip] = OrderedDict()

    def start(self, component: str, down_id: str, session_id: str, rate: int) -> None:
        self._open[component] = Clip(
            down_id=down_id,
            component=component,
            session_id=session_id,
            rate=rate,
            started=self.clock(),
        )

    def feed(self, component: str, data: bytes) -> bool:
        """録音中の耳から届いた音を足す。録音中でなければ捨てて False。"""
        clip = self._open.get(component)
        if clip is None:
            return False
        room = int(MAX_CLIP_SEC * clip.rate * 2) - len(clip.data)
        if room <= 0:
            clip.dropped += len(data)
            return True
        clip.data += data[:room]
        clip.dropped += max(0, len(data) - room)
        return True

    def stop(self, component: str) -> Clip | None:
        clip = self._open.pop(component, None)
        if clip is None:
            return None
        self._done[clip.down_id] = clip
        while len(self._done) > KEEP_DONE:
            self._done.popitem(last=False)
        return clip

    def recording(self, component: str) -> bool:
        return component in self._open

    def take(self, down_id: str) -> Clip | None:
        """ptt.down の id で、閉じたクリップを受け取る(1回だけ)。

        まだ閉じていない(ptt.up の前に切れた等)ものも、そこまでの音で受け取る。
        """
        clip = self._done.pop(down_id, None)
        if clip is not None:
            return clip
        for comp, c in list(self._open.items()):
            if c.down_id == down_id:
                del self._open[comp]
                return c
        return None

    def forget(self, component: str) -> None:
        """耳が切れた。録音中のものは閉じる(ptt.up が来ないので、そこまでで聞き取る)。"""
        self.stop(component)
