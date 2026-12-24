"""Simulate one short-haul A320 flight and publish it over MQTT.

The flight is 37 minutes of simulated time. --speed 10 plays it in under four
minutes; --speed 0 sends it as fast as possible (useful in CI).
"""

import argparse
import json
import math
import os
import random
import sys
import time
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from itertools import pairwise

import paho.mqtt.client as mqtt

AIRCRAFT_ID = "SIM-A320-01"

# (phase, end time in seconds)
PHASES = (("TAKEOFF", 60), ("CLIMB", 780), ("CRUISE", 1260), ("DESCENT", 1980), ("LANDING", 2220))
DURATION = PHASES[-1][1]

# Flight profile from a sea-level airport to 24 000 ft and back, interpolated
# linearly between rows. Engine values are for one engine and move together,
# as they do in reality: more thrust means more RPM, heat and fuel.
PROFILE_COLUMNS = ("altitude_ft", "airspeed_kt", "pitch_deg", "engine_rpm", "egt_c", "fuel_flow_kgh")
PROFILE = (
    #  t     alt  ias pitch   n1  egt  fuel
    (0,        0,   0,  0,   950, 450,  300),   # brakes released, engine idle
    (8,        0,  25,  0,  4500, 860, 4200),   # takeoff thrust
    (35,       0, 140,  0,  4500, 870, 4200),   # rotation
    (42,     150, 150, 15,  4500, 870, 4150),
    (60,    1100, 155, 15,  4500, 865, 4100),
    (75,    1700, 165, 13,  4350, 800, 3400),   # climb thrust
    (260,  10000, 250,  8,  4350, 790, 2900),
    (780,  24000, 290,  3,  4400, 780, 2100),
    (810,  24000, 300,  2,  4150, 690, 1300),   # cruise thrust
    (1260, 24000, 300,  2,  4150, 690, 1300),
    (1290, 23400, 290, -2,  1600, 480,  350),   # idle descent
    (1700, 10000, 250, -1,  1600, 490,  400),
    (1980,  2000, 180,  2,  2700, 560,  800),   # flaps and gear out
    (2151,     0, 135,  4,  2700, 560,  800),   # touchdown
    (2160,     0, 115,  0,  3500, 650, 1500),   # reverse thrust
    (2185,     0,  40,  0,  1000, 460,  320),
    (2220,     0,  10,  0,   950, 450,  300),
)

# Normal turns: (start, duration, peak bank in degrees)
TURNS = ((150, 40, 22), (1500, 40, -20), (1900, 30, 24))

# Injected faults, all in cruise: name -> (start, duration, {parameter: peak offset})
ANOMALIES = {
    "bank": (880, 24, {"roll_deg": 38}),
    "egt": (1000, 40, {"egt_c": 280, "fuel_flow_kgh": 250}),
    "rpm": (1140, 20, {"engine_rpm": 1150}),
}

# Standard deviation of the sensor noise
NOISE = {
    "altitude_ft": 5, "airspeed_kt": 0.8, "vertical_speed_fpm": 30, "pitch_deg": 0.15,
    "roll_deg": 0.3, "engine_rpm": 8, "egt_c": 2, "fuel_flow_kgh": 10,
}


def _profile_at(t: float) -> dict:
    for (t0, *start), (t1, *end) in pairwise(PROFILE):
        if t <= t1:
            fraction = (t - t0) / (t1 - t0)
            values = {c: a + (b - a) * fraction for c, a, b in zip(PROFILE_COLUMNS, start, end, strict=True)}
            values["vertical_speed_fpm"] = (end[0] - start[0]) / (t1 - t0) * 60
            return values
    raise ValueError(f"t={t} is outside the flight")


def _pulse(t: float, start: float, duration: float) -> float:
    """Smooth 0 -> 1 -> 0 bump."""
    if not start <= t <= start + duration:
        return 0.0
    return math.sin(math.pi * (t - start) / duration)


def generate_flight(seed: int = 42, hz: float = 1.0, anomalies: tuple[str, ...] = tuple(ANOMALIES)) -> Iterator[tuple[float, dict]]:
    """Yield (seconds since start, sensor values). Same arguments, same flight."""
    rng = random.Random(seed)
    heading = 90.0
    for step in range(int(DURATION * hz)):
        t = step / hz
        values = _profile_at(t)
        values["roll_deg"] = sum(bank * _pulse(t, start, length) for start, length, bank in TURNS)
        for name in anomalies:
            start, length, offsets = ANOMALIES[name]
            for parameter, peak in offsets.items():
                values[parameter] += peak * _pulse(t, start, length)

        # Coordinated turn: rate = g * tan(bank) / true airspeed.
        # True airspeed is roughly 2 % above indicated per 1000 ft.
        tas_ms = max(values["airspeed_kt"], 60) * (1 + 0.02 * values["altitude_ft"] / 1000) * 0.5144
        heading += math.degrees(9.81 * math.tan(math.radians(values["roll_deg"])) / tas_ms) / hz

        for parameter, sigma in NOISE.items():
            values[parameter] += rng.gauss(0, sigma)
        values["airspeed_kt"] = max(values["airspeed_kt"], 0)
        values["heading_deg"] = heading % 360
        values = {k: round(v, 2) for k, v in values.items()}
        values["phase"] = next(name for name, end in PHASES if t < end)
        yield t, values


def publish_flight(client: mqtt.Client, topic: str, speed: float, hz: float, seed: int, anomalies: tuple[str, ...]) -> str:
    # At speeds above 1, simulated time runs faster than the real clock. Start in
    # the past so that the flight lands "now" and no timestamp is in the future.
    real_duration = DURATION / speed if speed else 0
    started = datetime.now(timezone.utc)
    sim_start = started - timedelta(seconds=DURATION - real_duration)
    flight_id = f"{AIRCRAFT_ID}-{started:%Y%m%dT%H%M%SZ}"
    print(f"flight {flight_id}: {int(DURATION * hz)} samples in about {real_duration:.0f} s", flush=True)

    clock = time.monotonic()
    current_phase = None
    for t, values in generate_flight(seed, hz, anomalies):
        if speed:
            # Sleep towards an absolute target so that small delays do not add up.
            time.sleep(max(0, clock + t / speed - time.monotonic()))
        if values["phase"] != current_phase:
            current_phase = values["phase"]
            print(f"  t={t:6.0f} s  {current_phase}", flush=True)
        payload = {
            "timestamp": (sim_start + timedelta(seconds=t)).isoformat(),
            "flight_id": flight_id,
            "aircraft_id": AIRCRAFT_ID,
            "aircraft_type": "A320",
            "source": "simulator",
            **values,
        }
        info = client.publish(topic, json.dumps(payload), qos=1)
    info.wait_for_publish(timeout=30)
    if not info.is_published():
        raise TimeoutError("broker did not acknowledge the last sample")
    return flight_id


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--speed", type=float, default=10, help="time multiplier; 1 = real time, 0 = no delay (default 10)")
    parser.add_argument("--hz", type=float, default=1, help="samples per simulated second (default 1)")
    parser.add_argument("--seed", type=int, default=42, help="random seed for the sensor noise")
    parser.add_argument("--anomalies", nargs="*", choices=ANOMALIES, default=list(ANOMALIES),
                        help="faults to inject; pass the flag with no values for a clean flight")
    args = parser.parse_args()
    if args.speed < 0 or args.hz <= 0:
        parser.error("--speed must be >= 0 and --hz must be > 0")

    host, port = os.environ.get("MQTT_HOST", "localhost"), int(os.environ.get("MQTT_PORT", "1883"))
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    try:
        client.connect(host, port)
    except OSError as exc:
        print(f"cannot reach the MQTT broker at {host}:{port}: {exc}", file=sys.stderr)
        return 1
    client.loop_start()
    try:
        topic = os.environ.get("MQTT_TOPIC", "aircraft/telemetry")
        flight_id = publish_flight(client, topic, args.speed, args.hz, args.seed, tuple(args.anomalies))
        print(f"flight {flight_id} complete")
    finally:
        client.disconnect()
        client.loop_stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
