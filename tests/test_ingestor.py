"""The delivery guarantee: acknowledge only what is safely stored."""

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

import database
import main


def message(mid: int, payload: bytes | None = None) -> SimpleNamespace:
    if payload is None:
        payload = json.dumps({
            "timestamp": datetime.now(timezone.utc).isoformat(), "flight_id": "F1", "aircraft_id": "A1",
            "aircraft_type": "C172P", "source": "test", "roll_deg": 40,
        }).encode()
    return SimpleNamespace(mid=mid, qos=1, payload=payload)


@pytest.fixture
def ingestor(monkeypatch):
    """An ingestor with no broker or database; `calls` records what it does, in order."""
    calls = []
    monkeypatch.setattr(database, "load_state", lambda conn: ([], {}))

    def write_batch(conn, samples, events):
        calls.append(("write", len(samples), [e.rule_code for e in events]))
        return len(samples)

    monkeypatch.setattr(database, "write_batch", write_batch)
    ingestor = main.Ingestor(conn=None, topic="t")
    monkeypatch.setattr(ingestor.client, "ack", lambda mid, qos: calls.append(("ack", mid)))
    ingestor.calls = calls
    return ingestor


def test_messages_are_acknowledged_after_the_write(ingestor):
    ingestor._process([message(1), message(2)])
    assert ingestor.calls == [("write", 2, ["EXCESSIVE_BANK"]), ("ack", 1), ("ack", 2)]


def test_nothing_is_acknowledged_when_the_write_fails(ingestor, monkeypatch):
    def fail(*_):
        raise ConnectionError("database is down")

    monkeypatch.setattr(database, "write_batch", fail)
    with pytest.raises(ConnectionError):
        ingestor._process([message(1)])
    assert ingestor.calls == []


def test_invalid_message_is_acknowledged_but_not_stored(ingestor):
    # Otherwise the broker would send it again forever.
    ingestor._process([message(1, b"hello"), message(2)])
    assert ingestor.calls == [("write", 1, ["EXCESSIVE_BANK"]), ("ack", 1), ("ack", 2)]
    assert ingestor.stats["rejected"] == 1


def test_lost_broker_connection_stops_the_process(ingestor):
    ingestor._on_disconnect(None, None, None, "keep alive timeout", None)
    assert ingestor.stop.is_set() and "lost broker connection" in ingestor.error
