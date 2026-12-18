"""画面分類の共通部分: 検出器の型と、場面の出入りを決める見張り。

検出器は1枚のフレームを見て「この画面らしさ」を返すだけにする。何フレーム続いたら
入った・出たとみなすかは ``SceneTracker`` が決め、入った瞬間にだけ screen.classified を出す。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from guide.eye.screen.frame import Image


@dataclass(frozen=True)
class Detection:
    scene: str
    confidence: float
    """0〜1。``threshold`` 以上で「この画面」とみなす。"""
    data: dict[str, Any] = field(default_factory=dict[str, Any])
    roi: tuple[int, int, int, int] | None = None
    """画面の中の場所(x, y, w, h。ピクセル)。よく見える目に切り抜かせるときに使う。"""
    cues: dict[str, float] = field(default_factory=dict[str, float])
    """判定に使った手がかりの値(調整用に記録と --replay に出す)。"""


class Detector(Protocol):
    scene: str
    threshold: float
    auto_read: bool
    """分類されたら、よく見える目に自動で読ませるか(画面カタログの「動作」)。"""
    notify: bool
    """頭に知らせて、話すきっかけにするか。"""

    def detect(self, image: Image) -> Detection: ...


@dataclass
class _Track:
    active: bool = False
    hits: int = 0
    misses: int = 0
    best: Detection | None = None


class SceneTracker:
    """場面ごとに「入った」「出た」を決める。

    ``enter`` フレーム続けて閾値を超えたら入る、``exit`` フレーム続けて下回ったら出る。
    一瞬の誤検出で話し出さないためと、出ている間に何度も知らせないため。
    """

    def __init__(self, enter: int = 2, exit: int = 3) -> None:
        self.enter = max(1, enter)
        self.exit = max(1, exit)
        self._tracks: dict[str, _Track] = {}

    def active(self) -> list[str]:
        return [s for s, t in self._tracks.items() if t.active]

    def update(self, detections: list[tuple[Detection, bool]]) -> list[Detection]:
        """(検出結果, 閾値を超えたか) を受け取り、今回新しく入った場面を返す。"""
        entered: list[Detection] = []
        for det, hit in detections:
            t = self._tracks.setdefault(det.scene, _Track())
            if hit:
                t.misses = 0
                t.hits += 1
                if t.best is None or det.confidence > t.best.confidence:
                    t.best = det
                if not t.active and t.hits >= self.enter:
                    t.active = True
                    entered.append(t.best)
            else:
                t.hits = 0
                t.best = None
                if t.active:
                    t.misses += 1
                    if t.misses >= self.exit:
                        t.active = False
                        t.misses = 0
        return entered
