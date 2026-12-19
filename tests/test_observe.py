# pyright: basic
"""撮ってよいかの判定・観察係の予算・観察係。"""

import asyncio
import json

import pytest

from guide.head.client import Completion
from guide.observe import Budget, CapturePolicy, Decision, Observer, parse_observation, window_key
from guide.observe.config import observe_from_env
from guide.protocol import Envelope
from guide.statedb import StateDB


class FakeAsker:
    """ask を記録し、決まった答えを返す偽物のモデル。"""

    def __init__(self, answers=(), cost: float | None = 0.001, fail: bool = False) -> None:
        self.model = "fake-vlm"
        self.answers = list(answers)
        self.cost = cost
        self.fail = fail
        self.calls: list[dict] = []

    async def ask(self, messages, images=(), schema=None, schema_name="reply"):
        msgs = [dict(m) for m in messages]
        imgs = list(images)
        for m in msgs:  # 画像を content parts に入れて渡す係もある。読みやすく平らにする
            if isinstance(m.get("content"), list):
                parts = m["content"]
                imgs += [p["image_url"]["url"] for p in parts if p.get("type") == "image_url"]
                m["content"] = "\n".join(p["text"] for p in parts if p.get("type") == "text")
        self.calls.append({"messages": msgs, "images": imgs, "schema": schema_name})
        if self.fail:
            raise RuntimeError("HTTP 500")
        text = self.answers.pop(0) if self.answers else json.dumps(observation())
        usage = {} if self.cost is None else {"cost": self.cost}
        return Completion(text=text, model=self.model, usage=usage)


def observation(**kw) -> dict:
    return {
        "activity": "Minecraftをプレイ中",
        "game": "Minecraft",
        "playing": True,
        "summary": "変化なし",
        "notable": False,
        "details": {},
    } | kw


# ---- 撮ってよいか --------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "process"),
    [
        ("#general - Discord", "Discord.exe"),
        ("受信トレイ - Gmail - Google Chrome", "chrome.exe"),
        ("管理者: Windows PowerShell", "WindowsTerminal.exe"),
        ("三井住友銀行 - Microsoft Edge", "msedge.exe"),
        ("", ""),
    ],
)
def test_private_windows_are_never_captured(title: str, process: str) -> None:
    d = CapturePolicy(model=FakeAsker()).decide({"title": title, "process": process})
    assert d.allow is False


def test_user_lists_win_over_the_builtin_rules() -> None:
    p = CapturePolicy(allow=["javaw.exe", "discord"], deny=["minecraft wiki"])
    assert p.decide({"title": "Minecraft* 1.21.1", "process": "javaw.exe"}).allow is True
    assert p.decide({"title": "Discord", "process": "Discord.exe"}).allow is True
    d = p.decide({"title": "Minecraft Wiki - Chrome", "process": "javaw.exe"})
    assert d.allow is False and d.by == "user"


def test_unknown_window_is_denied_without_a_model() -> None:
    d = CapturePolicy().decide({"title": "Some Game", "process": "game.exe"})
    assert d.allow is False and d.by == "default"
    assert CapturePolicy(unknown_allows=True).decide({"title": "x", "process": "x.exe"}).allow


async def test_model_is_asked_by_text_only_and_remembered(tmp_path) -> None:
    db = StateDB(tmp_path / "g.db")
    model = FakeAsker([json.dumps({"allow": True, "reason": "ゲーム"})])
    p = CapturePolicy(db=db, model=model)
    w = {"title": "Arknights: Endfield 12:34", "process": "Endfield.exe"}
    assert p.decide(w).allow is None
    d = await p.ask(w)
    assert d.allow is True and d.by == "model"
    assert model.calls[0]["images"] == []  # 画像は送らない
    assert "Endfield.exe" in model.calls[0]["messages"][-1]["content"]
    # 時計の数字が変わっても同じウィンドウ。再起動しても覚えている
    again = CapturePolicy(db=db, model=model)
    d2 = again.decide({"title": "Arknights: Endfield 12:35", "process": "Endfield.exe"})
    assert d2.allow is True and d2.by == "memory"
    assert len(model.calls) == 1


async def test_model_failure_falls_back_to_deny() -> None:
    p = CapturePolicy(model=FakeAsker(fail=True))
    w = {"title": "Something", "process": "x.exe"}
    d = await p.ask(w)
    assert d.allow is False
    assert p.decide(w).allow is None  # 失敗は覚えない(次にまた聞く)


def test_window_key_ignores_numbers_and_process_case() -> None:
    assert window_key({"title": "FPS 60", "process": "A.EXE"}) == window_key(
        {"title": "FPS 144", "process": "a.exe"}
    )


# ---- 予算 ----------------------------------------------------------------


def test_budget_paces_calls_by_the_real_cost() -> None:
    t = [0.0]
    b = Budget(per_hour=1.0, burst_sec=60.0, clock=lambda: t[0])
    calls = 0
    while b.wait() == 0 and calls < 100:
        b.spend(0.004)
        calls += 1
    assert calls == 4  # 60秒分(約$0.0167)の貯金で $0.004 を4回
    assert b.wait() > 0
    # 1時間で使えるのは $1 前後
    spent = 0.0
    for _ in range(3600):
        t[0] += 1
        if b.wait() == 0:
            spent += b.spend(0.004)
    assert 0.95 <= spent <= 1.05


def test_budget_unknown_cost_uses_the_estimate() -> None:
    b = Budget(guess=0.003, clock=lambda: 0.0)
    assert b.spend(None) == 0.003
    assert b.snapshot()["spent_last_hour"] == 0.003


def test_zero_budget_never_calls() -> None:
    assert Budget(per_hour=0, clock=lambda: 0.0).wait() == float("inf")


# ---- 観察係 --------------------------------------------------------------


def frame(reason: str, key: str = "1|javaw.exe|Minecraft", score: float = 0.5, n: int = 0):
    return Envelope(
        type="screen.frame",
        source="eye-screen@gamepc",
        session_id="main",
        payload={
            "window": {"key": key, "title": "Minecraft", "process": "javaw.exe"},
            "frame_ref": f"gamepc:ring:{n}",
            "reason": reason,
            "score": score,
            "image": "data:image/jpeg;base64,AAAA",
            **({"crop": "data:image/jpeg;base64,BBBB"} if reason == "change" else {}),
        },
    )


async def test_observer_publishes_what_it_saw() -> None:
    got: list[Envelope] = []

    async def publish(e):
        got.append(e)

    model = FakeAsker([json.dumps(observation(summary="死亡画面", notable=True))], cost=0.0021)
    obs = Observer(model, Budget(), publish)
    obs.offer(frame("change"))
    await obs.wait_idle()
    p = got[0].payload
    assert got[0].type == "screen.observed" and got[0].source == "observer@nerve"
    assert p["ok"] and p["notable"] and p["summary"] == "死亡画面"
    assert p["cost"] == 0.0021 and p["cost_known"]
    assert model.calls[0]["images"] == [
        "data:image/jpeg;base64,AAAA",
        "data:image/jpeg;base64,BBBB",
    ]
    assert "Minecraft (javaw.exe)" in model.calls[0]["messages"][-1]["content"]
    # 次は前の様子と最近の変化を覚えたまま見る
    obs.offer(frame("keyframe", n=1))
    await obs.wait_idle()
    user = model.calls[1]["messages"][-1]["content"]
    assert "Minecraftをプレイ中" in user and "死亡画面" in user
    # 前回見た画像も一緒に渡して見比べさせる
    assert model.calls[1]["images"] == [
        "data:image/jpeg;base64,AAAA",  # 前回
        "data:image/jpeg;base64,AAAA",  # 今回
    ]
    assert "前回の画像:" in user and "今回の画像:" in user


async def test_no_news_is_not_kept_as_history() -> None:
    async def publish(e):
        pass

    answers = [json.dumps(observation(summary=s)) for s in ("初回観察", "変化なし", "種を拾った")]
    obs = Observer(FakeAsker(answers), Budget(), publish)
    for i in range(3):
        obs.offer(frame("change", n=i))
        await obs.wait_idle()
    assert list(obs.recent) == ["種を拾った"]


async def test_observer_keeps_only_the_most_important_frame_while_waiting() -> None:
    got: list[Envelope] = []

    async def publish(e):
        got.append(e)

    gate = asyncio.Event()
    model = FakeAsker()
    orig = model.ask

    async def slow(*a, **k):
        await gate.wait()
        return await orig(*a, **k)

    model.ask = slow
    obs = Observer(model, Budget(), publish)
    obs.offer(frame("new_window", n=0))  # すぐ見始める
    await asyncio.sleep(0)
    obs.offer(frame("keyframe", n=1))
    obs.offer(frame("change", score=0.1, n=2))
    obs.offer(frame("change", score=0.05, n=3))  # 小さい変化は捨てられる
    obs.offer(frame("keyframe", n=4))
    gate.set()
    await obs.wait_idle()
    assert [e.payload["frame_ref"] for e in got] == ["gamepc:ring:0", "gamepc:ring:2"]
    assert obs.dropped == 3


async def test_observer_failure_is_reported_and_costs_the_estimate() -> None:
    got: list[Envelope] = []

    async def publish(e):
        got.append(e)

    obs = Observer(FakeAsker(fail=True), Budget(guess=0.002), publish)
    obs.offer(frame("new_window"))
    await obs.wait_idle()
    assert got[0].payload["ok"] is False and got[0].payload["cost"] == 0.002


def test_parse_observation_repairs_and_fills_defaults() -> None:
    o = parse_observation(
        '```json\n{"activity": "ブラウザで攻略記事", "game": null, "playing": false}\n```'
    )
    assert o["activity"] == "ブラウザで攻略記事" and o["game"] is None
    assert o["notable"] is False and o["details"] == {}


def test_observe_from_env() -> None:
    policy, model, budget = observe_from_env(
        {
            "GUIDE_OBSERVER_MODEL": "google/gemini-2.5-flash",
            "GUIDE_OBSERVER_BUDGET": "0.5",
            "GUIDE_CAPTURE_ALLOW": "javaw.exe, Endfield.exe",
        }
    )
    assert model is not None and model.model == "google/gemini-2.5-flash"
    assert budget.per_hour == 0.5
    assert policy.allow == ("javaw.exe", "endfield.exe")
    assert policy.model is None
    _, none, b = observe_from_env({})
    assert none is None and b.per_hour == 1.0


def test_own_dashboard_is_not_captured() -> None:
    d = CapturePolicy(unknown_allows=True).decide(
        {"title": "GUIDE nerve dashboard - Google Chrome", "process": "chrome.exe"}
    )
    assert d.allow is False


async def test_email_in_title_is_hidden_from_the_model_and_memory(tmp_path) -> None:
    db = StateDB(tmp_path / "g.db")
    model = FakeAsker([json.dumps({"allow": False, "reason": "x"})])
    w = {"title": "Notes - someone@example.com - App", "process": "notes.exe"}
    await CapturePolicy(db=db, model=model).ask(w)
    sent = model.calls[0]["messages"][-1]["content"]
    assert "someone@example.com" not in sent and "<メール>" in sent
    assert "example.com" not in window_key(w)


async def test_observer_gives_up_on_a_call_that_never_ends() -> None:
    got: list[Envelope] = []

    async def publish(e):
        got.append(e)

    model = FakeAsker()

    async def hang(*a, **k):
        await asyncio.Event().wait()

    model.ask = hang  # pyright: ignore[reportAttributeAccessIssue]
    obs = Observer(model, Budget(), publish, timeout=0.05)
    obs.offer(frame("new_window"))
    await obs.wait_idle()
    assert got[0].payload["ok"] is False and "Timeout" in got[0].payload["error"]


async def test_model_names_the_game_and_reuses_known_names(tmp_path) -> None:
    db = StateDB(tmp_path / "g.db")
    model = FakeAsker(
        [
            json.dumps({"allow": True, "reason": "ランチャー", "game": "Arknights: Endfield"}),
            json.dumps({"allow": True, "reason": "本体", "game": "Arknights: Endfield"}),
        ]
    )
    p = CapturePolicy(db=db, model=model)
    launcher = {"title": "Endfield Launcher", "process": "launcher.exe"}
    client = {"title": "Arknights: Endfield", "process": "Endfield.exe"}
    assert (await p.ask(launcher)).game == "Arknights: Endfield"
    await p.ask(client)
    # 2回目は、それまでに出てきたゲームの名前を見せて同じ名前を使わせる
    assert "Arknights: Endfield" in model.calls[1]["messages"][-1]["content"]
    again = CapturePolicy(db=db)
    assert again.decide(launcher).game == "Arknights: Endfield"  # 再起動しても覚えている


async def test_allow_list_still_asks_which_game() -> None:
    model = FakeAsker([json.dumps({"allow": False, "reason": "?", "game": "Minecraft"})])
    p = CapturePolicy(allow=["javaw.exe"], model=model)
    w = {"title": "Minecraft* 1.21.1", "process": "javaw.exe"}
    assert p.decide(w).allow is None  # 撮るのは決まっているが、どのゲームかを聞く
    d = await p.ask(w)
    assert d.allow is True and d.by == "user" and d.game == "Minecraft"  # 自分の一覧が勝つ
    assert p.decide(w) == d


def test_old_database_gets_the_game_column(tmp_path) -> None:
    import sqlite3

    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE capture_policy (key TEXT PRIMARY KEY, allow INTEGER NOT NULL,"
        " reason TEXT NOT NULL, decided_by TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )
    con.execute("INSERT INTO capture_policy VALUES ('a|b', 1, 'r', 'model', 't')")
    con.commit()
    con.close()
    db = StateDB(path)
    assert db.capture_decision("a|b") == (True, "r", "model", None)
    w = {"title": "b", "process": "a"}  # window_key == "a|b"
    assert window_key(w) == "a|b"
    # 名前を覚える前に「撮る」と決めた窓は、システムモデルがいればゲーム名を聞き直す
    assert CapturePolicy(db=db, model=FakeAsker()).decide(w).allow is None
    assert CapturePolicy(db=db).decide(w) == Decision(True, "r", "memory", None)


async def test_window_that_is_not_a_game_is_not_asked_again(tmp_path) -> None:
    db = StateDB(tmp_path / "g.db")
    model = FakeAsker([json.dumps({"allow": True, "reason": "画像ビューア", "game": None})])
    w = {"title": "写真", "process": "photos.exe"}
    await CapturePolicy(db=db, model=model).ask(w)
    d = CapturePolicy(db=db, model=FakeAsker()).decide(w)
    assert d.allow is True and d.game is None and d.by == "memory"
    assert db.capture_games() == []


async def test_manual_frame_skips_the_budget_wait_and_goes_first() -> None:
    got: list[Envelope] = []

    async def publish(e):
        got.append(e)

    budget = Budget(per_hour=0.001)
    budget.spend(1.0)  # 使い切った。ふつうは長く待たされる
    assert budget.wait() > 60
    obs = Observer(FakeAsker(), budget, publish)
    obs.offer(frame("manual", n=7))
    await asyncio.wait_for(obs.wait_idle(), 2)
    assert got[0].payload["reason"] == "manual"


async def test_manual_frame_is_not_observed_when_the_budget_is_zero() -> None:
    async def publish(e):
        raise AssertionError("must not observe")

    obs = Observer(FakeAsker(), Budget(per_hour=0), publish)
    obs.offer(frame("manual"))
    await asyncio.sleep(0.05)
    assert obs.busy
    await obs.aclose()


def test_show_head_needs_a_reason_and_a_notable_change() -> None:
    from guide.observe.observer import parse_observation

    def parsed(**kw):
        return parse_observation(json.dumps(observation(**kw)))

    assert not parsed(notable=True, show_head_reason="")["show_head"]
    assert not parsed(notable=False, show_head_reason="地図が出た")["show_head"]
    assert not parsed(notable=True, show_head=True)["show_head"]  # 真偽だけでは見せない
    assert parsed(notable=True, show_head_reason="地図が出た")["show_head"]
