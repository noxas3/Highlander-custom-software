"""
Fuel economy (MPG) and estimated range, worked out from standard OBD2 data.

Where the numbers come from
---------------------------
The car doesn't report MPG over OBD2, but it does report:
  * speed (mph), and
  * mass air flow, "MAF" (grams of air going into the engine each second).
A petrol engine burns 1 gram of fuel for every 14.7 grams of air, and a US
gallon of gasoline weighs about 2,748 grams, so:

    gallons per hour = MAF x 3600 / (14.7 x 2748)
    MPG              = speed / gallons per hour

Adding these up every second gives the fuel used and miles driven.

What the page shows
-------------------
  * Instant MPG: right now (0 while stopped).
  * This drive: since the key was turned on (starts fresh every drive).
  * Trip: since you last pressed "Reset trip" (kept between drives).
  * Average: roughly the last 100 miles. This is what the range uses, because
    one hill or one traffic jam shouldn't swing the range wildly.
  * Towing mode (a switch on this page; Hamish tows a trailer now and then):
    while it's on, the miles and fuel go into a separate TOWING average and
    the range uses that, because a trailer can cost a third of the MPG. The
    normal average isn't touched, so it's still right once the trailer's off.
  * Range: fuel left x average MPG, MINUS a hidden 20-mile reserve.
    So when the screen says 0 mi there are still about 20 miles of fuel to
    find a gas station (Trae's rule). It never shows below 0.
  * A bar chart: each bar is the average MPG over 10 minutes of driving,
    covering the last 2 hours. The bar still being filled shows paler.

The fuel level sender in the tank sloshes about on corners and hills, so the
level is smoothed over about a minute. A jump of 8% or more while parked is
taken as a fill-up and used straight away.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
from pathlib import Path

from ..config import FuelConfig
from ..state import StateStore

log = logging.getLogger(__name__)

AIR_FUEL_RATIO = 14.7      # grams of air per gram of fuel (stoichiometric petrol)
GRAMS_PER_GALLON = 2748.0  # weight of one US gallon of gasoline
TICK = 1.0                 # seconds between updates
LEVEL_SMOOTHING = 60.0     # seconds: how slowly the shown fuel level follows the sender
FILL_UP_JUMP = 8.0         # % rise while parked that counts as a fill-up
BAR_SECONDS = 600         # each chart bar = 10 minutes
CHART_BARS = 12           # 12 bars = the last 2 hours
SAVE_EVERY = 60.0          # seconds between saves of trip/average numbers


def gallons_per_hour(maf_gps: float) -> float:
    """Fuel the engine is using right now, from the mass air flow."""
    return maf_gps * 3600.0 / (AIR_FUEL_RATIO * GRAMS_PER_GALLON)


def mpg(miles: float, gallons: float) -> float | None:
    """Miles per gallon, or None if there isn't enough to say yet."""
    return round(miles / gallons, 1) if gallons > 0.001 and miles > 0.05 else None


def shown_range(fuel_pct: float, tank_gallons: float, average_mpg: float, reserve_miles: float) -> int:
    """Range on screen: the real estimate minus the hidden reserve, never below 0."""
    real = fuel_pct / 100.0 * tank_gallons * average_mpg
    return max(0, int(real - reserve_miles))


class FuelService:
    def __init__(self, config: FuelConfig, store: StateStore) -> None:
        self.config = config
        self.store = store
        self.path = Path(config.path)
        saved = self._load()
        # Average: a running total that slowly "forgets" old miles. It starts
        # out as 50 pretend miles at the default MPG so the first drive
        # doesn't jump about.
        self.avg_miles = float(saved.get("avg_miles", 50.0))
        self.avg_gallons = float(saved.get("avg_gallons", 50.0 / config.default_mpg))
        # Towing average: the same idea, but only learned while Towing mode is
        # on. Starts as 50 pretend miles at the towing guess.
        self.tow_miles = float(saved.get("tow_miles", 50.0))
        self.tow_gallons = float(saved.get("tow_gallons", 50.0 / config.towing_default_mpg))
        self.trip_miles = float(saved.get("trip_miles", 0.0))
        self.trip_gallons = float(saved.get("trip_gallons", 0.0))
        self.drive_miles = 0.0     # "this drive" always starts at zero
        self.drive_gallons = 0.0
        self.level: float | None = None    # smoothed fuel level, %
        self.bars: list[float | None] = []      # average MPG of each finished 10 minutes (chart)
        self._bar = [0.0, 0.0, 0.0]             # miles, gallons, seconds in the bar being filled
        self._since_save = 0.0
        self._publish(instant=None)

    # -------------------------------------------------------------- storage
    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text())
            if isinstance(data, dict) and all(isinstance(v, (int, float)) and v >= 0 for v in data.values()):
                return data
            log.warning("Fuel file has bad values; starting fresh")
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            log.warning("Fuel file unreadable (%s); starting fresh", exc)
        return {}

    def save(self) -> None:
        """Write to a temp file then rename, so a power cut can't leave half a file."""
        data = {"avg_miles": self.avg_miles, "avg_gallons": self.avg_gallons,
                "tow_miles": self.tow_miles, "tow_gallons": self.tow_gallons,
                "trip_miles": self.trip_miles, "trip_gallons": self.trip_gallons}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            with open(tmp, "w") as fh:
                json.dump(data, fh)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except OSError as exc:
            log.warning("Could not save fuel numbers: %s", exc)

    # ---------------------------------------------------------------- maths
    @property
    def average_mpg(self) -> float:
        """The normal (not towing) average."""
        return self.avg_miles / self.avg_gallons if self.avg_gallons > 0 else self.config.default_mpg

    @property
    def towing(self) -> bool:
        """Towing mode switch (Fuel page; kept with the other settings)."""
        return bool(self.store.value("settings", "towing", False))

    @property
    def towing_average_mpg(self) -> float:
        return self.tow_miles / self.tow_gallons if self.tow_gallons > 0 else self.config.towing_default_mpg

    @property
    def range_mpg(self) -> float:
        """The average the range is worked out from: towing or normal."""
        return self.towing_average_mpg if self.towing else self.average_mpg

    def step(self, dt: float) -> None:
        """Take one reading from the car and add it up (called every second)."""
        car = self.store.get("car")
        if not car.get("online"):
            self._publish(instant=None)
            return
        speed = car.get("speed_mph")
        maf = car.get("maf_gps")
        instant = None
        # Only add up fuel/miles when BOTH readings are fresh (the OBD
        # service sends None for a reading that just failed)
        if speed is not None:
            speed = float(speed)
        if maf is not None and speed is not None:
            gph = gallons_per_hour(float(maf))
            miles, gallons = speed * dt / 3600.0, gph * dt / 3600.0
            self.drive_miles += miles
            self.drive_gallons += gallons
            self.trip_miles += miles
            self.trip_gallons += gallons
            # Running average that forgets old driving: every mile driven
            # shrinks the old totals a little (by e^(-miles/100)).
            # Miles with a trailer go into the towing average instead.
            keep = math.exp(-miles / self.config.average_over_miles)
            if self.towing:
                self.tow_miles = self.tow_miles * keep + miles
                self.tow_gallons = self.tow_gallons * keep + gallons
            else:
                self.avg_miles = self.avg_miles * keep + miles
                self.avg_gallons = self.avg_gallons * keep + gallons
            instant = round(min(99.0, speed / gph), 1) if speed >= 1 and gph > 0 else 0.0
            self._add_to_chart(miles, gallons, dt)

        self._smooth_level(car.get("fuel_pct"), speed or 0.0, dt)
        self._publish(instant)

    def _smooth_level(self, raw, speed: float, dt: float) -> None:
        if raw is None:
            return
        raw = float(raw)
        if self.level is None or (speed < 1 and raw - self.level >= FILL_UP_JUMP):
            self.level = raw            # first reading, or just filled up
        else:
            self.level += (raw - self.level) * min(1.0, dt / LEVEL_SMOOTHING)

    def _add_to_chart(self, miles: float, gallons: float, dt: float) -> None:
        b = self._bar
        b[0] += miles
        b[1] += gallons
        b[2] += dt
        if b[2] >= BAR_SECONDS:
            self.bars = (self.bars + [mpg(b[0], b[1])])[-CHART_BARS:]
            self._bar = [0.0, 0.0, 0.0]

    def _publish(self, instant: float | None) -> None:
        c = self.config
        avg = self.range_mpg          # towing average while Towing mode is on
        level = self.level
        self.store.update(
            "fuel",
            instant_mpg=instant,
            drive_mpg=mpg(self.drive_miles, self.drive_gallons),
            drive_miles=round(self.drive_miles, 1),
            drive_gallons=round(self.drive_gallons, 2),
            trip_mpg=mpg(self.trip_miles, self.trip_gallons),
            trip_miles=round(self.trip_miles, 1),
            average_mpg=round(avg, 1),                     # the one the range uses
            towing=self.towing,
            normal_average_mpg=round(self.average_mpg, 1),
            towing_average_mpg=round(self.towing_average_mpg, 1),
            level_pct=None if level is None else round(level, 1),
            gallons_left=None if level is None else round(level / 100 * c.tank_gallons, 1),
            range_miles=None if level is None else shown_range(level, c.tank_gallons, avg, c.reserve_miles),
            reserve_miles=c.reserve_miles,
            chart=list(self.bars),
            chart_now=mpg(self._bar[0], self._bar[1]),   # the 10 minutes being filled right now
        )

    # ------------------------------------------------------------- controls
    def new_drive(self) -> None:
        """The key came back on after a drive report: "this drive" starts again."""
        self.drive_miles = self.drive_gallons = 0.0
        self._publish(self.store.value("fuel", "instant_mpg"))

    def reset_trip(self) -> None:
        self.trip_miles = self.trip_gallons = 0.0
        self.save()
        self._publish(self.store.value("fuel", "instant_mpg"))

    async def run(self) -> None:
        while True:
            await asyncio.sleep(TICK)
            self.step(TICK)
            self._since_save += TICK
            if self._since_save >= SAVE_EVERY:
                self._since_save = 0.0
                await asyncio.to_thread(self.save)
