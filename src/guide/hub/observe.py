"""ダッシュボード向けの観測口。ハブのタップを、接続ごとの有限キューにつなぐ。"""

from __future__ import annotations

import asyncio

from guide.hub.core import Hub, TapEvent


class ObserverQueue:
    """溢れたら古いものから捨てるキュー。ダッシュボードが遅くても神経を止めない。"""

    def __init__(self, maxsize: int = 1000) -> None:
        self._q: asyncio.Queue[TapEvent] = asyncio.Queue(maxsize=maxsize)
        self.dropped = 0

    def put(self, ev: TapEvent) -> None:
        while True:
            try:
                self._q.put_nowait(ev)
                return
            except asyncio.QueueFull:
                self._q.get_nowait()
                self.dropped += 1

    async def get(self) -> TapEvent:
        return await self._q.get()


def snapshot(hub: Hub) -> TapEvent:
    return {
        "kind": "snapshot",
        "components": sorted(hub.components),
        "plugins": [p.to_json() for p in hub.plugins.all()],
    }
