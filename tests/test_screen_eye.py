# pyright: basic
"""画面の目: 手前のウィンドウの見張り、撮ってよいかの返事待ち、送るフレームの選び方。"""

from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest

from guide.eye.screen.capture import ForegroundWindow, ScriptedWatcher
from guide.eye.screen.diff import FrameDiff
from guide.eye.screen.frame import RingBuffer
from guide.eye.screen.main import ScreenEye, parse_args
from guide.protocol import Envelope

GAME = ForegroundWindow(1, "Minecraft* 1.21.1", "javaw.exe", 0, 0, 320, 180)
CHAT = ForegroundWindow(2, "Discord", "Discord.exe", 0, 0, 320, 180)


def blank(v: int = 40) -> np.ndarray:
    return np.full((180, 320, 3), v, dtype=np.uint8)


class Grab:
    def __init__(self, image: np.ndarray | None = None) -> None:
        self.image = blank() if image is None else image
        self.areas: list[dict[str, int]] = []
        self.fail = False

    def __call__(self, area: dict[str, int]) -> np.ndarray:
        self.areas.append(area)
        if self.fail:
            raise RuntimeError("BitBlt timeout")
        return self.image


def make_eye(windows, grab=None, clock=None, **kw) -> tuple[ScreenEye, Grab, list[float]]:
    g = grab or Grab()
    t = clock if clock is not None else [0.0]
    eye = ScreenEye(
        ScriptedWatcher(windows),
        g,
        session_id="main",
        source="eye-screen@gamepc",
        ring=RingBuffer("gamepc"),
        clock=lambda: t[0],
        now=lambda: datetime(2026, 12, 19, tzinfo=UTC),
        **kw,
    )
    return eye, g, t


def permit(key: str, allow: bool = True) -> Envelope:
    return Envelope(
        type="capture.permit",
        source="nerve@hub",
        session_id="main",
        payload={"key": key, "allow": allow, "reason": "test"},
    )


def test_nothing_is_captured_until_the_nerve_allows_it() -> None:
    eye, grab, _ = make_eye([GAME])
    out = eye.tick()
    assert [e.type for e in out] == ["window.focus"]
    assert out[0].payload["title"] == GAME.title
    assert out[0].payload["process"] == "javaw.exe"
    assert eye.tick() == []
    assert grab.areas == []  # 返事が来るまで画素は読まない
    eye.on_message(permit(GAME.key))
    out = eye.tick()
    assert [e.type for e in out] == ["screen.frame"]
    p = out[0].payload
    assert p["reason"] == "new_window"
    assert p["window"]["key"] == GAME.key
    assert p["image"].startswith("data:image/jpeg;base64,")
    assert grab.areas == [{"left": 0, "top": 0, "width": 320, "height": 180}]


def test_denied_window_is_never_captured() -> None:
    eye, grab, _ = make_eye([CHAT])
    eye.tick()
    eye.on_message(permit(CHAT.key, allow=False))
    for _ in range(5):
        assert eye.tick() == []
    assert grab.areas == []


def test_an_answer_for_an_old_window_is_ignored() -> None:
    eye, grab, _ = make_eye([GAME, CHAT])
    eye.tick()
    eye.tick()  # Discord に変わった
    eye.on_message(permit(GAME.key))
    assert eye.tick() == []
    assert grab.areas == []


def test_switching_windows_stops_capture_and_asks_again() -> None:
    eye, grab, _ = make_eye([GAME, GAME, CHAT])
    eye.tick()
    eye.on_message(permit(GAME.key))
    assert [e.type for e in eye.tick()] == ["screen.frame"]
    out = eye.tick()
    assert [e.type for e in out] == ["window.focus"]
    assert out[0].payload["key"] == CHAT.key
    assert len(grab.areas) == 1


def test_frames_are_sent_on_change_and_as_keyframes() -> None:
    eye, grab, t = make_eye([GAME], min_interval=2.0, keyframe_sec=30.0)
    eye.tick()
    eye.on_message(permit(GAME.key))
    assert eye.tick()[0].payload["reason"] == "new_window"
    t[0] = 1.0
    grab.image = blank(200)
    assert eye.tick() == []  # 変わったが、間隔の下限より前
    t[0] = 2.5
    out = eye.tick()
    assert out[0].payload["reason"] == "change"
    t[0] = 10.0
    assert eye.tick() == []  # 変化なし
    t[0] = 33.0
    assert eye.tick()[0].payload["reason"] == "keyframe"


def test_a_small_change_comes_with_its_crop() -> None:
    eye, grab, t = make_eye([GAME])
    eye.tick()
    eye.on_message(permit(GAME.key))
    eye.tick()
    img = blank()
    img[0:30, 260:320] = 230  # 右上にトーストのような何か
    grab.image = img
    t[0] = 3.0
    p = eye.tick()[0].payload
    assert p["reason"] == "change"
    x, y, w, _ = p["roi"]
    assert x >= 240 and y == 0 and w <= 80
    assert p["crop"].startswith("data:image/jpeg;base64,")


def test_failed_grab_and_minimized_window_are_skipped() -> None:
    small = ForegroundWindow(1, GAME.title, "javaw.exe", 0, 0, 320, 180, minimized=True)
    eye, grab, _ = make_eye([GAME, GAME, small])
    eye.tick()
    eye.on_message(permit(GAME.key))
    grab.fail = True
    assert eye.tick() == []
    out = eye.tick()  # 最小化。key は同じなので聞き直さず、撮らない
    assert out == []
    assert len(grab.areas) == 1


def test_nothing_in_front_is_reported() -> None:
    eye, _, _ = make_eye([None])
    out = eye.tick()
    assert out[0].payload == {"key": "", "none": True}
    assert eye.tick() == []


def test_reconnect_resends_the_window() -> None:
    eye, _, _ = make_eye([GAME])
    eye.tick()
    eye.on_message(permit(GAME.key))
    eye.resync()
    out = eye.tick()
    assert [e.type for e in out] == ["window.focus"]  # 神経は前の返事を知らないので聞き直す
    assert eye.allowed is None


def test_local_policy_for_dry_run() -> None:
    eye, _, _ = make_eye([GAME], local_policy=lambda w: w.process == "javaw.exe")
    assert [e.type for e in eye.tick()] == ["window.focus", "screen.frame"]


def test_save_writes_sent_frames(tmp_path: Path) -> None:
    eye, _, _ = make_eye([GAME], save_dir=tmp_path)
    eye.tick()
    eye.on_message(permit(GAME.key))
    p = eye.tick()[0].payload
    assert Path(p["saved"]).exists()
    assert len(list(tmp_path.glob("*.json"))) == 1


def test_frame_diff_finds_the_changed_corner() -> None:
    d = FrameDiff()
    a = blank()
    assert d.update(a).changed  # 最初は必ず変化あり
    b = a.copy()
    b[0:20, 280:320] = 255
    c = d.update(b)
    assert c.changed and c.roi is not None
    x, y, _, _ = c.roi
    assert x >= 0.8 and y == 0.0
    assert not d.update(b).changed


def test_frame_diff_against_keeps_the_baseline() -> None:
    d = FrameDiff()
    d.accept(blank())
    assert d.against(blank(200)).changed
    assert d.against(blank(200)).changed  # 相手は変わっていない


def test_ring_buffer_keeps_only_the_newest() -> None:
    ring = RingBuffer("gamepc", size=2)
    now = datetime(2026, 12, 19, tzinfo=UTC)
    f1 = ring.add(now, blank())
    f2 = ring.add(now, blank())
    f3 = ring.add(now, blank())
    assert ring.get(ring.ref(f1)) is None
    assert ring.get(ring.ref(f2)) is f2 and ring.get(ring.ref(f3)) is f3
    assert ring.get("other:ring:3") is None


def test_args_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GUIDE_SCREEN_FPS", "5")
    monkeypatch.setenv("GUIDE_SCREEN_KEYFRAME", "10")
    a = parse_args([])
    assert a.fps == 5 and a.keyframe == 10 and a.min_interval == 2
    assert parse_args(["--change", "0.1"]).change == 0.1


@pytest.mark.skipif("sys.platform != 'win32'")
def test_win32_foreground_reports_some_window() -> None:
    from guide.eye.screen.win32 import Win32Foreground

    w = Win32Foreground().foreground()
    assert w is None or isinstance(w.title, str)


def test_capture_request_sends_a_frame_even_without_change() -> None:
    eye, _, t = make_eye([GAME], min_interval=2.0, keyframe_sec=30.0)
    eye.tick()
    eye.on_message(permit(GAME.key))
    eye.tick()  # new_window
    t[0] = 0.5
    assert eye.tick() == []  # 変化なし
    req = Envelope(type="capture.request", source="nerve@hub", session_id="main")
    eye.on_message(req)
    out = eye.tick()
    assert out[0].payload["reason"] == "manual"
    assert out[0].correlation_id == req.id
    assert eye.tick() == []  # 1回きり


def test_capture_request_for_a_denied_window_is_dropped() -> None:
    eye, grab, _ = make_eye([CHAT])
    eye.tick()
    eye.on_message(permit(CHAT.key, allow=False))
    eye.on_message(Envelope(type="capture.request", source="nerve@hub", session_id="main"))
    assert eye.tick() == []
    assert grab.areas == []  # 撮ってよいと言われていないウィンドウは、頼まれても撮らない
    assert eye.tick() == []
