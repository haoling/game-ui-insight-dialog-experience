# pyright: basic
from pathlib import Path

from guide.games.minecraft import MinecraftLogParser, MinecraftRules, split_line
from guide.state import StateStore

FIX = Path(__file__).parent / "fixtures" / "minecraft"


def parse(name: str) -> list[dict]:
    parser = MinecraftLogParser()
    out = []
    for line in (FIX / name).read_text(encoding="utf-8").splitlines():
        p = parser.feed(line)
        if p is not None:
            out.append(p)
    return out


def test_split_line_handles_vanilla_and_neoforge() -> None:
    v = split_line("[21:00:05] [Render thread/INFO]: Setting user: Steve")
    assert v is not None and v.thread == "Render thread" and v.message == "Setting user: Steve"
    n = split_line("[18Dec2026 21:00:05.120] [Server thread/WARN] [minecraft/X]: hi")
    assert n is not None and (n.level, n.logger, n.message) == ("WARN", "minecraft/X", "hi")
    assert split_line("\tat java.lang.Thread.run(Thread.java:1583)") is None


def test_neoforge_japanese_log() -> None:
    kinds = [(p["kind"], p["data"]) for p in parse("neoforge-ja.log")]
    assert kinds == [
        ("session.user", {"player": "haoling"}),
        ("world.starting", {"version": "1.21.1"}),
        ("world.load", {"world": "メカニズム工場"}),
        ("player.joined", {"player": "haoling"}),
        ("advancement", {"player": "haoling", "title": "石器時代", "category": "task"}),
        ("death", {"player": "haoling", "message": "haolingはゾンビに殺された"}),
        (
            "advancement",
            {"player": "haoling", "title": "完全に冷却された", "category": "challenge"},
        ),
        ("chat", {"player": "haoling", "message": "銅が足りない"}),
        ("death", {"player": "haoling", "message": "haolingは溶岩遊泳を試みた"}),
        ("world.stop", {}),
    ]


def test_vanilla_english_log_strips_formatting_codes() -> None:
    got = [
        (p["kind"], p["data"].get("player"), p["data"].get("title"))
        for p in parse("vanilla-en.log")
    ]
    assert got == [
        ("session.user", "Steve", None),
        ("server.connect", None, None),
        ("player.joined", "Steve", None),
        ("player.joined", "Alex", None),
        ("advancement", "Steve", "Stone Age"),
        ("death", "Steve", None),
        ("death", "Alex", None),
        ("advancement", "Steve", "Acquire Hardware"),
        ("chat", "Alex", None),
        ("system", None, None),
        ("player.left", "Alex", None),
    ]


def run_rules(name: str) -> tuple[StateStore, list[tuple[str, bool]]]:
    store = StateStore(game="minecraft")
    rules = MinecraftRules()
    seen = []
    for p in parse(name):
        r = rules.reduce(store, p)
        store.apply(r.update)
        seen.append((p["kind"], r.notable))
    return store, seen


def test_rules_fill_facts_and_progress() -> None:
    store, seen = run_rules("neoforge-ja.log")
    assert store.facts == {
        "player": "haoling",
        "version": "1.21.1",
        "world": "メカニズム工場",
        "in_world": False,
    }
    assert store.progress["deaths"] == 2
    assert store.progress["last_death"] == "haolingは溶岩遊泳を試みた"
    assert store.progress["advancements"] == ["石器時代", "完全に冷却された"]
    assert [k for k, notable in seen if notable] == [
        "player.joined",
        "advancement",
        "death",
        "advancement",
        "death",
    ]


def test_rules_ignore_other_players_in_multiplayer() -> None:
    store, seen = run_rules("vanilla-en.log")
    assert store.facts["server"] == "mc.example.net:25565"
    assert store.progress["deaths"] == 1  # Alex の死亡は数えない
    assert [k for k, notable in seen if notable] == [
        "player.joined",
        "advancement",
        "death",
        "advancement",
    ]


def test_same_advancement_twice_is_not_notable() -> None:
    store = StateStore(game="minecraft", facts={"player": "a"})
    rules = MinecraftRules()
    p = {"kind": "advancement", "text": "", "data": {"player": "a", "title": "X"}}
    first = rules.reduce(store, p)
    store.apply(first.update)
    assert first.notable
    assert not rules.reduce(store, p).notable
