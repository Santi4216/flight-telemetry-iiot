"""Exceedances are events with a start, a peak and an end."""

from datetime import datetime, timedelta, timezone

from rules import ExceedanceDetector
from validation import COLUMNS

START = datetime(2026, 12, 24, 15, 0, tzinfo=timezone.utc)


def sample(second: float, aircraft_type="C172P", **sensors) -> dict:
    base = dict.fromkeys(COLUMNS)
    base.update(time=START + timedelta(seconds=second), flight_id="F1", aircraft_id="A1", aircraft_type=aircraft_type)
    return {**base, **sensors}


def run(detector, parameter, values, **kwargs) -> list:
    """Feed one value per second and return the distinct events, in order."""
    events = {}
    for second, value in enumerate(values):
        for event in detector.process(sample(second, **{parameter: value}, **kwargs)):
            events[event.key] = event
    return list(events.values())


def test_long_exceedance_is_one_event_with_its_peak():
    [event] = run(ExceedanceDetector(), "roll_deg", [10, 32, -40, 38, 33, 10])
    assert (event.rule_code, event.severity, event.peak_value) == ("EXCESSIVE_BANK", "CAUTION", -40)
    assert event.ended_at - event.started_at == timedelta(seconds=4)


def test_severity_escalates():
    [event] = run(ExceedanceDetector(), "roll_deg", [31, 50, 0])
    assert (event.severity, event.threshold) == ("CRITICAL", 45)


def test_noise_around_the_limit_does_not_split_the_event():
    assert len(run(ExceedanceDetector(), "roll_deg", [30.5, 29.5, 30.5, 29.5, 30.5])) == 1


def test_value_exactly_at_the_limit_is_allowed():
    assert run(ExceedanceDetector(), "roll_deg", [30]) == []


def test_nose_down_uses_the_lower_limit():
    [event] = run(ExceedanceDetector(), "pitch_deg", [5, -12, -53, 0])
    assert (event.rule_code, event.peak_value) == ("PITCH_LOW", -53)


def test_engine_limits_depend_on_the_aircraft():
    assert run(ExceedanceDetector(), "engine_rpm", [4500], aircraft_type="A320") == []
    assert [e.rule_code for e in run(ExceedanceDetector(), "engine_rpm", [4500])] == ["ENGINE_OVERSPEED"]


def test_redelivered_samples_do_not_reopen_an_event():
    detector = ExceedanceDetector()
    run(detector, "roll_deg", [40, 0])
    assert detector.process(sample(0, roll_deg=40)) == []


def test_event_survives_a_restart():
    before = ExceedanceDetector()
    [event] = before.process(sample(0, roll_deg=40))
    after = ExceedanceDetector([event], {"F1": event.started_at})  # state reloaded from the database
    [closed] = after.process(sample(1, roll_deg=0))
    assert closed.key == event.key and closed.ended_at is not None
