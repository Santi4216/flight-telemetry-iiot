"""MQTT-to-TimescaleDB ingestor.

Delivery guarantee: a message is acknowledged to the broker only after its row
is committed. If the ingestor or the database crashes, the broker redelivers,
and the primary key turns rows that were already stored into no-ops.

Error handling is crash-only: if either connection breaks, the process exits
and Docker restarts it. Recovery then uses the same code path as a normal
start, so there is no separate reconnect logic to get wrong.
"""

import logging
import os
import queue
import signal
import sys
import threading
import time
from pathlib import Path

import paho.mqtt.client as mqtt

import database
from rules import ExceedanceDetector
from validation import InvalidPayload, parse_payload

BATCH_SIZE = 500  # keep <= max_inflight_messages in mosquitto.conf
FLUSH_SECONDS = 1.0
STATS_SECONDS = 10.0
HEARTBEAT = Path(os.environ.get("HEARTBEAT_FILE", "/tmp/heartbeat"))

log = logging.getLogger("ingestor")


class Ingestor:
    def __init__(self, conn, topic: str):
        self.conn = conn
        self.topic = topic
        self.detector = ExceedanceDetector(*database.load_state(conn))
        self.inbox: queue.Queue[mqtt.MQTTMessage] = queue.Queue()
        self.stop = threading.Event()
        self.subscribed = threading.Event()
        self.error: str | None = None
        self.stats = {"stored": 0, "duplicate": 0, "rejected": 0}

        # A fixed client_id with clean_session=False gives a persistent session:
        # the broker queues messages for this client while it is offline.
        self.client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id="telemetry-ingestor",
            clean_session=False,
            manual_ack=True,
        )
        self.client.on_connect = self._on_connect
        self.client.on_subscribe = lambda *_: self.subscribed.set()
        self.client.on_disconnect = self._on_disconnect
        # The network thread only queues. Database work happens in run(), so a
        # slow query cannot block MQTT keep-alives.
        self.client.on_message = lambda _client, _userdata, message: self.inbox.put(message)

    def _on_connect(self, client, _userdata, _flags, reason_code, _properties):
        if reason_code.is_failure:
            self._fail(f"broker refused connection: {reason_code}")
        else:
            client.subscribe(self.topic, qos=1)

    def _on_disconnect(self, _client, _userdata, _flags, reason_code, _properties):
        if not self.stop.is_set():
            self._fail(f"lost broker connection: {reason_code}")

    def _fail(self, reason: str):
        self.error = reason
        self.stop.set()

    def run(self, host: str, port: int):
        self.client.connect(host, port)
        self.client.loop_start()
        next_stats = time.monotonic() + STATS_SECONDS
        try:
            while not self.stop.is_set():
                batch = self._next_batch()
                if batch:
                    self._process(batch)
                if self.subscribed.is_set():
                    HEARTBEAT.touch()
                if time.monotonic() >= next_stats:
                    self._log_stats()
                    next_stats = time.monotonic() + STATS_SECONDS
        finally:
            self.stop.set()
            self.client.disconnect()
            self.client.loop_stop()
            self._log_stats()
        if self.error:
            raise RuntimeError(self.error)

    def _next_batch(self) -> list[mqtt.MQTTMessage]:
        """Collect messages until the batch is full or FLUSH_SECONDS have passed."""
        batch = []
        deadline = time.monotonic() + FLUSH_SECONDS
        while len(batch) < BATCH_SIZE and (remaining := deadline - time.monotonic()) > 0:
            try:
                batch.append(self.inbox.get(timeout=remaining))
            except queue.Empty:
                break
        return batch

    def _process(self, batch: list[mqtt.MQTTMessage]):
        samples, events = [], {}
        for message in batch:
            try:
                sample = parse_payload(message.payload)
            except InvalidPayload as exc:
                self.stats["rejected"] += 1
                log.warning("rejected message: %s | %.120r", exc, message.payload)
                continue
            samples.append(sample)
            for event in self.detector.process(sample):
                is_new = event.key not in events
                events[event.key] = event
                if event.ended_at:
                    log.info(
                        "alert ended: %s %s %s peak=%.1f",
                        event.severity, event.flight_id, event.rule_code, event.peak_value,
                    )
                elif is_new:
                    log.warning(
                        "alert %s: %s %s %s=%.1f (limit %g)", event.severity, event.flight_id,
                        event.rule_code, event.parameter, event.peak_value, event.threshold,
                    )

        inserted = database.write_batch(self.conn, samples, list(events.values()))
        self.stats["stored"] += inserted
        self.stats["duplicate"] += len(samples) - inserted

        # Only now is it safe for the broker to forget these messages. Rejected
        # ones are acknowledged too; otherwise they would come back forever.
        for message in batch:
            self.client.ack(message.mid, message.qos)

    def _log_stats(self):
        if any(self.stats.values()):
            log.info("stored=%(stored)d duplicate=%(duplicate)d rejected=%(rejected)d", self.stats)
            self.stats = dict.fromkeys(self.stats, 0)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    env = os.environ
    try:
        conn = database.connect(
            host=env["DB_HOST"], port=env["DB_PORT"], dbname=env["DB_NAME"],
            user=env["DB_USER"], password=env["DB_PASSWORD"],
        )
        ingestor = Ingestor(conn, env["MQTT_TOPIC"])
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: ingestor.stop.set())
        log.info("ingestor started, topic=%s", env["MQTT_TOPIC"])
        ingestor.run(env["MQTT_HOST"], int(env["MQTT_PORT"]))
    except Exception:
        log.exception("fatal error, exiting so the container restarts")
        return 1
    log.info("ingestor stopped cleanly")
    return 0


if __name__ == "__main__":
    sys.exit(main())
