"""手の試作: ``guide-hand``。本人のChromeのゲーム画面を調べる・撮る・押す・クリックを記録する。

まだ神経にはつながない(操作係のAIも無い)。実機で次のことを確かめるための道具:
- Playwright の拡張で、いつもの Chrome の別ドメインの iframe の中までつなげるか
- タブが裏や隠れたウィンドウにあっても撮れるか・押せるか(``watch`` / ``--background``)
- 本人のクリックを「手順書」の素として記録できるか(``record``)

使い方(Chrome に Playwright Extension を入れておく。トークンが無ければ接続画面でタブを選ぶ):

    uv run guide-hand probe                  # ゲーム画面の場所・大きさ・描画エンジンを表示
    uv run guide-hand shot --out game.jpg    # ゲーム画面だけを撮る
    uv run guide-hand click 0.5 0.5          # ゲーム画面の真ん中を押す(割合で指定)
    uv run guide-hand watch --every 2 --count 15   # 2秒おきに撮って、描画が止まっていないか見る
    uv run guide-hand record --out routine   # 本人が押すたびに、場所と前後の画面を残す

設定(引数か環境変数。起動したフォルダの .env も読む):
- ``--token`` / GUIDE_HAND_EXTENSION_TOKEN: 拡張のトークン(拡張のアイコン→Manage clients)。
  あれば接続画面を出さずにつなぐ(新しい空のタブから始まるので ``--open`` と組み合わせる)
- ``--profile`` / GUIDE_HAND_PROFILE: Chrome のプロフィールのフォルダ名(既定 Default)
- ``--url`` / GUIDE_HAND_URL: 渡されたタブのうち、URL にこの文字を含むものを使う
- ``--open URL``: 使うタブでこの URL を開く
- ``--background``: タブを手前に出さない
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import signal
import sys
import time
from collections.abc import Sequence
from hashlib import sha256
from pathlib import Path
from typing import Any

from guide.dotenv import load_dotenv

log = logging.getLogger("guide.hand")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="guide-hand", description=(__doc__ or "").splitlines()[0])
    p.add_argument("--token", default=os.environ.get("GUIDE_HAND_EXTENSION_TOKEN") or None)
    p.add_argument("--profile", default=os.environ.get("GUIDE_HAND_PROFILE") or None)
    p.add_argument("--channel", default=os.environ.get("GUIDE_HAND_CHANNEL", "chrome"))
    p.add_argument("--url", default=os.environ.get("GUIDE_HAND_URL", ""))
    p.add_argument("--open", dest="open_url", default=None)
    p.add_argument("--background", action="store_true")
    p.add_argument("--timeout", type=float, default=120.0, help="接続を待つ秒数")
    p.add_argument(
        "--find-timeout", type=float, default=15.0, help="ゲーム画面が見えるまで待つ秒数"
    )
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("probe", help="ゲーム画面の場所・大きさ・描画エンジンを表示する")

    shot = sub.add_parser("shot", help="ゲーム画面だけを撮る")
    shot.add_argument("--out", type=Path, default=Path("game.jpg"))

    click = sub.add_parser("click", help="ゲーム画面の (x, y) を押す。0〜1の割合")
    click.add_argument("x", type=float)
    click.add_argument("y", type=float)
    click.add_argument("--out", type=Path, default=None, help="押した後の画面の保存先")
    click.add_argument("--wait", type=float, default=1.0, help="押してから撮るまでの秒数")

    watch = sub.add_parser("watch", help="一定間隔で撮って、描画が続いているかを見る")
    watch.add_argument("--every", type=float, default=2.0)
    watch.add_argument("--count", type=int, default=15)
    watch.add_argument("--save", type=Path, default=None, help="撮った画面を保存するフォルダ")

    rec = sub.add_parser("record", help="本人が押すたびに、場所と前後の画面を残す")
    rec.add_argument("--out", type=Path, default=Path("routine"))
    rec.add_argument("--after", type=float, default=1.0, help="押してから後の画面を撮るまでの秒数")
    rec.add_argument("--every", type=float, default=0.5, help="押す前の画面を撮り直す間隔(秒)")
    return p


async def _run(args: argparse.Namespace) -> int:
    from playwright.async_api import async_playwright

    from guide.hand.browser import (
        ClickRecorder,
        all_pages,
        connect,
        pick_page,
        probe,
        strip_url,
        wait_for_canvas,
    )

    async with async_playwright() as pw:
        print("Chrome につないでいます。接続画面が出たら、ゲームのタブを選んで許可してください")
        browser = await connect(
            pw,
            channel=args.channel,
            profile=args.profile,
            token=args.token,
            background=args.background,
            timeout_ms=args.timeout * 1000,
        )
        try:
            pages = all_pages(browser)
            print("渡されたタブ:", ", ".join(strip_url(p.url) for p in pages) or "(なし)")
            page = pick_page(pages, args.url)
            if page is None:
                print(f"URL に {args.url!r} を含むタブがありません", file=sys.stderr)
                return 2
            if args.open_url:
                await page.goto(args.open_url)
                await page.wait_for_load_state("load")

            if args.command == "probe":
                result = await probe(page, timeout=args.find_timeout)
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0

            game = await wait_for_canvas(page, timeout=args.find_timeout)
            if game is None:
                print(
                    f"{args.find_timeout:.0f}秒待ってもゲーム画面(大きな canvas)が見つかりません。"
                    "probe で確かめてください"
                )
                return 3
            print(f"ゲーム画面: {strip_url(game.frame.url)} canvas#{game.index} {game.box}")

            if args.command == "shot":
                args.out.write_bytes(await game.shot())
                print(f"保存しました: {args.out}")
            elif args.command == "click":
                x, y = await game.click(args.x, args.y)
                print(f"押しました: ページ座標 ({x:.0f}, {y:.0f})")
                if args.out is not None:
                    await asyncio.sleep(args.wait)
                    args.out.write_bytes(await game.shot())
                    print(f"保存しました: {args.out}")
            elif args.command == "watch":
                await _watch(game, page, args)
            elif args.command == "record":
                await _record(game, args, ClickRecorder)
            return 0
        finally:
            with contextlib.suppress(Exception):
                await browser.close()


async def _watch(game: Any, page: Any, args: argparse.Namespace) -> None:
    """撮るたびに、前と同じ画像か・タブが見えているか・撮るのにかかった時間を出す。"""
    if args.save is not None:
        args.save.mkdir(parents=True, exist_ok=True)
    prev: str | None = None
    changed = 0
    for i in range(args.count):
        t0 = time.monotonic()
        try:
            data = await game.shot()
        except Exception as e:
            print(f"{i + 1:3d}: 撮れませんでした: {str(e).splitlines()[0]}")
            await asyncio.sleep(args.every)
            continue
        took = time.monotonic() - t0
        digest = sha256(data).hexdigest()
        same = digest == prev
        if prev is not None and not same:
            changed += 1
        prev = digest
        vis = await page.evaluate("document.visibilityState")
        mark = "同じ" if same else "変化"
        print(f"{i + 1:3d}: {mark}  visibility={vis}  {took * 1000:.0f}ms  {len(data)}B")
        if args.save is not None:
            (args.save / f"{i + 1:04d}.jpg").write_bytes(data)
        await asyncio.sleep(max(0.0, args.every - took))
    print(f"{args.count - 1} 回のうち {changed} 回、前の画面から変わっていました")


async def _record(game: Any, args: argparse.Namespace, recorder_cls: Any) -> None:
    stop = asyncio.Event()

    def show(step: dict[str, Any]) -> None:
        print(f"  {step['step']:3d}手目: ({step['x']:.3f}, {step['y']:.3f})")

    recorder = recorder_cls(
        game, args.out, before_interval=args.every, after_delay=args.after, on_step=show
    )
    await recorder.start()
    loop = asyncio.get_running_loop()
    with contextlib.suppress(NotImplementedError):  # Windows の asyncio は対応していない
        loop.add_signal_handler(signal.SIGINT, stop.set)
    print(f"記録しています({args.out})。ゲームを遊んでください。Enter で終わります")
    waiter = loop.run_in_executor(None, sys.stdin.readline)
    waiter.add_done_callback(lambda _f: loop.call_soon_threadsafe(stop.set))
    await recorder.run(stop)
    print(f"{recorder.steps} 手を記録しました: {args.out / 'steps.jsonl'}")


def main(argv: Sequence[str] | None = None) -> None:
    load_dotenv()
    args = _parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        code = asyncio.run(_run(args))
    except KeyboardInterrupt:
        code = 130
    sys.exit(code)


if __name__ == "__main__":
    main()
