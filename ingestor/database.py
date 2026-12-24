"""All SQL used by the ingestor."""

from dataclasses import astuple, fields

import psycopg2
from psycopg2.extras import execute_values

from rules import Event
from validation import COLUMNS, MAX_AGE

EVENT_COLUMNS = ", ".join(f.name for f in fields(Event))

INSERT_TELEMETRY = f"""
    INSERT INTO telemetry ({", ".join(COLUMNS)}) VALUES %s
    ON CONFLICT (flight_id, time) DO NOTHING
"""

UPSERT_ALERTS = f"""
    INSERT INTO flight_alerts ({EVENT_COLUMNS}) VALUES %s
    ON CONFLICT (flight_id, rule_code, started_at) DO UPDATE SET
        severity   = EXCLUDED.severity,
        threshold  = EXCLUDED.threshold,
        peak_value = EXCLUDED.peak_value,
        ended_at   = EXCLUDED.ended_at
"""


def connect(**params):
    return psycopg2.connect(connect_timeout=5, **params)


def load_state(conn) -> tuple[list[Event], dict]:
    """Rebuild the detector's memory after a restart.

    Samples and alerts are committed together, so the newest stored sample of
    a flight is exactly the last one the detector had processed.
    """
    with conn, conn.cursor() as cur:
        cur.execute(f"SELECT {EVENT_COLUMNS} FROM flight_alerts WHERE ended_at IS NULL")
        open_events = [Event(*row) for row in cur.fetchall()]
        # Older samples would be rejected by validation, so no need to look further.
        cur.execute(
            "SELECT flight_id, max(time) FROM telemetry WHERE time > now() - %s GROUP BY flight_id",
            (MAX_AGE,),
        )
        return open_events, dict(cur.fetchall())


def write_batch(conn, samples: list[dict], events: list[Event]) -> int:
    """Write everything in one transaction; return the number of new rows."""
    inserted = 0
    with conn, conn.cursor() as cur:  # commits on success, rolls back on error
        if samples:
            rows = [tuple(sample[c] for c in COLUMNS) for sample in samples]
            execute_values(cur, INSERT_TELEMETRY, rows, page_size=len(rows))
            inserted = cur.rowcount
        if events:
            execute_values(cur, UPSERT_ALERTS, [astuple(e) for e in events], page_size=len(events))
    return inserted
