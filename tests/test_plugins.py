# pyright: basic
"""プラグイン(感覚器・ツール・目・口)を名乗りだけでつなぐ。docs/plugins.md の仕様どおりに動くか。"""

import asyncio
import json
import socket
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest
import uvicorn
from fastapi.testclient import TestClient

from guide.head import FakeHead
from guide.hub import Hub, create_app
from guide.hub.plugins import PluginInfo
from guide.observe import Budget
from guide.plugin import Plugin
from guide.protocol import Envelope
from guide.protocol.tools import READ_SCREEN_TOOL
from guide.session import SessionManager
from guide.statedb import StateDB
from tests.test_observe import FakeAsker, observation

SPEAK = json.dumps({"speak": True, "message": "はい", "tool_calls": [], "state_update": {}})
QUIET = json.dumps({"speak": False, "message": "", "tool_calls": [], "state_update": {}})
IMAGE = "data:image/jpeg;base64,AAAA"


def hello(name: str, **provides: Any) -> dict[str, Any]:
    game = provides.pop("game", None)
    payload: dict[str, Any] = {"name": name, "provides": provides}
    if game:
        payload["game"] = game
    return {"type": "plugin.hello", "payload": payload}


def tool_reply(name: str, args: dict[str, Any]) -> str:
    return json.dumps(
        {
            "speak": False,
            "message": "",
            "tool_calls": [{"name": name, "arguments": args}],
            "state_update": {},
        }
    )


def talk(type_: str, payload: dict[str, Any]) -> Envelope:
    return Envelope.model_validate(
        {"type": type_, "source": "keyboard@x", "session_id": "main", "payload": payload}
    )


def make(head: Any = None, **kw: Any) -> tuple[Hub, SessionManager, TestClient]:
    hub = Hub()
    mgr = SessionManager(hub, head or FakeHead(), clock=lambda: 100.0, db=StateDB(":memory:"), **kw)
    return hub, mgr, TestClient(create_app(hub, sessions=mgr))


def test_hello_parses_and_ignores_broken_fields() -> None:
    info = PluginInfo.from_hello(
        "x",
        {
            "name": "X",
            "game": {"id": "elite", "name": "Elite Dangerous"},
            "provides": {
                "sense": True,
                "eye": {"label": "Switchの画面"},
                "tools": [
                    {"name": "ok_tool", "description": "d"},
                    {"name": "bad name!"},
                    "nope",
                ],
                "future": 1,
            },
        },
    )
    assert info.sense and not info.say and not info.mouth
    assert info.eye == "Switchの画面"
    assert info.game_name == "Elite Dangerous"
    assert [t.name for t in info.tools] == ["ok_tool"]
    assert info.tools[0].parameters == {"type": "object", "properties": {}}


async def test_sensor_declares_everything_without_game_code() -> None:
    head = FakeHead(replies=[SPEAK])
    hub, mgr, client = make(head)
    with client.websocket_connect("/ws/elite-sense") as ws:
        # 封筒の細かい欄は省く。type と payload だけ
        ws.send_text(
            json.dumps(hello("Elite Sense", sense=True, game={"id": "elite", "name": "Elite"}))
        )
        ws.send_text(
            json.dumps(
                {
                    "type": "game.log",
                    "payload": {
                        "kind": "status",
                        "quiet": True,
                        "state": {"system": "Sol", "fuel": 0.8},
                    },
                }
            )
        )
        ws.send_text(
            json.dumps(
                {
                    "type": "game.log",
                    "payload": {
                        "kind": "interdiction",
                        "text": "海賊に引きずり出された",
                        "notable": True,
                        "state": {"fuel": 0.7},
                    },
                }
            )
        )
        ws.send_text('{"type": "nope"}')  # 処理順の区切り
        assert ws.receive_json()["error"] == "invalid_envelope"
        await mgr.wait_idle()
        assert [p.name for p in hub.plugins.all()] == ["Elite Sense"]
    await mgr.wait_idle()
    s = mgr.sessions["main"]
    assert s.store.game == "elite"  # 名乗りのゲームが封筒に入る
    assert s.store.facts["sensed"]["Elite"] == {"system": "Sol", "fuel": 0.7}
    assert [(n.kind, n.text) for n in s.store.events] == [
        ("interdiction", "海賊に引きずり出された")
    ]
    assert len(head.calls) == 1  # notable で頭が呼ばれる
    assert "海賊に引きずり出された" in head.calls[0][-1]["content"]
    assert hub.plugins.all() == []  # 切れたら台帳から消える
    assert s.game_names == {"elite": "Elite"}  # 名前は覚えておく


async def test_head_calls_a_plugin_tool_and_hears_the_result() -> None:
    head = FakeHead(replies=[tool_reply("roll_dice", {"sides": 6}), SPEAK])
    hub, mgr, _ = make(head)
    sent: list[Envelope] = []

    async def plugin_in(e: Envelope) -> None:
        sent.append(e)

    hub.connect("dice", plugin_in)
    tool = {
        "name": "roll_dice",
        "description": "サイコロを振る",
        "parameters": {"type": "object", "properties": {"sides": {"type": "integer"}}},
    }
    await hub.publish(
        Envelope(
            type="plugin.hello",
            source="dice@pc",
            session_id="main",
            payload={"name": "Dice", "provides": {"tools": [tool]}},
        )
    )
    s = mgr.get("main")
    for t, p in (("ptt.down", {}), ("ptt.up", {}), ("stt.final", {"text": "サイコロ振って"})):
        await hub.publish(talk(t, p))
    await mgr.wait_idle()
    assert "roll_dice" in head.calls[0][0]["content"]  # ツールはシステムプロンプトに載る
    calls = [e for e in sent if e.type == "tool.call"]
    assert [c.payload["name"] for c in calls] == ["roll_dice"]
    assert calls[0].payload["arguments"] == {"sides": 6}
    await hub.publish(
        calls[0].child(
            "tool.result",
            "dice@pc",
            correlation_id=calls[0].id,
            payload={"name": "roll_dice", "ok": True, "result": {"value": 4}},
        )
    )
    await mgr.wait_idle()
    assert len(head.calls) == 2
    assert '"value": 4' in head.calls[1][-1]["content"]
    assert s.state.phase.value in ("speaking", "idle")


async def test_unknown_tool_is_dropped() -> None:
    head = FakeHead(replies=[tool_reply("fly_to_the_moon", {})])
    hub, mgr, _ = make(head)
    notes: list[dict[str, Any]] = []
    hub.add_tap(notes.append)
    for t, p in (("ptt.down", {}), ("ptt.up", {}), ("stt.final", {"text": "見て"})):
        await hub.publish(talk(t, p))
    await mgr.wait_idle()
    assert len(head.calls) == 1
    assert any("fly_to_the_moon" in str(n.get("text")) for n in notes)


async def test_read_screen_without_an_eye_tells_the_head() -> None:
    """目がいないのに頭が read_screen を呼んだら、捨てずに「つながっていない」と結果で返す。"""
    head = FakeHead(replies=[tool_reply("read_screen", {"question": "体力は?"}), QUIET])
    hub, mgr, _ = make(head, observer_model=FakeAsker([]))
    for t, p in (("ptt.down", {}), ("ptt.up", {}), ("stt.final", {"text": "見て"})):
        await hub.publish(talk(t, p))
    await mgr.wait_idle()
    assert len(head.calls) == 2
    assert "画面の目がつながっていない" in head.calls[1][-1]["content"]


async def test_plugin_eye_answers_read_screen_with_a_frame() -> None:
    """目のプラグインが read_screen を名乗る → tool.call → その id を付けた manual の frame
    → 観察係が頭の質問つきで見る → 答えが頭に結果として届く。"""
    vlm = FakeAsker([json.dumps(observation(activity="Switchでゼルダ", answer="ハート3つ"))])
    head = FakeHead(replies=[tool_reply("read_screen", {"question": "体力は?"}), SPEAK])
    hub, mgr, _ = make(head, observer_model=vlm, budget=Budget(per_hour=1000.0))
    to_eye: list[Envelope] = []

    async def eye_in(e: Envelope) -> None:
        to_eye.append(e)

    hub.connect("switch-cam", eye_in)
    await hub.publish(
        Envelope.model_validate(
            {
                **hello("cam", eye={"label": "Switchの画面"}, tools=[READ_SCREEN_TOOL]),
                "source": "switch-cam@pc",
                "session_id": "main",
            }
        )
    )
    for t, p in (("ptt.down", {}), ("ptt.up", {}), ("stt.final", {"text": "体力どう?"})):
        await hub.publish(talk(t, p))
    await mgr.wait_idle()
    assert "read_screen" in head.calls[0][0]["content"]  # 目が名乗ったのでツール一覧に載る
    call = next(e for e in to_eye if e.type == "tool.call")
    assert call.payload["arguments"] == {"question": "体力は?"}
    await hub.publish(
        Envelope(
            type="screen.frame",
            source="switch-cam@pc",
            session_id="main",
            correlation_id=call.id,
            payload={"image": IMAGE, "reason": "manual"},
        )
    )
    await mgr.wait_idle()
    assert "相棒からの質問: 体力は?" in vlm.calls[0]["messages"][-1]["content"]
    assert len(head.calls) == 2
    last = head.calls[1][-1]["content"]
    assert "ハート3つ" in last and "待っていた結果が届いた" in last
    assert "requested" not in last  # 「見て」と頼まれた扱いで二重に呼ばない


async def test_read_screen_times_out_when_the_eye_does_not_answer() -> None:
    head = FakeHead(replies=[tool_reply("read_screen", {"question": "何が出てる?"}), QUIET])
    hub, mgr, _ = make(head, observer_model=FakeAsker([]), read_timeout=0.05)

    async def eye_in(e: Envelope) -> None:
        pass

    hub.connect("cam", eye_in)
    await hub.publish(
        Envelope.model_validate(
            {
                **hello("cam", eye={"label": "カメラ"}, tools=[READ_SCREEN_TOOL]),
                "source": "cam@pc",
                "session_id": "main",
            }
        )
    )
    for t, p in (("ptt.down", {}), ("ptt.up", {}), ("stt.final", {"text": "見て"})):
        await hub.publish(talk(t, p))
    await mgr.wait_idle()
    assert len(head.calls) == 1
    await asyncio.sleep(0.2)  # 待ち切り
    await mgr.wait_idle()
    assert len(head.calls) == 2
    assert "時間内に画面を見られなかった" in head.calls[1][-1]["content"]


async def test_reply_goes_to_the_last_mouth_and_to_say_plugins() -> None:
    hub, mgr, _ = make(FakeHead(replies=[SPEAK]))
    got: dict[str, list[Envelope]] = {"mouth": [], "phone": [], "pc-voice": [], "chat": []}
    for comp, lst in got.items():

        async def send(e: Envelope, lst: list[Envelope] = lst) -> None:
            lst.append(e)

        hub.connect(comp, send)
    for comp, provides in (
        ("phone", {"mouth": True}),
        ("pc-voice", {"mouth": True}),
        ("chat", {"say": True}),
    ):
        await hub.publish(
            Envelope(
                type="plugin.hello",
                source=f"{comp}@pc",
                session_id="main",
                payload={"name": comp, "provides": provides},
            )
        )
    for t, p in (("ptt.down", {}), ("ptt.up", {}), ("stt.final", {"text": "やあ"})):
        await hub.publish(talk(t, p))
    await mgr.wait_idle()
    plays = {k: [e for e in v if e.type == "tts.play"] for k, v in got.items()}
    assert len(plays["pc-voice"]) == 1  # 最後に名乗った口だけがしゃべる
    assert plays["phone"] == []
    assert plays["mouth"] == []  # 名乗った口があれば、名乗らない /ws/mouth は使わない
    assert len(plays["chat"]) == 1
    # 口が読み終えたら会話が先に進む
    s = mgr.sessions["main"]
    assert s.state.phase.value == "speaking"
    await hub.publish(
        plays["pc-voice"][0].child(
            "tts.done",
            "pc-voice@pc",
            payload={"utterance_id": plays["pc-voice"][0].payload["utterance_id"]},
        )
    )
    await mgr.wait_idle()
    assert s.state.phase.value == "idle"


async def test_plugin_eye_frames_go_to_the_observer() -> None:
    vlm = FakeAsker(
        [
            json.dumps(
                observation(activity="Switchでゼルダ", summary="ボス戦が始まった", notable=True)
            )
        ]
    )
    head = FakeHead(replies=[QUIET])
    hub, mgr, _ = make(head, observer_model=vlm, budget=Budget(per_hour=1000.0))
    to_eye: list[Envelope] = []

    async def eye_in(e: Envelope) -> None:
        to_eye.append(e)

    hub.connect("switch-cam", eye_in)
    await hub.publish(
        Envelope(
            type="plugin.hello",
            source="switch-cam@pc",
            session_id="main",
            payload={"name": "cam", "provides": {"eye": {"label": "Switchの画面"}}},
        )
    )
    # 「見て」と頼まれたら、PCの画面の目が無いのでプラグインの目に頼む
    await hub.publish(
        Envelope(
            type="game.log", source="mod@pc", session_id="main", payload={"kind": "look.request"}
        )
    )
    await mgr.wait_idle()
    assert [e.type for e in to_eye] == ["capture.request"]
    await hub.publish(
        Envelope(
            type="screen.frame",
            source="switch-cam@pc",
            session_id="main",
            payload={"image": IMAGE, "reason": "manual"},
        )
    )
    await mgr.wait_idle()
    s = mgr.sessions["main"]
    assert s.store.facts["observed"]["Switchの画面"]["activity"] == "Switchでゼルダ"
    assert len(head.calls) == 1


# ---- Python の道具(guide.plugin)を本物のサーバーで ----------------------------


def _free_port() -> int:
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        return int(sk.getsockname()[1])


@pytest.fixture
def server() -> Iterator[tuple[int, Hub, SessionManager, FakeHead]]:
    hub = Hub()
    head = FakeHead(replies=[tool_reply("roll_dice", {"sides": 20}), SPEAK])
    mgr = SessionManager(hub, head, clock=lambda: 100.0)
    port = _free_port()
    config = uvicorn.Config(
        create_app(hub, sessions=mgr), host="127.0.0.1", port=port, log_level="warning"
    )
    srv = uvicorn.Server(config)
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    deadline = time.monotonic() + 10
    while not srv.started:
        if time.monotonic() > deadline:
            raise RuntimeError("server did not start")
        time.sleep(0.05)
    yield port, hub, mgr, head
    srv.should_exit = True
    th.join(timeout=5)


async def test_python_plugin_end_to_end(server) -> None:
    port, hub, mgr, head = server
    plugin = Plugin(
        "サイコロ",
        component="dice",
        hub=f"ws://127.0.0.1:{port}",
        game_id="tabletop",
        game_name="TRPG",
        sense=True,
    )
    rolled: list[int] = []
    said: list[str] = []

    @plugin.tool(
        description="サイコロを振る",
        parameters={"type": "object", "properties": {"sides": {"type": "integer"}}},
    )
    def roll_dice(args: dict[str, Any]) -> Any:
        rolled.append(int(args["sides"]))
        return {"value": 17}

    @plugin.on_say
    def show(text: str) -> None:
        said.append(text)

    task = asyncio.create_task(plugin.run())
    try:
        await asyncio.wait_for(plugin.connected.wait(), 5)
        plugin.sense("table", state={"players": 4}, quiet=True)

        async def until(cond, what: str) -> None:
            for _ in range(200):
                if cond():
                    return
                await asyncio.sleep(0.02)
            raise AssertionError(what)

        await until(lambda: hub.plugins.tool_owner("roll_dice") == "dice", "hello")
        for t, p in (("ptt.down", {}), ("ptt.up", {}), ("stt.final", {"text": "d20振って"})):
            await hub.publish(talk(t, p))
        await until(lambda: len(head.calls) == 2, "head heard the tool result")
        assert rolled == [20]
        assert '"value": 17' in head.calls[1][-1]["content"]
        await until(lambda: said == ["はい"], "reply shown")
        s = mgr.sessions["main"]
        assert s.store.facts["sensed"]["TRPG"] == {"players": 4}
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


def test_plugin_task_done_queues_a_task_done_envelope() -> None:
    p = Plugin("Consult", component="consult")
    p.task_done("c1", {"summary": "炎が弱点"}, name="consult", asked="倒し方")
    p.task_done("c2", ok=False, error="検索できなかった")
    first, second = p._queue.get_nowait(), p._queue.get_nowait()
    assert first["type"] == "task.done"
    assert first["payload"] == {
        "task_id": "c1",
        "ok": True,
        "name": "consult",
        "asked": "倒し方",
        "result": {"summary": "炎が弱点"},
    }
    assert second["payload"] == {"task_id": "c2", "ok": False, "error": "検索できなかった"}
