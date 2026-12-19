"""観察係を画像ファイルで試す: ``guide-observe 画像かフォルダ ...``。

神経もゲームも動かさずに、観察係(GUIDE_OBSERVER_MODEL)が画像から何を読むかと、1枚いくらかかるかを見る。
1枚ずつ前の答えを覚えたまま順に見せるので、続けて撮った画像なら「何が変わったか」も試せる。

- ``--title`` / ``--process``: 画像を撮ったウィンドウのタイトルとプロセス名(観察係に渡す文字)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from guide.dotenv import load_dotenv
from guide.observe.budget import Budget
from guide.observe.config import observe_from_env
from guide.observe.observer import Observer
from guide.observe.policy import Asker
from guide.protocol import Envelope


async def observe_files(
    paths: list[Path], title: str, process: str, model: Asker
) -> list[dict[str, object]]:
    from guide.eye.screen.capture import load_image
    from guide.eye.screen.main import IMAGE_MAX_WIDTH, to_data_uri

    got: list[Envelope] = []

    async def keep(env: Envelope) -> None:
        got.append(env)

    observer = Observer(model, Budget(per_hour=1e9), keep)
    rows: list[dict[str, object]] = []
    for i, path in enumerate(paths):
        env = Envelope(
            type="screen.frame",
            source="observe-cli@local",
            session_id="cli",
            payload={
                "window": {"key": f"cli|{process}|{title}", "title": title, "process": process},
                "frame_ref": str(path),
                "reason": "new_window" if i == 0 else "change",
                "image": to_data_uri(load_image(path), IMAGE_MAX_WIDTH),
            },
        )
        observer.offer(env)
        await observer.wait_idle()
        p = got[-1].payload
        rows.append({"file": path.name, **{k: v for k, v in p.items() if k != "window"}})
    return rows


def main(argv: Sequence[str] | None = None) -> None:
    load_dotenv()
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    ap = argparse.ArgumentParser(prog="guide-observe", description="観察係を画像ファイルで試す")
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--title", default="")
    ap.add_argument("--process", default="")
    args = ap.parse_args(argv)
    _, model, _ = observe_from_env()
    if model is None:
        raise SystemExit("GUIDE_OBSERVER_MODEL(と GUIDE_HEAD_API_KEY)を設定してください")
    from guide.eye.screen.capture import image_files

    paths: list[Path] = []
    for p in map(Path, args.paths):
        paths += image_files(p) if p.is_dir() else [p]

    async def go() -> None:
        total = 0.0
        for row in await observe_files(paths, args.title, args.process, model):
            total += float(row.get("cost") or 0)  # type: ignore[arg-type]
            print(json.dumps(row, ensure_ascii=False), flush=True)
        print(f"# {len(paths)}枚 合計 ${total:.4f}", flush=True)

    asyncio.run(go())


if __name__ == "__main__":
    main()
