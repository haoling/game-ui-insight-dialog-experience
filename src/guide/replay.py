"""ハブが記録したJSONLを、偽物の頭をつないだ神経に流し直す(録画と再生)。

記録には外から来たイベント(PTT・文字起こし・再生完了など)と、神経や頭が出したイベントが
混ざっている。再生では外から来たものだけを流し、神経が出すものは作り直させる。
出てきた列を前回と比べれば、ターン制御や命令実行のデグレに気づける。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from guide.head import FakeHead, Head
from guide.hub import Hub
from guide.protocol import Envelope
from guide.session import NERVE_SOURCE, SessionManager

GENERATED_PREFIXES = ("head@", NERVE_SOURCE)
"""神経が自分で出すイベントの source。再生ではこれらを流さない。"""


def is_external(env: Envelope) -> bool:
    return not env.source.startswith(GENERATED_PREFIXES)


async def replay(
    recorded: Iterable[Envelope],
    head: Head | None = None,
    mouth: bool = False,
) -> list[Envelope]:
    """外から来たイベントを1つずつ流し、そのたびに静かになるまで待つ。神経が通した封筒の列を返す。"""
    hub = Hub()
    sessions = SessionManager(hub, head or FakeHead(), clock=lambda: 0.0)
    out: list[Envelope] = []

    async def on_any(e: Envelope) -> None:
        out.append(e)

    hub.subscribe("", on_any)
    if mouth:

        async def mouth_send(e: Envelope) -> None:
            out.append(e)

        hub.connect("mouth", mouth_send)
    try:
        for env in recorded:
            if is_external(env):
                await hub.publish(env)
                await sessions.wait_idle()
    finally:
        await sessions.aclose()
    return out


def summarize(envs: Iterable[Envelope]) -> list[tuple[str, str, dict[str, Any]]]:
    """比べやすい形にする。毎回変わる id・時刻・trace と、遅延などの計測値は落とす。"""
    volatile = {"latency_ms", "usage", "messages"}
    return [
        (e.type, e.session_id, {k: v for k, v in e.payload.items() if k not in volatile})
        for e in envs
    ]
