"""目から神経のハブ(WS)へ封筒を送る部分。ログの目と画面の目で共通。

神経が落ちていても待ってつなぎ直す。送りかけて切れた封筒は、つなぎ直したら最初に送る。
神経から目への封筒(撮ってよいかの返事など)は ``on_message`` に渡す。
"""

from __future__ import annotations

import asyncio
import logging
import re
import socket
from collections.abc import Callable

from pydantic import ValidationError
from websockets.asyncio.client import ClientConnection, connect

from guide.protocol import Envelope

log = logging.getLogger("guide.eye.link")


def source_for(component: str) -> str:
    """封筒の source(``component@ホスト名``)。"""
    host = re.sub(r"[^A-Za-z0-9_.-]", "-", socket.gethostname()) or "gamepc"
    return f"{component}@{host}"


def auth_headers(token: str | None) -> dict[str, str]:
    """神経の合言葉を付けるヘッダ(合言葉が無ければ空)。"""
    return {"Authorization": f"Bearer {token}"} if token else {}


def put_dropping_oldest(queue: asyncio.Queue[Envelope], env: Envelope) -> None:
    """キューが一杯なら古いものから捨てて入れる。"""
    if queue.full():
        queue.get_nowait()
        queue.task_done()
        log.warning("queue full; dropped the oldest event")
    queue.put_nowait(env)


async def send_forever(
    url: str,
    component: str,
    queue: asyncio.Queue[Envelope],
    *,
    on_message: Callable[[Envelope], None] | None = None,
    on_connect: Callable[[], None] | None = None,
    hello: Callable[[], Envelope] | None = None,
    token: str | None = None,
) -> None:
    """hello を渡すと、つなぐたびに最初にその封筒(plugin.hello)を送って名乗る。

    token は神経の合言葉(GUIDE_TOKEN)。``Authorization: Bearer`` で渡す。
    """
    delay = 1.0
    first = True
    pending: Envelope | None = None  # 送りかけて切れたもの。つなぎ直したら最初に送る
    while True:
        try:
            async with connect(
                f"{url.rstrip('/')}/ws/{component}", additional_headers=auth_headers(token)
            ) as ws:
                log.info("connected to %s as %s", url, component)
                delay = 1.0
                if on_connect is not None and not first:
                    on_connect()  # つなぎ直した(初回はキューにあるものを送れば足りる)
                first = False
                if hello is not None:
                    await ws.send(hello().model_dump_json())
                reader = asyncio.create_task(_read(ws, on_message))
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


async def _read(ws: ClientConnection, on_message: Callable[[Envelope], None] | None) -> None:
    async for msg in ws:
        try:
            env = Envelope.model_validate_json(msg)
        except ValidationError:
            log.info("from hub: %s", str(msg)[:300])  # エラー通知など
            continue
        if on_message is not None:
            on_message(env)
