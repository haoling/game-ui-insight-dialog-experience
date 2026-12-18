"""Minecraft のログを見る目: ``guide-eye-minecraft``。

latest.log を追いかけて、分かる行を game.log イベントにして神経のハブ(WS)へ送る。
神経が落ちていても待ってつなぎ直す(つながるまでのイベントは最大 ``QUEUE_MAX`` 件ためる)。

設定(引数か環境変数):
- ``--log`` / GUIDE_MINECRAFT_LOG: latest.log の場所(既定は公式ランチャーの場所)。
  過去のログ(``2026-12-18-1.log.gz`` など)も渡せる。そのときは先頭から全部読んで終わる
- ``--hub`` / GUIDE_HUB_URL: 神経のWS(既定 ws://127.0.0.1:8765)
- ``--session`` / GUIDE_SESSION: session_id(既定 main)
- ``--from-start``: 今あるログも先頭から送る(既定は起動後に増えた分だけ)
- ``--dry-run``: 送らずに、変換結果を1行ずつ表示する(自分のログで読み方を確かめる用)
- ``--once``: 今あるところまで読んだら終わる(``--dry-run --from-start --once`` で既存ログを確認)
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import re
import socket
import sys
from collections.abc import Sequence

from websockets.asyncio.client import ClientConnection, connect

from guide.dotenv import load_dotenv
from guide.eye.tail import LogTail, default_minecraft_log
from guide.games.minecraft import GAME_ID, MinecraftLogParser
from guide.protocol import Envelope

log = logging.getLogger("guide.eye.minecraft")

COMPONENT = "eye"
QUEUE_MAX = 1000


def _source() -> str:
    host = re.sub(r"[^A-Za-z0-9_.-]", "-", socket.gethostname()) or "gamepc"
    return f"{COMPONENT}@{host}"


def build_envelopes(
    lines: Sequence[str], parser: MinecraftLogParser, session_id: str, source: str
) -> list[Envelope]:
    out: list[Envelope] = []
    for line in lines:
        payload = parser.feed(line)
        if payload is not None:
            out.append(
                Envelope(
                    type="game.log",
                    source=source,
                    session_id=session_id,
                    game=GAME_ID,
                    payload=payload,
                )
            )
    return out


async def _produce(
    tail: LogTail,
    parser: MinecraftLogParser,
    queue: asyncio.Queue[Envelope],
    session_id: str,
    *,
    once: bool,
    dry_run: bool,
) -> None:
    source = _source()
    while True:
        for env in build_envelopes(tail.poll(), parser, session_id, source):
            if dry_run:
                print(json.dumps(env.payload, ensure_ascii=False), flush=True)
                continue
            if queue.full():
                queue.get_nowait()  # 古いものから捨てる
                queue.task_done()
                log.warning("queue full; dropped the oldest event")
            queue.put_nowait(env)
        if once:
            return
        await asyncio.sleep(0.25)


async def _send_forever(url: str, queue: asyncio.Queue[Envelope]) -> None:
    delay = 1.0
    pending: Envelope | None = None  # 送りかけて切れたもの。つなぎ直したら最初に送る
    while True:
        try:
            async with connect(f"{url.rstrip('/')}/ws/{COMPONENT}") as ws:
                log.info("connected to %s", url)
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


async def run(args: argparse.Namespace) -> None:
    tail = LogTail(args.log, from_start=args.from_start)
    if tail.is_archive:
        args.once = True  # 過去のログは増えないので、読み終わったら終わる
    parser = MinecraftLogParser()
    queue: asyncio.Queue[Envelope] = asyncio.Queue(QUEUE_MAX)
    producer = _produce(tail, parser, queue, args.session, once=args.once, dry_run=args.dry_run)
    if args.dry_run:
        await producer
        return
    sender = asyncio.create_task(_send_forever(args.hub, queue))
    try:
        await producer
        if args.once:
            await queue.join()
    finally:
        sender.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await sender


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="guide-eye-minecraft", description="Minecraft のログを神経へ送る目"
    )
    log_path = os.environ.get("GUIDE_MINECRAFT_LOG") or default_minecraft_log()
    p.add_argument("--log", default=log_path)
    p.add_argument("--hub", default=os.environ.get("GUIDE_HUB_URL", "ws://127.0.0.1:8765"))
    p.add_argument("--session", default=os.environ.get("GUIDE_SESSION", "main"))
    p.add_argument("--from-start", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--once", action="store_true")
    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    args = parse_args(argv)
    log.info("watching %s", args.log)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run(args))


if __name__ == "__main__":
    main()
