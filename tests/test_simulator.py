"""The simulator is the reference signal for CI, so it must be predictable."""

from flight_simulator import DURATION, generate_flight
from rules import ExceedanceDetector
from test_rules import sample


def events_of(flight) -> list[str]:
    detector, found = ExceedanceDetector(), {}
    for second, values in flight:
        for event in detector.process(sample(second, aircraft_type="A320", **values)):
            found[event.key] = event
    return [event.rule_code for event in found.values()]


def test_same_seed_gives_the_same_flight():
    assert list(generate_flight(seed=1)) == list(generate_flight(seed=1))
    assert list(generate_flight(seed=1)) != list(generate_flight(seed=2))


def test_flight_has_every_phase_in_order():
    phases = list(dict.fromkeys(values["phase"] for _, values in generate_flight()))
    assert phases == ["TAKEOFF", "CLIMB", "CRUISE", "DESCENT", "LANDING"]
    assert sum(1 for _ in generate_flight()) == DURATION


def test_each_injected_fault_is_detected_once():
    assert events_of(generate_flight()) == ["EXCESSIVE_BANK", "EGT_OVERTEMP", "N1_OVERSPEED"]


def test_clean_flight_raises_no_alert():
    assert events_of(generate_flight(anomalies=())) == []
