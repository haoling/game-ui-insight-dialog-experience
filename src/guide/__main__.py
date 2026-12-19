"""神経を起動する: ``python -m guide`` または ``guide-nerve``。

設定は環境変数で渡す(Docker / k8s / Windows で共通)。起動したフォルダの .env も読む。
- GUIDE_HOST(既定 127.0.0.1。Dockerでは 0.0.0.0)
- GUIDE_PORT(既定 8765)
- GUIDE_RECORD_DIR(指定するとイベントをJSONLに記録する)
- GUIDE_DB(状態ストアのSQLiteファイル。既定 guide.db。Dockerでは /data/guide.db)
- GUIDE_DEBUG(1 でダッシュボードからのイベント発行を有効にする。開発用)
- GUIDE_HEAD など頭の設定は guide.head.client.head_from_env を参照
- 画面の観察係と「撮ってよいか」の設定は guide.observe.config.observe_from_env を参照
- GUIDE_GATHER_SEC(ゲームのイベントをまとめて待つ秒数。既定 3。0 ですぐ頭を呼ぶ)
- GUIDE_OBSERVER_HINTS(観察係にModやログの値を見せるか。既定 1。観察係だけの精度を測るときは 0)
- GUIDE_CHARACTER_FILE / GUIDE_GAME_PROFILE_FILE / GUIDE_ADVANCED_FILE(プロンプトの層2〜4)
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from datetime import UTC, datetime
from pathlib import Path

import uvicorn

from guide.dotenv import load_dotenv
from guide.head import PromptLayers, head_from_env
from guide.head.prompt import DEFAULT_CHARACTER
from guide.hub import Hub, JsonlRecorder, create_app
from guide.observe.config import observe_from_env, read_model_from_env
from guide.session import SessionManager
from guide.statedb import StateDB
from guide.turn import TurnConfig

DEFAULT_GATHER_SEC = 3.0


class QuickExitServer(uvicorn.Server):
    """止めるときに接続の切断やWSハンドラの終了を待たない uvicorn。

    神経は通信の途中で切れても困るものがない(状態ストアは書くたびにコミット、記録は行単位)。
    標準の uvicorn は接続が閉じきるまで待つため、Windows ではダッシュボードの WS などで
    Ctrl+C が固まったり数秒待たされたりする。ここでは残っている処理をすぐ打ち切り、
    lifespan の後始末(セッションを閉じる)と DB・記録ファイルのクローズだけを確実に行う。
    """

    async def _wait_tasks_to_complete(self) -> None:
        tasks = list(self.server_state.tasks)
        for t in tasks:
            t.cancel()
        # 打ち切った処理の finally(ハブからの切り離しなど)だけは走らせる
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=1)


log = logging.getLogger("guide")


def _read(name: str, default: str = "") -> str:
    path = os.environ.get(name)
    return Path(path).read_text(encoding="utf-8") if path else default


def layers_from_env() -> PromptLayers:
    return PromptLayers(
        game_profile=_read("GUIDE_GAME_PROFILE_FILE"),
        character=_read("GUIDE_CHARACTER_FILE", DEFAULT_CHARACTER),
        advanced=_read("GUIDE_ADVANCED_FILE"),
    )


def turn_from_env() -> TurnConfig:
    """GUIDE_GATHER_SEC を読む。

    最初のゲームのイベントから何秒待って、同じ頃に来たイベントとまとめて頭を呼ぶか。
    """
    return TurnConfig(gather_sec=float(os.environ.get("GUIDE_GATHER_SEC") or DEFAULT_GATHER_SEC))


def main() -> None:
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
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
    read_model = read_model_from_env()
    if observer_model is None:
        log.warning("観察係なし(GUIDE_OBSERVER_MODEL が空): 画面の目のフレームは見ずに捨てます")
    else:
        log.info("観察係: %s、予算 $%.2f/時", observer_model.model, budget.per_hour)
        if read_model is not None:
            log.info("read_screen に答えるモデル: %s", read_model.model)
    sessions = SessionManager(
        hub,
        head,
        system_repair=system_repair,
        layers=layers_from_env(),
        db=db,
        policy=policy,
        observer_model=observer_model,
        read_model=read_model,
        budget=budget,
        turn=turn_from_env(),
        observer_hints=os.environ.get("GUIDE_OBSERVER_HINTS", "1").lower()
        not in ("0", "false", "no", "off"),
    )
    app = create_app(hub, debug=debug, sessions=sessions)
    try:
        # uvicorn は止めた後に Ctrl+C を投げ直すので、uvicorn.run と同じく握りつぶす
        with contextlib.suppress(KeyboardInterrupt):
            QuickExitServer(uvicorn.Config(app, host=host, port=port)).run()
    finally:
        db.close()
        if recorder is not None:
            recorder.close()


if __name__ == "__main__":
    main()
