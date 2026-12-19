from datetime import datetime

import pytest
from pydantic import ValidationError

from guide.protocol import EVENT_TYPES, Envelope, new_ulid


def make(**kw: object) -> Envelope:
    base: dict[str, object] = {"type": "ptt.down", "source": "mouth@phone", "session_id": "s1"}
    base.update(kw)
    return Envelope.model_validate(base)


def test_event_types_are_19() -> None:
    assert len(EVENT_TYPES) == 23


def test_defaults_are_filled() -> None:
    env = make()
    assert len(env.id) == 26
    assert len(env.trace_id) == 32
    assert len(env.span_id) == 16
    assert env.ts.tzinfo is not None


def test_ulid_is_sortable_by_time() -> None:
    a = new_ulid(now_ms=1_000, randomness=b"\xff" * 10)
    b = new_ulid(now_ms=1_001, randomness=b"\x00" * 10)
    assert a < b


def test_ulid_rejects_bad_randomness() -> None:
    with pytest.raises(ValueError):
        new_ulid(randomness=b"short")


@pytest.mark.parametrize(
    "kw",
    [
        {"type": "unknown.event"},
        {"source": "no-at-sign"},
        {"id": "not-a-ulid"},
        {"trace_id": "0" * 32},
        {"span_id": "XYZ"},
        {"ts": datetime(2026, 12, 18, 9, 0, 0)},
        {"extra_field": 1},
    ],
)
def test_invalid_envelopes_are_rejected(kw: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        make(**kw)


def test_roundtrip_json() -> None:
    env = make(payload={"origin": "phone"}, correlation_id="req_1", game="ff14")
    assert Envelope.model_validate_json(env.model_dump_json()) == env


def test_child_keeps_trace_and_session() -> None:
    parent = make(game="elite")
    child = parent.child("stt.final", source="nerve@home", payload={"text": "hi"})
    assert child.trace_id == parent.trace_id
    assert child.session_id == parent.session_id
    assert child.game == "elite"
    assert child.span_id != parent.span_id
    assert child.id != parent.id
