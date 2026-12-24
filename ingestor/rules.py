"""FOQA-style exceedance detection.

An exceedance is an event with a start, a peak and an end. A 20-second
over-temperature sampled once per second is one event, not 20 alerts.

Pure Python with no MQTT or SQL, so it can be unit-tested on its own.
"""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Rule:
    code: str
    parameter: str
    caution: float | None
    critical: float
    # The value must fall this far below the limit before the event closes.
    # Without it, noise around the limit opens and closes dozens of events.
    hysteresis: float
    mode: str = "high"  # "high", "low" (limit is a minimum) or "abs"

    def magnitude(self, value: float) -> float:
        """Convert so that a larger number is always worse."""
        if self.mode == "abs":
            return abs(value)
        return -value if self.mode == "low" else value

    @property
    def trigger(self) -> float:
        return self.magnitude(self.critical if self.caution is None else self.caution)

    def classify(self, value: float) -> tuple[str, float] | None:
        """Return (severity, limit exceeded), or None when within limits."""
        magnitude = self.magnitude(value)
        if magnitude > self.magnitude(self.critical):
            return "CRITICAL", self.critical
        if self.caution is not None and magnitude > self.magnitude(self.caution):
            return "CAUTION", self.caution
        return None

    def cleared(self, value: float) -> bool:
        return self.magnitude(value) < self.trigger - self.hysteresis


# Attitude rules apply to every aircraft. 45 degrees of bank, 25 nose up and
# 10 nose down are the classic FAA "airplane upset" values; the 30 degree
# caution is this project's own threshold.
ATTITUDE_RULES = (
    Rule("EXCESSIVE_BANK", "roll_deg", caution=30, critical=45, hysteresis=2, mode="abs"),
    Rule("PITCH_HIGH", "pitch_deg", caution=None, critical=25, hysteresis=1),
    Rule("PITCH_LOW", "pitch_deg", caution=None, critical=-10, hysteresis=1, mode="low"),
)

# Limits that depend on the aircraft.
AIRCRAFT_RULES = {
    # CFM56-5B4 type-certificate data sheet: N1 5200 rpm, EGT 950 C at takeoff
    # and 915 C maximum continuous.
    "A320": (
        Rule("EGT_OVERTEMP", "egt_c", caution=915, critical=950, hysteresis=10),
        Rule("N1_OVERSPEED", "engine_rpm", caution=None, critical=5200, hysteresis=50),
    ),
    # Lycoming O-320-D2J: 2700 rpm. Never-exceed speed (Vne): 158 KIAS.
    # No EGT rule: on this piston engine EGT is used to adjust the fuel mixture,
    # so this project sets no alert limit for it.
    "C172P": (
        Rule("ENGINE_OVERSPEED", "engine_rpm", caution=None, critical=2700, hysteresis=25),
        Rule("VNE_EXCEEDED", "airspeed_kt", caution=None, critical=158, hysteresis=3),
    ),
}


@dataclass
class Event:
    flight_id: str
    aircraft_id: str
    phase: str | None
    rule_code: str
    parameter: str
    severity: str
    threshold: float
    peak_value: float
    started_at: datetime
    ended_at: datetime | None = None

    @property
    def key(self) -> tuple:
        return self.flight_id, self.rule_code, self.started_at


class ExceedanceDetector:
    """Tracks open events per flight across samples."""

    def __init__(self, open_events: list[Event] = (), last_times: dict[str, datetime] | None = None):
        self._open = {(e.flight_id, e.rule_code): e for e in open_events}
        self._last_time = dict(last_times or {})

    def process(self, sample: dict) -> list[Event]:
        """Return the events that this sample opened, worsened or closed."""
        flight_id, time = sample["flight_id"], sample["time"]

        # Skip redelivered or out-of-order samples: replaying an old reading
        # could reopen an event that has already ended.
        last = self._last_time.get(flight_id)
        if last is not None and time <= last:
            return []
        self._last_time[flight_id] = time

        changed = []
        rules = ATTITUDE_RULES + AIRCRAFT_RULES.get(sample["aircraft_type"], ())
        for rule in rules:
            value = sample[rule.parameter]
            if value is None:
                continue
            slot = (flight_id, rule.code)
            event = self._open.get(slot)
            hit = rule.classify(value)

            if event is None:
                if hit:
                    severity, limit = hit
                    event = Event(
                        flight_id, sample["aircraft_id"], sample["phase"], rule.code,
                        rule.parameter, severity, limit, value, started_at=time,
                    )
                    self._open[slot] = event
                    changed.append(event)
            elif rule.cleared(value):
                event.ended_at = time
                del self._open[slot]
                changed.append(event)
            elif rule.magnitude(value) > rule.magnitude(event.peak_value):
                event.peak_value = value
                if hit:
                    event.severity, event.threshold = hit
                changed.append(event)
        return changed
