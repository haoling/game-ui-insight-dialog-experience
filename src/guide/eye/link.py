"""目から神経のハブ(WS)へ封筒を送る部分。ログの目と画面の目で共通。

神経が落ちていても待ってつなぎ直す。送りかけて切れた封筒は、つなぎ直したら最初に送る。
"""

from __future__ import annotations

import asyncio
import logging
import re
import socket

from websockets.asyncio.client import ClientConnection, connect

from guide.protocol import Envelope

log = logging.getLogger("guide.eye.link")


def source_for(component: str) -> str:
    """封筒の source(``component@ホスト名``)。"""
    host = re.sub(r"[^A-Za-z0-9_.-]", "-", socket.gethostname()) or "gamepc"
    return f"{component}@{host}"


def put_dropping_oldest(queue: asyncio.Queue[Envelope], env: Envelope) -> None:
    """キューが一杯なら古いものから捨てて入れる。"""
    if queue.full():
        queue.get_nowait()
        queue.task_done()
        log.warning("queue full; dropped the oldest event")
    queue.put_nowait(env)


async def send_forever(url: str, component: str, queue: asyncio.Queue[Envelope]) -> None:
    delay = 1.0
    pending: Envelope | None = None  # 送りかけて切れたもの。つなぎ直したら最初に送る
    while True:
        try:
            async with connect(f"{url.rstrip('/')}/ws/{component}") as ws:
                log.info("connected to %s as %s", url, component)
                delay = 1.0
                reader = asyncio.create_task(_drain(ws))
                try:
                    while True:
                        if pending is None:
                            pending = await queue.get()
                        await ws.send(pending.model_dump_json())
                        pending = None
                        queue.task_done()
                finally:
                    reader.cancel()
        except asyncio.CancelledError:
            raise
        except Exception as e:  # つながらない・切れた
            log.warning("hub unavailable (%r); retry in %.0fs", e, delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30.0)


async def _drain(ws: ClientConnection) -> None:
    # 神経から目への命令はまだ無い。エラー通知だけログに出す
    async for msg in ws:
        log.info("from hub: %s", msg)
