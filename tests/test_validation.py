"""Could this reading be real? Impossible data must never reach the database."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from validation import InvalidPayload, parse_payload

NOW = datetime(2026, 12, 24, 15, 0, tzinfo=timezone.utc)


def payload(**changes) -> bytes:
    data = {
        "timestamp": NOW.isoformat(), "flight_id": "F1", "aircraft_id": "A1",
        "aircraft_type": "A320", "source": "simulator", "phase": "CRUISE", "roll_deg": 2.0,
    }
    return json.dumps({**data, **changes}).encode()


def test_valid_payload_keeps_missing_sensors_as_none():
    sample = parse_payload(payload(), now=NOW)
    assert sample["roll_deg"] == 2.0
    assert sample["egt_c"] is None  # not measured, which is not zero


def test_dangerous_but_possible_value_is_accepted():
    assert parse_payload(payload(roll_deg=-179.8), now=NOW)["roll_deg"] == -179.8


@pytest.mark.parametrize("changes", [
    {"egt_c": -9999},                               # broken sensor
    {"roll_deg": float("nan")},
    {"roll_deg": True},                             # bool is an int in Python
    {"roll_deg": "12"},
    {"roll_deg": None},                             # no sensor left
    {"altitude": 1000},                             # typo of altitude_ft
    {"phase": "TAXI"},
    {"flight_id": "a\u0000b"},                      # PostgreSQL cannot store NUL
    {"flight_id": None},
    {"timestamp": "2026-12-24T15:00:00"},           # no time zone
    {"timestamp": "1970-01-01T00:00:00+00:00"},     # clock never set
    {"timestamp": (NOW + timedelta(hours=1)).isoformat()},
    {"timestamp": 5},
])
def test_invalid_values_are_rejected(changes):
    with pytest.raises(InvalidPayload):
        parse_payload(payload(**changes), now=NOW)


@pytest.mark.parametrize("raw", [b"", b"hello", b"[]", b"\xff\xfe", b"[" * 100_000])
def test_garbage_is_rejected(raw):
    with pytest.raises(InvalidPayload):
        parse_payload(raw, now=NOW)
