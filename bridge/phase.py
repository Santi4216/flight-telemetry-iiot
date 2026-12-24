"""Work out the flight phase from what the aircraft is doing.

The Python simulator knows its own phase. FlightGear does not report one, so it
is inferred from ground contact, speed, height and climb rate.
"""

import math

ROLLING_KT = 30           # slower than this on the ground is parked or taxiing
LOW_HEIGHT_FT = 500       # below this, climbing is TAKEOFF and descending is LANDING
LOW_CLIMB_FPM = 200
ENTER_CLIMB_FPM = 300     # enter CLIMB or DESCENT beyond this rate...
LEAVE_CLIMB_FPM = 150     # ...and leave only below this one, to avoid flickering
SMOOTHING_SECONDS = 5     # so that a gust does not count as a climb


class PhaseDetector:
    def __init__(self):
        self.phase: str | None = None  # None = parked or taxiing
        self._climb_fpm = 0.0
        self._last_time: float | None = None

    def update(self, now: float, on_ground: bool, airspeed_kt: float, agl_ft: float, climb_fpm: float) -> str | None:
        elapsed = 0.0 if self._last_time is None else max(now - self._last_time, 0.0)
        self._last_time = now
        self._climb_fpm += (climb_fpm - self._climb_fpm) * (1 - math.exp(-elapsed / SMOOTHING_SECONDS))

        # The speed check also covers a crashed aircraft lying upside down, whose
        # wheels do not touch the ground, and the seconds while FlightGear loads.
        if on_ground or airspeed_kt < ROLLING_KT:
            self.phase = self._ground_phase(airspeed_kt)
        elif agl_ft < LOW_HEIGHT_FT:
            self.phase = self._low_phase()
        else:
            self.phase = self._airborne_phase()
        return self.phase

    def _ground_phase(self, airspeed_kt: float) -> str | None:
        if airspeed_kt < ROLLING_KT:
            return None
        # Rolling fast: a landing if it was flying before, otherwise a takeoff.
        return "TAKEOFF" if self.phase in (None, "TAKEOFF") else "LANDING"

    def _low_phase(self) -> str | None:
        if self._climb_fpm < -LOW_CLIMB_FPM:
            return "LANDING"
        # A CLIMB or CRUISE that crosses a hill is not a new takeoff.
        if self._climb_fpm > LOW_CLIMB_FPM and self.phase not in ("CLIMB", "CRUISE"):
            return "TAKEOFF"
        return self.phase

    def _airborne_phase(self) -> str:
        climb = self._climb_fpm
        if climb > (LEAVE_CLIMB_FPM if self.phase in ("TAKEOFF", "CLIMB") else ENTER_CLIMB_FPM):
            return "CLIMB"
        if climb < -(LEAVE_CLIMB_FPM if self.phase in ("DESCENT", "LANDING") else ENTER_CLIMB_FPM):
            return "DESCENT"
        return "CRUISE"
