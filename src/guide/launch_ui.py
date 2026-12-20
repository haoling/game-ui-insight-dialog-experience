"""ランチャーの画面: 設定(``.env`` と ``guide-launch.toml``)と、起動・停止・出力。

``guide-launch`` が ``http://127.0.0.1:8760/`` で出し、ブラウザで開く。

- このPCからしか開けない(127.0.0.1 で待ち受け、Host ヘッダも確かめる)
- 起動するたびに作る鍵を、ブラウザを開くアドレスに付けて渡し、クッキーにする。
  鍵の無いページ(よそのサイトなど)からは設定もコマンドも触れない
  (画面からはプラグインのコマンドを書けるので、ここが破られると何でも実行できてしまうため)
- 変更の要求には ``X-Guide-Launch`` ヘッダを付ける(よそのサイトのフォームからは送れない)
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import secrets
import socket
import webbrowser
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from guide.dotenv import parse_dotenv
from guide.launch import (
    BUILTINS,
    IS_WINDOWS,
    LAUNCH,
    ConfigError,
    LaunchConfig,
    Output,
    Supervisor,
    child_env,
    dashboard_url,
    dump_config,
    hub_url,
    on_sigterm,
    own_scripts,
    parse_config,
    read_config_data,
    read_dotenv,
    update_dotenv,
)
from guide.mouth.player import default_player
from guide.mouth.voicevox import DEFAULT_URL as DEFAULT_TTS_URL
from guide.mouth.voicevox import EngineError, Voice, VoicevoxEngine

COOKIE = "guide_launch"
HEADER = "x-guide-launch"


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    group: str
    help: str = ""
    kind: str = "text"  # text / secret / select / check / voice(声の一覧から選ぶ)
    options: tuple[tuple[str, str], ...] = ()
    placeholder: str = ""
    advanced: bool = False


FIELDS: tuple[Field, ...] = (
    Field(
        "GUIDE_HEAD",
        "AIにつなぐ",
        "AI",
        "「つながない」は決まった返事だけのお試し用。話すには OpenRouter などのAPIキーが要ります",
        kind="select",
        options=(("fake", "つながない(お試し)"), ("openai", "つなぐ(OpenRouter など)")),
    ),
    Field(
        "GUIDE_HEAD_API_KEY",
        "APIキー",
        "AI",
        "OpenRouter なら https://openrouter.ai/keys で作れます(sk-or- で始まる文字列)",
        kind="secret",
        placeholder="sk-or-...",
    ),
    Field(
        "GUIDE_HEAD_MODEL",
        "話すAIのモデル",
        "AI",
        "画像を読めるモデルにします",
        placeholder="google/gemini-2.5-flash",
    ),
    Field(
        "GUIDE_OBSERVER_MODEL",
        "画面を見るAIのモデル(観察係)",
        "AI",
        "空なら画面は見ません。画像を読めるモデルにします",
        placeholder="google/gemini-2.5-flash",
    ),
    Field(
        "GUIDE_OBSERVER_BUDGET",
        "画面を見るAIの予算(1時間あたりのドル)",
        "AI",
        placeholder="1.0",
    ),
    Field(
        "GUIDE_SYSTEM_MODEL",
        "裏方のモデル",
        "AI",
        "撮ってよい画面かの判断や、返事が壊れたときの直しに使います。空でも動きます",
        placeholder="google/gemini-2.5-flash-lite",
    ),
    Field(
        "GUIDE_HEAD_BASE_URL",
        "AIの接続先",
        "AI",
        "OpenRouter 以外の OpenAI 互換APIを使うときだけ",
        placeholder="https://openrouter.ai/api/v1",
        advanced=True,
    ),
    Field(
        "GUIDE_HOST",
        "ほかの機器からつなぐ",
        "つなぎ方",
        "スマホや別のPCからつなぐなら「つなぐ」にして、合言葉を決めます",
        kind="select",
        options=(("", "このPCだけ"), ("0.0.0.0", "ほかのPC・スマホからもつなぐ")),
    ),
    Field(
        "GUIDE_TOKEN",
        "合言葉",
        "つなぎ方",
        "ほかの機器からつなぐときは必ず決めます。目・Mod・ダッシュボードにも同じものを渡します",
        kind="secret",
    ),
    Field(
        "GUIDE_HTTPS",
        "HTTPS でも待つ(自己署名の証明書)",
        "つなぎ方",
        "スマホのブラウザでマイクを使うときに。起動のたびに証明書を作り、ポート 8766 で待ちます。"
        "初めて開くとブラウザが警告するので「詳細」から進みます",
        kind="check",
    ),
    Field("GUIDE_PORT", "ポート", "つなぎ方", placeholder="8765", advanced=True),
    Field(
        "GUIDE_HUB_URL",
        "別のPCの神経のアドレス",
        "つなぎ方",
        "神経をこのPCで動かさないときだけ(例 ws://192.168.1.10:8765)",
        placeholder="ws://192.168.1.10:8765",
        advanced=True,
    ),
    Field(
        "GUIDE_CAPTURE_ALLOW",
        "必ず撮るウィンドウ",
        "画面",
        "プロセス名かタイトルの一部をカンマ区切りで(例 javaw.exe)",
        placeholder="javaw.exe",
    ),
    Field(
        "GUIDE_CAPTURE_DENY",
        "撮らないウィンドウ",
        "画面",
        "プロセス名かタイトルの一部をカンマ区切りで",
    ),
    Field(
        "GUIDE_MINECRAFT_LOG",
        "Minecraft の latest.log の場所",
        "Minecraft",
        "CurseForge なら Instances\\<パック>\\logs\\latest.log。空なら公式ランチャーの場所",
        placeholder="C:\\Users\\you\\curseforge\\minecraft\\Instances\\MyPack\\logs\\latest.log",
    ),
    Field(
        "GUIDE_TTS_SPEAKER",
        "声",
        "声",
        "VOICEVOX を起動しておくと一覧から選べます。選ぶと下の「声の読み上げ」も使うになります",
        kind="voice",
    ),
    Field(
        "GUIDE_TTS_SPEED",
        "話す速さ",
        "声",
        "1.0 がふつう。1.2 で少し速く",
        placeholder="1.0",
    ),
    Field(
        "GUIDE_TTS_VOLUME",
        "声の大きさ",
        "声",
        "1.0 がふつう",
        placeholder="1.0",
    ),
    Field(
        "GUIDE_TTS_URL",
        "読み上げエンジンのアドレス",
        "声",
        "VOICEVOX 以外の互換エンジンを使うときだけ(AivisSpeech は http://127.0.0.1:10101)",
        placeholder="http://127.0.0.1:50021",
        advanced=True,
    ),
    Field(
        "GUIDE_EAR_KEY",
        "押して話すキー",
        "耳",
        "押しているあいだ、マイクの声をAIに届けます。ゲームで使っていないキーにします"
        "(キーはゲームにもそのまま届きます)。選ぶと下の「声で話しかける」も使うになります",
        kind="select",
        options=(
            ("", "使わない"),
            ("rctrl", "右Ctrl"),
            ("ralt", "右Alt"),
            ("mouse4", "マウスの戻るボタン"),
            ("mouse5", "マウスの進むボタン"),
            ("capslock", "CapsLock"),
            ("f9", "F9"),
        ),
    ),
    Field(
        "GUIDE_STT_MODEL",
        "声を文字にするモデル",
        "耳",
        "OpenRouter のモデル名。話すAIと同じAPIキーを使います",
        placeholder="deepgram/nova-3",
    ),
    Field(
        "GUIDE_STT_KEYTERMS",
        "聞き取ってほしい言葉",
        "耳",
        "ゲームの固有名詞などをカンマ区切りで(例 メカニズム,エンドフィールド)。対応するモデルだけ",
    ),
    Field(
        "GUIDE_EAR_DEVICE",
        "マイク",
        "耳",
        "空ならふだん使うマイク。番号は guide-ear --list-devices で調べられます",
        advanced=True,
    ),
    Field(
        "GUIDE_STT",
        "声の聞き取り",
        "耳",
        "「自動」はAPIキーがあれば聞き取ります",
        kind="select",
        options=(("", "自動"), ("off", "聞き取らない")),
        advanced=True,
    ),
    Field(
        "GUIDE_RECORD_DIR",
        "記録を残すフォルダ",
        "記録",
        "指定すると出来事をJSONLに残します(不具合の調査用。大きくなります)",
        placeholder="recordings",
        advanced=True,
    ),
    Field(
        "GUIDE_DEBUG",
        "開発用の機能",
        "記録",
        "ダッシュボードから出来事を作れるようにします",
        kind="check",
        advanced=True,
    ),
)
FIELD_KEYS = {f.key for f in FIELDS}


def split_command(text: str) -> list[str]:
    """1行のコマンドを並びにする。空白で区切り、"..." でくくった中の空白は区切らない。

    Windows のパスの ``\\`` はそのまま(shlex と違い、逃がし文字として扱わない)。
    """
    out: list[str] = []
    cur: list[str] = []
    quoted = False
    has = False
    for c in text:
        if c == '"':
            quoted = not quoted
            has = True
        elif c.isspace() and not quoted:
            if has:
                out.append("".join(cur))
            cur, has = [], False
        else:
            cur.append(c)
            has = True
    if has:
        out.append("".join(cur))
    return out


def join_command(parts: list[str]) -> str:
    return " ".join(f'"{p}"' if (not p or any(c.isspace() for c in p)) else p for p in parts)


class LauncherState:
    def __init__(
        self,
        *,
        sup: Supervisor,
        config_path: Path,
        env_file: Path,
        base_env: Mapping[str, str],
        key: str,
        quit_event: asyncio.Event,
    ) -> None:
        self.sup = sup
        self.config_path = config_path
        self.env_file = env_file
        self.base_env = dict(base_env)
        self.key = key
        self.quit = quit_event
        self.port = 0

    def env(self) -> dict[str, str]:
        return child_env(self.base_env, self.env_file)

    # ---- 設定 ----

    def settings(self) -> dict[str, Any]:
        dotenv = read_dotenv(self.env_file)
        fields: list[dict[str, Any]] = []
        for f in FIELDS:
            value = dotenv.get(f.key, "")
            item: dict[str, Any] = {
                "key": f.key,
                "label": f.label,
                "group": f.group,
                "help": f.help,
                "kind": f.kind,
                "options": [list(o) for o in f.options],
                "placeholder": f.placeholder,
                "advanced": f.advanced,
                "overridden": f.key in self.base_env,
            }
            if f.kind == "secret":
                item["set"] = bool(value)
            else:
                item["value"] = value
            fields.append(item)
        data = read_config_data(self.config_path, {**dotenv, **self.base_env})
        procs: list[dict[str, Any]] = []
        for raw in data.get("process", []):
            p: dict[str, Any] = raw
            run = p.get("run")
            name = str(p.get("name") or run or "")
            entry: dict[str, Any] = {
                "name": name,
                "enabled": p.get("enabled", True) is not False,
                "restart": p.get("restart", True) is not False,
            }
            if run is not None:
                entry["run"] = str(run)
                entry["label"] = BUILTINS.get(str(run), str(run))
            else:
                cmd = p.get("command", [])
                entry["command"] = join_command([cmd] if isinstance(cmd, str) else list(cmd))
            procs.append(entry)
        present = {p.get("run") for p in procs}
        for run, label in BUILTINS.items():
            if run not in present:
                procs.append(
                    {"name": run, "run": run, "label": label, "enabled": False, "restart": True}
                )
        return {
            "fields": fields,
            "processes": procs,
            "open_dashboard": bool(data.get("open_dashboard", False)),
            "autostart": data.get("autostart", True) is not False,
            "log_dir": str(data.get("log_dir") or ""),
            "env_file": str(self.env_file.resolve()),
            "config_file": str(self.config_path.resolve()),
            "windows": IS_WINDOWS,
        }

    def save(self, body: Mapping[str, Any]) -> LaunchConfig:
        """画面から届いた設定を確かめてから、.env と guide-launch.toml に書く。"""
        env_updates: dict[str, str | None] = {}
        raw_env = body.get("env", {})
        if not isinstance(raw_env, dict):
            raise ConfigError("env の形が違います")
        for k, v in raw_env.items():  # pyright: ignore[reportUnknownVariableType]
            key = str(k)  # pyright: ignore[reportUnknownArgumentType]
            if key not in FIELD_KEYS:
                raise ConfigError(f"知らない設定です: {key}")
            if v is not None and not isinstance(v, str):
                raise ConfigError(f"{key} の値は文字列にしてください")
            if isinstance(v, str) and ("\n" in v or "\r" in v):
                raise ConfigError(f"{key} に改行は入れられません")
            env_updates[key] = v.strip() if isinstance(v, str) else None

        old = read_config_data(self.config_path, self.env())
        old_by_name: dict[str, dict[str, Any]] = {}
        for raw in old.get("process", []):
            p: dict[str, Any] = raw
            old_by_name[str(p.get("name") or p.get("run") or "")] = p
        procs: list[dict[str, Any]] = []
        raw_procs = body.get("processes", [])
        if not isinstance(raw_procs, list):
            raise ConfigError("processes の形が違います")
        for raw in raw_procs:  # pyright: ignore[reportUnknownVariableType]
            if not isinstance(raw, dict):
                raise ConfigError("processes の形が違います")
            item: dict[str, Any] = raw  # pyright: ignore[reportUnknownVariableType]
            name = str(item.get("name") or "").strip()
            run = item.get("run")
            # 画面に出していない欄(args・env・cwd など)は前の設定から引き継ぐ
            entry: dict[str, Any] = dict(old_by_name.get(name, {}))
            if run:
                entry.pop("command", None)
                entry["run"] = str(run)
                if name != run:
                    entry["name"] = name
                else:
                    entry.pop("name", None)
            else:
                command = split_command(str(item.get("command") or ""))
                if not name:
                    raise ConfigError("プラグインに名前を付けてください")
                if not command:
                    raise ConfigError(f"{name}: コマンドを書いてください")
                entry.pop("run", None)
                entry["name"] = name
                entry["command"] = command
                if "args" in entry and name not in old_by_name:
                    entry.pop("args")
            entry["enabled"] = bool(item.get("enabled", True))
            if item.get("restart", True):
                entry.pop("restart", None)
            else:
                entry["restart"] = False
            procs.append(entry)
        data: dict[str, Any] = {k: v for k, v in old.items() if k != "process"}
        data["open_dashboard"] = bool(body.get("open_dashboard", False))
        data["autostart"] = bool(body.get("autostart", True))
        log_dir = str(body.get("log_dir") or "").strip()
        if log_dir:
            data["log_dir"] = log_dir
        else:
            data.pop("log_dir", None)
        data["process"] = procs

        # 書く前に、新しい設定で読めるか確かめる
        new_env_text = update_dotenv(
            self.env_file.read_text(encoding="utf-8-sig") if self.env_file.is_file() else "",
            env_updates,
        )
        merged = {**parse_dotenv(new_env_text), **self.base_env}
        values = {"hub": merged.get("GUIDE_HUB_URL") or hub_url(merged), "python": ""}
        config = parse_config(data, scripts=own_scripts(), values=values)
        if env_updates:
            self.env_file.write_text(new_env_text, encoding="utf-8")
        self.config_path.write_text(dump_config(data), encoding="utf-8")
        # {hub} の置き換えは子どもを起動するときの値で
        return config

    # ---- 状態 ----

    def state(self, since: int) -> dict[str, Any]:
        env = self.env()
        procs: list[dict[str, Any]] = []
        for c in self.sup.children.values():
            procs.append(
                {
                    "name": c.spec.name,
                    "label": BUILTINS.get(c.spec.run or "", c.spec.name),
                    "enabled": c.spec.enabled,
                    "state": c.state if c.active or c.state == "failed" else "stopped",
                    "active": c.active,
                    "last_code": c.last_code,
                    "restarts": c.restarts,
                    "nerve": c.spec.is_nerve,
                }
            )
        nerve = any(c.spec.is_nerve and c.state == "running" for c in self.sup.children.values())
        return {
            "processes": procs,
            "logs": [{"seq": s, "name": n, "text": t} for s, n, t in self.sup.out.since(since)],
            "seq": self.sup.out.seq,
            "dashboard": dashboard_url(env) if nerve else None,
        }


VOICE_SAMPLE = "こんにちは。この声で、返事を読み上げます。"


def create_app(st: LauncherState) -> FastAPI:
    app = FastAPI(title="GUIDE launcher", docs_url=None, redoc_url=None, openapi_url=None)

    def host_ok(request: Request) -> bool:
        host = request.headers.get("host", "")
        return host in (f"127.0.0.1:{st.port}", f"localhost:{st.port}")

    def authed(request: Request) -> bool:
        given = request.cookies.get(COOKIE, "")
        return bool(given) and hmac.compare_digest(given.encode(), st.key.encode())

    @app.middleware("http")
    async def guard(  # pyright: ignore[reportUnusedFunction]
        request: Request, call_next: Callable[[Request], Any]
    ) -> Response:
        if not host_ok(request):
            return Response("forbidden", status_code=403)
        path = request.url.path
        if path.startswith("/api/"):
            if not authed(request):
                return JSONResponse({"error": "鍵がありません"}, status_code=403)
            if request.method != "GET" and request.headers.get(HEADER) != "1":
                return JSONResponse({"error": "ヘッダがありません"}, status_code=403)
        response: Response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.get("/", response_model=None)
    async def index(request: Request, key: str = "") -> Response:  # pyright: ignore[reportUnusedFunction]
        if key:
            if not hmac.compare_digest(key.encode(), st.key.encode()):
                return HTMLResponse(_NO_KEY, status_code=403)
            r = RedirectResponse("/", status_code=303)
            r.set_cookie(COOKIE, st.key, httponly=True, samesite="strict")
            return r
        if not authed(request):
            return HTMLResponse(_NO_KEY, status_code=403)
        html = files("guide").joinpath("static/launch.html").read_text(encoding="utf-8")
        return HTMLResponse(html)

    @app.get("/api/state")
    async def state(since: int = 0) -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        return st.state(since)

    @app.get("/api/settings")
    async def get_settings() -> dict[str, Any]:  # pyright: ignore[reportUnusedFunction]
        try:
            return {"ok": True, **st.settings()}
        except ConfigError as e:
            return {"ok": False, "error": str(e)}

    @app.post("/api/settings")
    async def post_settings(request: Request) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        body = await request.json()
        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "error": "形が違います"}, status_code=400)
        try:
            config = st.save(body)  # pyright: ignore[reportUnknownArgumentType]
        except (ConfigError, OSError) as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
        st.sup.set_config(config)
        st.sup.out.line(
            LAUNCH, "設定を保存しました。動いているものは、起動し直すと新しい設定になります"
        )
        return JSONResponse({"ok": True})

    async def _act(action: str, name: str | None) -> JSONResponse:
        sup = st.sup
        if name is not None and name not in sup.children:
            return JSONResponse({"ok": False, "error": f"{name} はありません"}, status_code=404)
        if action == "start":
            if name is None:
                asyncio.create_task(sup.start_all())  # noqa: RUF006
            else:
                sup.start(name)
        elif action == "stop":
            if name is None:
                await sup.stop_all()
            else:
                await sup.children[name].stop()
        elif action == "restart":
            if name is None:
                await sup.stop_all()
                asyncio.create_task(sup.start_all())  # noqa: RUF006
            else:
                await sup.children[name].stop()
                sup.start(name)
        return JSONResponse({"ok": True})

    def _engine_url(url: str) -> str:
        url = (url or st.env().get("GUIDE_TTS_URL") or DEFAULT_TTS_URL).strip()
        if not url.startswith(("http://", "https://")):
            raise EngineError(f"{url} は http:// か https:// で始まるアドレスにしてください")
        return url

    @app.get("/api/voices")
    async def voices(url: str = "") -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """読み上げエンジンの声の一覧。"""
        try:
            engine = VoicevoxEngine(_engine_url(url), timeout=5.0)
            try:
                found = await engine.speakers()
            finally:
                await engine.aclose()
        except EngineError as e:
            return JSONResponse({"ok": False, "error": str(e)})
        return JSONResponse({"ok": True, "voices": found})

    @app.post("/api/voice-test")
    async def voice_test(request: Request) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """選んだ声で見本を読み、このPCで鳴らす。"""
        body = await request.json()
        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "error": "形が違います"}, status_code=400)
        b: dict[str, Any] = body  # pyright: ignore[reportUnknownVariableType]
        try:
            voice = Voice(
                speaker=int(b.get("speaker") or 3),
                speed=float(b.get("speed") or 1.0),
                volume=float(b.get("volume") or 1.0),
            )
        except (TypeError, ValueError):
            return JSONResponse({"ok": False, "error": "声の番号・速さ・大きさは数で入れます"})
        player = default_player()
        if player is None:
            return JSONResponse({"ok": False, "error": "このPCでは音を鳴らせません"})
        try:
            engine = VoicevoxEngine(_engine_url(str(b.get("url") or "")), timeout=15.0)
            try:
                wav = await engine.synthesize(VOICE_SAMPLE, voice)
            finally:
                await engine.aclose()
        except EngineError as e:
            return JSONResponse({"ok": False, "error": str(e)})
        await player.play(wav)
        return JSONResponse({"ok": True})

    @app.post("/api/{action}")
    async def act_all(action: str) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        if action == "quit":
            st.quit.set()
            return JSONResponse({"ok": True})
        if action not in ("start", "stop", "restart"):
            return JSONResponse({"ok": False}, status_code=404)
        return await _act(action, None)

    @app.post("/api/{action}/{name}")
    async def act_one(action: str, name: str) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        if action not in ("start", "stop", "restart"):
            return JSONResponse({"ok": False}, status_code=404)
        return await _act(action, name)

    return app


_NO_KEY = """<!doctype html><meta charset="utf-8"><title>GUIDE</title>
<body style="font-family:system-ui;background:#0f1115;color:#e6e8ee;padding:2em">
<h1>GUIDE ランチャー</h1>
<p>この画面は、ランチャーの黒い窓に出ているアドレスから開いてください
(起動するたびに変わる鍵が付いています)。</p></body>"""


class _Server(uvicorn.Server):
    """Ctrl+C はランチャーが受ける(uvicorn には横取りさせない)。"""

    def capture_signals(self) -> contextlib.AbstractContextManager[None]:  # pyright: ignore[reportIncompatibleMethodOverride]
        return contextlib.nullcontext()


def _free_port(start: int) -> int:
    for port in range(start, start + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise OSError(f"{start}〜{start + 19} のポートがすべて使われています")


async def serve(
    *,
    out: Output,
    config: LaunchConfig,
    config_path: Path,
    env_file: Path,
    base_env: Mapping[str, str],
    port: int,
    open_browser: bool,
    first_run: bool,
) -> None:
    quit_event = asyncio.Event()
    holder: dict[str, LauncherState] = {}
    sup = Supervisor(config, out, lambda: holder["st"].env())
    st = LauncherState(
        sup=sup,
        config_path=config_path,
        env_file=env_file,
        base_env=base_env,
        key=secrets.token_urlsafe(24),
        quit_event=quit_event,
    )
    holder["st"] = st
    st.port = _free_port(port)
    server = _Server(
        uvicorn.Config(create_app(st), host="127.0.0.1", port=st.port, log_level="warning")
    )
    on_sigterm()
    server_task = asyncio.create_task(server.serve())
    url = f"http://127.0.0.1:{st.port}/?key={st.key}"
    try:
        while not server.started and not server_task.done():
            await asyncio.sleep(0.05)
        if server_task.done():
            server_task.result()
            return
        out.line(LAUNCH, f"設定と起動の画面: {url}")
        out.line(LAUNCH, "止めるときは画面の「終了」か、この窓で Ctrl+C を押すか、窓を閉じます")
        if open_browser:
            with contextlib.suppress(Exception):
                webbrowser.open(url)
        if first_run:
            out.line(LAUNCH, "はじめての起動です。画面で設定してから「全部起動」を押してください")
        elif config.autostart and config.enabled:
            asyncio.create_task(sup.start_all())  # noqa: RUF006
        await quit_event.wait()
    finally:
        await sup.stop_all()
        server.should_exit = True
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await asyncio.wait_for(server_task, 3)
