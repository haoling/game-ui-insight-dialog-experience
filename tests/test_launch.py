# pyright: basic
"""ランチャー(guide-launch)の設定の読み書き、起動・停止、画面のAPI。"""

from __future__ import annotations

import asyncio
import io
import os
import sys
import time
import tomllib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from guide.dotenv import parse_dotenv
from guide.launch import (
    Child,
    ConfigError,
    LaunchConfig,
    Output,
    ProcessSpec,
    Supervisor,
    dashboard_url,
    default_config_data,
    dump_config,
    hub_url,
    launch,
    load_config,
    parse_config,
    update_dotenv,
)
from guide.launch_ui import COOKIE, LauncherState, create_app, join_command, split_command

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


def test_disabled_is_kept_but_not_enabled() -> None:
    cfg = parse_config(
        {"process": [{"run": "guide-nerve"}, {"run": "guide-eye-screen", "enabled": False}]},
        scripts=SCRIPTS,
        values=VALUES,
    )
    assert [p.name for p in cfg.processes] == ["guide-nerve", "guide-eye-screen"]
    assert [p.name for p in cfg.enabled] == ["guide-nerve"]


@pytest.mark.parametrize(
    "procs",
    [
        [{"run": "guide-unknown"}],
        [{"name": "x"}],
        [{"run": "guide-nerve", "command": ["a"]}],
        [{"run": "guide-nerve"}, {"run": "guide-nerve", "name": "nerve2"}],
        [{"name": "a", "command": ["x"]}, {"name": "a", "command": ["y"]}],
        [{"name": "a", "command": []}],
        [{"name": "launch", "command": ["x"]}],
    ],
)
def test_bad_config(procs: list[dict[str, object]]) -> None:
    with pytest.raises(ConfigError):
        parse_config({"process": procs}, scripts=SCRIPTS, values=VALUES)


def test_default_config() -> None:
    win = default_config_data(
        {"GUIDE_MINECRAFT_LOG": "x", "GUIDE_TTS_SPEAKER": "3", "GUIDE_EAR_KEY": "rctrl"},
        windows=True,
    )
    assert [(p["run"], p.get("enabled", True)) for p in win["process"]] == [
        ("guide-nerve", True),
        ("guide-eye-screen", True),
        ("guide-eye-minecraft", True),
        ("guide-mouth", True),
        ("guide-ear", True),
    ]
    other = default_config_data({}, windows=False)
    assert [p.get("enabled", True) for p in other["process"]] == [True, False, False, False, False]


def test_load_example_config() -> None:
    example = Path(__file__).parent.parent / "guide-launch.example.toml"
    cfg, used = load_config(example, {})
    assert used == example
    assert [p.name for p in cfg.enabled] == ["guide-nerve", "guide-eye-screen"]
    assert cfg.open_dashboard


def test_addresses() -> None:
    assert hub_url({"GUIDE_HOST": "0.0.0.0", "GUIDE_PORT": "9000"}) == "ws://127.0.0.1:9000"
    assert dashboard_url({"GUIDE_TOKEN": "abc"}) == "http://127.0.0.1:8765/dashboard?token=abc"
    assert dashboard_url({}) == "http://127.0.0.1:8765/dashboard"


def test_dump_config_round_trips() -> None:
    data = {
        "open_dashboard": True,
        "wait_nerve_sec": 12.5,
        "process": [
            {"run": "guide-nerve", "env": {"GUIDE_DEBUG": "1"}},
            {"name": "日本語", "command": ["python", 'C:\\a b\\"x".py'], "enabled": False},
        ],
    }
    assert tomllib.loads(dump_config(data)) == data


def test_update_dotenv_keeps_other_lines() -> None:
    text = "# 頭\nGUIDE_HEAD=fake\n# GUIDE_TOKEN=\nGUIDE_PORT=8765\n"
    new = update_dotenv(
        text,
        {
            "GUIDE_HEAD": "openai",
            "GUIDE_PORT": None,
            "GUIDE_MINECRAFT_LOG": "C:\\Users\\me\\new folder\\latest.log",
            "GUIDE_TOKEN": "it's",
        },
    )
    assert new.startswith("# 頭\nGUIDE_HEAD=openai\n# GUIDE_TOKEN=\n")
    assert "GUIDE_PORT" not in parse_dotenv(new)
    env = parse_dotenv(new)
    assert env["GUIDE_MINECRAFT_LOG"] == "C:\\Users\\me\\new folder\\latest.log"
    assert env["GUIDE_TOKEN"] == "it's"


@pytest.mark.parametrize(
    ("text", "parts"),
    [
        ("python plugins\\x.py --hub {hub}", ["python", "plugins\\x.py", "--hub", "{hub}"]),
        ('"C:\\Program Files\\p.exe"  -a ""', ["C:\\Program Files\\p.exe", "-a", ""]),
    ],
)
def test_split_and_join_command(text: str, parts: list[str]) -> None:
    assert split_command(text) == parts
    assert split_command(join_command(parts)) == parts


def _spec(name: str, code: str, *, restart: bool = False) -> ProcessSpec:
    return ProcessSpec(name=name, command=[sys.executable, "-c", code], restart=restart)


async def test_launch_collects_output_and_restarts(tmp_path: Path) -> None:
    buf = io.StringIO()
    out = Output(["a", "b"], None, buf)
    cfg = LaunchConfig(
        processes=[
            _spec("a", "print('hello')"),
            _spec("b", "import sys; print('boom'); sys.exit(2)", restart=True),
        ],
        log_dir=str(tmp_path),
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
    assert [t for _, n, t in out.since(0) if n == "a"] == ["hello"]


async def test_stop_ends_long_running_child() -> None:
    out = Output(["s"], None, io.StringIO())
    code = "import time; print('up', flush=True); time.sleep(60)"
    child = Child(_spec("s", code), lambda: os.environ, out)
    child.start()
    await asyncio.sleep(1)
    assert child.state == "running"
    await asyncio.wait_for(child.stop(), 15)
    assert not child.active
    assert child.state == "stopped"


def _ui(tmp_path: Path) -> tuple[TestClient, LauncherState]:
    out = Output([], None, None)
    env_file = tmp_path / ".env"
    env_file.write_text("# 自分のメモ\nGUIDE_HEAD_API_KEY=sk-old\n", encoding="utf-8")
    config_path = tmp_path / "guide-launch.toml"
    holder: dict[str, LauncherState] = {}
    sup = Supervisor(LaunchConfig(processes=[]), out, lambda: holder["st"].env())
    st = LauncherState(
        sup=sup,
        config_path=config_path,
        env_file=env_file,
        base_env={"PATH": os.environ.get("PATH", "")},
        key="k" * 20,
        quit_event=asyncio.Event(),
    )
    holder["st"] = st
    st.port = 8760
    return TestClient(create_app(st), base_url="http://127.0.0.1:8760"), st


def test_ui_needs_key_and_host(tmp_path: Path) -> None:
    client, _ = _ui(tmp_path)
    assert client.get("/api/state").status_code == 403
    assert client.get("/", params={"key": "wrong"}).status_code == 403
    r = client.get("/", params={"key": "k" * 20}, follow_redirects=False)
    assert r.status_code == 303
    assert COOKIE in r.cookies
    client.cookies.set(COOKIE, "k" * 20)
    assert "GUIDE ランチャー" in client.get("/").text
    assert client.get("/api/state").status_code == 200
    # よそのサイトからのフォーム送信(独自ヘッダなし)は通さない
    assert client.post("/api/stop").status_code == 403
    # DNS rebinding(別の Host 名)も通さない
    other = TestClient(client.app, base_url="http://evil.example:8760")
    other.cookies.set(COOKIE, "k" * 20)
    assert other.get("/api/state").status_code == 403


def test_ui_saves_settings(tmp_path: Path) -> None:
    client, st = _ui(tmp_path)
    client.cookies.set(COOKIE, "k" * 20)
    h = {"X-Guide-Launch": "1"}
    s = client.get("/api/settings").json()
    key = next(f for f in s["fields"] if f["key"] == "GUIDE_HEAD_API_KEY")
    assert key["set"] is True
    assert "value" not in key  # 秘密は画面に返さない
    assert {p["run"] for p in s["processes"] if "run" in p} >= {"guide-nerve", "guide-eye-screen"}

    body = {
        "env": {"GUIDE_HEAD": "openai", "GUIDE_HEAD_MODEL": "google/gemini-2.5-flash"},
        "processes": [
            {"name": "guide-nerve", "run": "guide-nerve", "enabled": True, "restart": True},
            {"name": "guide-eye-screen", "run": "guide-eye-screen", "enabled": False},
            {"name": "dice", "command": "python dice.py --hub {hub}", "enabled": True},
        ],
        "autostart": False,
        "open_dashboard": True,
        "log_dir": "logs",
    }
    r = client.post("/api/settings", json=body, headers=h)
    assert r.json() == {"ok": True}
    env = parse_dotenv((tmp_path / ".env").read_text(encoding="utf-8"))
    assert env == {
        "GUIDE_HEAD_API_KEY": "sk-old",
        "GUIDE_HEAD": "openai",
        "GUIDE_HEAD_MODEL": "google/gemini-2.5-flash",
    }
    assert (tmp_path / ".env").read_text(encoding="utf-8").startswith("# 自分のメモ\n")
    data = tomllib.loads((tmp_path / "guide-launch.toml").read_text(encoding="utf-8"))
    assert data["autostart"] is False
    assert data["process"][2] == {
        "name": "dice",
        "command": ["python", "dice.py", "--hub", "{hub}"],
        "enabled": True,
    }
    assert set(st.sup.children) == {"guide-nerve", "guide-eye-screen", "dice"}

    # 秘密を消す
    client.post("/api/settings", json={**body, "env": {"GUIDE_HEAD_API_KEY": None}}, headers=h)
    assert "GUIDE_HEAD_API_KEY" not in parse_dotenv((tmp_path / ".env").read_text("utf-8"))


@pytest.mark.parametrize(
    "env",
    [{"PATH": "x"}, {"GUIDE_TOKEN": "a\nGUIDE_HEAD=openai"}],
)
def test_ui_rejects_bad_env(tmp_path: Path, env: dict[str, str]) -> None:
    client, _ = _ui(tmp_path)
    client.cookies.set(COOKIE, "k" * 20)
    r = client.post(
        "/api/settings", json={"env": env, "processes": []}, headers={"X-Guide-Launch": "1"}
    )
    assert r.status_code == 400
    assert "sk-old" in (tmp_path / ".env").read_text(encoding="utf-8")


def test_ui_starts_and_stops(tmp_path: Path) -> None:
    client, st = _ui(tmp_path)
    client.cookies.set(COOKIE, "k" * 20)
    h = {"X-Guide-Launch": "1"}
    with client:
        st.sup.set_config(
            LaunchConfig(
                processes=[_spec("s", "import time; print('up', flush=True); time.sleep(60)")]
            )
        )
        assert client.post("/api/start/s", headers=h).json() == {"ok": True}
        s = {}
        for _ in range(50):
            s = client.get("/api/state").json()
            if any(line["text"] == "up" for line in s["logs"]):
                break
            time.sleep(0.1)
        assert s["processes"][0]["state"] == "running"
        assert client.post("/api/stop/s", headers=h).json() == {"ok": True}
        assert client.get("/api/state").json()["processes"][0]["active"] is False
        assert client.post("/api/start/nope", headers=h).status_code == 404


def test_ui_lists_voices_and_tests_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import guide.launch_ui as ui
    from guide.mouth.voicevox import EngineError, Voice

    played: list[bytes] = []
    synthesized: list[tuple[str, Voice]] = []

    class FakeEngine:
        def __init__(self, url: str, timeout: float = 0) -> None:
            self.url = url

        async def speakers(self) -> list[tuple[int, str]]:
            if "down" in self.url:
                raise EngineError("つながりません")
            return [(3, "ずんだもん(ノーマル)")]

        async def synthesize(self, text: str, voice: Voice) -> bytes:
            synthesized.append((text, voice))
            return b"RIFF"

        async def aclose(self) -> None:
            pass

    class FakePlayer:
        async def play(self, wav: bytes) -> None:
            played.append(wav)

    monkeypatch.setattr(ui, "VoicevoxEngine", FakeEngine)
    monkeypatch.setattr(ui, "default_player", lambda: FakePlayer())
    client, _ = _ui(tmp_path)
    client.cookies.set(COOKIE, "k" * 20)
    assert client.get("/api/voices").json() == {"ok": True, "voices": [[3, "ずんだもん(ノーマル)"]]}
    assert client.get("/api/voices", params={"url": "http://down:1"}).json()["ok"] is False
    assert client.get("/api/voices", params={"url": "file:///x"}).json()["ok"] is False
    r = client.post(
        "/api/voice-test",
        json={"speaker": "3", "speed": "1.2", "volume": ""},
        headers={"X-Guide-Launch": "1"},
    )
    assert r.json() == {"ok": True}
    assert played == [b"RIFF"]
    assert synthesized[0][1] == Voice(speaker=3, speed=1.2, volume=1.0)
    voice_field = next(
        f for f in client.get("/api/settings").json()["fields"] if f["kind"] == "voice"
    )
    assert voice_field["key"] == "GUIDE_TTS_SPEAKER"
