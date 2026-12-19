"""画面の目: ``guide-eye-screen``。

画面を撮り続け、変化があったフレームだけ画面分類にかけ、場面に入った瞬間に
screen.classified を神経のハブ(WS)へ送る。今は Minecraft の死亡画面と、右上のトースト
(種類は問わない)だけ。
見つけた場所の切り抜きを載せて送り、何が書いてあるかは頭(VLM)が読む。

設定(引数か環境変数):
- ``--game`` / GUIDE_GAME: どのゲームの検出器を使うか(今は minecraft だけ)
- ``--window`` / GUIDE_SCREEN_WINDOW: 撮るウィンドウのタイトルの一部(既定 Minecraft。Windows)。
  ゲームのウィンドウの中身だけを、ゲームが一番手前にあるときだけ撮る。空にすると画面全体を撮る
- ``--monitor`` / GUIDE_SCREEN_MONITOR: ``--window`` を空にしたときに撮るモニター(1 が主モニター)
- ``--region`` / GUIDE_SCREEN_REGION: モニターの一部だけ撮る ``x,y,幅,高さ``
- ``--fps`` / GUIDE_SCREEN_FPS: 1秒に何枚撮るか(既定 4)
- ``--hub`` / GUIDE_HUB_URL、``--session`` / GUIDE_SESSION: ログの目と同じ
- ``--save DIR`` / GUIDE_SCREEN_SAVE: 場面に入ったフレームをPNGで保存する(画面カタログの例画像集め)
- ``--dry-run``: 送らずに、出すはずの screen.classified を1行ずつ表示する
- ``--replay PATH``: 画像のフォルダ(か1枚)を順に分類して、各画像の判定と手がかりを表示する。
  Minecraft で F2 を押して撮ったスクリーンショットで、検出器が正しく見えるかを確かめる用
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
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
from guide.eye.screen.capture import Capture, ImageFiles, image_files, load_image
from guide.eye.screen.diff import FrameDiff
from guide.eye.screen.frame import Frame, Image, RingBuffer
from guide.eye.screen.scenes import Detection, Detector, SceneTracker
from guide.protocol import Envelope

log = logging.getLogger("guide.eye.screen")

COMPONENT = "eye-screen"
QUEUE_MAX = 100
CATALOG = "builtin-1"
"""画面カタログの版。検出器の値を変えたら上げる(trace でどの版が何を間違えたか追うため)。"""


def detectors_for(game: str) -> list[Detector]:
    if game == "minecraft":
        from guide.eye.screen.minecraft import detectors

        return detectors()
    raise ValueError(f"no screen detectors for game {game!r}")


def classify(detectors: Sequence[Detector], image: Image) -> list[tuple[Detection, bool]]:
    out: list[tuple[Detection, bool]] = []
    for d in detectors:
        det = d.detect(image)
        out.append((det, det.confidence >= d.threshold))
    return out


class ScreenEye:
    """撮る → リングバッファ → 差分 → 分類 → 場面の出入り → 封筒。ネットワークは触らない。"""

    def __init__(
        self,
        capture: Capture,
        detectors: Sequence[Detector],
        *,
        game: str,
        session_id: str,
        source: str,
        ring: RingBuffer,
        diff: FrameDiff | None = None,
        tracker: SceneTracker | None = None,
        save_dir: Path | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.capture = capture
        self.detectors = list(detectors)
        self._by_scene = {d.scene: d for d in self.detectors}
        self.game = game
        self.session_id = session_id
        self.source = source
        self.ring = ring
        self.diff = diff or FrameDiff()
        self.tracker = tracker or SceneTracker()
        self.save_dir = save_dir
        self.now = now
        self.frames = 0
        self.classified = 0
        self._last: list[tuple[Detection, bool]] = []

    def tick(self) -> list[Envelope] | None:
        """1枚撮って処理する。撮れなくなったら None。"""
        image = self.capture.grab()
        if image is None:
            return None
        if image.size == 0:
            return []  # 今は見るものが無い(ゲームが裏にいるなど)
        frame = self.ring.add(self.now(), image)
        self.frames += 1
        change = self.diff.update(image)
        if change.changed:
            self.classified += 1
            self._last = classify(self.detectors, image)
        # 変化が無ければ前の分類結果をそのまま使う(止まった画面も「続いている」と数える)
        entered = self.tracker.update(self._last)
        return [self._envelope(frame, det) for det in entered]

    def _envelope(self, frame: Frame, det: Detection) -> Envelope:
        ref = self.ring.ref(frame)
        d = self._by_scene[det.scene]
        payload: dict[str, Any] = {
            "frame_ref": ref,
            "scene": det.scene,
            "confidence": round(det.confidence, 3),
            "auto_read": d.auto_read,
            "notify": d.notify,
            "data": det.data,
            "frame_size": [frame.width, frame.height],
            "catalog": CATALOG,
            "cues": {k: round(v, 3) for k, v in det.cues.items()},
        }
        if det.roi is not None:
            payload["roi"] = list(det.roi)
            payload["image"] = crop_data_uri(frame.image, det.roi)
        if self.save_dir is not None:
            payload["saved"] = str(self._save(frame, det))
        return Envelope(
            type="screen.classified",
            ts=frame.ts,
            source=self.source,
            session_id=self.session_id,
            game=self.game,
            payload=payload,
        )

    def _save(self, frame: Frame, det: Detection) -> Path:
        from PIL import Image as PILImage

        assert self.save_dir is not None
        folder = self.save_dir / det.scene
        folder.mkdir(parents=True, exist_ok=True)
        stem = f"{frame.ts.strftime('%Y%m%d-%H%M%S')}-{frame.seq}"
        path = folder / f"{stem}.png"
        PILImage.fromarray(frame.image).save(path)
        meta = {
            "scene": det.scene,
            "confidence": det.confidence,
            "cues": det.cues,
            "data": det.data,
            "roi": det.roi,
            "catalog": CATALOG,
        }
        (folder / f"{stem}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1))
        return path


CROP_MAX_WIDTH = 640


def crop_data_uri(image: Image, roi: tuple[int, int, int, int]) -> str:
    """roi を切り抜いて縮め、JPEG の data URI にする。頭(VLM)に見せる用。

    フレームの本体は目に置いたままにする決まりだが、切り抜きは小さい(数十KB)ので
    封筒に載せる。これで目と神経のあいだに画像の取り寄せの仕組みが要らない。
    """
    import base64
    import io

    from PIL import Image as PILImage

    x, y, w, h = roi
    im = PILImage.fromarray(image[y : y + h, x : x + w])
    if im.width > CROP_MAX_WIDTH:
        im = im.resize(
            (CROP_MAX_WIDTH, max(1, round(im.height * CROP_MAX_WIDTH / im.width))),
            PILImage.Resampling.LANCZOS,
        )
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


# ---- 実行 ------------------------------------------------------------------


def replay(paths: list[Path], detectors: Sequence[Detector]) -> list[dict[str, Any]]:
    """画像を1枚ずつ分類した結果(場面の出入りは見ない)。"""
    rows: list[dict[str, Any]] = []
    for path in paths:
        image = load_image(path)
        hits = classify(detectors, image)
        rows.append(
            {
                "file": path.name,
                "scenes": [det.scene for det, hit in hits if hit],
                "detail": {
                    det.scene: {
                        "confidence": round(det.confidence, 3),
                        "cues": {k: round(v, 3) for k, v in det.cues.items()},
                        **({"data": det.data} if det.data else {}),
                    }
                    for det, _ in hits
                },
            }
        )
    return rows


async def run(args: argparse.Namespace, capture: Capture | None = None) -> None:
    detectors = detectors_for(args.game)
    if capture is None:
        capture = make_capture(args)
    source = source_for(COMPONENT)
    eye = ScreenEye(
        capture,
        detectors,
        game=args.game,
        session_id=args.session,
        source=source,
        ring=RingBuffer(source.split("@", 1)[1], size=args.ring),
        save_dir=Path(args.save) if args.save else None,
    )
    queue: asyncio.Queue[Envelope] = asyncio.Queue(QUEUE_MAX)
    sender = None if args.dry_run else asyncio.create_task(send_forever(args.hub, COMPONENT, queue))
    interval = 1.0 / max(0.1, args.fps)
    last_report = time.monotonic()
    try:
        while True:
            started = time.monotonic()
            envs = eye.tick()
            if envs is None:
                break
            for env in envs:
                p = env.payload
                log.info("%s (%.2f) roi=%s", p["scene"], p["confidence"], p.get("roi"))
                if args.dry_run:
                    shown = {k: v for k, v in env.payload.items() if k != "image"}
                    print(json.dumps(shown, ensure_ascii=False), flush=True)
                else:
                    put_dropping_oldest(queue, env)
            if started - last_report >= 60:
                log.info("frames=%d classified=%d", eye.frames, eye.classified)
                last_report = started
            await asyncio.sleep(max(0.0, interval - (time.monotonic() - started)))
        if sender is not None:
            await queue.join()
    finally:
        capture.close()
        if sender is not None:
            sender.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await sender


def make_capture(args: argparse.Namespace) -> Capture:
    """既定はゲームのウィンドウだけを撮る(Windows)。

    --window を空にするか --region を指定したら、モニターを撮る。
    """
    from guide.eye.screen.capture import MssCapture, WindowCapture, mss_grabber

    if args.window and sys.platform == "win32" and args.region is None:
        from guide.eye.screen.win32 import Win32WindowFinder

        grab, close = mss_grabber()
        cap = WindowCapture(Win32WindowFinder(args.window), grab)
        cap.close = close  # type: ignore[method-assign]
        log.info("watching the window whose title contains %r", args.window)
        return cap
    return MssCapture(monitor=args.monitor, region=args.region)


def _region(text: str) -> tuple[int, int, int, int]:
    parts = [int(p) for p in text.replace(" ", "").split(",")]
    if len(parts) != 4:
        raise argparse.ArgumentTypeError("region must be x,y,width,height")
    return parts[0], parts[1], parts[2], parts[3]


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    env = os.environ.get
    p = argparse.ArgumentParser(prog="guide-eye-screen", description="画面を見て神経へ送る目")
    p.add_argument("--game", default=env("GUIDE_GAME", "minecraft"))
    p.add_argument("--window", default=env("GUIDE_SCREEN_WINDOW", "Minecraft"))
    p.add_argument("--monitor", type=int, default=int(env("GUIDE_SCREEN_MONITOR", "1")))
    region = env("GUIDE_SCREEN_REGION")
    p.add_argument("--region", type=_region, default=_region(region) if region else None)
    p.add_argument("--fps", type=float, default=float(env("GUIDE_SCREEN_FPS", "4")))
    p.add_argument("--ring", type=int, default=int(env("GUIDE_SCREEN_RING", "12")))
    p.add_argument("--hub", default=env("GUIDE_HUB_URL", "ws://127.0.0.1:8765"))
    p.add_argument("--session", default=env("GUIDE_SESSION", "main"))
    p.add_argument("--save", default=env("GUIDE_SCREEN_SAVE"))
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--replay", metavar="PATH")
    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    args = parse_args(argv)
    if args.replay:
        target = Path(args.replay)
        paths = image_files(target) if target.is_dir() else [target]
        for row in replay(paths, detectors_for(args.game)):
            print(json.dumps(row, ensure_ascii=False), flush=True)
        return
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run(args))


__all__ = ["ImageFiles", "ScreenEye", "main", "replay", "run"]

if __name__ == "__main__":
    main()
