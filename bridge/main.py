"""FlightGear-to-MQTT bridge: UDP packets in, standard JSON telemetry out.

UDP has no delivery guarantee, but between FlightGear and this process there is
only the local machine. From here on the data travels over MQTT QoS 1.
"""

import json
import logging
import os
import signal
import socket
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import paho.mqtt.client as mqtt

from phase import PhaseDetector
from telemetry import parse_packet, to_sensor_values

NEW_FLIGHT_GAP_SECONDS = 60  # silence longer than this starts a new flight
STATS_SECONDS = 10
HEARTBEAT = Path(os.environ.get("HEARTBEAT_FILE", "/tmp/heartbeat"))

log = logging.getLogger("bridge")


class Bridge:
    def __init__(self, client: mqtt.Client, topic: str, aircraft_id: str, aircraft_type: str):
        self.client = client
        self.topic = topic
        self.aircraft_id = aircraft_id
        self.aircraft_type = aircraft_type
        self.flight_id: str | None = None
        self.detector = PhaseDetector()
        self.last_packet = float("-inf")
        self.stats = {"published": 0, "paused": 0, "invalid": 0}

    def handle(self, packet: bytes, now: float, timestamp: datetime):
        """Process one UDP packet. `now` is a monotonic clock in seconds."""
        try:
            raw = parse_packet(packet)
        except ValueError as exc:
            self.stats["invalid"] += 1
            log.warning("ignored packet: %s | %.80r", exc, packet)
            return

        if now - self.last_packet > NEW_FLIGHT_GAP_SECONDS:
            self.flight_id = f"{self.aircraft_id}-{timestamp:%Y%m%dT%H%M%SZ}"
            self.detector = PhaseDetector()
            log.info("receiving data from FlightGear, new flight %s", self.flight_id)
        self.last_packet = now

        # FlightGear keeps sending while paused; repeated values are not a flight.
        if raw["paused"]:
            self.stats["paused"] += 1
            return

        values = to_sensor_values(raw)
        previous = self.detector.phase
        phase = self.detector.update(
            now, bool(raw["on_ground"]), values["airspeed_kt"], raw["agl_ft"], values["vertical_speed_fpm"],
        )
        if phase != previous:
            log.info("phase: %s -> %s", previous or "GROUND", phase or "GROUND")

        payload = {
            "timestamp": timestamp.isoformat(),
            "flight_id": self.flight_id,
            "aircraft_id": self.aircraft_id,
            "aircraft_type": self.aircraft_type,
            "source": "flightgear",
            "phase": phase,
            **values,
        }
        self.client.publish(self.topic, json.dumps(payload), qos=1)
        self.stats["published"] += 1

    def log_stats(self):
        if any(self.stats.values()):
            log.info("published=%(published)d paused=%(paused)d invalid=%(invalid)d", self.stats)
            self.stats = dict.fromkeys(self.stats, 0)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    env = os.environ
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client.connect(env.get("MQTT_HOST", "localhost"), int(env.get("MQTT_PORT", "1883")))
    client.loop_start()  # reconnects by itself and keeps unsent messages meanwhile

    bridge = Bridge(
        client,
        env.get("MQTT_TOPIC", "aircraft/telemetry"),
        env.get("AIRCRAFT_ID", "FG-C172P-01"),
        env.get("AIRCRAFT_TYPE", "C172P"),
    )
    running = True

    def stop(*_):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        udp.bind((env.get("UDP_HOST", "127.0.0.1"), int(env.get("UDP_PORT", "5500"))))
        udp.settimeout(1)
        log.info("waiting for FlightGear on UDP port %d", udp.getsockname()[1])
        next_stats = time.monotonic() + STATS_SECONDS
        while running:
            try:
                packet = udp.recv(4096)
                bridge.handle(packet, time.monotonic(), datetime.now(timezone.utc))
            except TimeoutError:
                pass
            HEARTBEAT.touch()
            if time.monotonic() >= next_stats:
                bridge.log_stats()
                next_stats = time.monotonic() + STATS_SECONDS

    bridge.log_stats()
    client.disconnect()
    client.loop_stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
