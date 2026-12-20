"""神経・目・プラグインをまとめて起動するランチャー: ``guide-launch``。

Windows ではリポジトリの ``guide.cmd`` をダブルクリックすると、これが動く。

- ブラウザに設定と起動・停止の画面(``guide.launch_ui``)を開く。``--no-ui`` なら窓だけで動く
- 何を起動するかは ``guide-launch.toml``(``--config`` / GUIDE_LAUNCH_FILE で別の場所)。
  画面から保存するとこのファイルと ``.env`` に書く。無ければ、神経と画面の目(Windowsのとき)と、
  GUIDE_MINECRAFT_LOG があれば Minecraft のログの目
- 起動するたびに ``.env`` を読み直して子どもに渡す(画面で変えた設定は、起動し直せば効く)。
  ランチャーを起動したときにすでにあった環境変数のほうが勝つ
- 神経を起動するときは、神経が応答してから(/healthz)ほかを起動する。GUIDE_HUB_URL が無ければ
  その神経のアドレスを子どもに渡す
- 子どもの出力は名前を前に付けて1つの窓と画面にまとめる。``log_dir`` を書けばファイルにも残す
- 落ちたものは間隔を伸ばしながら起動し直す(``restart = false`` で起動し直さない)
- Ctrl+C か窓を閉じると全部止める。Windows では Ctrl+Break を送り(神経はDBを閉じて終わる)、
  止まらなければ数秒後に強制終了する

設定ファイルの書き方は ``guide-launch.example.toml`` を参照。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import importlib.metadata
import json
import os
import signal
import subprocess
import sys
import time
import tomllib
import urllib.request
import webbrowser
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from guide.dotenv import parse_dotenv

DEFAULT_CONFIG = "guide-launch.toml"
DEFAULT_UI_PORT = 8760
STOP_TIMEOUT = 8.0
BACKOFF_MAX = 60.0
STABLE_SEC = 60.0
LOG_KEEP = 3000
COLORS = ("36", "32", "35", "33", "34", "96", "92", "95", "93", "94")
IS_WINDOWS = sys.platform == "win32"
CREATE_NEW_PROCESS_GROUP = 0x00000200  # subprocess の同名の定数(Windows にしか無い)
LAUNCH = "launch"

# 画面で名前を出す、このパッケージのコマンド
BUILTINS: dict[str, str] = {
    "guide-nerve": "神経(ハブ)",
    "guide-eye-screen": "画面の目",
    "guide-eye-minecraft": "Minecraft のログの目",
    "guide-mouth": "声の読み上げ(VOICEVOX)",
    "guide-consult": "攻略の相談役(作戦係・調査係)",
}


class ConfigError(Exception):
    pass


@dataclass
class ProcessSpec:
    """起動するもの1つ。``run`` はこのパッケージのコマンド名、``command`` は任意のコマンド。"""

    name: str
    command: list[str]
    env: dict[str, str] = field(default_factory=dict[str, str])
    cwd: str | None = None
    restart: bool = True
    is_nerve: bool = False
    enabled: bool = True
    run: str | None = None


@dataclass
class LaunchConfig:
    processes: list[ProcessSpec]
    open_dashboard: bool = False
    log_dir: str | None = None
    wait_nerve_sec: float = 30.0
    autostart: bool = True

    @property
    def enabled(self) -> list[ProcessSpec]:
        return [p for p in self.processes if p.enabled]


def own_scripts() -> dict[str, str]:
    """このパッケージのコマンド名 → ``モジュール:関数``(pyproject の [project.scripts])。"""
    out: dict[str, str] = {}
    with contextlib.suppress(importlib.metadata.PackageNotFoundError):
        for ep in importlib.metadata.distribution("guide").entry_points:
            if ep.group == "console_scripts":
                out[ep.name] = ep.value
    return out


def script_command(name: str, target: str) -> list[str]:
    """``guide-nerve`` などを、このPythonで動かすコマンドにする(.exe の場所を探さなくて済む)。"""
    module, _, func = target.partition(":")
    code = f"import sys; sys.argv[0] = {name!r}; from {module} import {func}; sys.exit({func}())"
    return [sys.executable, "-c", code]


def hub_url(environ: Mapping[str, str]) -> str:
    """同じPCで動かす神経へのアドレス。"""
    host = environ.get("GUIDE_HOST", "127.0.0.1")
    if host in ("0.0.0.0", "::", ""):
        host = "127.0.0.1"
    return f"ws://{host}:{environ.get('GUIDE_PORT', '8765')}"


def _expand(value: str, values: Mapping[str, str]) -> str:
    for key, v in values.items():
        value = value.replace("{" + key + "}", v)
    return value


def _str_list(raw: object, where: str) -> list[str]:
    if isinstance(raw, str):
        return [raw]
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):  # pyright: ignore[reportUnknownVariableType]
        raise ConfigError(f"{where} は文字列の並びで書いてください")
    return [str(x) for x in raw]  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]


def parse_config(
    data: Mapping[str, Any],
    *,
    scripts: Mapping[str, str],
    values: Mapping[str, str],
) -> LaunchConfig:
    """TOML を読んだ辞書を LaunchConfig にする。``enabled = false`` のものも持っておく(画面用)。

    ``values`` は ``{hub}`` などの置き換え。``command`` の先頭の ``python`` はこのPythonにする。
    """
    raw_procs = data.get("process", [])
    if not isinstance(raw_procs, list):
        raise ConfigError("[[process]] の形で書いてください")
    procs: list[ProcessSpec] = []
    seen: set[str] = set()
    for i, raw in enumerate(raw_procs):  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        if not isinstance(raw, dict):
            raise ConfigError(f"process の {i + 1} 番目が表になっていません")
        p: dict[str, Any] = raw  # pyright: ignore[reportUnknownVariableType]
        run = p.get("run")
        name = str(p.get("name") or run or "")
        if not name:
            raise ConfigError(f"process の {i + 1} 番目に name がありません")
        if name in seen:
            raise ConfigError(f"process の名前 {name!r} が重なっています")
        if name == LAUNCH:
            raise ConfigError(f"{LAUNCH!r} はランチャー自身の名前なので使えません")
        seen.add(name)
        args = [_expand(a, values) for a in _str_list(p.get("args", []), f"{name} の args")]
        if run is not None and "command" in p:
            raise ConfigError(f"{name}: run と command はどちらか1つにしてください")
        if run is not None:
            run = str(run)
            if run not in scripts:
                known = "、".join(sorted(scripts)) or "(なし)"
                raise ConfigError(
                    f"{name}: run = {run!r} は知らないコマンドです。使えるもの: {known}"
                )
            command = script_command(run, scripts[run]) + args
        elif "command" in p:
            command = [_expand(a, values) for a in _str_list(p["command"], f"{name} の command")]
            if not command:
                raise ConfigError(f"{name}: command が空です")
            if command[0] in ("python", "python3", "py"):
                command[0] = sys.executable
            command += args
        else:
            raise ConfigError(f"{name}: run か command を書いてください")
        env_raw = p.get("env", {})
        if not isinstance(env_raw, dict):
            raise ConfigError(f"{name}: env は表で書いてください")
        env = {str(k): _expand(str(v), values) for k, v in env_raw.items()}  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        cwd = p.get("cwd")
        procs.append(
            ProcessSpec(
                name=name,
                command=command,
                env=env,
                cwd=str(cwd) if cwd else None,
                restart=bool(p.get("restart", True)),
                is_nerve=run == "guide-nerve",
                enabled=p.get("enabled", True) is not False,
                run=run,
            )
        )
    if sum(p.is_nerve and p.enabled for p in procs) > 1:
        raise ConfigError('神経(run = "guide-nerve")は1つだけにしてください')
    log_dir = data.get("log_dir")
    return LaunchConfig(
        processes=procs,
        open_dashboard=bool(data.get("open_dashboard", False)),
        log_dir=str(log_dir) if log_dir else None,
        wait_nerve_sec=float(data.get("wait_nerve_sec", 30.0)),
        autostart=bool(data.get("autostart", True)),
    )


def default_config_data(environ: Mapping[str, str], *, windows: bool) -> dict[str, Any]:
    """設定ファイルが無いときに起動するもの。画面にはどれも出す(使わないものは enabled = false)。"""
    return {
        "process": [
            {"run": "guide-nerve"},
            {"run": "guide-eye-screen", "enabled": windows},
            {"run": "guide-eye-minecraft", "enabled": bool(environ.get("GUIDE_MINECRAFT_LOG"))},
            {
                "run": "guide-mouth",
                "enabled": bool(environ.get("GUIDE_TTS_SPEAKER") or environ.get("GUIDE_TTS_URL")),
            },
            {
                # 本物の頭(OpenRouter など)を使うときだけ。検索も同じキーで行う
                "run": "guide-consult",
                "enabled": environ.get("GUIDE_HEAD", "").lower() == "openai",
            },
        ],
    }


def read_config_data(path: Path | None, environ: Mapping[str, str]) -> dict[str, Any]:
    """設定ファイルの中身(無ければ既定)。"""
    if path is not None and path.is_file():
        try:
            return tomllib.loads(path.read_text(encoding="utf-8-sig"))
        except tomllib.TOMLDecodeError as e:
            raise ConfigError(f"{path} の書き方がおかしいです: {e}") from e
    return default_config_data(environ, windows=IS_WINDOWS)


def load_config(
    path: Path | None, environ: Mapping[str, str], *, windows: bool = IS_WINDOWS
) -> tuple[LaunchConfig, Path | None]:
    values = {"hub": environ.get("GUIDE_HUB_URL") or hub_url(environ), "python": sys.executable}
    if path is not None and path.is_file():
        data = read_config_data(path, environ)
        return parse_config(data, scripts=own_scripts(), values=values), path
    data = default_config_data(environ, windows=windows)
    return parse_config(data, scripts=own_scripts(), values=values), None


# ---- 設定ファイルを書く(画面から保存したとき) ----


def _toml_value(v: object) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int | float):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
    if isinstance(v, dict):
        items = ", ".join(f"{_toml_key(str(k))} = {_toml_value(x)}" for k, x in v.items())  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        return "{ " + items + " }" if items else "{}"
    raise ConfigError(f"設定ファイルに書けない値です: {v!r}")


def _toml_key(k: str) -> str:
    if k and all(c.isascii() and (c.isalnum() or c in "-_") for c in k):
        return k
    return json.dumps(k, ensure_ascii=False)


def dump_config(data: Mapping[str, Any]) -> str:
    """LaunchConfig の元になる辞書を TOML にする(文字列・数・真偽・並び・表だけ)。"""
    lines = [
        "# GUIDE ランチャーの設定。ランチャーの画面から保存すると書き直されます",
        "# (書き方は guide-launch.example.toml)",
        "",
    ]
    for k, v in data.items():
        if k != "process":
            lines.append(f"{_toml_key(k)} = {_toml_value(v)}")
    for proc in data.get("process", []):
        lines += ["", "[[process]]"]
        lines += [f"{_toml_key(str(k))} = {_toml_value(v)}" for k, v in proc.items()]
    return "\n".join(lines) + "\n"


def _env_quote(value: str) -> str:
    if value and not any(c in value for c in " #'\"\t") and value.strip() == value:
        return value
    if "'" not in value:
        return f"'{value}'"  # シングルクォートの中はそのまま(Windows のパスの \ も)
    return '"' + value.replace('"', '\\"') + '"'


def update_dotenv(text: str, updates: Mapping[str, str | None]) -> str:
    """``.env`` の指定したキーだけ書き換える。None か空は行を消す。ほかの行と注釈は残す。"""
    out: list[str] = []
    done: set[str] = set()
    for line in text.splitlines():
        key = next(iter(parse_dotenv(line)), None)
        if key is not None and key in updates:
            value = updates[key]
            if key not in done and value:
                out.append(f"{key}={_env_quote(value)}")
            done.add(key)
            continue
        out.append(line)
    for key, value in updates.items():
        if key not in done and value:
            out.append(f"{key}={_env_quote(value)}")
    return "\n".join(out) + ("\n" if out else "")


def read_dotenv(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    return parse_dotenv(path.read_text(encoding="utf-8-sig"))


def child_env(base: Mapping[str, str], env_file: Path) -> dict[str, str]:
    """子どもに渡す環境変数: ランチャー起動時の環境変数 + .env(起動時の環境変数が勝つ)。"""
    env = {**read_dotenv(env_file), **base}
    env.setdefault("PYTHONUNBUFFERED", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("GUIDE_HUB_URL", hub_url(env))
    return env


def dashboard_url(environ: Mapping[str, str]) -> str:
    base = hub_url(environ).replace("ws://", "http://", 1)
    token = environ.get("GUIDE_TOKEN")
    return f"{base}/dashboard" + (f"?token={token}" if token else "")


# ---- 出力 ----


class Output:
    """子どもの出力に名前を付けて1つの窓にまとめ、画面用に新しいものを取っておく。"""

    def __init__(self, names: Sequence[str], log_dir: Path | None, stream: TextIO | None) -> None:
        self.width = max((len(n) for n in [*names, LAUNCH]), default=6)
        self.stream = stream
        self.color = stream is not None and _enable_color(stream)
        self.colors = {n: COLORS[i % len(COLORS)] for i, n in enumerate(names)}
        self.log_dir = log_dir
        self.files: dict[str, TextIO] = {}
        self.seq = 0
        self.recent: deque[tuple[int, str, str]] = deque(maxlen=LOG_KEEP)

    def line(self, name: str, text: str) -> None:
        self.seq += 1
        self.recent.append((self.seq, name, text))
        if self.stream is not None:
            label = name.ljust(self.width)
            if self.color:
                label = f"\x1b[{self.colors.get(name, '1')}m{label}\x1b[0m"
            with contextlib.suppress(OSError, ValueError):
                self.stream.write(f"{label} | {text}\n")
                self.stream.flush()
        f = self._file(name)
        if f is not None:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")
            f.flush()

    def since(self, seq: int) -> list[tuple[int, str, str]]:
        return [r for r in self.recent if r[0] > seq]

    def _file(self, name: str) -> TextIO | None:
        if self.log_dir is None:
            return None
        if name not in self.files:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            self.files[name] = (self.log_dir / f"{name}.log").open("a", encoding="utf-8")
        return self.files[name]

    def close(self) -> None:
        for f in self.files.values():
            f.close()
        self.files.clear()


def _enable_color(stream: TextIO) -> bool:
    if os.environ.get("NO_COLOR") or not stream.isatty():
        return False
    if IS_WINDOWS:
        os.system("")  # pyright: ignore[reportDeprecated] — Windows のコンソールで色(ANSI)を有効にする
    return True


# ---- 子ども ----


class Child:
    """起動した1つ。落ちたら起動し直す。"""

    def __init__(
        self, spec: ProcessSpec, env: Callable[[], Mapping[str, str]], out: Output
    ) -> None:
        self.spec = spec
        self.env = env
        self.out = out
        self.proc: asyncio.subprocess.Process | None = None
        self.task: asyncio.Task[None] | None = None
        self.stopping = False
        self.state = "stopped"  # stopped / running / waiting(起動し直し待ち)/ failed
        self.last_code: int | None = None
        self.restarts = 0

    @property
    def active(self) -> bool:
        return self.task is not None and not self.task.done()

    def say(self, text: str) -> None:
        self.out.line(LAUNCH, f"{self.spec.name}: {text}")

    def start(self) -> None:
        if self.active:
            return
        self.stopping = False
        self.task = asyncio.create_task(self.run_forever())

    async def run_forever(self) -> None:
        delay = 1.0
        try:
            while not self.stopping:
                started = time.monotonic()
                code = await self.run_once()
                self.last_code = code
                if self.stopping:
                    return
                if code is None:
                    pass  # 起動できなかった(run_once が理由を出した)
                elif code == 0:
                    self.say("終わりました")
                else:
                    self.say(f"落ちました(終了コード {code})")
                if not self.spec.restart:
                    self.state = "stopped" if code == 0 else "failed"
                    return
                if time.monotonic() - started > STABLE_SEC:
                    delay = 1.0
                self.state = "waiting"
                self.say(f"{delay:.0f}秒後に起動し直します")
                await asyncio.sleep(delay)
                self.restarts += 1
                delay = min(delay * 2, BACKOFF_MAX)
        finally:
            if self.state in ("running", "waiting"):
                self.state = "stopped"

    async def run_once(self) -> int | None:
        kwargs: dict[str, Any] = {}
        if IS_WINDOWS:
            # Ctrl+C はランチャーだけが受け、子どもには Ctrl+Break で止まるよう伝える
            kwargs["creationflags"] = CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *self.spec.command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env={**self.env(), **self.spec.env},
                cwd=self.spec.cwd,
                **kwargs,
            )
        except OSError as e:
            self.say(f"起動できません: {e}")
            self.state = "failed"
            return None
        self.state = "running"
        assert self.proc.stdout is not None
        async for raw in self.proc.stdout:
            self.out.line(self.spec.name, raw.decode("utf-8", errors="replace").rstrip("\r\n"))
        return await self.proc.wait()

    async def stop(self) -> None:
        self.stopping = True
        proc = self.proc
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError, OSError):
                proc.send_signal(signal.CTRL_BREAK_EVENT if IS_WINDOWS else signal.SIGINT)  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType, reportUnknownArgumentType]
            try:
                await asyncio.wait_for(proc.wait(), STOP_TIMEOUT)
            except TimeoutError:
                self.say("止まらないので強制終了します")
                with contextlib.suppress(ProcessLookupError, OSError):
                    proc.kill()
                await proc.wait()
        task = self.task
        if task is not None and not task.done():
            # 止まったものの最後の出力を読み切る。起動し直し待ちならここで打ち切る
            await asyncio.wait([task], timeout=1)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.state = "stopped"


def nerve_healthy(environ: Mapping[str, str], timeout: float = 1.0) -> bool:
    url = hub_url(environ).replace("ws://", "http://", 1) + "/healthz"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return 200 <= r.status < 300
    except OSError:
        return False


async def wait_nerve(environ: Mapping[str, str], limit: float, alive: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline and alive():
        if await asyncio.to_thread(nerve_healthy, environ):
            return True
        await asyncio.sleep(0.5)
    return False


class Supervisor:
    """起動するものをまとめて扱う。画面からも窓からも使う。"""

    def __init__(
        self,
        config: LaunchConfig,
        out: Output,
        env: Callable[[], Mapping[str, str]],
    ) -> None:
        self.out = out
        self.env = env
        self.config = config
        self.children: dict[str, Child] = {}
        self.lock = asyncio.Lock()
        self.set_config(config)

    def set_config(self, config: LaunchConfig) -> None:
        """設定を入れ替える。動いているものはそのまま(次に起動したときから新しい設定)。"""
        self.config = config
        self.out.log_dir = Path(config.log_dir) if config.log_dir else None
        for spec in config.processes:
            child = self.children.get(spec.name)
            if child is None:
                self.children[spec.name] = Child(spec, self.env, self.out)
            else:
                child.spec = spec
        names = {p.name for p in config.processes}
        for name in list(self.children):
            if name not in names and not self.children[name].active:
                del self.children[name]

    @property
    def any_active(self) -> bool:
        return any(c.active for c in self.children.values())

    def start(self, name: str) -> None:
        child = self.children[name]
        if not child.spec.is_nerve and not child.active:
            nerve = next((c for c in self.children.values() if c.spec.is_nerve), None)
            if nerve is not None and nerve.spec.enabled and not nerve.active:
                child.say("神経が止まっています。神経が起動するまでつながりません")
        child.start()

    async def start_all(self) -> None:
        async with self.lock:
            env = self.env()
            nerve = next((c for c in self.children.values() if c.spec.is_nerve), None)
            if nerve is not None and nerve.spec.enabled and not nerve.active:
                nerve.start()
                self.out.line(LAUNCH, "神経の起動を待っています…")
                ok = await wait_nerve(env, self.config.wait_nerve_sec, lambda: nerve.active)
                if ok:
                    self.out.line(LAUNCH, f"神経が起動しました: {env['GUIDE_HUB_URL']}")
                    if self.config.open_dashboard:
                        with contextlib.suppress(Exception):
                            webbrowser.open(dashboard_url(env))
                else:
                    self.out.line(
                        LAUNCH,
                        "神経の応答がありません。ほかは先に起動します(神経が来たらつながります)",
                    )
            for c in self.children.values():
                if c.spec.enabled and not c.spec.is_nerve:
                    c.start()

    async def stop_all(self) -> None:
        async with self.lock:
            # 神経は最後に止める(目やプラグインが「神経が落ちた」と騒がないように)
            others = [c for c in self.children.values() if not c.spec.is_nerve]
            await asyncio.gather(*(c.stop() for c in others), return_exceptions=True)
            nerves = [c for c in self.children.values() if c.spec.is_nerve]
            await asyncio.gather(*(c.stop() for c in nerves), return_exceptions=True)

    async def wait_all(self) -> None:
        tasks = [c.task for c in self.children.values() if c.task is not None]
        if tasks:
            # gather と違い、ランチャーが止められても子どもの出力を読む処理は打ち切らない
            await asyncio.wait(tasks)


async def launch(config: LaunchConfig, environ: Mapping[str, str], out: Output) -> None:
    """画面なしで、有効なものを全部起動して、全部終わるか止められるまで待つ。"""
    env = dict(environ)
    env.setdefault("PYTHONUNBUFFERED", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("GUIDE_HUB_URL", hub_url(env))
    sup = Supervisor(config, out, lambda: env)
    on_sigterm()
    try:
        await sup.start_all()
        out.line(LAUNCH, "止めるときは Ctrl+C を押すか、この窓を閉じます")
        await sup.wait_all()
        out.line(LAUNCH, "起動したものがすべて終わりました")
    finally:
        await sup.stop_all()


def on_sigterm() -> None:
    """docker stop / systemd などの SIGTERM でも Ctrl+C と同じく全部止める。"""
    if IS_WINDOWS:
        return
    me = asyncio.current_task()
    if me is not None:
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, me.cancel)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="guide-launch", description="神経・目・プラグインをまとめて起動する"
    )
    ap.add_argument(
        "--config",
        default=None,
        help=f"設定ファイル(既定 GUIDE_LAUNCH_FILE か {DEFAULT_CONFIG}。無ければ神経と目)",
    )
    ap.add_argument("--list", action="store_true", help="起動するものを表示するだけで終わる")
    ap.add_argument("--no-ui", action="store_true", help="設定・起動の画面を出さず、窓だけで動かす")
    ap.add_argument(
        "--ui-port",
        type=int,
        default=int(os.environ.get("GUIDE_LAUNCH_PORT") or DEFAULT_UI_PORT),
        help=f"画面のポート(既定 {DEFAULT_UI_PORT}、GUIDE_LAUNCH_PORT)",
    )
    ap.add_argument("--no-browser", action="store_true", help="画面をブラウザで開かない")
    args = ap.parse_args(argv)
    base_env = dict(os.environ)
    env_file = Path(base_env.get("GUIDE_ENV_FILE") or ".env")
    path = Path(args.config or base_env.get("GUIDE_LAUNCH_FILE") or DEFAULT_CONFIG)
    if args.config and not path.is_file():
        print(f"設定ファイルがありません: {path}", file=sys.stderr)
        return 2
    merged = {**read_dotenv(env_file), **base_env}
    try:
        config, used = load_config(path, merged)
    except ConfigError as e:
        if args.no_ui or args.list:
            print(f"設定ファイルの誤り: {e}", file=sys.stderr)
            return 2
        print(f"設定ファイルの誤り(画面で直してください): {e}", file=sys.stderr)
        config, used = LaunchConfig(processes=[], autostart=False), None
    print(
        f"設定: {used or '既定(guide-launch.toml なし)'}、.env: "
        f"{env_file if env_file.is_file() else 'なし'}",
        flush=True,
    )
    for p in config.processes:
        flags = ("" if p.enabled else "(使わない)") + ("" if p.restart else "(起動し直さない)")
        print(f"  {p.name}{flags}", flush=True)
    if args.list:
        for p in config.enabled:
            print(f"{p.name}: {subprocess.list2cmdline(p.command)}")
        return 0
    out = Output(
        [p.name for p in config.processes],
        Path(config.log_dir) if config.log_dir else None,
        sys.stdout,
    )
    try:
        with contextlib.suppress(KeyboardInterrupt, asyncio.CancelledError):
            if args.no_ui:
                if not config.enabled:
                    print("起動するものが1つもありません", file=sys.stderr)
                    return 2
                asyncio.run(launch(config, merged, out))
            else:
                from guide.launch_ui import serve

                asyncio.run(
                    serve(
                        out=out,
                        config=config,
                        config_path=path,
                        env_file=env_file,
                        base_env=base_env,
                        port=args.ui_port,
                        open_browser=not args.no_browser,
                        first_run=used is None and not env_file.is_file(),
                    )
                )
    finally:
        out.close()
    print("止めました", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
