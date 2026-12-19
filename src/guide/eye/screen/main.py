"""画面の目: ``guide-eye-screen``。

何が写っているかは判断しない。やることは3つだけ:
1. 一番手前のウィンドウを見張る(タイトル・プロセス名・位置。画素は読まない)。
   変わったら window.focus を神経へ送る
2. 神経から「撮ってよい」(capture.permit)が返ってきたウィンドウだけを撮る。
   返事が来るまで・撮らないと言われたウィンドウ・裏に回ったウィンドウは撮らない。モニター全体は撮らない
3. 撮った画像を前に送ったものと比べ、ウィンドウが変わった直後・大きく変わったとき・一定時間ごとに
   screen.frame(縮小したウィンドウ全体と、変わった部分の切り抜き)を送る。神経から「今すぐ1枚」
   (capture.request)が来たら、変化が無くても次の回に reason=manual で送る。
   頭のツール read_screen も名乗っていて、tool.call が来たら同じく1枚撮って送る
   (correlation_id にその tool.call の id を入れる。撮れなければ ok=false の tool.result を返す)
   何をしているか、何が起きたかは神経の観察係(VLM)が読む

設定(引数か環境変数):
- ``--fps`` / GUIDE_SCREEN_FPS: 1秒に何回見張って撮るか(既定 2)
- ``--min-interval`` / GUIDE_SCREEN_MIN_INTERVAL: 変化で送る間隔の下限(秒、既定 2)
- ``--keyframe`` / GUIDE_SCREEN_KEYFRAME: 変化が無くても送る間隔(秒、既定 30)
- ``--change`` / GUIDE_SCREEN_CHANGE: 「変わった」とみなす差(0〜1、既定 0.03)
- ``--hub`` / GUIDE_HUB_URL、``--session`` / GUIDE_SESSION、``--token`` / GUIDE_TOKEN:
  ログの目と同じ
- ``--save DIR`` / GUIDE_SCREEN_SAVE: 送ったフレームをPNGで保存する(観察係の試験用の例を集める)
- ``--dry-run``: 送らずに、出すはずの封筒を1行ずつ表示する(画像は省く)。撮ってよいかは
  神経の代わりにこの場の決まり(GUIDE_CAPTURE_ALLOW など。システムモデルには聞かない)で決める
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import io
import json
import logging
import os
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from guide.dotenv import load_dotenv
from guide.eye.link import put_dropping_oldest, send_forever, source_for
from guide.eye.screen.capture import ForegroundWindow, Grabber, Watcher
from guide.eye.screen.diff import FrameDiff
from guide.eye.screen.frame import Frame, Image, RingBuffer
from guide.protocol import Envelope
from guide.protocol.tools import READ_SCREEN, READ_SCREEN_TOOL

log = logging.getLogger("guide.eye.screen")

COMPONENT = "eye-screen"
EYE_LABEL = "PCの手前のウィンドウ"
QUEUE_MAX = 30
IMAGE_MAX_WIDTH = 1280
MANUAL_MAX_WIDTH = 1920
"""頼まれた1枚(manual)は大きいまま送る。数を数える・細かい文字を読むなどの質問に答えるため。"""
CROP_MAX_WIDTH = 640
_UNSENT = "\0unsent"


def to_data_uri(image: Image, max_width: int, quality: int = 80) -> str:
    """縮めて JPEG の data URI にする。フレームの本体は目に置いたまま、これだけ封筒に載せる。"""
    from PIL import Image as PILImage

    im = PILImage.fromarray(image)
    if im.width > max_width:
        im = im.resize(
            (max_width, max(1, round(im.height * max_width / im.width))),
            PILImage.Resampling.LANCZOS,
        )
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=quality)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


class ScreenEye:
    """見張る → 撮ってよいか聞く → 撮る → 差分 → 封筒。ネットワークは触らない。"""

    def __init__(
        self,
        watcher: Watcher,
        grab: Grabber,
        *,
        session_id: str,
        source: str,
        ring: RingBuffer,
        min_interval: float = 2.0,
        keyframe_sec: float = 30.0,
        change: float = 0.03,
        local_policy: Callable[[ForegroundWindow], bool] | None = None,
        save_dir: Path | None = None,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.watcher = watcher
        self._grab = grab
        self.session_id = session_id
        self.source = source
        self.ring = ring
        self.min_interval = min_interval
        self.keyframe_sec = keyframe_sec
        self.diff = FrameDiff(threshold=change)
        self.local_policy = local_policy
        self.save_dir = save_dir
        self.clock = clock
        self.now = now
        self.window: ForegroundWindow | None = None
        self.allowed: bool | None = None
        """None は返事待ち。"""
        self._sent_key = _UNSENT
        self._last_sent: float | None = None
        self._requested: str | None = None
        """神経から「今すぐ1枚」(capture.request か read_screen の tool.call)が来ている。
        値は頼みの封筒の id。"""
        self._requested_tool: Envelope | None = None
        """頼みが頭のツール(read_screen)なら、その tool.call。撮れなければ失敗を返す。"""
        self._outbox: list[Envelope] = []
        """次の tick で送る封筒(届いた頼みへの返事)。"""
        self.frames_sent = 0

    # ---- 神経とのやりとり ------------------------------------------------

    def resync(self) -> None:
        """つなぎ直した。神経は目の様子を知らないので、手前のウィンドウを送り直す。"""
        self._sent_key = _UNSENT

    def hello(self) -> Envelope:
        """名乗り。目であることと、頭が呼べる read_screen を持っていること。"""
        return self._envelope(
            "plugin.hello",
            {
                "name": "GUIDE screen eye",
                "provides": {"eye": {"label": EYE_LABEL}, "tools": [READ_SCREEN_TOOL]},
            },
        )

    def on_message(self, env: Envelope) -> None:
        if env.type == "capture.request":
            self._requested, self._requested_tool = env.id, None
            log.info("capture requested")
            return
        if env.type == "tool.call":
            name = str(env.payload.get("name") or "")
            if name != READ_SCREEN:
                self._outbox.append(self._tool_failed(env, f"知らないツール: {name}"))
                return
            if self._requested_tool is not None:
                # 前の頼みがまだ撮れていない。新しいほうに答え、前のほうには失敗を返す
                self._outbox.append(self._tool_failed(self._requested_tool, "次の頼みに替えた"))
            self._requested, self._requested_tool = env.id, env
            log.info("read_screen requested: %s", env.payload.get("arguments"))
            return
        if env.type != "capture.permit":
            return
        p = env.payload
        if self.window is None or p.get("key") != self.window.key:
            return  # 前のウィンドウへの返事
        self.allowed = bool(p.get("allow"))
        self._last_sent = None
        self.diff.reset()
        log.info(
            "capture %s: %s (%s)",
            "allowed" if self.allowed else "denied",
            self.window.title,
            p.get("reason"),
        )

    # ---- 1回分 -----------------------------------------------------------

    def _tool_failed(self, call: Envelope, error: str) -> Envelope:
        return Envelope(
            type="tool.result",
            ts=self.now(),
            source=self.source,
            session_id=call.session_id,
            trace_id=call.trace_id,
            correlation_id=call.id,
            payload={"name": call.payload.get("name"), "ok": False, "error": error},
        )

    def tick(self) -> list[Envelope]:
        out, self._outbox = self._outbox, []
        win = self.watcher.foreground()
        key = win.key if win is not None else ""
        if key != self._sent_key:
            self._sent_key = key
            self.window = win
            self.allowed = None
            self._last_sent = None
            self.diff.reset()
            out.append(self._focus(win))
            if self.local_policy is not None and win is not None:
                self.allowed = self.local_policy(win)
        if win is None or not self.allowed or not win.visible:
            if self._requested is not None:
                log.info("capture request dropped: the window is not allowed or not visible")
                if self._requested_tool is not None:
                    if win is None:
                        error = "手前にウィンドウが無い"
                    elif self.allowed is None:
                        error = "手前の画面を撮ってよいか確かめている途中"
                    elif not self.allowed:
                        error = "手前の画面は撮らない設定になっている"
                    else:
                        error = "手前の画面が最小化か隠れていて撮れない"
                    out.append(self._tool_failed(self._requested_tool, error))
                self._requested, self._requested_tool = None, None
            return out
        try:
            image = self._grab(win.area)
        except Exception as e:  # BitBlt のタイムアウトなど。落ちずに次の回へ
            log.warning("capture failed: %r", e)
            return out
        if image.size == 0:
            return out
        t = self.clock()
        change = self.diff.against(image)
        request, self._requested = self._requested, None
        self._requested_tool = None
        if request is not None:
            reason = "manual"  # 頼まれた。変化が無くても送る
        elif self._last_sent is None:
            reason = "new_window"
        elif t - self._last_sent >= self.min_interval and change.changed:
            reason = "change"
        elif t - self._last_sent >= self.keyframe_sec:
            reason = "keyframe"
        else:
            return out
        self.diff.accept(image)
        self._last_sent = t
        frame = self.ring.add(self.now(), image)
        env = self._frame(win, frame, reason, change.score, change.roi)
        if request is not None:
            env = env.model_copy(update={"correlation_id": request})
        out.append(env)
        return out

    def _envelope(
        self, type_: Any, payload: dict[str, Any], ts: datetime | None = None
    ) -> Envelope:
        return Envelope(
            type=type_,
            ts=ts or self.now(),
            source=self.source,
            session_id=self.session_id,
            payload=payload,
        )

    def _focus(self, win: ForegroundWindow | None) -> Envelope:
        if win is None:
            return self._envelope("window.focus", {"key": "", "none": True})
        return self._envelope(
            "window.focus",
            {
                "key": win.key,
                "title": win.title,
                "process": win.process,
                "size": [win.width, win.height],
                "minimized": win.minimized,
            },
        )

    def _frame(
        self,
        win: ForegroundWindow,
        frame: Frame,
        reason: str,
        score: float,
        roi: tuple[float, float, float, float] | None,
    ) -> Envelope:
        payload: dict[str, Any] = {
            "window": {"key": win.key, "title": win.title, "process": win.process},
            "frame_ref": self.ring.ref(frame),
            "reason": reason,
            "score": round(score, 3),
            "size": [frame.width, frame.height],
            "image": to_data_uri(
                frame.image, MANUAL_MAX_WIDTH if reason == "manual" else IMAGE_MAX_WIDTH
            ),
        }
        if reason == "change" and roi is not None and roi[2] * roi[3] < 0.5:
            x, y = round(roi[0] * frame.width), round(roi[1] * frame.height)
            w, h = round(roi[2] * frame.width), round(roi[3] * frame.height)
            payload["roi"] = [x, y, w, h]
            payload["crop"] = to_data_uri(frame.image[y : y + h, x : x + w], CROP_MAX_WIDTH, 85)
        if self.save_dir is not None:
            try:
                payload["saved"] = str(self._save(frame, payload))
            except (OSError, ValueError):
                # 保存は開発用のおまけ。失敗しても目は止めない
                log.exception("could not save frame")
        self.frames_sent += 1
        return self._envelope("screen.frame", payload, ts=frame.ts)

    def _save(self, frame: Frame, payload: dict[str, Any]) -> Path:
        from PIL import Image as PILImage

        assert self.save_dir is not None
        self.save_dir.mkdir(parents=True, exist_ok=True)
        stem = f"{frame.ts.strftime('%Y%m%d-%H%M%S')}-{frame.seq}"
        path = self.save_dir / f"{stem}.png"
        PILImage.fromarray(frame.image).save(path)
        meta = {k: v for k, v in payload.items() if k not in ("image", "crop")}
        (self.save_dir / f"{stem}.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        return path


# ---- 実行 ------------------------------------------------------------------


def _shown(env: Envelope) -> dict[str, Any]:
    p = {k: v for k, v in env.payload.items() if k not in ("image", "crop")}
    return {"type": env.type, **p}


def local_policy_from_env() -> Callable[[ForegroundWindow], bool]:
    """--dry-run 用。神経と同じ決まりを、システムモデル抜きでこの場で使う。"""
    from guide.observe.policy import CapturePolicy

    policy = CapturePolicy.from_env(os.environ)

    def decide(win: ForegroundWindow) -> bool:
        d = policy.decide({"title": win.title, "process": win.process})
        log.info("local policy: %s -> %s (%s)", win.title, d.allow, d.reason)
        return bool(d.allow)

    return decide


async def run(
    args: argparse.Namespace,
    watcher: Watcher | None = None,
    grab: Grabber | None = None,
    *,
    ticks: int | None = None,
) -> ScreenEye:
    close: Callable[[], None] = lambda: None  # noqa: E731
    if watcher is None:
        watcher = make_watcher()
    if grab is None:
        from guide.eye.screen.capture import mss_grabber

        grab, close = mss_grabber()
    source = source_for(COMPONENT)
    eye = ScreenEye(
        watcher,
        grab,
        session_id=args.session,
        source=source,
        ring=RingBuffer(source.split("@", 1)[1], size=args.ring),
        min_interval=args.min_interval,
        keyframe_sec=args.keyframe,
        change=args.change,
        local_policy=local_policy_from_env() if args.dry_run else None,
        save_dir=Path(args.save) if args.save else None,
    )
    queue: asyncio.Queue[Envelope] = asyncio.Queue(QUEUE_MAX)
    sender = None
    if not args.dry_run:
        sender = asyncio.create_task(
            send_forever(
                args.hub,
                COMPONENT,
                queue,
                on_message=eye.on_message,
                on_connect=eye.resync,
                hello=eye.hello,
                token=args.token,
            )
        )
    interval = 1.0 / max(0.1, args.fps)
    last_report = time.monotonic()
    n = 0
    try:
        while ticks is None or n < ticks:
            n += 1
            started = time.monotonic()
            for env in eye.tick():
                if env.type == "window.focus":
                    log.info(
                        "foreground: %s (%s)", env.payload.get("title"), env.payload.get("process")
                    )
                if args.dry_run:
                    print(json.dumps(_shown(env), ensure_ascii=False), flush=True)
                else:
                    put_dropping_oldest(queue, env)
            if started - last_report >= 60:
                log.info("frames sent=%d", eye.frames_sent)
                last_report = started
            await asyncio.sleep(max(0.0, interval - (time.monotonic() - started)))
        if sender is not None:
            await asyncio.wait_for(queue.join(), timeout=10)
    finally:
        close()
        if sender is not None:
            sender.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await sender
    return eye


def make_watcher() -> Watcher:
    if sys.platform != "win32":
        raise SystemExit("guide-eye-screen は今は Windows でだけ動く(手前のウィンドウの見張り)")
    from guide.eye.screen.win32 import Win32Foreground

    return Win32Foreground()


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    env = os.environ.get
    p = argparse.ArgumentParser(
        prog="guide-eye-screen", description="手前のウィンドウを見て神経へ送る目"
    )
    p.add_argument("--fps", type=float, default=float(env("GUIDE_SCREEN_FPS", "2")))
    p.add_argument(
        "--min-interval", type=float, default=float(env("GUIDE_SCREEN_MIN_INTERVAL", "2"))
    )
    p.add_argument("--keyframe", type=float, default=float(env("GUIDE_SCREEN_KEYFRAME", "30")))
    p.add_argument("--change", type=float, default=float(env("GUIDE_SCREEN_CHANGE", "0.03")))
    p.add_argument("--ring", type=int, default=int(env("GUIDE_SCREEN_RING", "12")))
    p.add_argument("--hub", default=env("GUIDE_HUB_URL", "ws://127.0.0.1:8765"))
    p.add_argument("--session", default=env("GUIDE_SESSION", "main"))
    p.add_argument(
        "--token",
        default=env("GUIDE_TOKEN", "") or None,
        help="神経の合言葉(GUIDE_TOKEN)。神経に設定してあるときだけ要る",
    )
    p.add_argument("--save", default=env("GUIDE_SCREEN_SAVE"))
    p.add_argument("--dry-run", action="store_true")
    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    args = parse_args(argv)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run(args))


__all__ = ["ScreenEye", "main", "run"]

if __name__ == "__main__":
    main()
