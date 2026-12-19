# pyright: basic
"""Minecraft のログ → 目 → ハブ → セッション → 状態ストア(SQLite)の縦の流れ。"""

from pathlib import Path

from fastapi.testclient import TestClient

from guide.eye.minecraft import build_envelopes
from guide.games.minecraft import MinecraftLogParser
from guide.head import FakeHead
from guide.hub import Hub, create_app
from guide.session import SessionManager
from guide.statedb import StateDB

FIX = Path(__file__).parent / "fixtures" / "minecraft"


def envelopes(name: str):
    lines = (FIX / name).read_text(encoding="utf-8").splitlines()
    return build_envelopes(lines, MinecraftLogParser(), "main", "eye@gamepc")


async def feed(db: StateDB, head: FakeHead, name: str, *, clock: float = 100.0):
    hub = Hub()
    mgr = SessionManager(hub, head, db=db, clock=lambda: clock)
    to_mouth = []

    async def mouth(e):
        to_mouth.append(e)

    hub.connect("mouth", mouth)
    for env in envelopes(name):
        await hub.publish(env)
        await mgr.wait_idle()
    return hub, mgr, to_mouth


async def test_log_fills_sqlite_store_and_survives_restart(tmp_path: Path) -> None:
    path = tmp_path / "guide.db"
    db = StateDB(path)
    head = FakeHead()
    _, mgr, to_mouth = await feed(db, head, "neoforge-ja.log")
    store = mgr.sessions["main"].store
    assert store.game == "minecraft"
    assert store.facts["sensed"]["Minecraft"]["world"] == "メカニズム工場"
    assert store.progress["deaths"] == 2
    assert [n.kind for n in store.events][:3] == ["session.user", "world.starting", "world.load"]
    # 状態が変わるたびに口へ state.changed が出る
    assert any(e.type == "state.changed" and "progress" in e.payload for e in to_mouth)
    await mgr.aclose()
    db.close()

    # 神経を再起動しても続きから
    db2 = StateDB(path)
    rows = db2.events("main", 100)
    assert len(rows) == len(envelopes("neoforge-ja.log"))
    assert rows[-1]["kind"] == "session.user"
    mgr2 = SessionManager(Hub(), FakeHead(), db=db2)
    again = mgr2.get("main").store
    assert again.progress["advancements"] == ["石器時代", "完全に冷却された"]
    assert again.facts["sensed"]["Minecraft"]["player"] == "haoling"
    await mgr2.aclose()


async def test_only_notable_events_reach_the_head() -> None:
    head = FakeHead()
    _, mgr, _ = await feed(StateDB(":memory:"), head, "neoforge-ja.log")
    # 能動発話のクールダウン(20秒)があるので、時計が止まっていれば最初の1件(参加)だけ
    assert len(head.calls) == 1
    prompt = head.calls[0][1]["content"]
    assert "ゲームのイベント: player.joined" in prompt
    assert "# 最近のゲームの出来事" in prompt
    assert "[world.load] ワールド「メカニズム工場」を読み込み" in prompt
    await mgr.aclose()


async def test_resent_envelope_is_not_applied_twice() -> None:
    db = StateDB(":memory:")
    hub = Hub()
    mgr = SessionManager(hub, FakeHead(), db=db, clock=lambda: 0.0)
    death = next(e for e in envelopes("neoforge-ja.log") if e.payload["kind"] == "death")
    s = mgr.get("main", "minecraft")
    await s.handle(death)
    await s.handle(death)  # ハブの重複排除の窓を越えて再送されたとき
    assert s.store.progress["deaths"] == 1
    await mgr.aclose()


def test_game_events_api() -> None:
    db = StateDB(":memory:")
    hub = Hub()
    mgr = SessionManager(hub, FakeHead(), db=db)
    app = create_app(hub, sessions=mgr)
    with TestClient(app) as client:
        for env in envelopes("vanilla-en.log")[:3]:
            db.add_event(env, env.payload["kind"], False, env.payload["text"])
        got = client.get("/api/game-events", params={"limit": 2}).json()
        assert got["session_id"] == "main"
        assert [e["kind"] for e in got["events"]] == ["player.joined", "server.connect"]
    assert TestClient(create_app(Hub())).get("/api/game-events").status_code == 404


def test_dry_run_reads_gz_archive(tmp_path: Path, capsys) -> None:
    import asyncio
    import gzip
    import json

    from guide.eye.minecraft import parse_args, run

    f = tmp_path / "2026-12-18-1.log.gz"
    f.write_bytes(gzip.compress((FIX / "neoforge-ja.log").read_bytes()))
    asyncio.run(asyncio.wait_for(run(parse_args(["--log", str(f), "--dry-run"])), timeout=5))
    lines = capsys.readouterr().out.splitlines()
    assert json.loads(lines[0])["kind"] == "session.user"
    assert len(lines) == len(envelopes("neoforge-ja.log"))
