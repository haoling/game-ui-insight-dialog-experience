# pyright: basic
"""見張り: 「〜になったら教えて」を条件にして覚え、満たされた瞬間に頭を呼ぶ。

ゲーム専用の判定は書かない。頭が watch ツールで条件を登録し、神経は状態ストアの値か
観察係の答えで確かめるだけ。
"""

import json
from datetime import UTC, datetime, timedelta

from guide.head import FakeHead
from guide.hub import Hub
from guide.protocol import Envelope
from guide.session import SessionManager
from guide.state import StateStore
from guide.statedb import StateDB
from guide.turn import GameEvent, HeadReply, Phase, TtsDone, TurnState, step
from guide.turn.machine import InvokeHead, SpeechEnd, SpeechStart, SttFinal
from guide.watch import WatchError, Watches, compare, lookup
from tests.test_observe import observation
from tests.test_screen_eye import blank
from tests.test_sense_fusion import setup

T0 = datetime(2026, 12, 19, 0, 0, 0, tzinfo=UTC)
FACTS = {
    "foreground": "Minecraft (javaw.exe)",
    "sensed": {"Minecraft": {"pos": [12, 64, 15], "health": 20.0, "biome": "minecraft:plains"}},
    "observed": {"minecraft": {"seen": {"boss_bar": "なし"}}},
}


def head_says(message: str = "", tools: list | None = None, speak: bool = True) -> str:
    return json.dumps(
        {"speak": speak, "message": message, "tool_calls": tools or [], "state_update": {}}
    )


def watch_call(**args) -> dict:
    return {"name": "watch", "arguments": args}


def y_le(n: int) -> list[dict]:
    return [{"path": "pos.1", "op": "<=", "value": n}]


# ---- 条件の読み方 --------------------------------------------------------


def test_lookup_finds_values_by_the_key_the_head_saw() -> None:
    assert lookup(FACTS, "pos.1") == 64  # Modやログが読んだ値の中を探す
    assert lookup(FACTS, "pos[1]") == 64
    assert lookup(FACTS, "sensed.Minecraft.health") == 20.0  # 根からの道でもよい
    assert lookup(FACTS, "boss_bar") == "なし"  # 観察係が画面で読んだ値
    assert lookup(FACTS, "foreground") == "Minecraft (javaw.exe)"


def test_compare_says_unknown_instead_of_guessing() -> None:
    assert compare(16, "<=", 16) is True
    assert compare("16", "<", 20) is True  # 数字の文字列は数として比べる
    assert compare("minecraft:the_nether", "contains", "nether") is True
    assert compare(["iron_ingot", "diamond"], "contains", "diamond") is True
    assert compare("Plains", "==", "plains") is True
    assert compare(None, "<=", 16) is None
    assert compare("たくさん", "<=", 16) is None


def test_bad_watches_are_refused_with_a_reason() -> None:
    w = Watches()
    for args in (
        {"text": "", "when": y_le(16)},
        {"text": "y16", "when": [{"path": "pos.1", "op": "=<", "value": 16}]},
        {"text": "y16"},
        {"text": "y16", "when": y_le(16), "screen": "ボス"},
    ):
        try:
            w.add(args, FACTS, T0)
        except WatchError:
            continue
        raise AssertionError(f"accepted {args}")
    assert w.items == []


# ---- 満たした瞬間だけ知らせる --------------------------------------------


def facts_at(y: float) -> dict:
    return {"sensed": {"Minecraft": {"pos": [0, y, 0]}}}


def test_fires_once_when_the_value_crosses_the_line() -> None:
    w = Watches()
    added, now_true = w.add({"text": "y16まで掘ったら教えて", "when": y_le(16)}, facts_at(64), T0)
    assert now_true is False and added.id == "w1"
    assert w.check_values(facts_at(30), T0) == []
    fired = w.check_values(facts_at(16), T0)
    assert [f.id for f in fired] == ["w1"]
    assert w.items == []  # 一度知らせたら消える
    assert w.check_values(facts_at(10), T0) == []


def test_already_true_waits_until_it_goes_false_once() -> None:
    w = Watches()
    _, now_true = w.add({"text": "y16", "when": y_le(16)}, facts_at(10), T0)
    assert now_true is True
    assert w.check_values(facts_at(5), T0) == []
    assert w.check_values(facts_at(40), T0) == []
    assert len(w.check_values(facts_at(16), T0)) == 1


def test_missing_values_do_not_fire_or_rearm() -> None:
    w = Watches()
    w.add({"text": "y16", "when": y_le(16)}, {}, T0)  # まだModの値が無い
    assert w.items[0].armed
    assert w.check_values({}, T0) == []
    assert len(w.check_values(facts_at(3), T0)) == 1


def test_repeat_rearms_and_does_not_flap_at_the_border() -> None:
    w = Watches()
    w.add({"text": "体力が5以下になるたび", "when": [{"path": "health", "op": "<=", "value": 5}],
           "repeat": True}, {"health": 20}, T0)  # fmt: skip
    assert len(w.check_values({"health": 4}, T0)) == 1
    assert w.check_values({"health": 6}, T0 + timedelta(seconds=5)) == []
    assert w.check_values({"health": 4}, T0 + timedelta(seconds=10)) == []  # 間隔が短い
    assert w.check_values({"health": 6}, T0 + timedelta(seconds=70)) == []
    assert len(w.check_values({"health": 4}, T0 + timedelta(seconds=80))) == 1
    assert len(w.items) == 1


def test_watches_survive_a_restart() -> None:
    store = StateStore(game="minecraft")
    store.watches.add({"text": "y16", "when": y_le(16)}, facts_at(64), T0)
    db = StateDB(":memory:")
    db.save("main", store)
    loaded = db.load("main")
    assert loaded is not None
    assert loaded.watches.items == store.watches.items
    assert loaded.watches.add({"text": "次", "screen": "ボス"}, {}, T0)[0].id == "w2"


# ---- ターン制御 ----------------------------------------------------------


def promised(now: float = 0.0) -> GameEvent:
    return GameEvent(kind="watch", now=now, data={"watch_id": "w1", "promised": True})


def test_promised_event_is_kept_while_speaking_and_passed_after() -> None:
    s = TurnState()
    s, _ = step(s, SpeechStart())
    s, _ = step(s, SpeechEnd())
    s, _ = step(s, SttFinal("こんにちは"))
    s, _ = step(s, HeadReply(invocation_id=1, speak=True, message="やあ"))
    assert s.phase is Phase.SPEAKING
    s, cmds = step(s, promised())
    assert cmds == []
    s, cmds = step(s, TtsDone(utterance_id=1))
    inv = [c for c in cmds if isinstance(c, InvokeHead)]
    assert inv and inv[0].trigger == "event" and inv[0].events[0].kind == "watch"


def test_promised_event_does_not_wait_to_gather() -> None:
    """値は動き続けているので、まとめる待ち(gather_sec)のあいだに通り過ぎてしまう。すぐ呼ぶ。"""
    from guide.turn import TurnConfig

    s = TurnState(config=TurnConfig(gather_sec=3.0))
    s, cmds = step(s, promised())
    assert any(isinstance(c, InvokeHead) for c in cmds)


def test_promised_event_ignores_the_proactive_cooldown() -> None:
    s = TurnState(last_proactive_at=99.0)
    s, cmds = step(s, promised(now=100.0))
    assert any(isinstance(c, InvokeHead) for c in cmds)


# ---- セッションを通して --------------------------------------------------


def mod_state(y: int) -> Envelope:
    return Envelope(
        type="game.log",
        source="mod@test",
        session_id="main",
        game="minecraft",
        payload={"kind": "player.state", "text": "状態", "data": {"pos": {"x": 1, "y": y, "z": 2}}},
    )


def talk(type_: str, payload: dict) -> Envelope:
    return Envelope.model_validate(
        {"type": type_, "source": "keyboard@test", "session_id": "main", "payload": payload}
    )


async def say(hub: Hub, mgr: SessionManager, text: str) -> None:
    for t, p in (("ptt.down", {}), ("ptt.up", {}), ("stt.final", {"text": text})):
        await hub.publish(talk(t, p))
    await mgr.wait_idle()


async def test_head_registers_a_watch_and_is_called_when_y_reaches_16() -> None:
    head = FakeHead(
        replies=[
            head_says(
                "わかった、y16になったら教えるね",
                [watch_call(text="y16まで掘ったら教えて", when=y_le(16))],
            ),
            head_says("y16に着いたよ!"),
        ]
    )
    hub = Hub()
    db = StateDB(":memory:")
    mgr = SessionManager(hub, head, db=db, clock=lambda: 100.0)
    seen: list[Envelope] = []

    async def on_any(e: Envelope) -> None:
        seen.append(e)

    hub.subscribe("", on_any)
    await hub.publish(mod_state(64))
    await mgr.wait_idle()
    # ツール一覧に神経の見張りが出ている
    await say(hub, mgr, "y16まで掘ったら教えて")
    assert "- watch:" in head.calls[0][0]["content"]
    changed = [e for e in seen if e.type == "watch.changed"]
    assert changed and changed[0].payload["now"] is False
    assert changed[0].payload["values"] == {"pos.1": 64}
    assert len(head.calls) == 1  # 登録できただけでは頭をもう一度呼ばない
    s = mgr.sessions["main"]
    assert [w.id for w in s.store.watches.items] == ["w1"]
    saved = db.load("main")
    assert saved is not None and saved.watches.items  # 保存されている

    for y in (40, 20):
        await hub.publish(mod_state(y))
        await mgr.wait_idle()
    assert len(head.calls) == 1
    await hub.publish(mod_state(16))
    await mgr.wait_idle()
    assert len(head.calls) == 2
    prompt = head.calls[1][-1]["content"]
    assert "ゲームのイベント: watch" in prompt
    assert "y16まで掘ったら教えて" in prompt
    assert "必ずプレイヤーに伝える" in prompt
    fired = [e for e in seen if e.type == "watch.fired"]
    assert fired[0].payload["values"] == {"pos.1": 16}
    assert s.store.watches.items == []
    await hub.publish(mod_state(10))
    await mgr.wait_idle()
    assert len(head.calls) == 2
    await mgr.aclose()


async def test_the_prompt_lists_active_watches() -> None:
    head = FakeHead(replies=[head_says("了解", [watch_call(text="y16", when=y_le(16))])])
    hub = Hub()
    mgr = SessionManager(hub, head, clock=lambda: 100.0)
    await say(hub, mgr, "y16になったら教えて")
    await say(hub, mgr, "いまどう?")
    prompt = head.calls[-1][-1]["content"]
    assert "# 見張り中" in prompt
    assert "- w1: y16 / 条件: pos.1 <= 16 / 一度知らせたら消える" in prompt
    await mgr.aclose()


async def test_a_broken_watch_is_returned_to_the_head_as_a_failed_result() -> None:
    head = FakeHead(
        replies=[
            head_says(
                "了解", [watch_call(text="y16", when=[{"path": "y", "op": "=<", "value": 16}])]
            ),
            head_says("ごめん、もう一度", speak=True),
        ]
    )
    hub = Hub()
    mgr = SessionManager(hub, head, clock=lambda: 100.0)
    await say(hub, mgr, "y16になったら教えて")
    assert len(head.calls) == 2
    assert '"ok": false' in head.calls[1][-1]["content"]
    assert "op は" in head.calls[1][-1]["content"]
    await mgr.aclose()


async def test_unwatch_removes_it() -> None:
    head = FakeHead(
        replies=[
            head_says("了解", [watch_call(text="y16", when=y_le(16))]),
            head_says("やめとくね", [{"name": "unwatch", "arguments": {"id": "w1"}}]),
        ]
    )
    hub = Hub()
    mgr = SessionManager(hub, head, clock=lambda: 100.0)
    await say(hub, mgr, "y16になったら教えて")
    await say(hub, mgr, "やっぱりいいや")
    assert mgr.sessions["main"].store.watches.items == []
    await mgr.aclose()


async def test_screen_watch_is_checked_by_the_observer() -> None:
    answers = [
        observation(),
        observation(summary="ボスの体力バーが出た", watch_hits=["w1", "w9"]),
    ]
    _hub, mgr, head, vlm, grab, t, _system, tick = await setup(answers=answers)
    await tick()  # 撮ってよいかを決める
    s = mgr.sessions["main"]
    s.store.watches.add(
        {"text": "ボスが出たら教えて", "screen": "ボスの体力バーが出ている"}, {}, T0
    )
    await tick()
    assert "- w1: ボスの体力バーが出ている" in vlm.calls[-1]["messages"][-1]["content"]
    assert head.calls == []
    grab.image = blank(200)
    t[0] = 5.0
    await tick()
    assert len(head.calls) == 1
    prompt = head.calls[0][-1]["content"]
    assert "ゲームのイベント: watch" in prompt
    assert "ボスが出たら教えて" in prompt
    assert s.store.watches.items == []
    await mgr.aclose()


async def test_a_head_that_never_answers_does_not_leave_the_turn_thinking() -> None:
    """OpenRouter が空白を送り続けて HTTP のタイムアウトで切れないことがある。
    全体に上限をかける。"""
    import asyncio

    from guide.head.client import Completion

    class StuckHead:
        name = "stuck"
        model = "stuck"

        async def complete(self, messages, images=()) -> Completion:
            await asyncio.sleep(3600)
            raise AssertionError

    hub = Hub()
    mgr = SessionManager(hub, StuckHead(), clock=lambda: 100.0, head_timeout=0.05)
    seen: list[Envelope] = []

    async def on_any(e: Envelope) -> None:
        seen.append(e)

    hub.subscribe("", on_any)
    await say(hub, mgr, "y16になったら教えて")
    reply = [e for e in seen if e.type == "head.reply"]
    assert reply and reply[0].payload["ok"] is False
    assert "答えなかった" in reply[0].payload["error"]
    assert mgr.sessions["main"].state.phase is Phase.IDLE
    await mgr.aclose()


# ---- あとで答える仕事(task.done) -----------------------------------------


def task_done(**payload) -> Envelope:
    return Envelope(type="task.done", source="consult@plugin", session_id="main", payload=payload)


async def test_a_finished_task_calls_the_head_and_must_be_told() -> None:
    head = FakeHead(replies=[head_says("弱点は炎だって")])
    hub = Hub()
    mgr = SessionManager(hub, head, clock=lambda: 100.0)
    await hub.publish(
        task_done(task_id="t1", name="consult", asked="ボスの倒し方", ok=True, result="炎が弱点")
    )
    await mgr.wait_idle()
    assert len(head.calls) == 1
    prompt = head.calls[0][-1]["content"]
    assert "ゲームのイベント: task" in prompt
    assert "炎が弱点" in prompt
    assert "あとで答えると引き受けていた仕事" in prompt
    assert "見張り(kind=watch" not in prompt
    await mgr.aclose()


async def test_a_failed_task_is_told_too() -> None:
    # 話し中に届いたときは見張りと同じ promised の扱い(上の test_promised_event_*)
    head = FakeHead(replies=[head_says("調べてみるね"), head_says("ごめん、調べられなかった")])
    hub = Hub()
    mgr = SessionManager(hub, head, clock=lambda: 100.0)
    await say(hub, mgr, "このボスどう倒すの")
    await hub.publish(task_done(task_id="t1", ok=False, error="検索できなかった"))
    await mgr.wait_idle()
    assert len(head.calls) == 2
    prompt = head.calls[1][-1]["content"]
    assert "検索できなかった" in prompt
    assert "できなかったことと理由を伝える" in prompt
    await mgr.aclose()
