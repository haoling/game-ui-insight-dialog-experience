# pyright: basic
"""画面の目 → ハブ → セッション → 状態ストア(SQLite)の縦の流れ。"""

from datetime import UTC, datetime, timedelta

from guide.eye.screen.frame import RingBuffer
from guide.eye.screen.main import ScreenEye
from guide.eye.screen.minecraft import detectors
from guide.head import FakeHead
from guide.hub import Hub
from guide.protocol import Envelope
from guide.session import SessionManager
from guide.statedb import StateDB
from tests.screens import death_screen, toast, world
from tests.test_screen_eye import Frames, jitter

T0 = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


def screen(scene: str, at: float, **data) -> Envelope:
    return Envelope(
        type="screen.classified",
        ts=T0 + timedelta(seconds=at),
        source="eye-screen@gamepc",
        session_id="main",
        game="minecraft",
        payload={
            "frame_ref": "gamepc:ring:1",
            "scene": scene,
            "confidence": 0.9,
            "auto_read": False,
            "notify": True,
            "data": data,
        },
    )


def log(kind: str, at: float, **data) -> Envelope:
    return Envelope(
        type="game.log",
        ts=T0 + timedelta(seconds=at),
        source="eye@gamepc",
        session_id="main",
        game="minecraft",
        payload={"kind": kind, "text": data.get("message", kind), "data": data},
    )


async def setup(db: StateDB | None = None, clock: list[float] | None = None):
    hub = Hub()
    now = clock if clock is not None else [100.0]
    head = FakeHead()
    mgr = SessionManager(hub, head, db=db or StateDB(":memory:"), clock=lambda: now[0])
    to_mouth = []

    async def mouth(e):
        to_mouth.append(e)

    hub.connect("mouth", mouth)
    return hub, mgr, head, to_mouth


async def test_screen_eye_death_reaches_the_store_and_the_head() -> None:
    base = world("plains")
    dead = death_screen(base)
    eye = ScreenEye(
        Frames([base, dead, jitter(dead, 1), jitter(dead, 2)]),
        detectors(),
        game="minecraft",
        session_id="main",
        source="eye-screen@gamepc",
        ring=RingBuffer("gamepc"),
    )
    hub, mgr, head, to_mouth = await setup()
    while (envs := eye.tick()) is not None:
        for env in envs:
            await hub.publish(env)
            await mgr.wait_idle()
    store = mgr.sessions["main"].store
    assert store.progress["deaths"] == 1
    assert store.events[-1].kind == "screen:minecraft.death"
    assert store.events[-1].text == "死亡画面が出た"
    assert any(e.type == "state.changed" for e in to_mouth)
    # 能動発話のきっかけになる
    assert len(head.calls) == 1
    assert "ゲームのイベント: screen:minecraft.death" in head.calls[0][1]["content"]
    await mgr.aclose()


async def test_death_from_log_and_screen_is_counted_once() -> None:
    hub, mgr, head, _ = await setup()
    await hub.publish(screen("minecraft.death", 0))
    await mgr.wait_idle()
    await hub.publish(log("death", 1.5, player="haoling", message="haolingは溶岩遊びをした"))
    await mgr.wait_idle()
    store = mgr.sessions["main"].store
    assert store.progress["deaths"] == 1
    assert store.progress["last_death"] == "haolingは溶岩遊びをした"  # 死因はログから足す
    assert len(head.calls) == 1
    # 間が空けば別の死亡
    await hub.publish(screen("minecraft.death", 120))
    await mgr.wait_idle()
    assert store.progress["deaths"] == 2
    await mgr.aclose()


async def test_log_first_then_screen_is_counted_once() -> None:
    hub, mgr, _, _ = await setup()
    await hub.publish(log("death", 0, player="haoling", message="haolingは落下した"))
    await mgr.wait_idle()
    await hub.publish(screen("minecraft.death", 0.8))
    await mgr.wait_idle()
    assert mgr.sessions["main"].store.progress["deaths"] == 1
    await mgr.aclose()


async def test_advancement_toast_counts_and_marks_challenge() -> None:
    clock = [100.0]
    hub, mgr, head, _ = await setup(clock=clock)
    await hub.publish(screen("minecraft.advancement", 0, category="challenge"))
    await mgr.wait_idle()
    store = mgr.sessions["main"].store
    assert store.progress["advancements_seen"] == 1
    assert store.events[-1].text.startswith("挑戦達成のトースト")
    assert len(head.calls) == 1
    assert '"category": "challenge"' in head.calls[0][1]["content"]
    await mgr.aclose()


async def test_resent_screen_event_is_ignored_and_survives_restart(tmp_path) -> None:
    db = StateDB(tmp_path / "guide.db")
    _hub, mgr, _, _ = await setup(db)
    env = screen("minecraft.death", 0)
    await mgr.get("main").handle(env)
    await mgr.get("main").handle(env)
    assert mgr.sessions["main"].store.progress["deaths"] == 1
    await mgr.aclose()
    db.close()
    db2 = StateDB(tmp_path / "guide.db")
    again = SessionManager(Hub(), FakeHead(), db=db2).get("main").store
    assert again.progress["deaths"] == 1
    assert "death.screen" in again.marks
    rows = db2.events("main")
    assert rows[0]["kind"] == "screen:minecraft.death"


async def test_toast_eye_to_store() -> None:
    base = world("cave")
    shown = toast(base, scale=2)
    eye = ScreenEye(
        Frames([base, shown, jitter(shown, 1)]),
        detectors(),
        game="minecraft",
        session_id="main",
        source="eye-screen@gamepc",
        ring=RingBuffer("gamepc"),
    )
    hub, mgr, _, _ = await setup()
    while (envs := eye.tick()) is not None:
        for env in envs:
            await hub.publish(env)
    await mgr.wait_idle()
    assert mgr.sessions["main"].store.progress["advancements_seen"] == 1
    await mgr.aclose()


async def test_recipe_is_counted_but_not_announced() -> None:
    hub, mgr, head, _ = await setup()
    env = screen("minecraft.recipe", 0, category="recipe")
    env = env.model_copy(update={"payload": {**env.payload, "notify": False}})
    await hub.publish(env)
    await mgr.wait_idle()
    store = mgr.sessions["main"].store
    assert store.progress["recipes_seen"] == 1
    assert store.events[-1].text == "新レシピ解禁のトーストが出た"
    assert head.calls == []
    await mgr.aclose()
