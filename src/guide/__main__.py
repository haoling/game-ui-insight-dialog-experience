"""神経を起動する: ``python -m guide`` または ``guide-nerve``。

設定は環境変数で渡す(Docker / k8s / Windows で共通)。起動したフォルダの .env も読む。
- GUIDE_HOST(既定 127.0.0.1。Dockerでは 0.0.0.0)
- GUIDE_PORT(既定 8765)
- GUIDE_RECORD_DIR(指定するとイベントをJSONLに記録する)
- GUIDE_DB(状態ストアのSQLiteファイル。既定 guide.db。Dockerでは /data/guide.db)
- GUIDE_DEBUG(1 でダッシュボードからのイベント発行を有効にする。開発用)
- GUIDE_HEAD など頭の設定は guide.head.client.head_from_env を参照
- 画面の観察係と「撮ってよいか」の設定は guide.observe.config.observe_from_env を参照
- GUIDE_CHARACTER_FILE / GUIDE_GAME_PROFILE_FILE / GUIDE_ADVANCED_FILE(プロンプトの層2〜4)
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

import uvicorn

from guide.dotenv import load_dotenv
from guide.head import PromptLayers, head_from_env
from guide.head.prompt import DEFAULT_CHARACTER
from guide.hub import Hub, JsonlRecorder, create_app
from guide.observe.config import observe_from_env
from guide.session import SessionManager
from guide.statedb import StateDB


def _read(name: str, default: str = "") -> str:
    path = os.environ.get(name)
    return Path(path).read_text(encoding="utf-8") if path else default


def layers_from_env() -> PromptLayers:
    return PromptLayers(
        game_profile=_read("GUIDE_GAME_PROFILE_FILE"),
        character=_read("GUIDE_CHARACTER_FILE", DEFAULT_CHARACTER),
        advanced=_read("GUIDE_ADVANCED_FILE"),
    )


def main() -> None:
    load_dotenv()
    host = os.environ.get("GUIDE_HOST", "127.0.0.1")
    port = int(os.environ.get("GUIDE_PORT", "8765"))
    record_dir = os.environ.get("GUIDE_RECORD_DIR")
    recorder = None
    if record_dir:
        name = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + ".jsonl"
        recorder = JsonlRecorder(Path(record_dir) / name)
    debug = os.environ.get("GUIDE_DEBUG", "") in ("1", "true", "yes")
    hub = Hub(recorder=recorder)
    db = StateDB(os.environ.get("GUIDE_DB") or "guide.db")
    head, system_repair = head_from_env()
    policy, observer_model, budget = observe_from_env(db=db)
    sessions = SessionManager(
        hub,
        head,
        system_repair=system_repair,
        layers=layers_from_env(),
        db=db,
        policy=policy,
        observer_model=observer_model,
        budget=budget,
    )
    app = create_app(hub, debug=debug, sessions=sessions)
    try:
        uvicorn.run(app, host=host, port=port)
    finally:
        db.close()
        if recorder is not None:
            recorder.close()


if __name__ == "__main__":
    main()
