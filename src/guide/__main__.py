"""神経を起動する: ``python -m guide`` または ``guide-nerve``。

設定は環境変数で渡す(Docker / k8s / Windows で共通)。
- GUIDE_HOST(既定 127.0.0.1。Dockerでは 0.0.0.0)
- GUIDE_PORT(既定 8765)
- GUIDE_RECORD_DIR(指定するとイベントをJSONLに記録する)
- GUIDE_DEBUG(1 でダッシュボードからのイベント発行を有効にする。開発用)
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

import uvicorn

from guide.hub import Hub, JsonlRecorder, create_app


def main() -> None:
    host = os.environ.get("GUIDE_HOST", "127.0.0.1")
    port = int(os.environ.get("GUIDE_PORT", "8765"))
    record_dir = os.environ.get("GUIDE_RECORD_DIR")
    recorder = None
    if record_dir:
        name = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + ".jsonl"
        recorder = JsonlRecorder(Path(record_dir) / name)
    debug = os.environ.get("GUIDE_DEBUG", "") in ("1", "true", "yes")
    app = create_app(Hub(recorder=recorder), debug=debug)
    try:
        uvicorn.run(app, host=host, port=port)
    finally:
        if recorder is not None:
            recorder.close()


if __name__ == "__main__":
    main()
