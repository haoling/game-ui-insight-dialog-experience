"""神経を起動する: ``python -m guide`` または ``guide-nerve``。

設定は環境変数で渡す(Docker / k8s / Windows で共通)。起動したフォルダの .env も読む。
- GUIDE_HOST(既定 127.0.0.1。Dockerでは 0.0.0.0)
- GUIDE_PORT(既定 8765)
- GUIDE_RECORD_DIR(指定するとイベントをJSONLに記録する)
- GUIDE_DB(状態ストアのSQLiteファイル。既定 guide.db。Dockerでは /data/guide.db)
- GUIDE_DEBUG(1 でダッシュボードからのイベント発行を有効にする。開発用)
- GUIDE_HTTPS(self-signed で、起動のたびに自己署名の証明書を作り HTTPS でも待つ。
  スマホのブラウザでマイクを使うため。GUIDE_TLS_CERT / GUIDE_TLS_KEY で自分の証明書も使える)
- GUIDE_HTTPS_PORT(HTTPS のポート。既定は GUIDE_PORT+1 = 8766。HTTP はそのまま待つ)
- GUIDE_TOKEN(合言葉。設定すると、知っているものだけがつなげる。別のPCからつなぐときに使う)
- GUIDE_HEAD など頭の設定は guide.head.client.head_from_env を参照
- GUIDE_STT など耳(声の聞き取り)の設定は guide.ear.stt.stt_from_env を参照
- 画面の観察係と「撮ってよいか」の設定は guide.observe.config.observe_from_env を参照
- GUIDE_GATHER_SEC(ゲームのイベントをまとめて待つ秒数。既定 3。0 ですぐ頭を呼ぶ)
- 観察の頻度(低/高)の設定は guide.pace を参照。GUIDE_PACE=off で切り替えない(いつも高と同じ速さ)
- GUIDE_OBSERVER_HINTS(観察係にModやログの値を見せるか。既定 1。観察係だけの精度を測るときは 0)
- GUIDE_CHARACTER_FILE / GUIDE_GAME_PROFILE_FILE / GUIDE_ADVANCED_FILE(プロンプトの層2〜4)
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import socket
from collections.abc import Generator, Mapping
from datetime import UTC, datetime
from pathlib import Path

import uvicorn

from guide import tls
from guide.dotenv import load_dotenv
from guide.ear.stt import stt_from_env
from guide.head import PromptLayers, head_from_env
from guide.head.prompt import DEFAULT_CHARACTER
from guide.hub import Hub, JsonlRecorder, create_app
from guide.mouth.voicevox import DEFAULT_URL as DEFAULT_TTS_URL
from guide.mouth.voicevox import VoicevoxEngine, voice_from_env
from guide.observe.config import observe_from_env
from guide.pace import PaceConfig
from guide.session import SessionManager
from guide.statedb import StateDB
from guide.tls import Cert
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


def pace_from_env() -> PaceConfig | None:
    """観察の頻度。既定は低で始まり、頭が set_observe_mode で高に切り替える。

    GUIDE_PACE=off で使わない。
    """
    if (os.environ.get("GUIDE_PACE") or "on").lower() in ("0", "off", "false", "no"):
        return None
    return PaceConfig.from_env()


LOOPBACK = ("127.0.0.1", "localhost", "::1")


def lan_address() -> str | None:
    """このPCの同じネットワーク向けのアドレス(分からなければ None)。

    UDPの connect は経路を選ぶだけで、実際には何も送らない。
    """
    with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("192.0.2.1", 9))
        addr = str(s.getsockname()[0])
        if not addr.startswith("127."):
            return addr
    return None


def announce(host: str, port: int, token: str | None) -> None:
    """どこから開けるかと、合言葉なしで外に開いていないかを知らせる。"""
    if host in LOOPBACK:
        log.info("ダッシュボード: http://127.0.0.1:%d/dashboard(このPCからだけ)", port)
        return
    shown = host if host not in ("0.0.0.0", "::", "") else (lan_address() or "<このPCのアドレス>")
    q = "?token=<合言葉>" if token else ""
    log.info("ダッシュボード: http://%s:%d/dashboard%s", shown, port, q)
    log.info("スマホで鳴らす口: http://%s:%d/mouth%s", shown, port, q)
    log.info("目・Mod・プラグインの接続先: ws://%s:%d", shown, port)
    if not token:
        log.warning(
            "GUIDE_TOKEN が空のまま %s で待ち受けています。同じネットワークの誰でも"
            "ダッシュボードや画面に触れられます。"
            "別のPCからつなぐなら GUIDE_TOKEN を設定してください",
            host,
        )


class SideServer(QuickExitServer):
    """もう1つの待ち口(HTTPS)。Ctrl+C は本体の uvicorn が受け、止めるときは本体が止める。"""

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        yield


def https_from_env(
    host: str, port: int, env: Mapping[str, str] | None = None
) -> tuple[Cert, int] | None:
    """HTTPS でも待つなら(証明書, ポート)。"""
    e = os.environ if env is None else env
    certfile, keyfile = e.get("GUIDE_TLS_CERT") or "", e.get("GUIDE_TLS_KEY") or ""
    mode = (e.get("GUIDE_HTTPS") or "").strip().lower()
    https_port = int(e.get("GUIDE_HTTPS_PORT") or port + 1)
    if certfile and keyfile:
        return tls.from_files(certfile, keyfile), https_port
    if mode in ("", "0", "off", "false", "no"):
        return None
    if mode not in ("self-signed", "selfsigned", "1", "on", "true", "yes"):
        raise ValueError(f"GUIDE_HTTPS must be self-signed or off, got {mode!r}")
    names = tls.local_names(lan_address() if host not in LOOPBACK else None)
    if host not in ("0.0.0.0", "::", "", *LOOPBACK):
        names.append(host)
    return tls.self_signed(names), https_port


def announce_https(host: str, https_port: int, cert: Cert, token: str | None) -> None:
    shown = "127.0.0.1"
    if host not in LOOPBACK:
        shown = host if host not in ("0.0.0.0", "::", "") else (lan_address() or shown)
    q = "?token=<合言葉>" if token else ""
    log.info("HTTPS でも待ちます: https://%s:%d/mouth%s(マイクはこちらで)", shown, https_port, q)
    if cert.names:
        log.info(
            "自己署名の証明書を作りました。初めて開くとブラウザが警告するので「詳細」から進みます。"
            "指紋 SHA-256 %s",
            cert.fingerprint,
        )


async def serve(http: uvicorn.Server, https: uvicorn.Server | None) -> None:
    side: asyncio.Task[None] | None = None
    if https is not None:

        async def run_https() -> None:
            try:
                await https.serve()
            except SystemExit:  # ポートが使われているなど。HTTP はそのまま動かす
                log.error("HTTPS で待てませんでした(%s)。HTTP だけで動きます", https.config.port)

        side = asyncio.create_task(run_https(), name="https")
    try:
        await http.serve()
    finally:
        if https is not None and side is not None:
            https.should_exit = True
            with contextlib.suppress(Exception):
                await asyncio.wait_for(side, timeout=3)


def main() -> None:
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    host = os.environ.get("GUIDE_HOST", "127.0.0.1")
    port = int(os.environ.get("GUIDE_PORT", "8765"))
    token = os.environ.get("GUIDE_TOKEN") or None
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
    if observer_model is None:
        log.warning("観察係なし(GUIDE_OBSERVER_MODEL が空): 画面の目のフレームは見ずに捨てます")
    else:
        log.info("観察係: %s、予算 $%.2f/時", observer_model.model, budget.per_hour)
    stt, stt_config = stt_from_env()
    if stt is None:
        log.info("耳なし(GUIDE_STT=off かAPIキーなし): 声で話しかけても聞き取りません")
    else:
        log.info("耳: %s(%s)", stt.model, stt_config.lang or "言語は自動")
    sessions = SessionManager(
        hub,
        head,
        system_repair=system_repair,
        layers=layers_from_env(),
        db=db,
        policy=policy,
        observer_model=observer_model,
        budget=budget,
        turn=turn_from_env(),
        pace=pace_from_env(),
        stt=stt,
        stt_config=stt_config,
        observer_hints=os.environ.get("GUIDE_OBSERVER_HINTS", "1").lower()
        not in ("0", "false", "no", "off"),
    )
    tts = VoicevoxEngine(os.environ.get("GUIDE_TTS_URL") or DEFAULT_TTS_URL)
    app = create_app(
        hub,
        debug=debug,
        sessions=sessions,
        token=token,
        tts=tts,
        voice=voice_from_env(os.environ),
    )
    announce(host, port, token)
    secure = https_from_env(host, port)
    https: uvicorn.Server | None = None
    if secure is not None:
        cert, https_port = secure
        https = SideServer(
            uvicorn.Config(
                app,
                host=host,
                port=https_port,
                lifespan="off",  # セッションの後始末は本体の1回だけ
                ssl_certfile=str(cert.certfile),
                ssl_keyfile=str(cert.keyfile),
            )
        )
        announce_https(host, https_port, cert, token)
    try:
        # uvicorn は止めた後に Ctrl+C を投げ直すので、uvicorn.run と同じく握りつぶす
        with contextlib.suppress(KeyboardInterrupt):
            asyncio.run(serve(QuickExitServer(uvicorn.Config(app, host=host, port=port)), https))
    finally:
        db.close()
        if recorder is not None:
            recorder.close()


if __name__ == "__main__":
    main()
