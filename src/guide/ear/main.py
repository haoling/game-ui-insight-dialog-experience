"""guide-ear: 押して話すキーを押しているあいだのマイクの声を、神経に届ける耳のプラグイン。

    uv run --extra ear guide-ear                    # 右Ctrl を押しているあいだ話す(Windows)
    uv run --extra ear guide-ear --key mouse4       # マウスの「戻る」ボタンで話す
    uv run --extra ear guide-ear --list-devices     # マイクの番号を一覧する
    uv run --extra ear guide-ear --level            # マイクに声が入っているか確かめる

キーを押すと神経に ptt.down を送り(話している口は止まる)、押しているあいだの音を送り、
離すと ptt.up を送る。神経が聞き取った文字(stt.final)はこの窓にも出る。
押した直前の少しの音(--preroll)と、離した直後の少しの音(--tail)も送り、語頭と語尾が切れないようにする。
声を文字にするのは神経(GUIDE_STT)。このPCにAPIキーは要らない。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import sys
from collections import deque
from collections.abc import Sequence
from typing import Any

from guide.dotenv import load_dotenv
from guide.ear.keys import DEFAULT_KEY, ENTER, KeyNameError, parse_key, watch_enter, watch_key
from guide.ear.mic import RATE
from guide.plugin import Plugin

log = logging.getLogger("guide.ear")

COMPONENT = "ear"
PREROLL_SEC = 0.3
TAIL_SEC = 0.3


class Ear:
    """キーとマイクの音から、ptt.down → 音 → ptt.up を組み立てる。デバイスには触らない。"""

    def __init__(
        self,
        plugin: Plugin,
        *,
        rate: int = RATE,
        preroll_sec: float = PREROLL_SEC,
        tail_sec: float = TAIL_SEC,
    ) -> None:
        self.plugin = plugin
        self.rate = rate
        self._preroll_bytes = int(preroll_sec * rate * 2)
        self._tail_bytes = int(tail_sec * rate * 2)
        self._ring: deque[bytes] = deque()
        self._ring_len = 0
        self.talking = False
        self._tail_left = 0
        """離したあと、まだ送る音のバイト数。0 より大きいあいだは発話が続いている。"""
        plugin.on_heard(self.heard)

    @property
    def open(self) -> bool:
        """神経に ptt.down を送ってから、まだ ptt.up を送っていない。"""
        return self.talking or self._tail_left > 0

    def key(self, down: bool) -> None:
        if down:
            self.press()
        else:
            self.release()

    def press(self) -> None:
        if self.talking:
            return
        self.talking = True
        if self._tail_left > 0:
            self._tail_left = 0  # 離してすぐ押し直した。同じ発話の続き
            return
        self.plugin.ptt_down(self.rate)
        for chunk in self._ring:
            self.plugin.audio(chunk)
        self._ring.clear()
        self._ring_len = 0
        print("● 聞いています…", flush=True)

    def release(self) -> None:
        if not self.talking:
            return
        self.talking = False
        self._tail_left = self._tail_bytes
        if self._tail_left <= 0:
            self._finish()

    def chunk(self, pcm: bytes) -> None:
        """マイクから届いた音(50ms ほど)。"""
        if self.talking:
            self.plugin.audio(pcm)
            return
        if self._tail_left > 0:
            self.plugin.audio(pcm)
            self._tail_left -= len(pcm)
            if self._tail_left <= 0:
                self._finish()
            return
        self._ring.append(pcm)
        self._ring_len += len(pcm)
        while self._ring and self._ring_len - len(self._ring[0]) >= self._preroll_bytes:
            self._ring_len -= len(self._ring.popleft())

    def _finish(self) -> None:
        self._tail_left = 0
        self.plugin.ptt_up()

    def heard(self, payload: dict[str, Any]) -> None:
        text = str(payload.get("text") or "")
        if payload.get("error"):
            print(f"x 聞き取れませんでした: {payload['error']}", flush=True)
        elif payload.get("skipped") == "too_short":
            print("x 短すぎたので聞き取りませんでした", flush=True)
        elif not text:
            print("x 何も聞き取れませんでした", flush=True)
        else:
            print(f"「{text}」", flush=True)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="guide-ear", description="押して話すキーで、声を神経に届ける耳"
    )
    p.add_argument("--hub", default=os.environ.get("GUIDE_HUB_URL", "ws://127.0.0.1:8765"))
    p.add_argument("--session", default=os.environ.get("GUIDE_SESSION", "main"))
    p.add_argument(
        "--token",
        default=os.environ.get("GUIDE_TOKEN") or None,
        help="神経の合言葉(GUIDE_TOKEN)。神経に設定してあるときだけ要る",
    )
    p.add_argument(
        "--key",
        default=os.environ.get("GUIDE_EAR_KEY") or DEFAULT_KEY,
        help=(
            f"押して話すキー(GUIDE_EAR_KEY、既定 {DEFAULT_KEY})。rctrl / mouse4 / mouse5 / f9 / "
            f"ctrl+f9 など。{ENTER} はこの窓で Enter を押すたびに切り替え(Windows 以外)"
        ),
    )
    p.add_argument(
        "--device",
        default=os.environ.get("GUIDE_EAR_DEVICE") or None,
        help="マイクの番号か名前の一部(GUIDE_EAR_DEVICE)。省くとふだん使うマイク",
    )
    p.add_argument("--list-devices", action="store_true", help="マイクを一覧して終わる")
    p.add_argument("--level", action="store_true", help="マイクの音の大きさを表示し続ける(確認用)")
    return p.parse_args(argv)


async def _level(device: str | None) -> int:
    from guide.ear.mic import Microphone, level

    def show(pcm: bytes) -> None:
        v = level(pcm)
        bar = "#" * min(50, int(v * 200))
        print(f"\r{v:5.3f} {bar:<50}", end="", flush=True)

    mic = Microphone(show, device)
    mic.open(asyncio.get_running_loop())
    print("マイクの音の大きさ(Ctrl+C で終わる)。話すとバーが伸びます")
    try:
        await asyncio.Event().wait()
    finally:
        mic.close()
    return 0


async def run(args: argparse.Namespace) -> int:
    try:
        import sounddevice  # noqa: F401  # pyright: ignore[reportMissingImports, reportUnusedImport]
    except (ImportError, OSError) as e:
        log.error(
            "マイクを使う部品がありません(%r)。uv run --extra ear guide-ear で起動してください", e
        )
        return 1
    from guide.ear.mic import Microphone, list_devices

    if args.list_devices:
        for i, name, default in list_devices():
            print(f"{i:>4}  {name}{'  (ふだん使う)' if default else ''}")
        return 0
    if args.level:
        return await _level(args.device)
    use_enter = args.key.strip().lower() == ENTER
    codes: tuple[int, ...] = ()
    if not use_enter:
        if sys.platform != "win32":
            log.error("キーで話すのは Windows だけです。ほかのOSでは --key enter を使ってください")
            return 1
        try:
            codes = parse_key(args.key)
        except KeyNameError as e:
            log.error("%s", e)
            return 1
    plugin = Plugin(
        "耳(マイク)",
        component=COMPONENT,
        hub=args.hub,
        session=args.session,
        token=args.token,
        version="0.1.0",
    )
    ear = Ear(plugin)
    mic = Microphone(ear.chunk, args.device)
    try:
        mic.open(asyncio.get_running_loop())
    except Exception as e:
        log.error("マイクを開けません: %r(--list-devices で番号を確かめて --device で選べます)", e)
        return 1
    if use_enter:
        print("Enter で話し始め、もう一度 Enter で終わります")
        keys = asyncio.create_task(watch_enter(ear.key))
    else:
        from guide.ear.keys import WindowsKey

        key = WindowsKey(codes)
        print(f"{args.key} を押しているあいだ話せます")
        keys = asyncio.create_task(watch_key(key.pressed, ear.key))
    try:
        await plugin.run()
    finally:
        keys.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await keys
        mic.close()
    return 0


def main(argv: Sequence[str] | None = None) -> None:
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    args = parse_args(argv)
    code = 0
    with contextlib.suppress(KeyboardInterrupt):
        code = asyncio.run(run(args))
    sys.exit(code)


if __name__ == "__main__":
    main()
