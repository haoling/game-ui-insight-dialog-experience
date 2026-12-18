# pyright: basic
from pathlib import Path

from guide.protocol import Envelope
from guide.state import GameEventNote, StateStore
from guide.statedb import StateDB


def test_store_round_trip_survives_reopen(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "guide.db"
    db = StateDB(path)
    store = StateStore(game="minecraft", goal="銅を集める")
    store.apply({"facts": {"player": "haoling"}, "progress": {"deaths": 2}})
    store.remember("player", "こんにちは")
    store.note_event(GameEventNote(ts="t", kind="death", text="死んだ", notable=True))
    db.save("main", store)
    db.close()

    again = StateDB(path).load("main")
    assert again is not None
    assert again.to_json() == store.to_json()
    assert StateDB(path).load("other") is None


def test_add_event_is_idempotent_and_listed_newest_first() -> None:
    db = StateDB(":memory:")
    a = Envelope(type="game.log", source="eye@pc", session_id="main", payload={"kind": "a"})
    b = Envelope(type="game.log", source="eye@pc", session_id="main", payload={"kind": "b"})
    assert db.add_event(a, "a", False, "A")
    assert not db.add_event(a, "a", False, "A")
    assert db.add_event(b, "b", True, "B")
    got = db.events("main")
    assert [e["kind"] for e in got] == ["b", "a"]
    assert got[0]["notable"] is True and got[0]["payload"] == {"kind": "b"}
    assert db.events("other") == []
