# pyright: basic
"""クライアントMod(mods/minecraft-neoforge)の出力を、神経と正解の読み出しに通す。

フィクスチャ mod-truth.jsonl は、開発用サーバーに接続した本物のクライアントでModが書いた正解の記録。
ハブへ送る封筒も同じ形なので、そのままハブに流して状態ストアまで確かめる。
"""

import asyncio
from datetime import timedelta
from pathlib import Path

from guide.games.minecraft import MinecraftRules
from guide.head import FakeHead
from guide.hub import Hub
from guide.protocol import Envelope
from guide.session import SessionManager
from guide.state import StateStore
from guide.statedb import StateDB
from guide.truth import Truth

FIX = Path(__file__).parent / "fixtures" / "minecraft" / "mod-truth.jsonl"
QUIET = {"player.state", "screen.open", "screen.close", "advancement.chat", "overlay"}


def mod_envelopes() -> list[Envelope]:
    return Truth.load(FIX).envelopes


def test_every_line_is_a_valid_envelope_from_the_mod() -> None:
    envs = mod_envelopes()
    assert envs
    for env in envs:
        assert env.type == "game.log"
        assert env.game == "minecraft"
        assert env.source.startswith("mod@")
        assert env.ts.microsecond % 1000 == 0  # ミリ秒まで


async def test_mod_events_reach_the_state_store() -> None:
    hub = Hub()
    db = StateDB(":memory:")
    mgr = SessionManager(hub, FakeHead(), db=db, clock=lambda: 100.0)
    for env in mod_envelopes():
        await hub.publish(env)
        await mgr.wait_idle()
    store = mgr.sessions["main"].store
    mc = store.facts["sensed"]["Minecraft"]  # Modの値はゲーム名の箱に入る
    assert mc["player"] == "Dev"
    assert mc["version"] == "1.21.1"
    assert mc["server"] == "localhost:25565"
    assert mc["dimension"] == "minecraft:overworld"
    assert len(mc["pos"]) == 3
    assert mc["screen"] == "DeathScreen"
    assert store.progress["deaths"] == 1
    assert store.progress["last_death"] == "Dev was slain by Zombie"
    assert "Adventure" in store.progress["advancements"]
    # 数秒おきの状態や画面の出入りで、最近の出来事と game_events を埋めない
    assert not {n.kind for n in store.events} & QUIET
    kinds = {r["kind"] for r in db.events("main", 1000)}
    assert "death" in kinds
    assert not kinds & QUIET
    await mgr.aclose()


def test_player_state_updates_facts_quietly() -> None:
    store = StateStore(game="minecraft")
    r = MinecraftRules().reduce(
        store,
        {
            "kind": "player.state",
            "data": {
                "pos": {"x": 1, "y": 64, "z": -3},
                "dimension": "minecraft:the_nether",
                "health": 7.5,
                "inventory": [{"id": "minecraft:stone", "count": 3}],
            },
        },
    )
    assert r.quiet and not r.notable
    facts = r.update["facts"]
    assert facts["pos"] == [1, 64, -3]
    assert facts["dimension"] == "minecraft:the_nether"
    assert "inventory" not in facts  # 持ち物の一覧は頭に渡さない


def test_screen_name_prefers_menu_id() -> None:
    rules = MinecraftRules()
    store = StateStore(game="minecraft")
    opened = rules.reduce(
        store,
        {
            "kind": "screen.open",
            "data": {"class": "mekanism.client.gui.GuiElectrolyticSeparator", "menu": "mekanism:x"},
        },
    )
    assert opened.update["facts"]["screen"] == "mekanism:x"
    closed = rules.reduce(store, {"kind": "screen.close", "data": {"class": "x"}})
    assert closed.update["facts"]["screen"] is None


def test_truth_lookup_by_frame_time() -> None:
    truth = Truth.load(FIX)
    death = next(e for e in truth.envelopes if e.payload["kind"] == "death")
    # 死亡の直後のフレームには死亡画面が出ているはず
    after = death.ts + timedelta(milliseconds=200)
    assert truth.screen_at(after)["class"].endswith("DeathScreen")
    state = truth.state_at(after, max_age=None)
    assert state is not None and state["dimension"] == "minecraft:overworld"
    # 接続前は画面の記録より前なので「画面なし」
    first = truth.envelopes[0].ts
    assert truth.screen_at(first - timedelta(seconds=1)) == {"class": "none"}
    assert truth.state_at(first - timedelta(seconds=1)) is None
    # 出来事の取り出し(状態と画面の出入りは含めない)
    kinds = [e.payload["kind"] for e in truth.events_between(first, after)]
    assert "death" in kinds and "player.state" not in kinds and "screen.open" not in kinds


def test_state_at_gives_up_when_recording_paused() -> None:
    truth = Truth.load(FIX)
    last = max(e.ts for e in truth.envelopes if e.payload["kind"] == "player.state")
    assert truth.state_at(last + timedelta(seconds=10)) is None
    assert truth.state_at(last + timedelta(seconds=10), max_age=None) is not None


def test_leaving_the_world_clears_the_screen() -> None:
    rules = MinecraftRules()
    store = StateStore(game="minecraft")
    store.apply(
        rules.reduce(store, {"kind": "screen.open", "data": {"class": "a.ProgressScreen"}}).update
    )
    store.apply(rules.reduce(store, {"kind": "world.stop", "data": {}}).update)
    assert store.facts["screen"] is None
    assert store.facts["in_world"] is False


async def test_talking_from_the_game_chat_gets_a_reply_in_the_game() -> None:
    """チャット欄の /guide を3つの封筒で送り、返事の tts.play がModにも届く。"""
    hub = Hub()
    head = FakeHead()
    mgr = SessionManager(hub, head, db=StateDB(":memory:"), clock=lambda: 100.0)
    to_mod: list[Envelope] = []

    async def mod(e: Envelope) -> None:
        to_mod.append(e)

    hub.connect("mod", mod)
    down = Envelope(
        type="ptt.down",
        source="mod@gamepc",
        session_id="main",
        game="minecraft",
        payload={"origin": "minecraft"},
    )
    for env in (
        down,
        down.child("ptt.up", "mod@gamepc", payload={"origin": "minecraft"}),
        down.child("stt.final", "mod@gamepc", payload={"text": "鉄はどこ?", "lang": "ja"}),
    ):
        await hub.publish(env)
        await mgr.wait_idle()
    for _ in range(50):
        if to_mod:
            break
        await asyncio.sleep(0.01)
        await mgr.wait_idle()
    assert len(head.calls) == 1
    assert "鉄はどこ?" in head.calls[0][-1]["content"]
    plays = [e for e in to_mod if e.type == "tts.play"]
    assert len(plays) == 1 and plays[0].payload["text"]
    await mgr.aclose()
