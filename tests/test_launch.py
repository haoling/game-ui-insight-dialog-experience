"""ランチャー(guide-launch)の設定の読み方と、起動・停止。"""

from __future__ import annotations

import asyncio
import io
import os
import sys
from pathlib import Path

import pytest

from guide.launch import (
    Child,
    ConfigError,
    LaunchConfig,
    Output,
    ProcessSpec,
    dashboard_url,
    default_config_data,
    hub_url,
    launch,
    load_config,
    parse_config,
)

SCRIPTS = {"guide-nerve": "guide.__main__:main", "guide-eye-screen": "guide.eye.screen.main:main"}
VALUES = {"hub": "ws://127.0.0.1:8765"}


def test_run_uses_this_python() -> None:
    cfg = parse_config(
        {"process": [{"run": "guide-nerve", "args": ["--x"]}]}, scripts=SCRIPTS, values=VALUES
    )
    (p,) = cfg.processes
    assert p.name == "guide-nerve"
    assert p.is_nerve
    assert p.command[0] == sys.executable
    assert "from guide.__main__ import main" in p.command[2]
    assert p.command[-1] == "--x"


def test_command_expands_python_and_hub() -> None:
    cfg = parse_config(
        {"process": [{"name": "dice", "command": ["python", "dice.py", "--hub", "{hub}"]}]},
        scripts=SCRIPTS,
        values=VALUES,
    )
    assert cfg.processes[0].command == [sys.executable, "dice.py", "--hub", "ws://127.0.0.1:8765"]
    assert not cfg.processes[0].is_nerve


def test_disabled_is_skipped() -> None:
    cfg = parse_config(
        {"process": [{"run": "guide-nerve"}, {"run": "guide-eye-screen", "enabled": False}]},
        scripts=SCRIPTS,
        values=VALUES,
    )
    assert [p.name for p in cfg.processes] == ["guide-nerve"]


@pytest.mark.parametrize(
    "procs",
    [
        [],
        [{"run": "guide-unknown"}],
        [{"name": "x"}],
        [{"run": "guide-nerve", "command": ["a"]}],
        [{"run": "guide-nerve"}, {"run": "guide-nerve", "name": "nerve2"}],
        [{"name": "a", "command": ["x"]}, {"name": "a", "command": ["y"]}],
        [{"name": "a", "command": []}],
    ],
)
def test_bad_config(procs: list[dict[str, object]]) -> None:
    with pytest.raises(ConfigError):
        parse_config({"process": procs}, scripts=SCRIPTS, values=VALUES)


def test_default_config() -> None:
    win = default_config_data({"GUIDE_MINECRAFT_LOG": "x"}, windows=True)
    assert [p["run"] for p in win["process"]] == [
        "guide-nerve",
        "guide-eye-screen",
        "guide-eye-minecraft",
    ]
    assert win["open_dashboard"] is True
    other = default_config_data({}, windows=False)
    assert [p["run"] for p in other["process"]] == ["guide-nerve"]


def test_load_example_config() -> None:
    example = Path(__file__).parent.parent / "guide-launch.example.toml"
    cfg, used = load_config(example, {})
    assert used == example
    assert [p.name for p in cfg.processes] == ["guide-nerve", "guide-eye-screen"]
    assert cfg.open_dashboard


def test_addresses() -> None:
    assert hub_url({"GUIDE_HOST": "0.0.0.0", "GUIDE_PORT": "9000"}) == "ws://127.0.0.1:9000"
    assert dashboard_url({"GUIDE_TOKEN": "abc"}) == "http://127.0.0.1:8765/dashboard?token=abc"
    assert dashboard_url({}) == "http://127.0.0.1:8765/dashboard"


def _spec(name: str, code: str, *, restart: bool = False) -> ProcessSpec:
    return ProcessSpec(name=name, command=[sys.executable, "-c", code], restart=restart)


async def test_launch_collects_output_and_restarts(tmp_path: Path) -> None:
    buf = io.StringIO()
    out = Output(["a", "b"], tmp_path, buf)
    cfg = LaunchConfig(
        processes=[
            _spec("a", "print('hello')"),
            _spec("b", "import sys; print('boom'); sys.exit(2)", restart=True),
        ]
    )
    task = asyncio.create_task(launch(cfg, dict(os.environ), out))
    await asyncio.sleep(2.5)  # b は 1秒後に起動し直す
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    out.close()
    text = buf.getvalue()
    assert "a      | hello" in text
    assert text.count("b      | boom") >= 2
    assert "落ちました(終了コード 2)" in text
    assert "hello" in (tmp_path / "a.log").read_text(encoding="utf-8")


async def test_stop_ends_long_running_child() -> None:
    out = Output(["s"], None, io.StringIO())
    child = Child(
        _spec("s", "import time; print('up', flush=True); time.sleep(60)"), dict(os.environ), out
    )
    task = asyncio.create_task(child.run_forever())
    await asyncio.sleep(1)
    await asyncio.wait_for(child.stop(), 15)
    await asyncio.wait_for(task, 5)
    assert child.proc is not None
    assert child.proc.returncode is not None
