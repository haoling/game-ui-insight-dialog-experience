# pyright: basic
"""観察の頻度(低/高): ふだんは低で観察も頭の呼び出しも減らし、頭が必要な場面だけ高にする。

どの場面が高かはゲームごとに書かない。頭が set_observe_mode で決める。
"""

import asyncio
import json
import time

import httpx
import pytest

from guide.head import FakeHead, head_from_env
from guide.hub import Hub
from guide.observe import Budget, Observer
from guide.pace import HIGH, LOW, Pace, PaceConfig, PaceError
from guide.protocol import Envelope
from guide.session import SessionManager
from tests.test_observe import FakeAsker, frame
from tests.test_watch import head_says, say


def mode_call(**args) -> dict:
    return {"name": "set_observe_mode", "arguments": args}


# ---- 切り替えと時間切れ ----------------------------------------------------


def test_starts_low_and_high_ends_by_itself() -> None:
    p = Pace(PaceConfig())
    assert p.mode == LOW and p.gap == 10 and p.cooldown == 60
    got = p.set({"mode": "high", "reason": "ボス戦"}, now=100.0)
    assert got == {
        "mode": HIGH,
        "prev": LOW,
        "reason": "ボス戦",
        "by": "head",
        "minutes_left": 10.0,
    }
    assert p.gap == 0 and p.cooldown == 40  # 高でも頭を呼ぶ間隔は控えめに縮める
    assert p.expire(100.0 + 599) is None
    gone = p.expire(100.0 + 600)
    assert gone is not None and gone["by"] == "timeout" and gone["was"] == "ボス戦"
    assert p.mode == LOW and p.expire(10_000) is None


def test_minutes_are_clamped_and_bad_args_are_refused() -> None:
    p = Pace()
    assert p.set({"mode": "HIGH", "reason": "x", "minutes": 999}, 0)["minutes_left"] == 30
    assert p.set({"mode": "high", "reason": "x", "minutes": "5"}, 0)["minutes_left"] == 5
    assert p.set({"mode": "low", "reason": "終わった"}, 0)["mode"] == LOW and p.until is None
    with pytest.raises(PaceError, match="mode は"):
        p.set({"mode": "turbo"}, 0)
    with pytest.raises(PaceError, match="minutes は"):
        p.set({"mode": "high", "minutes": "しばらく"}, 0)


def test_config_from_env() -> None:
    c = PaceConfig.from_env({"GUIDE_PACE_LOW_GAP": "15", "GUIDE_PACE_HIGH_MINUTES": "60"})
    assert c.low_gap == 15 and c.high_minutes == 30 and c.low_cooldown == 60


# ---- 観察係: 低のときは間をあける -----------------------------------------


async def test_observer_rests_between_looks_but_not_for_urgent_frames() -> None:
    got: list[Envelope] = []

    async def publish(e):
        got.append(e)

    obs = Observer(FakeAsker(), Budget(per_hour=1000.0), publish)
    obs.min_gap = 60.0
    obs.offer(frame("change", n=0))
    await obs.wait_idle()
    assert len(got) == 1
    obs.offer(frame("change", n=1))  # 間をあけて待つ
    await asyncio.sleep(0.05)
    assert len(got) == 1 and obs.busy
    # ウィンドウが変わったら待たずに見る(待っていた分は入れ替わる)
    obs.offer(frame("new_window", key="2|endfield.exe|Endfield", n=2))
    await asyncio.wait_for(obs.wait_idle(), 2)
    assert [e.payload["frame_ref"] for e in got] == ["gamepc:ring:0", "gamepc:ring:2"]


async def test_observer_without_a_gap_looks_as_the_budget_allows() -> None:
    got: list[Envelope] = []

    async def publish(e):
        got.append(e)

    obs = Observer(FakeAsker(), Budget(per_hour=1000.0), publish)
    obs.min_gap = 0.2
    obs.offer(frame("change", n=0))
    await obs.wait_idle()
    started = time.monotonic()
    obs.offer(frame("change", n=1))
    await asyncio.wait_for(obs.wait_idle(), 2)
    assert time.monotonic() - started >= 0.15
    assert len(got) == 2


async def test_observer_is_told_the_mode() -> None:
    async def publish(e):
        pass

    model = FakeAsker()
    obs = Observer(model, Budget(per_hour=1000.0), publish)
    obs.pace_note = Pace().observer_text()
    obs.offer(frame("change"))
    await obs.wait_idle()
    assert "観察の頻度: low" in model.calls[0]["messages"][-1]["content"]
    assert "low のときは" in model.calls[0]["messages"][0]["content"]


# ---- セッション: 頭が切り替える -------------------------------------------


async def test_head_switches_to_high_and_it_falls_back_to_low() -> None:
    head = FakeHead(
        replies=[
            head_says("ボス戦だね、よく見てる", [mode_call(mode="high", reason="ボス戦")]),
            head_says("どう?"),
            head_says("うん"),
        ]
    )
    hub = Hub()
    now = [100.0]
    mgr = SessionManager(hub, head, clock=lambda: now[0], pace=PaceConfig())
    seen: list[Envelope] = []

    async def on_any(e: Envelope) -> None:
        seen.append(e)

    hub.subscribe("", on_any)
    s = mgr.get("main")
    assert s.state.config.proactive_cooldown_sec == 60  # 低で始まる
    await say(hub, mgr, "ボス戦はじまった")
    system = head.calls[0][0]["content"]
    assert "- set_observe_mode:" in system
    assert "観察の頻度: low" in head.calls[0][-1]["content"]
    changed = [e for e in seen if e.type == "pace.changed"]
    assert changed[0].payload["mode"] == "high" and changed[0].payload["by"] == "head"
    assert len(head.calls) == 1  # 切り替えただけでは頭をもう一度呼ばない
    assert s.state.config.proactive_cooldown_sec == 40
    assert s.snapshot()["pace"]["mode"] == "high"

    now[0] += 60
    await say(hub, mgr, "どう?")
    line = "観察の頻度: high(理由: ボス戦、あと約9.0分で low に戻る)"
    assert line in head.calls[1][-1]["content"]

    now[0] += 10 * 60  # 戻し忘れても時間で低に戻る
    await say(hub, mgr, "まだいる?")
    changed = [e for e in seen if e.type == "pace.changed"]
    assert changed[-1].payload["by"] == "timeout"
    assert s.state.config.proactive_cooldown_sec == 60
    assert "観察の頻度: low" in head.calls[2][-1]["content"]
    await mgr.aclose()


async def test_a_bad_mode_is_returned_to_the_head() -> None:
    head = FakeHead(
        replies=[head_says("", [mode_call(mode="max", reason="x")], speak=False), head_says("あ")]
    )
    hub = Hub()
    mgr = SessionManager(hub, head, clock=lambda: 100.0, pace=PaceConfig())
    await say(hub, mgr, "ボス")
    assert len(head.calls) == 2
    assert "mode は low か high" in head.calls[1][-1]["content"]
    await mgr.aclose()


async def test_without_pace_nothing_changes() -> None:
    head = FakeHead(replies=[head_says("はい")])
    hub = Hub()
    mgr = SessionManager(hub, head, clock=lambda: 100.0)
    await say(hub, mgr, "やあ")
    assert "- set_observe_mode:" not in head.calls[0][0]["content"]
    assert "観察の頻度" not in head.calls[0][-1]["content"]
    assert mgr.sessions["main"].state.config.proactive_cooldown_sec == 20
    await mgr.aclose()


# ---- 頭の考える量 --------------------------------------------------------


async def test_head_reasoning_effort_is_sent() -> None:
    bodies: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(req.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    head, _ = head_from_env(
        {"GUIDE_HEAD": "openai", "GUIDE_HEAD_MODEL": "m", "GUIDE_HEAD_REASONING": "Low"}
    )
    head._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))  # type: ignore[attr-defined]
    await head.complete([{"role": "user", "content": "やあ"}])
    assert bodies[0]["reasoning"] == {"effort": "low"}
    with pytest.raises(ValueError, match="GUIDE_HEAD_REASONING"):
        head_from_env(
            {"GUIDE_HEAD": "openai", "GUIDE_HEAD_MODEL": "m", "GUIDE_HEAD_REASONING": "x"}
        )
