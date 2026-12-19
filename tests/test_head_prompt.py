from guide.head import PromptLayers, build_messages, situation_text
from guide.head.prompt import CORE_LAYER, OUTPUT_LAYER
from guide.state import StateStore
from guide.turn import GameEvent, InvokeHead, ResultArrived


def test_layers_are_stacked_in_order_and_output_is_last() -> None:
    layers = PromptLayers(
        game_profile="# ゲーム\nMinecraft", character="# キャラ\nねこ", advanced="追記"
    )
    text = layers.system_text()
    order = [
        text.index(s) for s in (CORE_LAYER[:20], "Minecraft", "ねこ", "追記", OUTPUT_LAYER[:10])
    ]
    assert order == sorted(order)
    assert text.endswith(OUTPUT_LAYER)


def test_empty_layers_are_skipped() -> None:
    text = PromptLayers(character="").system_text()
    assert text == CORE_LAYER + "\n\n" + OUTPUT_LAYER


def test_system_text_does_not_change_between_calls() -> None:
    """層1〜4は毎回同じ文面(プロンプトキャッシュに乗せる)。状況は user 側にだけ入る。"""
    layers = PromptLayers()
    store = StateStore()
    a = build_messages(layers, store, InvokeHead(1, "utterance", "やあ", ()))
    store.remember("player", "やあ")
    store.goal = "鉄を集める"
    b = build_messages(layers, store, InvokeHead(2, "utterance", "次は?", ()))
    assert a[0] == b[0]
    assert a[0]["role"] == "system"
    assert a[1] != b[1]


def test_situation_includes_store_and_trigger() -> None:
    store = StateStore(game="minecraft", goal="鉄を集める")
    store.facts["tool"] = "石のツルハシ"
    store.remember("player", "こんにちは")
    store.remember("companion", "やあ")
    text = situation_text(store, InvokeHead(3, "utterance", "次は何する?", ()))
    assert "ゲーム: minecraft" in text
    assert "ゴール: 鉄を集める" in text
    assert "石のツルハシ" in text
    assert "プレイヤー: こんにちは" in text
    assert "あなた: やあ" in text
    assert "プレイヤーに話しかけられた: 次は何する?" in text


def test_situation_for_results_and_events() -> None:
    store = StateStore()
    r = ResultArrived("c1", {"mob": "スライム", "count": 3})
    text = situation_text(store, InvokeHead(1, "result", None, (r,)))
    assert "# 届いた結果" in text
    assert "スライム" in text
    ev = GameEvent(kind="death", now=0.0, data={"cause": "creeper"})
    text = situation_text(store, InvokeHead(2, "event", None, (), events=(ev,)))
    assert "ゲームのイベント: death" in text
    assert "speak を false" in text


def test_requested_look_must_be_answered() -> None:
    store = StateStore()
    ev = GameEvent(kind="screen", now=0.0, data={"summary": "変化なし", "requested": True})
    text = situation_text(store, InvokeHead(1, "event", None, (), events=(ev,)))
    assert "必ず答える" in text
    assert "speak を false にする" not in text


def test_core_asks_for_a_question_and_to_keep_the_system_out_of_talk() -> None:
    from guide.head.prompt import CORE_LAYER

    assert "必ず question" in CORE_LAYER
    assert "聞かれない限りしない" in CORE_LAYER and "聞かれたら答えてよい" in CORE_LAYER
