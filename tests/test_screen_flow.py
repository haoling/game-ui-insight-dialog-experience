# pyright: basic
# ruff: noqa: RUF059
"""画面の目 → ハブ → セッション(撮ってよいか → 観察係)→ 状態ストア → 頭 の縦の流れ。"""

import json

from guide.eye.screen.capture import ScriptedWatcher
from guide.head import FakeHead
from guide.hub import Hub
from guide.observe import Budget, CapturePolicy
from guide.protocol import Envelope
from guide.session import SessionManager
from guide.statedb import StateDB
from tests.test_observe import FakeAsker, observation
from tests.test_screen_eye import CHAT, GAME, blank, make_eye

BROWSER_TITLE = "Minecraft Wiki - Google Chrome"


async def setup(*, answers=(), policy=None, db=None, system=None):
    hub = Hub()
    head = FakeHead()
    vlm = FakeAsker([json.dumps(a) for a in answers])
    db = db or StateDB(":memory:")
    mgr = SessionManager(
        hub,
        head,
        db=db,
        clock=lambda: 100.0,
        policy=policy or CapturePolicy(allow=["javaw.exe"], db=db, model=system),
        observer_model=vlm,
        budget=Budget(per_hour=1000.0),
    )
    eye, grab, t = make_eye([GAME])
    to_eye: list[Envelope] = []
    to_mouth: list[Envelope] = []

    async def eye_in(e: Envelope) -> None:
        to_eye.append(e)
        eye.on_message(e)

    async def mouth(e: Envelope) -> None:
        to_mouth.append(e)

    hub.connect("eye-screen", eye_in)
    hub.connect("mouth", mouth)

    async def tick():
        for env in eye.tick():
            await hub.publish(env)
        await mgr.wait_idle()

    return hub, mgr, head, vlm, eye, grab, t, to_eye, to_mouth, tick


async def test_game_window_is_allowed_observed_and_spoken_about() -> None:
    answers = [
        observation(summary="ワールドに入った"),
        observation(activity="ネザーで探索中", summary="死亡画面が出た", notable=True),
    ]
    hub, mgr, head, vlm, eye, grab, t, to_eye, to_mouth, tick = await setup(answers=answers)
    await tick()  # 手前のウィンドウを知らせる → 撮ってよいと返る
    assert [e.payload["allow"] for e in to_eye] == [True]
    await tick()  # 撮って送る → 観察係が見る
    s = mgr.sessions["main"]
    assert s.store.facts["observed"]["javaw.exe"]["activity"] == "Minecraftをプレイ中"
    assert s.store.facts["observed"]["javaw.exe"]["playing"] is True
    assert s.store.facts["foreground"] == f"{GAME.title} (javaw.exe)"
    assert head.calls == []  # 注目すべき変化ではないので頭は呼ばない
    grab.image = blank(200)
    t[0] = 5.0
    await tick()
    assert s.store.facts["observed"]["javaw.exe"]["activity"] == "ネザーで探索中"
    assert len(head.calls) == 1  # 死亡で頭が自分から話すか決める
    prompt = head.calls[0][-1]["content"]
    assert "死亡画面が出た" in prompt
    assert head.images == [[]]  # 頭は画像を見ない(観察を読むだけ)
    assert mgr.db is not None
    assert [e["text"] for e in mgr.db.events("main")] == [
        "死亡画面が出た",
        "ワールドに入った",
    ]
    assert len(vlm.calls) == 2


async def test_private_window_is_not_captured_or_observed() -> None:
    hub, mgr, head, vlm, eye, grab, t, to_eye, _, tick = await setup()
    eye.watcher = ScriptedWatcher([CHAT])
    await tick()
    await tick()
    assert [e.payload["allow"] for e in to_eye] == [False]
    assert grab.areas == [] and vlm.calls == []
    s = mgr.sessions["main"]
    assert s.store.facts["foreground"] == "撮らない画面"  # タイトルも頭に見せない


async def test_unknown_window_is_asked_to_the_system_model() -> None:
    system = FakeAsker([json.dumps({"allow": True, "reason": "攻略サイト"})])
    policy = CapturePolicy(model=system)
    hub, mgr, head, vlm, eye, grab, t, to_eye, _, tick = await setup(policy=policy)
    from guide.eye.screen.capture import ForegroundWindow

    wiki = ForegroundWindow(3, BROWSER_TITLE, "chrome.exe", 0, 0, 320, 180)
    eye.watcher = ScriptedWatcher([wiki])
    await tick()
    assert [e.payload["allow"] for e in to_eye] == [True]
    assert to_eye[0].payload["by"] == "model"
    assert system.calls[0]["images"] == []
    await tick()
    assert len(vlm.calls) == 1


async def test_frame_of_a_window_that_was_not_allowed_is_dropped() -> None:
    hub, mgr, head, vlm, *_ = await setup()
    await hub.publish(
        Envelope(
            type="screen.frame",
            source="eye-screen@gamepc",
            session_id="main",
            payload={"window": {"key": "x"}, "reason": "new_window", "image": "data:,"},
        )
    )
    await mgr.wait_idle()
    assert vlm.calls == []


async def test_observation_for_an_old_window_is_ignored() -> None:
    hub, mgr, head, vlm, eye, grab, t, to_eye, _, tick = await setup(
        answers=[observation(activity="古い")]
    )
    await tick()
    s = mgr.sessions["main"]
    s.window = dict(s.window or {}, key="something-else")
    await tick()  # フレームは捨てられる
    assert vlm.calls == []
    assert s.store.facts.get("observed") is None


async def test_switching_to_a_private_window_keeps_what_was_seen_in_the_game() -> None:
    answers = [observation(activity="ネザーで探索中", details={"hotbar": ["seeds"]})]
    hub, mgr, head, vlm, eye, grab, t, to_eye, _, tick = await setup(answers=answers)
    await tick()
    await tick()
    eye.watcher = ScriptedWatcher([CHAT])
    await tick()  # 手前がチャットに(ダッシュボードで文字を打ったときも同じ)
    s = mgr.sessions["main"]
    assert s.store.facts["foreground"] == "撮らない画面"
    assert (
        s.store.facts["observed"]["javaw.exe"]["activity"] == "ネザーで探索中"
    )  # ゲームの様子は残す
    from guide.head.prompt import situation_text
    from guide.turn import InvokeHead

    text = situation_text(s.store, InvokeHead(1, "utterance", "なんか拾った", ()))
    assert "ゲームごとの様子" in text and "seeds" in text


async def test_two_games_are_remembered_separately() -> None:
    from guide.eye.screen.capture import ForegroundWindow
    from guide.head.prompt import situation_text
    from guide.turn import InvokeHead

    other = ForegroundWindow(5, "Endfield", "Endfield.exe", 0, 0, 320, 180)
    answers = [
        observation(activity="ネザーで探索中", summary="ネザーに入った"),
        observation(game="Arknights: Endfield", activity="工場を組んでいる", summary="工場画面"),
        observation(activity="ネザーで探索中", summary="ガストが出た"),
    ]
    policy = CapturePolicy(allow=["javaw.exe", "endfield.exe"])
    hub, mgr, head, vlm, eye, grab, t, to_eye, _, tick = await setup(answers=answers, policy=policy)
    for windows in ([GAME], [other], [GAME]):
        eye.watcher = ScriptedWatcher(windows)
        await tick()
        await tick()
    s = mgr.sessions["main"]
    observed = s.store.facts["observed"]
    assert observed["javaw.exe"]["activity"] == "ネザーで探索中"
    assert observed["endfield.exe"]["activity"] == "工場を組んでいる"
    # Minecraft に戻ったら、前に見た Minecraft の画像と見比べる(Endfield のではない)
    third = vlm.calls[2]
    assert "ネザーで探索中" in third["messages"][-1]["content"]
    assert "工場" not in third["messages"][-1]["content"]
    text = situation_text(s.store, InvokeHead(1, "utterance", "x", ()))
    assert text.index("## Minecraft(いま手前)") < text.index("## Arknights: Endfield")


async def test_launcher_and_game_share_one_memory() -> None:
    from guide.eye.screen.capture import ForegroundWindow

    launcher = ForegroundWindow(7, "Endfield Launcher", "launcher.exe", 0, 0, 320, 180)
    client = ForegroundWindow(8, "Arknights: Endfield", "Endfield.exe", 0, 0, 320, 180)
    system = FakeAsker([json.dumps({"allow": True, "reason": "ok", "game": "Endfield"})] * 2)
    answers = [
        observation(game="Endfield", activity="アップデート待ちで計画を立てている"),
        observation(game="Endfield", activity="ゲームを始めた"),
    ]
    policy = CapturePolicy(model=system)
    hub, mgr, head, vlm, eye, grab, t, to_eye, _, tick = await setup(answers=answers, policy=policy)
    for w in (launcher, client):
        eye.watcher = ScriptedWatcher([w])
        await tick()
        await tick()
    # 本体を見るときも、ランチャーで見ていた様子を覚えている
    assert "アップデート待ちで計画を立てている" in vlm.calls[1]["messages"][-1]["content"]
    observed = mgr.sessions["main"].store.facts["observed"]
    assert list(observed) == ["Endfield"]
    assert observed["Endfield"]["activity"] == "ゲームを始めた"


async def test_look_request_from_the_mod_is_observed_and_handed_to_the_head() -> None:
    """MinecraftでShift+スクショキー → Modの look.request → 目がその場で1枚 → 観察係 → 頭。"""
    hub, mgr, head, vlm, eye, grab, t, to_eye, to_mouth, tick = await setup()
    await tick()  # 撮ってよいと返る
    await tick()  # 最初の1枚(new_window)
    t[0] = 1.0
    await tick()
    assert len(vlm.calls) == 1  # 変化も無く間隔前なので、ふつうは送られない
    look = Envelope(
        type="game.log",
        source="mod@gamepc",
        session_id="main",
        game="minecraft",
        payload={"kind": "look.request", "text": "見て", "data": {}},
    )
    await hub.publish(look)
    await mgr.wait_idle()
    req = [e for e in to_eye if e.type == "capture.request"]
    assert len(req) == 1 and req[0].correlation_id == look.id
    await tick()  # 変化が無くても送る
    assert len(vlm.calls) == 2
    assert "送られた理由: manual" in vlm.calls[1]["messages"][-1]["content"]
    # 観察係が「変化なし・notable でない」と答えても、頼まれたので頭に渡す
    assert len(head.calls) == 1
    assert "requested" in head.calls[0][-1]["content"]
    assert len(head.images[0]) == 1  # 「見て」と頼まれた画面は頭も自分で見る
    assert "プレイヤーが「今の画面を見て」と頼んだ画面" in head.calls[0][-1]["content"]
    s = mgr.sessions["main"]
    assert not any(n.kind == "look.request" for n in s.store.events)


async def test_look_request_without_the_screen_eye_is_noted() -> None:
    hub = Hub()
    notes: list[dict] = []
    hub.add_tap(lambda ev: notes.append(ev))
    mgr = SessionManager(hub, FakeHead(), db=StateDB(":memory:"), clock=lambda: 100.0)
    await hub.publish(
        Envelope(
            type="game.log",
            source="mod@gamepc",
            session_id="main",
            game="minecraft",
            payload={"kind": "look.request", "text": "見て", "data": {}},
        )
    )
    await mgr.wait_idle()
    assert any("画面の目がつながっていない" in str(n.get("text")) for n in notes)
    await mgr.aclose()


def read_screen_reply(question: str) -> str:
    return json.dumps(
        {
            "speak": False,
            "message": "",
            "tool_calls": [{"name": "read_screen", "arguments": {"question": question}}],
            "state_update": {},
        }
    )


SAID = json.dumps({"speak": True, "message": "ハート3つだよ", "tool_calls": [], "state_update": {}})


async def talk_to(hub, text: str) -> None:
    for t, p in (("ptt.down", {}), ("ptt.up", {}), ("stt.final", {"text": text})):
        await hub.publish(
            Envelope.model_validate(
                {"type": t, "source": "keyboard@x", "session_id": "main", "payload": p}
            )
        )


async def test_head_reads_the_screen_through_the_screen_eye() -> None:
    """頭が read_screen → 目(eye-screen が名乗ったツール)が1枚撮る → 観察係が質問つきで見る
    → 答えが tool.result で頭に届く。"""
    answers = [
        observation(summary="ワールドに入った"),
        observation(activity="洞窟を探索中", answer="ハートは3つ残っている"),
    ]
    hub, mgr, head, vlm, eye, grab, t, to_eye, to_mouth, tick = await setup(answers=answers)
    head._replies = [read_screen_reply("体力はいくつ?"), SAID]
    await hub.publish(eye.hello())
    await tick()  # 撮ってよいと返る
    await tick()  # 最初の1枚
    assert len(vlm.calls) == 1
    assert "read_screen" in "".join(t.name for t in hub.plugins.tools())
    await talk_to(hub, "体力どう?")
    await mgr.wait_idle()
    call = next(e for e in to_eye if e.type == "tool.call")
    assert call.payload["name"] == "read_screen"
    t[0] = 1.0
    await tick()  # 変化が無くても撮る
    assert len(vlm.calls) == 2
    text = vlm.calls[1]["messages"][-1]["content"]
    assert "送られた理由: manual" in text and "相棒からの質問: 体力はいくつ?" in text
    assert "前回の画像" not in text  # 質問に答えるときは今回の1枚だけ
    assert len(head.calls) == 2
    last = head.calls[1][-1]["content"]
    assert "ハートは3つ残っている" in last
    # 頭は観察係の答えだけでなく、撮った画像を自分で見る
    assert len(head.images[1]) == 1 and head.images[1][0].startswith("data:image/jpeg")
    assert "read_screen で頼んだ画面(質問: 体力はいくつ?)" in last
    assert "requested" not in last
    assert not mgr.sessions["main"]._reads


async def test_read_screen_on_a_private_window_fails_at_once() -> None:
    from guide.eye.screen.capture import ForegroundWindow

    hub, mgr, head, vlm, eye, grab, t, to_eye, to_mouth, tick = await setup()
    head._replies = [read_screen_reply("何が見える?"), SAID]
    eye.watcher = ScriptedWatcher(
        [ForegroundWindow(9, "家計簿.xlsx - Excel", "EXCEL.EXE", 0, 0, 320, 180)]
    )
    await hub.publish(eye.hello())
    await tick()  # 撮らないと返る
    await talk_to(hub, "画面見て")
    await mgr.wait_idle()
    await tick()  # 撮らずに失敗を返す
    assert vlm.calls == []
    assert len(head.calls) == 2
    assert "撮らない設定" in head.calls[1][-1]["content"]
    assert not mgr.sessions["main"]._reads


def test_screen_eye_names_itself_with_read_screen() -> None:
    eye, _, _ = __import__("tests.test_screen_eye", fromlist=["make_eye"]).make_eye([GAME])
    hello = eye.hello()
    assert hello.type == "plugin.hello"
    provides = hello.payload["provides"]
    assert "label" in provides["eye"]
    assert [t["name"] for t in provides["tools"]] == ["read_screen"]


def test_python_plugin_eye_offers_read_screen_only_with_on_look() -> None:
    from guide.plugin import Plugin

    cam = Plugin("cam", component="cam", eye="カメラ")
    assert "tools" not in cam.hello()["payload"]["provides"]
    cam.on_look(lambda: None)
    tools = cam.hello()["payload"]["provides"]["tools"]
    assert [t["name"] for t in tools] == ["read_screen"]


async def test_observer_can_hand_the_picture_to_the_head() -> None:
    """観察係が「文だけでは伝わりにくい」(show_head)と言った notable な画面は、頭も画像で見る。
    そうでない観察では画像を添えない。"""
    answers = [
        observation(summary="ワールドに入った", notable=True, show_head_reason=""),
        observation(
            summary="複雑な配線の装置が完成した", notable=True, show_head_reason="配線の配置"
        ),
    ]
    hub, mgr, head, vlm, eye, grab, t, to_eye, to_mouth, tick = await setup(answers=answers)
    await tick()
    await tick()
    s = mgr.sessions["main"]
    assert head.images == [[]]  # notable でも show_head でなければ文だけ
    s.state = s.state.__class__(config=s.state.config)  # クールダウン(20秒)を戻す
    grab.image = blank(200)
    t[0] = 100.0
    await tick()
    assert len(head.images) == 2 and len(head.images[1]) == 1
    assert "文だけでは伝わりにくい」と添えた画面(配線の配置)" in head.calls[1][-1]["content"]
