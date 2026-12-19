# pyright: basic
"""頭のプロンプトキャッシュ: 変わらない部分が先頭に揃うこと、Claude には区切りを付けること。"""

import json

import httpx

from guide.cachecheck import collect, report
from guide.head import OpenAICompatHead, PromptLayers, build_messages
from guide.head.client import mark_cache, needs_cache_control
from guide.head.prompt import CACHE_SPLIT
from guide.protocol import Envelope
from guide.state import GameEventNote, StateStore
from guide.turn import InvokeHead
from guide.usage import UsageMeter


def _store() -> StateStore:
    store = StateStore(game="minecraft", goal="鉄を集める")
    store.remember("player", "やあ")
    store.remember("companion", "こんにちは")
    store.note_event(GameEventNote("2026-12-19T11:00:00+00:00", "death", "ゾンビにやられた"))
    return store


def _user(store: StateStore, cmd: InvokeHead) -> str:
    return build_messages(PromptLayers(), store, cmd)[1]["content"]


def test_history_comes_before_what_changes_every_call() -> None:
    text = _user(_store(), InvokeHead(1, "utterance", "次は?", ()))
    split = text.index(CACHE_SPLIT)
    assert text.index("プレイヤー: やあ") < split
    assert text.index("ゾンビにやられた") < split
    assert text.index("ゴール: 鉄を集める") > split
    assert text.index("プレイヤーに話しかけられた: 次は?") > split
    assert "いまの時刻:" in text[split:]
    # 出来事は「何秒前」ではなく時刻で書く(呼ぶたびに文面が変わらないように)
    assert "秒前" not in text[:split] and "分前" not in text[:split]


def test_new_event_and_facts_keep_the_earlier_prefix() -> None:
    store = _store()
    a = _user(store, InvokeHead(1, "event", None, ()))
    store.facts["hp"] = 3
    store.note_event(GameEventNote("2026-12-19T11:00:05+00:00", "hurt", "ダメージを受けた"))
    b = _user(store, InvokeHead(2, "event", None, ()))
    # facts が変わり出来事が1つ増えても、前回の出来事の終わりまでは同じ文面のまま
    stable = a[: a.index(CACHE_SPLIT)].rstrip()
    assert b.startswith(stable)
    store.remember("companion", "大丈夫?")
    c = _user(store, InvokeHead(3, "event", None, ()))
    assert c.startswith(a[: a.index("\n\n# 最近のゲームの出来事")])


def test_old_lines_are_dropped_in_batches() -> None:
    store = StateStore()
    for i in range(store.recent_limit):
        store.remember("player", str(i))
    first = store.recent[0]
    store.remember("player", "x")  # 上限を超えたら keep 件までまとめて捨てる
    assert len(store.recent) == store.recent_keep
    head = store.recent[0]
    for i in range(store.recent_limit - store.recent_keep):
        store.remember("player", f"y{i}")
        assert store.recent[0] == head  # 次に超えるまで先頭は動かない
    assert first != head


def test_cache_control_only_where_needed() -> None:
    assert needs_cache_control("anthropic/claude-sonnet-5.5")
    assert not needs_cache_control("google/gemini-helium")
    assert needs_cache_control("google/gemini-helium", "on")
    assert not needs_cache_control("anthropic/claude-sonnet-5.5", "off")


def test_mark_cache_splits_user_at_the_boundary() -> None:
    msgs = build_messages(PromptLayers(), _store(), InvokeHead(1, "utterance", "次は?", ()))
    marked = mark_cache(msgs)
    sys_parts = marked[0]["content"]
    assert sys_parts[-1]["cache_control"] == {"type": "ephemeral"}
    user_parts = marked[1]["content"]
    assert len(user_parts) == 2
    assert "cache_control" in user_parts[0] and "cache_control" not in user_parts[1]
    assert user_parts[1]["text"].startswith(CACHE_SPLIT)
    assert user_parts[0]["text"] + "\n\n" + user_parts[1]["text"] == msgs[1]["content"]


async def _body(model: str, base_url: str, images: tuple[str, ...] = ()) -> dict:
    bodies: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(req.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    head = OpenAICompatHead(
        base_url=base_url,
        api_key=None,
        model=model,
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        meter=UsageMeter(),
    )
    msgs = build_messages(PromptLayers(), _store(), InvokeHead(1, "utterance", "次は?", ()))
    await head.complete(msgs, images)
    return bodies[0]


async def test_claude_gets_breakpoints_and_images_stay_last() -> None:
    body = await _body("anthropic/claude-sonnet-5.5", "https://openrouter.ai/api/v1", ("data:x",))
    user = body["messages"][1]["content"]
    assert "cache_control" in user[0]
    assert user[-1] == {"type": "image_url", "image_url": {"url": "data:x"}}
    assert body["session_id"].startswith("guide-head-")


async def test_gemini_is_sent_as_plain_text() -> None:
    body = await _body("google/gemini-helium", "https://openrouter.ai/api/v1")
    assert isinstance(body["messages"][0]["content"], str)
    assert isinstance(body["messages"][1]["content"], str)


async def test_session_id_only_for_openrouter() -> None:
    body = await _body("m", "http://localhost:8000/v1")
    assert "session_id" not in body


def test_meter_counts_cached_tokens() -> None:
    meter = UsageMeter(clock=lambda: 0.0)
    usage = {
        "prompt_tokens": 4000,
        "completion_tokens": 10,
        "cost": 0.001,
        "prompt_tokens_details": {"cached_tokens": 3000, "cache_write_tokens": 0},
    }
    meter.record("head", "m", usage, 100)
    meter.record("head", "m", {"prompt_tokens": 4000, "cost": 0.002}, 100)
    line = meter.snapshot()[0]
    assert line["tokens_cached"] == 3000
    assert line["cache_ratio"] == 0.375


def _env(type_: str, payload: dict, **kw: object) -> Envelope:
    base: dict[str, object] = {"type": type_, "source": "nerve@hub", "session_id": "main"}
    base |= {"payload": payload, **kw}
    return Envelope.model_validate(base)


def test_cachecheck_reports_shared_prefix_and_actual_cache() -> None:
    envs = []
    for i, tail in enumerate(["いち", "に"]):
        inv = _env(
            "head.invoke",
            {
                "invocation_id": i + 1,
                "messages": [
                    {"role": "system", "content": "あ" * 900},
                    {"role": "user", "content": tail},
                ],
            },
        )
        envs.append(inv)
        usage = {"prompt_tokens": 1000, "prompt_tokens_details": {"cached_tokens": 900 * i}}
        envs.append(_env("head.reply", {"usage": usage}, correlation_id=inv.id))
    calls = collect(envs)
    assert [c.cached_tokens for c in calls] == [0, 900]
    assert calls[1].shared_tokens > 800
    text = report(calls, min_tokens=512, tail_tokens=0)
    assert "キャッシュ実績: 900 (45%)" in text
