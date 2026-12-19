# pyright: basic
# ruff: noqa: RUF059
"""目(観察係)とModを対等な感覚器として束ねる。

- Modの値は facts.sensed[ゲーム名] に入り、観察係の記憶と名寄せして頭に同じ見出しで見せる
- 観察係には、そのゲームのModの値と最近の出来事を添える(GUIDE_OBSERVER_HINTS=0 で切れる)
- 同じ頃に来た Mod の死亡と観察係の死亡画面は、頭の呼び出し1回にまとめる
"""

import json
from datetime import UTC, datetime

from guide.games import same_game
from guide.head import FakeHead
from guide.head.prompt import situation_text
from guide.hub import Hub
from guide.observe import Budget, CapturePolicy
from guide.protocol import Envelope
from guide.session import SessionManager
from guide.statedb import StateDB
from guide.turn import InvokeHead, TurnConfig
from tests.test_observe import FakeAsker, observation
from tests.test_screen_eye import GAME, blank, make_eye

# 目の時計は 2026-12-19 00:00(UTC)。Modの出来事はその少し前に起きたことにする
BEFORE = datetime(2026, 12, 18, 23, 59, 50, tzinfo=UTC)


def mod(kind: str, text: str, data: dict, ts: datetime = BEFORE) -> Envelope:
    return Envelope(
        type="game.log",
        source="mod@test",
        session_id="main",
        game="minecraft",
        ts=ts,
        payload={"kind": kind, "text": text, "data": data},
    )


STATE = mod(
    "player.state",
    "状態",
    {"pos": {"x": 12, "y": -60, "z": 15}, "health": 3.0, "dimension": "minecraft:overworld"},
)
DEATH = mod("death", "Dev was slain by Zombie", {"player": "Dev", "message": "Dev was slain"})


async def setup(*, answers=(), gather_sec=0.0, hints=True):
    hub = Hub()
    head = FakeHead()
    vlm = FakeAsker([json.dumps(a) for a in answers])
    # 撮る一覧にある javaw.exe に、システムモデルが「Minecraft」と名前を付ける
    system = FakeAsker([json.dumps({"allow": True, "reason": "ゲーム", "game": "Minecraft"})])
    db = StateDB(":memory:")
    mgr = SessionManager(
        hub,
        head,
        db=db,
        clock=lambda: 100.0,
        policy=CapturePolicy(allow=["javaw.exe"], db=db, model=system),
        observer_model=vlm,
        budget=Budget(per_hour=1000.0),
        turn=TurnConfig(gather_sec=gather_sec),
        observer_hints=hints,
    )
    eye, grab, t = make_eye([GAME])

    async def eye_in(e: Envelope) -> None:
        eye.on_message(e)

    hub.connect("eye-screen", eye_in)

    async def tick():
        for env in eye.tick():
            await hub.publish(env)
        await mgr.wait_idle()

    return hub, mgr, head, vlm, grab, t, system, tick


def test_same_game_ignores_case_spaces_and_edition() -> None:
    assert same_game("Minecraft", "minecraft")
    assert same_game("Minecraft", "Minecraft: Java Edition")
    assert same_game("アークナイツ:エンドフィールド", "アークナイツ エンドフィールド")
    assert not same_game("Minecraft", "HoloCure")
    assert not same_game("Minecraft", None)
    assert not same_game("a", "abc")  # 短すぎる名前は含むだけでは同じにしない


async def test_mod_values_are_shown_to_the_observer_and_beside_it_for_the_head() -> None:
    hub, mgr, head, vlm, grab, t, system, tick = await setup()
    await hub.publish(STATE)
    await mgr.wait_idle()
    s = mgr.sessions["main"]
    assert s.store.facts["sensed"]["Minecraft"]["health"] == 3.0
    # Modが名乗った名前を、システムモデルにも「これまでに出てきたゲーム」として見せる
    await tick()
    assert "Minecraft" in system.calls[0]["messages"][-1]["content"]
    await hub.publish(DEATH)
    await mgr.wait_idle()
    await tick()  # 撮って観察係が見る
    text = vlm.calls[-1]["messages"][-1]["content"]
    assert "Modやログが読んだ値(Minecraft)" in text
    assert '"health": 3.0' in text
    assert "(10秒前) [death] Dev was slain by Zombie" in text
    # 頭には、観察係の様子とModの値が同じゲームの見出しに並ぶ
    head_prompt = situation_text(s.store, InvokeHead(9, "utterance", "いまどう?", ()))
    section = head_prompt.split("## Minecraft", 1)[1]
    assert "様子: Minecraftをプレイ中" in section
    assert "Modやログが読んだ値" in section
    assert head_prompt.count("## Minecraft") == 1


async def test_hints_can_be_turned_off_to_measure_the_observer_alone() -> None:
    hub, mgr, head, vlm, grab, t, system, tick = await setup(hints=False)
    await hub.publish(STATE)
    await mgr.wait_idle()
    await tick()
    await tick()
    assert vlm.calls
    assert "Modやログが読んだ値" not in vlm.calls[-1]["messages"][-1]["content"]


async def test_mod_death_and_observed_death_screen_make_one_head_call() -> None:
    answers = [observation(), observation(summary="死亡画面が出た", notable=True)]
    hub, mgr, head, vlm, grab, t, system, tick = await setup(answers=answers, gather_sec=0.2)
    await tick()
    await tick()
    assert head.calls == []
    # Modの死亡が届き、まとめて待っているうちに観察係も死亡画面を見る
    await hub.publish(DEATH)
    grab.image = blank(200)
    t[0] = 5.0
    await tick()
    assert len(head.calls) == 1
    prompt = head.calls[0][-1]["content"]
    assert "同じ頃に届いた分をまとめた" in prompt
    assert "ゲームのイベント: death" in prompt
    assert "ゲームのイベント: screen" in prompt


async def test_state_saved_by_the_previous_version_is_moved_under_the_game_name() -> None:
    from guide.state import StateStore

    db = StateDB(":memory:")
    old = StateStore(game="minecraft", facts={"player": "Dev", "pos": [1, 2, 3], "foreground": "x"})
    db.save("main", old)
    mgr = SessionManager(Hub(), FakeHead(), db=db)
    store = mgr.get("main").store
    assert store.facts == {
        "foreground": "x",
        "sensed": {"Minecraft": {"player": "Dev", "pos": [1, 2, 3]}},
    }
    await mgr.aclose()
