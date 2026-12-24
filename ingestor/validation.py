"""Turn a raw MQTT payload into a clean sample, or reject it.

Validation asks "could this reading be real?". A 38 degree bank is real and
dangerous, so it passes here and is flagged by rules.py. An EGT of -9999 is a
broken sensor, so it is rejected and never reaches the database.
"""

import json
import re
from datetime import datetime, timedelta, timezone

PHASES = {"TAKEOFF", "CLIMB", "CRUISE", "DESCENT", "LANDING"}
ID_FIELDS = ("flight_id", "aircraft_id", "aircraft_type", "source")

# Physically plausible range for each sensor, not operational limits.
SENSOR_RANGES = {
    "altitude_ft": (-2_000, 60_000),
    "airspeed_kt": (0, 700),
    "vertical_speed_fpm": (-30_000, 30_000),
    "heading_deg": (0, 360),
    "pitch_deg": (-90, 90),
    "roll_deg": (-180, 180),
    "engine_rpm": (0, 30_000),
    "egt_c": (-80, 1_500),
    "fuel_flow_kgh": (0, 15_000),
}

# Order of the columns written to the telemetry table.
COLUMNS = ("time", *ID_FIELDS, "phase", *SENSOR_RANGES)

MAX_AGE = timedelta(days=7)
MAX_CLOCK_SKEW = timedelta(minutes=5)

_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,64}")
_ALLOWED_FIELDS = {"timestamp", *ID_FIELDS, "phase", *SENSOR_RANGES}


class InvalidPayload(ValueError):
    """The message can never be stored, so retrying it is pointless."""


def parse_payload(raw: bytes, now: datetime | None = None) -> dict:
    """Return a dict keyed by COLUMNS, or raise InvalidPayload."""
    now = now or datetime.now(timezone.utc)
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise InvalidPayload("not valid JSON") from exc
    if not isinstance(data, dict):
        raise InvalidPayload("payload is not a JSON object")

    # Reject unknown names: a typo such as "altitude" would otherwise be
    # stored as a silent NULL in altitude_ft.
    if unknown := data.keys() - _ALLOWED_FIELDS:
        raise InvalidPayload(f"unknown fields: {sorted(unknown)}")

    sample = {"time": _parse_time(data.get("timestamp"), now)}

    for field in ID_FIELDS:
        value = data.get(field)
        if not isinstance(value, str) or not _ID_PATTERN.fullmatch(value):
            raise InvalidPayload(f"missing or malformed {field}")
        sample[field] = value

    phase = data.get("phase")
    if phase is not None and (not isinstance(phase, str) or phase not in PHASES):
        raise InvalidPayload("unknown phase")
    sample["phase"] = phase

    for field, (low, high) in SENSOR_RANGES.items():
        value = data.get(field)
        if value is not None:
            # bool is a subclass of int in Python, so exclude it explicitly.
            # NaN, which json.loads accepts, fails the range comparison.
            is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
            if not is_number or not low <= value <= high:
                raise InvalidPayload(f"{field} is not a number in [{low}, {high}]")
            value = float(value)
        sample[field] = value

    if all(sample[field] is None for field in SENSOR_RANGES):
        raise InvalidPayload("no sensor values")
    return sample


def _parse_time(value: object, now: datetime) -> datetime:
    try:
        time = datetime.fromisoformat(value)
        if time.tzinfo is None:
            raise InvalidPayload("timestamp has no time zone")
        time = time.astimezone(timezone.utc)
    except InvalidPayload:
        raise
    except (TypeError, ValueError, OverflowError) as exc:
        raise InvalidPayload("missing or malformed timestamp") from exc
    # Catches devices with an unset clock (an ESP32 without NTP reports 1970).
    if not now - MAX_AGE <= time <= now + MAX_CLOCK_SKEW:
        raise InvalidPayload("timestamp too old or in the future")
    return time
