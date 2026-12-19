"""画面の目: 差分・場面の出入り・リングバッファ・封筒・--replay。"""

import base64
import io
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from PIL import Image as PILImage

from guide.eye.screen.capture import NOTHING, WindowCapture, WindowInfo
from guide.eye.screen.diff import FrameDiff
from guide.eye.screen.frame import Image, RingBuffer
from guide.eye.screen.main import ScreenEye, parse_args, replay
from guide.eye.screen.minecraft import DEATH, TOAST, detectors
from guide.eye.screen.scenes import Detection, SceneTracker
from guide.protocol import Envelope
from tests.screens import death_screen, toast, world


class Frames:
    def __init__(self, images: list[Image]) -> None:
        self.images = list(images)

    def grab(self) -> Image | None:
        return self.images.pop(0) if self.images else None

    def close(self) -> None:
        pass


def make_eye(images: list[Image], save_dir: Path | None = None) -> ScreenEye:
    t0 = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    ticks = iter(range(10_000))
    return ScreenEye(
        Frames(images),
        detectors(),
        game="minecraft",
        session_id="main",
        source="eye-screen@gamepc",
        ring=RingBuffer("gamepc", size=4),
        save_dir=save_dir,
        now=lambda: t0 + timedelta(seconds=next(ticks) * 0.25),
    )


def run_all(eye: ScreenEye) -> list[Envelope]:
    out: list[Envelope] = []
    while (envs := eye.tick()) is not None:
        out.extend(envs)
    return out


def jitter(img: Image, seed: int) -> Image:
    """撮るたびに少しずつ違う(カメラが揺れている)ことにする。"""
    rng = np.random.default_rng(seed)
    noise = rng.integers(-3, 4, img.shape)
    return np.clip(img.astype(np.int16) + noise, 0, 255).astype(np.uint8)


def test_death_is_sent_once_while_the_screen_stays() -> None:
    base = world("plains")
    dead = death_screen(base, scale=2)
    frames = [jitter(base, i) for i in range(3)] + [jitter(dead, i) for i in range(6)]
    frames += [jitter(base, 10 + i) for i in range(4)]
    frames += [jitter(dead, 20 + i) for i in range(3)]  # もう一度死んだ
    envs = run_all(make_eye(frames))
    assert [e.payload["scene"] for e in envs] == [DEATH, DEATH]
    first = envs[0]
    assert first.type == "screen.classified"
    assert first.game == "minecraft"
    assert first.source == "eye-screen@gamepc"
    assert first.payload["frame_ref"].startswith("gamepc:ring:")
    assert first.payload["catalog"] == "builtin-1"
    assert first.payload["notify"] is True
    assert first.payload["frame_size"] == [960, 540]
    # 2枚続いたところで入る(1枚目の死亡画面は3枚目、その次が4枚目 = 連番5)
    assert first.payload["frame_ref"] == "gamepc:ring:5"


def test_one_frame_glitch_is_ignored() -> None:
    base = world("nether")
    frames = [jitter(base, 0), death_screen(base), jitter(base, 1), jitter(base, 2)]
    assert run_all(make_eye(frames)) == []


def test_toast_is_sent_with_its_place() -> None:
    base = world("cave")
    frames = [jitter(base, i) for i in range(2)]
    frames += [jitter(toast(base, scale=2, visible=v), i) for i, v in enumerate((0.5, 1, 1, 1))]
    envs = run_all(make_eye(frames))
    assert [e.payload["scene"] for e in envs] == [TOAST]
    p = envs[0].payload
    assert all(abs(c - 33) <= 3 for c in p["data"]["background"])  # 撮るたびの揺れは許す
    x, y, w, _h = p["roi"]
    assert x + w == 960 - 4 and y == 4  # 地の箱(外周と縁の内側)
    # 切り抜きを載せる(頭が読む)
    assert p["image"].startswith("data:image/jpeg;base64,")
    raw = base64.b64decode(p["image"].split(",", 1)[1])
    with PILImage.open(io.BytesIO(raw)) as im:
        assert im.size == (p["roi"][2], p["roi"][3])


def test_unchanged_frames_are_not_classified() -> None:
    base = world("plains")
    eye = make_eye([base] * 5)
    run_all(eye)
    assert eye.frames == 5
    assert eye.classified == 1


def test_frame_diff_finds_the_changed_corner() -> None:
    base = world("plains")
    diff = FrameDiff()
    assert diff.update(base).changed  # 最初の1枚は全部変わったことにする
    assert not diff.update(base.copy()).changed
    change = diff.update(toast(base, scale=1))
    assert change.changed
    assert change.roi is not None
    x, y, w, _ = change.roi
    assert x >= 0.75 and y == 0 and x + w == 1.0


def test_ring_buffer_keeps_only_the_newest() -> None:
    ring = RingBuffer("gamepc", size=2)
    now = datetime.now(UTC)
    frames = [ring.add(now, world("plains")) for _ in range(3)]
    assert len(ring) == 2
    assert ring.get(ring.ref(frames[0])) is None
    assert ring.get(ring.ref(frames[2])) is frames[2]
    assert ring.get("otherpc:ring:3") is None


def test_tracker_needs_consecutive_hits_and_misses() -> None:
    tr = SceneTracker(enter=2, exit=2)
    hit = (Detection("s", 0.9), True)
    miss = (Detection("s", 0.1), False)
    assert tr.update([hit]) == []
    assert [d.scene for d in tr.update([hit])] == ["s"]
    assert tr.update([hit]) == []
    assert tr.update([miss]) == []
    assert tr.active() == ["s"]  # 1回外れただけでは出ない
    assert tr.update([hit]) == []  # 戻ってきても知らせ直さない
    tr.update([miss])
    tr.update([miss])
    assert tr.active() == []


def test_save_writes_example_images(tmp_path: Path) -> None:
    base = world("plains")
    dead = death_screen(base)
    envs = run_all(make_eye([base, dead, jitter(dead, 1)], save_dir=tmp_path))
    saved = Path(envs[0].payload["saved"])
    assert saved.parent == tmp_path / DEATH
    assert saved.exists()
    meta = json.loads(saved.with_suffix(".json").read_text())
    assert meta["scene"] == DEATH
    assert meta["cues"]["gamut"] > 0.9


def test_replay_reports_each_image(tmp_path: Path) -> None:
    PILImage.fromarray(world("plains")).save(tmp_path / "a.png")
    PILImage.fromarray(death_screen(world("plains"))).save(tmp_path / "b.png")
    PILImage.fromarray(toast(world("night"), scale=3)).save(tmp_path / "c.png")
    from guide.eye.screen.capture import image_files

    rows = replay(image_files(tmp_path), detectors())
    assert [(r["file"], r["scenes"]) for r in rows] == [
        ("a.png", []),
        ("b.png", [DEATH]),
        ("c.png", [TOAST]),
    ]
    assert "gamut" in rows[1]["detail"][DEATH]["cues"]


def test_args_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GUIDE_SCREEN_REGION", "10,20,800,600")
    monkeypatch.setenv("GUIDE_SCREEN_FPS", "2")
    args = parse_args([])
    assert args.region == (10, 20, 800, 600)
    assert args.fps == 2.0
    assert args.game == "minecraft"


# ---- ゲームのウィンドウだけを撮る ------------------------------------------------


class FakeFinder:
    def __init__(self) -> None:
        self.win: WindowInfo | None = None

    def find(self) -> WindowInfo | None:
        return self.win


def window(**kw: object) -> WindowInfo:
    base: dict[str, object] = {
        "handle": 1,
        "title": "Minecraft NeoForge* 1.21.1",
        "left": 100,
        "top": 50,
        "width": 960,
        "height": 540,
        "foreground": True,
        "minimized": False,
    }
    base.update(kw)
    return WindowInfo(**base)  # type: ignore[arg-type]


def test_window_capture_only_looks_at_the_game_in_front() -> None:
    finder = FakeFinder()
    areas: list[dict[str, int]] = []

    def grab(area: dict[str, int]) -> Image:
        areas.append(area)
        return world("plains")

    cap = WindowCapture(finder, grab)
    assert cap.grab().size == 0  # 見つからない
    finder.win = window(foreground=False)
    assert cap.grab().size == 0  # ブラウザなどが手前にある
    finder.win = window(minimized=True)
    assert cap.grab().size == 0
    finder.win = window()
    assert cap.grab().shape == (540, 960, 3)
    assert areas == [{"left": 100, "top": 50, "width": 960, "height": 540}]


def test_window_capture_survives_a_failed_grab() -> None:
    finder = FakeFinder()
    finder.win = window()

    def grab(area: dict[str, int]) -> Image:
        raise RuntimeError("BitBlt: timeout")

    assert WindowCapture(finder, grab).grab().size == 0


def test_eye_waits_while_there_is_nothing_to_see() -> None:
    base = world("plains")
    dead = death_screen(base)
    frames = [base, NOTHING, dead, NOTHING, jitter(dead, 1)]
    envs = run_all(make_eye(frames))
    assert [e.payload["scene"] for e in envs] == [DEATH]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_win32_finder_returns_none_for_missing_window() -> None:
    from guide.eye.screen.win32 import Win32WindowFinder

    assert Win32WindowFinder("no-such-window-guide-test").find() is None
