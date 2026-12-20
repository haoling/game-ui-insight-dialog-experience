"""手の試作: ``guide-hand``。本人のChromeのゲーム画面を調べる・撮る・押す・クリックを記録する。

まだ神経にはつながない。実機で次のことを確かめるための道具:
- Playwright の拡張で、いつもの Chrome の別ドメインの iframe の中までつなげるか
- タブが裏や隠れたウィンドウにあっても撮れるか・押せるか(``watch`` / ``--background``)
- 本人のクリックを「手順書」の素として記録できるか(``record``)

使い方(Chrome に Playwright Extension を入れておく。トークンが無ければ接続画面でタブを選ぶ):

    uv run guide-hand probe                  # ゲーム画面の場所・大きさ・描画エンジンを表示
    uv run guide-hand shot --out game.jpg    # ゲーム画面だけを撮る
    uv run guide-hand click 0.5 0.5          # ゲーム画面の真ん中を押す(割合で指定)
    uv run guide-hand watch --every 2 --count 15   # 2秒おきに撮って、描画が止まっていないか見る
    uv run guide-hand record --out routine   # 本人が押すたびに、場所と前後の画面を残す
    uv run guide-hand run "ログインボーナスを受け取る" --dry-run  # AIが指示し本人が押す
    uv run guide-hand run "ログインボーナスを受け取る" --examples routine   # AIが押して進める

設定(引数か環境変数。起動したフォルダの .env も読む):
- ``--token`` / GUIDE_HAND_EXTENSION_TOKEN: 拡張のトークン(拡張のアイコン→Manage clients)。
  あれば接続画面を出さずにつなぐ(新しい空のタブから始まるので ``--open`` と組み合わせる)
- ``--profile`` / GUIDE_HAND_PROFILE: Chrome のプロフィールのフォルダ名(既定 Default)
- ``--url`` / GUIDE_HAND_URL: 渡されたタブのうち、URL にこの文字を含むものを使う
- ``--open URL``: 使うタブでこの URL を開く
- ``--background``: タブを手前に出さない
- GUIDE_HAND_PLANNER_MODEL: ``run`` の頭(計画する賢いVLM)。空なら GUIDE の頭(GUIDE_HEAD_MODEL)
- GUIDE_HAND_MODEL: ``run`` の手(期待どおりか確かめる安いVLM。空なら GUIDE_OBSERVER_MODEL)
- GUIDE_HAND_GROUNDER_MODEL: ``run`` の座標係(推奨は bytedance/ui-tars-1.5-7b など、
  場所の特定に強くしたモデル。空ならマスの真ん中を押す)。表に無いモデルは
  GUIDE_HAND_GROUNDER_COORDS(pixel / ratio / thousand)で座標の書き方を選ぶ
- 接続先とキーは頭と同じ(GUIDE_HEAD_BASE_URL、GUIDE_HEAD_API_KEY)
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
    run = sub.add_parser("run", help="目的を渡すと、AIが画面を見て押して進める")
    run.add_argument("goal", help="目的(例: ログインボーナスを受け取る)")
    run.add_argument(
        "--examples",
        type=Path,
        action="append",
        default=[],
        help="本人の記録(record のフォルダ)。似た画面で押した場所を見本に見せる。複数可",
    )
    run.add_argument("--max-steps", type=int, default=60)
    run.add_argument("--max-cost", type=float, default=0.30, help="実費の上限(ドル)")
    run.add_argument(
        "--dry-run",
        action="store_true",
        help="AIは押さず「〜を押して」と指示する。本人が押したら次の手へ(押した場所も記録)",
    )
    run.add_argument("--log-dir", type=Path, default=Path("runs"), help="1回ごとの記録の置き場")
    run.add_argument("--planner", default=None, help="GUIDE_HAND_PLANNER_MODEL の代わり")
    run.add_argument(
        "--notes",
        type=Path,
        default=None,
        help="本人から教わったことのメモ(既定 hand-notes/<ゲームのホスト名>.md)",
    )
    run.add_argument("--model", default=None, help="GUIDE_HAND_MODEL の代わり")
    run.add_argument("--grounder", default=None, help="GUIDE_HAND_GROUNDER_MODEL の代わり")
    run.add_argument(
        "--grounder-coords",
        default=None,
        choices=["pixel", "ratio", "thousand"],
        help="表に無い場所の係の座標の書き方",
    )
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
            elif args.command == "run":
                return await _operate(game, args)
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


def _notes_path(frame_url: str) -> Path:
    """ゲームごとのメモの既定の置き場(ゲーム本体の iframe のホスト名ごと)。"""
    from urllib.parse import urlsplit

    host = urlsplit(frame_url).hostname or "game"
    return Path(os.environ.get("GUIDE_HAND_NOTES_DIR") or "hand-notes") / f"{host}.md"


class _Terminal:
    """ターミナルの入力を1行ずつ受ける。聞いている間は答え、それ以外の行は on_idle_line へ。"""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        import threading

        self.loop = loop
        self.answers: asyncio.Queue[str] | None = None
        self.on_idle_line: Any = None
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in sys.stdin:
            self.loop.call_soon_threadsafe(self._line, line.rstrip("\r\n"))

    def _line(self, line: str) -> None:
        if self.answers is not None:
            self.answers.put_nowait(line)
        elif self.on_idle_line is not None:
            self.on_idle_line()

    async def ask(self, question: str, timeout: float) -> str | None:
        print(f"  ❓ {question}")
        print("     答えを入力して Enter(空のまま Enter で答えない)")
        self.answers = asyncio.Queue()
        try:
            return await asyncio.wait_for(self.answers.get(), timeout)
        except TimeoutError:
            return None
        finally:
            self.answers = None


class _TerminalHuman:
    """ゲームの画面で押してもらうのは ClickWatcher、文で答えてもらうのはターミナル。"""

    def __init__(self, watcher: Any, terminal: _Terminal) -> None:
        self.watcher = watcher
        self.terminal = terminal

    def clear(self) -> None:
        self.watcher.clear()

    async def wait_click(self, timeout: float) -> tuple[float, float] | None:
        return await self.watcher.wait_click(timeout)

    async def answer(self, question: str, timeout: float) -> str | None:
        return await self.terminal.ask(question, timeout)


async def _operate(game: Any, args: argparse.Namespace) -> int:
    from datetime import datetime

    from guide.hand.operator import (
        Limits,
        Notes,
        Operator,
        grounder_from_env,
        load_examples,
        operator_head,
        planner_head,
    )

    head = operator_head(os.environ, model=args.model)
    planner = planner_head(os.environ, model=args.planner)
    grounder = grounder_from_env(os.environ, model=args.grounder, coords=args.grounder_coords)
    if head is None:
        print("GUIDE_HAND_MODEL(か GUIDE_OBSERVER_MODEL)に画像を読めるモデルを書いてください")
        return 2
    examples = [e for folder in args.examples for e in load_examples(folder)]
    log_dir = args.log_dir / datetime.now().strftime("%Y%m%d-%H%M%S")

    def show(rec: dict[str, Any]) -> None:
        cost = f" ${rec['cost']:.4f}" if isinstance(rec.get("cost"), int | float) else ""
        if rec["kind"] == "ask":
            print(f"📝 覚えた: {rec['lesson']}")
            return
        if rec["kind"] == "plan":
            print(f"🧠 計画{rec['plan']}: [{rec['screen']}] {rec['situation']}")
            for i, st in enumerate(rec["steps"], 1):
                to = f"→{st['to_cell']}" if st.get("to_cell") else ""
                print(f"     {i}. {st['action']} {st['cell']}{to} {st['target']} … {st['expect']}")
            print(f"     {rec['status']} … {rec['reason']}  ({rec['ms']}ms{cost})")
            return
        where = ""
        if rec.get("x") is not None:
            where = f" → ({rec['x']:.3f}, {rec['y']:.3f})"
        mine: dict[str, Any] = rec.get("human") or {}
        if mine:
            where += f"  本人: {mine['cell']}(AIの狙いから {mine['off_px']}px)"
        result = "✓" if rec.get("ok") else "✗"
        check: dict[str, Any] = rec.get("check") or {}
        note = str(check.get("note") or rec.get("note") or "")
        print(
            f"  ✋ {rec['index']} {rec['action']} {rec['cell']} {rec['target']}{where}"
            f"  {result} {note}{cost}"
        )

    from guide.hand.browser import ClickWatcher

    loop = asyncio.get_running_loop()
    terminal = _Terminal(loop)
    human = _TerminalHuman(ClickWatcher(game), terminal)
    await human.watcher.start()
    notes_path = args.notes or _notes_path(game.frame.url)
    notes = Notes(notes_path)

    def instruct(text: str) -> None:
        print(f"  👉 {text}")

    operator = Operator(
        screen=game,
        asker=head,
        planner=planner,
        goal=args.goal,
        grounder=grounder,
        examples=examples,
        limits=Limits(max_steps=args.max_steps, max_cost=args.max_cost),
        dry_run=args.dry_run,
        human=human,
        notes=notes,
        on_instruct=instruct,
        log_dir=log_dir,
        on_step=show,
    )
    ground = (
        f"{grounder.asker.model}({grounder.style.name}の流儀)" if grounder else "なし(マスの真ん中)"
    )
    brain = planner.model if planner else f"{head.model}(手と兼用)"
    print(f"頭: {brain}  手: {head.model}  座標係: {ground}")
    print(f"見本 {len(examples)} 枚  メモ {notes_path}  記録 {log_dir}")
    print("止めるときは Ctrl+C か Enter")
    task = asyncio.create_task(operator.run())
    with contextlib.suppress(NotImplementedError):
        loop.add_signal_handler(signal.SIGINT, task.cancel)
    terminal.on_idle_line = task.cancel  # 聞かれていないときの Enter は「止めて」
    try:
        outcome = await task
    except asyncio.CancelledError:
        print("止めました(本人の操作)")
        return 130
    print(
        f"結果: {outcome.status} … {outcome.message}\n"
        f"計画 {outcome.plans} 回 / {outcome.steps} 手 / ${outcome.cost:.4f}"
        f" / {outcome.seconds:.0f}秒"
        f" / 記録 {outcome.log_dir}"
    )
    return 0 if outcome.status in ("done", "dry_run") else 1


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
