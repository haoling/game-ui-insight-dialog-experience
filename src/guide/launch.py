"""神経・目・プラグインをまとめて起動するランチャー: ``guide-launch``。

Windows ではリポジトリの ``guide.cmd`` をダブルクリックすると、これが動く。

- 何を起動するかは ``guide-launch.toml``(``--config`` / GUIDE_LAUNCH_FILE で別の場所)に書く。
  無ければ、神経と画面の目(Windowsのとき)と、GUIDE_MINECRAFT_LOG があれば Minecraft のログの目
- 起動前に ``.env`` を読み、子どもにも同じ環境変数を渡す(GUIDE_TOKEN などを1か所に書けばよい)
- 神経を起動するときは、神経が応答してから(/healthz)ほかを起動する。GUIDE_HUB_URL が無ければ
  その神経のアドレスを子どもに渡す
- 子どもの出力は名前を前に付けて1つの画面にまとめる。``log_dir`` を書けばファイルにも残す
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
import os
import signal
import subprocess
import sys
import time
import tomllib
import urllib.request
import webbrowser
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from guide.dotenv import load_dotenv

DEFAULT_CONFIG = "guide-launch.toml"
STOP_TIMEOUT = 8.0
BACKOFF_MAX = 60.0
STABLE_SEC = 60.0
COLORS = ("36", "32", "35", "33", "34", "96", "92", "95", "93", "94")
IS_WINDOWS = sys.platform == "win32"
CREATE_NEW_PROCESS_GROUP = 0x00000200  # subprocess の同名の定数(Windows にしか無い)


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


@dataclass
class LaunchConfig:
    processes: list[ProcessSpec]
    open_dashboard: bool = False
    log_dir: str | None = None
    wait_nerve_sec: float = 30.0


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
    """TOML を読んだ辞書を LaunchConfig にする。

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
        if p.get("enabled", True) is False:
            continue
        run = p.get("run")
        name = str(p.get("name") or run or "")
        if not name:
            raise ConfigError(f"process の {i + 1} 番目に name がありません")
        if name in seen:
            raise ConfigError(f"process の名前 {name!r} が重なっています")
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
            )
        )
    if not procs:
        raise ConfigError("起動するものが1つもありません([[process]] を書いてください)")
    if sum(p.is_nerve for p in procs) > 1:
        raise ConfigError('神経(run = "guide-nerve")は1つだけにしてください')
    log_dir = data.get("log_dir")
    return LaunchConfig(
        processes=procs,
        open_dashboard=bool(data.get("open_dashboard", False)),
        log_dir=str(log_dir) if log_dir else None,
        wait_nerve_sec=float(data.get("wait_nerve_sec", 30.0)),
    )


def default_config_data(environ: Mapping[str, str], *, windows: bool) -> dict[str, Any]:
    """設定ファイルが無いときに起動するもの。"""
    procs: list[dict[str, Any]] = [{"run": "guide-nerve"}]
    if windows:
        procs.append({"run": "guide-eye-screen"})
    if environ.get("GUIDE_MINECRAFT_LOG"):
        procs.append({"run": "guide-eye-minecraft"})
    return {"open_dashboard": windows, "process": procs}


def load_config(
    path: Path | None, environ: Mapping[str, str], *, windows: bool = IS_WINDOWS
) -> tuple[LaunchConfig, Path | None]:
    values = {"hub": environ.get("GUIDE_HUB_URL") or hub_url(environ), "python": sys.executable}
    if path is not None and path.is_file():
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
        except tomllib.TOMLDecodeError as e:
            raise ConfigError(f"{path} の書き方がおかしいです: {e}") from e
        return parse_config(data, scripts=own_scripts(), values=values), path
    data = default_config_data(environ, windows=windows)
    return parse_config(data, scripts=own_scripts(), values=values), None


def dashboard_url(environ: Mapping[str, str]) -> str:
    base = hub_url(environ).replace("ws://", "http://", 1)
    token = environ.get("GUIDE_TOKEN")
    return f"{base}/dashboard" + (f"?token={token}" if token else "")


class Output:
    """子どもの出力に名前を付けて1つの画面にまとめる。"""

    def __init__(self, names: Sequence[str], log_dir: Path | None, stream: TextIO) -> None:
        self.width = max((len(n) for n in [*names, "launch"]), default=6)
        self.stream = stream
        self.color = _enable_color(stream)
        self.colors = {n: COLORS[i % len(COLORS)] for i, n in enumerate(names)}
        self.files: dict[str, TextIO] = {}
        if log_dir is not None:
            log_dir.mkdir(parents=True, exist_ok=True)
            for n in names:
                self.files[n] = (log_dir / f"{n}.log").open("a", encoding="utf-8")

    def line(self, name: str, text: str) -> None:
        label = name.ljust(self.width)
        if self.color:
            label = f"\x1b[{self.colors.get(name, '1')}m{label}\x1b[0m"
        with contextlib.suppress(OSError, ValueError):
            self.stream.write(f"{label} | {text}\n")
            self.stream.flush()
        f = self.files.get(name)
        if f is not None:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")
            f.flush()

    def close(self) -> None:
        for f in self.files.values():
            f.close()


def _enable_color(stream: TextIO) -> bool:
    if os.environ.get("NO_COLOR") or not stream.isatty():
        return False
    if IS_WINDOWS:
        os.system("")  # pyright: ignore[reportDeprecated] — Windows のコンソールで色の指定(ANSI)を使えるようにする
    return True


class Child:
    """起動した1つ。落ちたら起動し直す。"""

    def __init__(self, spec: ProcessSpec, env: Mapping[str, str], out: Output) -> None:
        self.spec = spec
        self.env = {**env, **spec.env}
        self.out = out
        self.proc: asyncio.subprocess.Process | None = None
        self.stopping = False

    def say(self, text: str) -> None:
        self.out.line("launch", f"{self.spec.name}: {text}")

    async def run_forever(self) -> None:
        delay = 1.0
        while not self.stopping:
            started = time.monotonic()
            code = await self.run_once()
            if self.stopping:
                return
            if code is None:
                pass  # 起動できなかった(run_once が理由を出した)
            elif code == 0:
                self.say("終わりました")
            else:
                self.say(f"落ちました(終了コード {code})")
            if not self.spec.restart:
                return
            if time.monotonic() - started > STABLE_SEC:
                delay = 1.0
            self.say(f"{delay:.0f}秒後に起動し直します")
            await asyncio.sleep(delay)
            delay = min(delay * 2, BACKOFF_MAX)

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
                env=self.env,
                cwd=self.spec.cwd,
                **kwargs,
            )
        except OSError as e:
            self.say(f"起動できません: {e}")
            return None
        assert self.proc.stdout is not None
        async for raw in self.proc.stdout:
            self.out.line(self.spec.name, raw.decode("utf-8", errors="replace").rstrip("\r\n"))
        return await self.proc.wait()

    async def stop(self) -> None:
        self.stopping = True
        proc = self.proc
        if proc is None or proc.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError, OSError):
            proc.send_signal(signal.CTRL_BREAK_EVENT if IS_WINDOWS else signal.SIGINT)  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType, reportUnknownArgumentType]
        try:
            await asyncio.wait_for(proc.wait(), STOP_TIMEOUT)
        except TimeoutError:
            self.say("止まらないので強制終了します")
            with contextlib.suppress(ProcessLookupError, OSError):
                proc.kill()
            await proc.wait()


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


async def launch(config: LaunchConfig, environ: Mapping[str, str], out: Output) -> None:
    env = dict(environ)
    env.setdefault("PYTHONUNBUFFERED", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    nerve = next((p for p in config.processes if p.is_nerve), None)
    if nerve is not None:
        env.setdefault("GUIDE_HUB_URL", hub_url(env))
    children = [Child(p, env, out) for p in config.processes]
    tasks: list[asyncio.Task[None]] = []
    if not IS_WINDOWS:
        # docker stop / systemd などの SIGTERM でも Ctrl+C と同じく全部止める
        me = asyncio.current_task()
        if me is not None:
            asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, me.cancel)
    try:
        rest = children
        if nerve is not None:
            first = next(c for c in children if c.spec is nerve)
            rest = [c for c in children if c is not first]
            tasks.append(asyncio.create_task(first.run_forever()))
            out.line("launch", "神経の起動を待っています…")
            ok = await wait_nerve(env, config.wait_nerve_sec, lambda: not tasks[0].done())
            if ok:
                out.line("launch", f"神経が起動しました: {env['GUIDE_HUB_URL']}")
                if config.open_dashboard:
                    with contextlib.suppress(Exception):
                        webbrowser.open(dashboard_url(env))
            else:
                out.line(
                    "launch",
                    "神経の応答がありません。ほかは先に起動します(神経が来たらつながります)",
                )
        tasks += [asyncio.create_task(c.run_forever()) for c in rest]
        out.line("launch", "止めるときは Ctrl+C を押すか、この窓を閉じます")
        # gather と違い、ランチャーが止められても子どもの出力を読む処理は打ち切らない
        await asyncio.wait(tasks)
        out.line("launch", "起動したものがすべて終わりました")
    finally:
        # 神経は最後に止める(目やプラグインが「神経が落ちた」と騒がないように)
        others = [c for c in children if not c.spec.is_nerve]
        await asyncio.gather(*(c.stop() for c in others), return_exceptions=True)
        await asyncio.gather(
            *(c.stop() for c in children if c.spec.is_nerve), return_exceptions=True
        )
        # 止まったものの最後の出力を読み切る。起動し直し待ちのものはここで打ち切る
        if tasks:
            await asyncio.wait(tasks, timeout=1)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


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
    args = ap.parse_args(argv)
    env_file = load_dotenv()
    path = Path(args.config or os.environ.get("GUIDE_LAUNCH_FILE") or DEFAULT_CONFIG)
    if args.config and not path.is_file():
        print(f"設定ファイルがありません: {path}", file=sys.stderr)
        return 2
    try:
        config, used = load_config(path, os.environ)
    except ConfigError as e:
        print(f"設定ファイルの誤り: {e}", file=sys.stderr)
        return 2
    print(f"設定: {used or '既定(guide-launch.toml なし)'}、.env: {env_file or 'なし'}")
    for p in config.processes:
        print(f"  {p.name}{'' if p.restart else '(落ちても起動し直さない)'}", flush=True)
    if args.list:
        for p in config.processes:
            print(f"{p.name}: {subprocess.list2cmdline(p.command)}")
        return 0
    out = Output(
        [p.name for p in config.processes],
        Path(config.log_dir) if config.log_dir else None,
        sys.stdout,
    )
    try:
        with contextlib.suppress(KeyboardInterrupt, asyncio.CancelledError):
            asyncio.run(launch(config, os.environ, out))
    finally:
        out.close()
    print("止めました", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
