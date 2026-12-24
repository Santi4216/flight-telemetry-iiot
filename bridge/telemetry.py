"""Parse FlightGear packets and convert them to the project's units."""

import math

# Same order as flightgear/Protocol/telemetry.xml.
FIELDS = (
    "altitude_ft", "agl_ft", "airspeed_kt", "climb_fps", "heading_deg", "pitch_deg",
    "roll_deg", "rpm", "egt_degf", "fuel_gph", "on_ground", "paused",
)

AVGAS_KG_PER_GALLON = 2.72  # 6.0 lb per US gallon


def parse_packet(packet: bytes) -> dict[str, float]:
    """Return FlightGear's raw values, or raise ValueError if the packet is unusable."""
    parts = packet.decode("ascii").strip().split(",")
    if len(parts) != len(FIELDS):
        raise ValueError(f"expected {len(FIELDS)} values, got {len(parts)}")
    raw = dict(zip(FIELDS, map(float, parts), strict=True))
    if not all(map(math.isfinite, raw.values())):
        raise ValueError("packet contains NaN or infinity")
    return raw


def to_sensor_values(raw: dict[str, float]) -> dict[str, float]:
    """Convert to the names and units of the telemetry table."""
    values = {
        "altitude_ft": raw["altitude_ft"],
        # A parked aircraft can report values slightly below zero.
        "airspeed_kt": max(raw["airspeed_kt"], 0),
        "vertical_speed_fpm": raw["climb_fps"] * 60,
        "heading_deg": raw["heading_deg"] % 360,
        "pitch_deg": raw["pitch_deg"],
        "roll_deg": raw["roll_deg"],
        "engine_rpm": max(raw["rpm"], 0),
        "egt_c": (raw["egt_degf"] - 32) * 5 / 9,
        "fuel_flow_kgh": max(raw["fuel_gph"], 0) * AVGAS_KG_PER_GALLON,
    }
    return {name: round(value, 2) for name, value in values.items()}
