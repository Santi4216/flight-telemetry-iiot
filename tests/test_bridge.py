"""FlightGear packets: parsing, units and flight phase."""

import importlib.util
import json
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

import pytest

from phase import PhaseDetector
from telemetry import FIELDS, parse_packet, to_sensor_values
from validation import parse_payload

ROOT = Path(__file__).parents[1]
PROTOCOL = ROOT / "flightgear" / "Protocol" / "telemetry.xml"
PACKET = b"1665.0,1550.0,105.00,10.000,360.00,2.00,-5.00,2500.0,1238.0,16.000,0,0\n"


def test_xml_and_parser_agree_on_the_field_order():
    names = tuple(chunk.findtext("name") for chunk in ET.parse(PROTOCOL).iter("chunk"))
    assert names == FIELDS


def test_units_are_converted():
    values = to_sensor_values(parse_packet(PACKET))
    assert values["vertical_speed_fpm"] == 600       # 10 ft/s
    assert values["egt_c"] == 670                    # 1238 F
    assert values["fuel_flow_kgh"] == 43.52          # 16 US gal/h of avgas
    assert values["heading_deg"] == 0                # 360 and 0 are the same heading


@pytest.mark.parametrize("packet", [b"", b"1,2,3\n", b"\xff", PACKET.replace(b"2500.0", b"nan"), PACKET.replace(b"2500.0", b"-nan(ind)")])
def test_bad_packets_raise(packet):
    with pytest.raises(ValueError):
        parse_packet(packet)


class Flight:
    """Drives a PhaseDetector at 5 Hz."""

    def __init__(self):
        self.detector, self.now = PhaseDetector(), 0.0

    def fly(self, seconds, *, wheels=False, kt=0, agl=0, fpm=0):
        for _ in range(int(seconds * 5)):
            self.now += 0.2
            phase = self.detector.update(self.now, wheels, kt, agl, fpm)
        return phase


def test_normal_flight():
    f = Flight()
    assert f.fly(10, wheels=True) is None
    assert f.fly(10, wheels=True, kt=50) == "TAKEOFF"
    assert f.fly(20, kt=70, agl=200, fpm=700) == "TAKEOFF"
    assert f.fly(20, kt=80, agl=1500, fpm=700) == "CLIMB"
    assert f.fly(30, kt=105, agl=3000) == "CRUISE"
    assert f.fly(30, kt=90, agl=1500, fpm=-500) == "DESCENT"
    assert f.fly(20, kt=65, agl=200, fpm=-500) == "LANDING"
    assert f.fly(5, wheels=True, kt=50) == "LANDING"
    assert f.fly(5, wheels=True, kt=10) is None


def test_loading_simulator_is_not_a_cruise():
    # FlightGear reports no wheel contact while it is still loading.
    assert Flight().fly(30) is None


def test_crashed_upside_down_is_not_a_landing():
    f = Flight()
    f.fly(10, wheels=True, kt=50)
    f.fly(20, kt=80, agl=1500, fpm=700)
    assert f.fly(5, kt=190, agl=300, fpm=-6000) == "LANDING"
    assert f.fly(1, kt=0, agl=3) is None


@pytest.fixture
def bridge():
    # Loaded by path because the ingestor also has a main.py.
    spec = importlib.util.spec_from_file_location("bridge_main", ROOT / "bridge" / "main.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class FakeClient:
        def __init__(self):
            self.sent = []

        def publish(self, topic, payload, qos):
            assert qos == 1
            self.sent.append(json.loads(payload))

    return module.Bridge(FakeClient(), "t", "FG-1", "C172P")


NOON = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)


def test_published_payload_is_accepted_by_the_ingestor(bridge):
    bridge.handle(PACKET, 0, NOON)
    [payload] = bridge.client.sent
    sample = parse_payload(json.dumps(payload).encode(), now=NOON)
    assert (sample["flight_id"], sample["roll_deg"]) == ("FG-1-20261224T120000Z", -5.0)


def test_paused_and_invalid_packets_are_not_published(bridge):
    bridge.handle(PACKET.replace(b",0,0\n", b",0,1\n"), 0, NOON)
    bridge.handle(b"garbage", 1, NOON)
    assert bridge.client.sent == []
    assert (bridge.stats["paused"], bridge.stats["invalid"]) == (1, 1)


def test_long_silence_starts_a_new_flight(bridge):
    bridge.handle(PACKET, 0, NOON)
    bridge.handle(PACKET, 30, NOON.replace(second=30))
    bridge.handle(PACKET, 120, NOON.replace(minute=2))
    assert [p["flight_id"] for p in bridge.client.sent] == ["FG-1-20261224T120000Z"] * 2 + ["FG-1-20261224T120200Z"]
