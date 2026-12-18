"""
The drive report shown on the screen after the key is turned off.

While you drive, this quietly keeps the lowest and highest value of each
engine reading. At key-off it turns them into a short report:

  * distance, time on the move, average MPG and fuel used this drive
  * a health checklist: every reading is compared with the range a healthy
    2019 Highlander stays in (table below). Green tick = fine all drive,
    amber = something to look at, with what was seen
  * fault codes: none / the codes stored, marking any that appeared this drive

It is a quick "all good?" glance, not a diagnosis: an amber line means
"worth a look", and the Car health page has the detail.
"""

from __future__ import annotations

import asyncio
import time

from .obd.pids import ENHANCED_PIDS
from .state import StateStore

# What "healthy" looks like. Each line: the reading's key in the car data,
# its name on screen, its unit, the lowest and highest healthy values
# (None = no limit), and when to check it ("running" = only while the engine
# runs, so a cold start or key-on-engine-off doesn't count against it).
CHECKS = [
    # key            name                 unit   low    high   when
    ("coolant_f",    "Engine temperature", "°F", None,  230,   "running"),
    ("battery_v",    "Charging voltage",   "V",  12.8,  15.0,  "running"),   # Toyota charges ~13.5-14.8 V
    ("intake_f",     "Intake air",         "°F", None,  150,   "running"),
    ("rpm",          "Engine speed",       "rpm", None, 6200,  "running"),   # redline is ~6,600
    ("load_pct",     "Engine load",        "%",  None,  100,   "running"),
    # Only on the report if the car gives them (Toyota-only / not every car)
    ("trans_f",      "Transmission temp",  "°F", None,  230,   "running"),   # fluid life drops fast above ~230 F
    ("oil_f",        "Oil temperature",    "°F", None,  260,   "running"),
]
OPTIONAL_CHECKS = {"trans_f", "oil_f"}   # left off the report when the car has no reading
# Readings whose decoding isn't confirmed on Hamish (see hamish/obd/pids.py)
# never pass or fail the report: a wrong formula could raise a false alarm
# or, worse, hide a real one.
UNVERIFIED_KEYS = {p.key for p in ENHANCED_PIDS if not p.verified}
WARM_ENGINE_F = 160        # after 10 minutes of driving the engine should be at least this warm
WARM_UP_DRIVING_S = 600
OBD_OFFLINE_LIMIT = 0.10   # more than 10% of the drive without OBD data = flag it
ENGINE_RUNNING_RPM = 400


class DriveReport:
    def __init__(self, store: StateStore) -> None:
        self.store = store
        self.reset()

    def reset(self) -> None:
        """Start a fresh report (start-up, or the key came back on after a report)."""
        self.started = time.monotonic()
        self.seen: dict[str, list[float]] = {}   # key -> [lowest, highest]
        self.samples = 0                          # readings taken
        self.offline_samples = 0                  # ...of which the car wasn't answering
        self.moving_s = 0.0
        self.codes_at_start: set[str] | None = None
        self.towed = False                        # Towing mode was on at some point
        self.start_pos: list[float] | None = None   # first GPS position this drive [lat, lon]
        self.end_pos: list[float] | None = None     # latest one
        self.store.update("report", ready=False)

    # ------------------------------------------------------------ recording
    def sample(self, dt: float) -> None:
        """Take one look at the car (called every second while driving)."""
        car = self.store.get("car")
        self.samples += 1
        if self.store.value("settings", "towing"):
            self.towed = True
        gps = self.store.get("gps")
        if gps.get("fix") and gps.get("lat") is not None:
            self.end_pos = [gps["lat"], gps["lon"]]
            if self.start_pos is None:
                self.start_pos = list(self.end_pos)
        if not car.get("online"):
            self.offline_samples += 1
            return
        if (car.get("speed_mph") or 0) > 0:
            self.moving_s += dt
        if self.codes_at_start is None and self.store.value("codes", "status") in ("ok", "partial"):
            # first time the fault codes have been read this drive
            self.codes_at_start = self._codes()
        running = (car.get("rpm") or 0) > ENGINE_RUNNING_RPM
        for key, _name, _unit, _low, _high, when in CHECKS:
            value = car.get(key)
            if value is None or (when == "running" and not running):
                continue
            low_high = self.seen.setdefault(key, [value, value])
            low_high[0] = min(low_high[0], value)
            low_high[1] = max(low_high[1], value)

    def _codes(self) -> set[str]:
        codes = self.store.get("codes")
        return {c["code"] for c in (codes.get("stored") or []) + (codes.get("pending") or [])}

    # ------------------------------------------------------------- the report
    def build(self) -> dict:
        """Turn the drive into the report the screen shows. Also saved in the store."""
        fuel = self.store.get("fuel")
        checks = [self._check(*c) for c in CHECKS
                  if c[0] not in UNVERIFIED_KEYS and (c[0] not in OPTIONAL_CHECKS or c[0] in self.seen)]

        # Did the engine warm up? A thermostat stuck open keeps it cold.
        coolant = self.seen.get("coolant_f")
        if coolant and self.moving_s >= WARM_UP_DRIVING_S and coolant[1] < WARM_ENGINE_F:
            checks.append({"name": "Engine warm-up", "ok": False,
                           "detail": f"only reached {coolant[1]:.0f}°F after {self.moving_s / 60:.0f} min"})

        # Did the OBD data keep coming?
        offline = self.offline_samples / self.samples if self.samples else 1.0
        checks.append({"name": "Car data (OBD)", "ok": offline <= OBD_OFFLINE_LIMIT,
                       "detail": "connected all drive" if offline == 0
                       else f"no data for {offline * 100:.0f}% of the drive"})

        # Fuel: only a warning once the shown range is down to the reserve
        rng = fuel.get("range_miles")
        if rng is not None:
            checks.append({"name": "Fuel", "ok": rng > 30,
                           "detail": f"{rng} mi range" if rng > 0
                           else "0 mi range: fill up now"})   # the hidden reserve is never mentioned

        # Fault codes, marking the ones that showed up during this drive
        codes = self.store.get("codes")
        start = self.codes_at_start or set()
        # Say so if the codes couldn't be fully read: an empty list then
        # means "don't know", not "no faults"
        if codes.get("status") in ("partial", "error"):
            checks.append({"name": "Fault code read", "ok": False,
                           "detail": "incomplete" if codes["status"] == "partial" else "couldn't read the codes"})
        code_list = [{"code": c["code"], "text": c.get("text", ""), "kind": kind,
                      "new": c["code"] not in start}
                     for kind, items in (("stored", codes.get("stored")), ("pending", codes.get("pending")))
                     for c in items or []]

        report = {
            "ready": True,
            "distance_miles": fuel.get("drive_miles", 0.0),
            "moving_minutes": round(self.moving_s / 60),
            "total_minutes": round((time.monotonic() - self.started) / 60),
            "average_mpg": fuel.get("drive_mpg"),
            # added up from the fuel flow; steadier than the tank's float
            "fuel_used_gallons": fuel.get("drive_gallons"),
            "range_miles": rng,
            # So a slow MPG drive can be told apart in the saved drive files
            "towing": self.towed or bool(self.store.value("settings", "towing")),
            # From the GPS, if there is one (None otherwise)
            "start_position": self.start_pos,
            "end_position": self.end_pos,
            "checks": checks,
            "all_ok": all(c["ok"] for c in checks) and not code_list,
            "codes": code_list,
        }
        self.store.update("report", **report)
        return report

    def _check(self, key, name, unit, low, high, _when) -> dict:
        seen = self.seen.get(key)
        if not seen:
            return {"name": name, "ok": True, "detail": "no reading this drive", "missing": True}
        lo, hi = seen
        decimals = 1 if unit == "V" else 0
        span = f"{lo:.{decimals}f}–{hi:.{decimals}f} {unit}" if round(lo, decimals) != round(hi, decimals) \
            else f"{hi:.{decimals}f} {unit}"
        problems = []
        if low is not None and lo < low:
            problems.append(f"went down to {lo:.{decimals}f} {unit} (low)")
        if high is not None and hi > high:
            problems.append(f"went up to {hi:.{decimals}f} {unit} (high)")
        return {"name": name, "ok": not problems, "detail": "; ".join(problems) or span}

    async def run(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            if self.store.value("power", "state", "on") == "on":   # stop recording once the key is off
                self.sample(1.0)
