"""
Live warnings while driving.

The idea comes from TrailCurrent's alarm banner (github.com/trailcurrentoss,
MIT licence): instead of only finding out at key-off (the drive report),
the driver hears a chime and sees a warning the moment something needs
attention. Two levels:

  "danger"  red, full screen, CarPlay steps aside until it's acknowledged
            * engine overheating: coolant at 240 F or more
  "warn"    amber banner at the top of the status panel
            * engine running hot: coolant over the drive report's 230 F limit
            * battery not charging: under 12.8 V with the engine running
            * charging voltage too high: over 15.0 V with the engine running
            * transmission hot: over 230 F (works hardest when towing). Only
              once that reading is confirmed on Hamish (it's Tacoma data for
              now, and a wrong decode mustn't set off alarms)
            * a new fault code turned up during this drive
            * low fuel: range down to 30 mi, and again at 0 mi ("fill up now").
              The range already has the hidden reserve taken off, and the
              reserve is never mentioned (Trae's rule).
            * low tire pressure: a tire sensor under [tpms] low_psi (hamish/tpms.py)
            * trailer lights: only while Towing mode is on. The car is
              signalling, braking or has its lights on but no power reaches
              the trailer plug (hamish/trailer, which already waits a few
              seconds before calling it a fault).

Two things stop warnings flickering on and off:
  * a reading has to stay out of range for a few seconds before it counts
    (one odd reading from the car doesn't set anything off), and
  * once a warning is up, the reading has to come back inside the limit by
    a margin before it clears (no on/off/on right at the edge).

If the car stops answering (OBD offline), nothing changes until it answers
again: warnings already up stay up, and no new ones are judged. Otherwise a
flaky connection would make warnings vanish and come back with a fresh
chime every few seconds. (Trailer warnings don't come from OBD, so they
carry on as normal.)

The driver can acknowledge a warning (the X on the banner, or OK on the red
screen). It then stops shouting but stays listed in the status panel for as
long as the problem lasts.

This class only decides; the screen (ui/app.js) draws and chimes.
The state it publishes:
    alerts.active  = [{id, level, title, detail, since, acked}, ...]   newest first
    alerts.history = [{id, level, title, detail, since, until}, ...]   newest first, last 20
"""

from __future__ import annotations

import asyncio
import time

from .report import CHECKS, ENGINE_RUNNING_RPM
from .state import StateStore

# Limits. The "warn" ones are the drive report's healthy limits, so the live
# warning and the key-off report always agree.
LIMITS = {key: (low, high) for key, _name, _unit, low, high, _when in CHECKS}
HOT_COOLANT_F = LIMITS["coolant_f"][1]            # 230 F: running hot
DANGER_COOLANT_F = 240                            # boiling over soon: pull over
LOW_CHARGE_V, HIGH_CHARGE_V = LIMITS["battery_v"]  # 12.8 V / 15.0 V with the engine running
HOT_TRANS_F = LIMITS["trans_f"][1]                # 230 F: fluid wears out fast above this
LOW_FUEL_MILES = 30                               # same as the status panel and report

# How far back inside the limit a reading must come before a warning clears
CLEAR_MARGIN_F = 5.0
CLEAR_MARGIN_V = 0.2
CLEAR_MARGIN_MILES = 5

# Seconds a reading must stay out of range before the warning goes up
DELAY_DANGER_S = 3
DELAY_TEMP_S = 5
DELAY_VOLTS_S = 10      # voltage dips for a moment when the fan or starter kicks in

HISTORY_KEEP = 20
TRAILER_PREFIX = "trailer-"      # ids of trailer light warnings: "trailer-left-turn"...


class AlertWatcher:
    def __init__(self, store: StateStore, clock=time.time, timer=None) -> None:
        self.store = store
        self.clock = clock          # time of day, shown on screen ("since")
        # A stopwatch for "out of range for 5 seconds". Not the time of day:
        # GPS or Wi-Fi can correct that by months in the middle of a drive,
        # which would set off a warning early or hold it back.
        self.timer = timer or (time.monotonic if clock is time.time else clock)
        self.reset()

    def reset(self) -> None:
        """Start fresh (a new drive): no warnings up, fault codes re-learned."""
        self.pending: dict[str, float] = {}       # id -> when its problem was first seen
        self.active: dict[str, dict] = {}         # id -> the warning on screen
        self.history: list[dict] = getattr(self, "history", [])
        self.codes_at_start: set[str] | None = None
        self._publish()

    # ---------------------------------------------------------------- rules
    def _problems(self) -> dict[str, tuple[str, str, str, float]]:
        """What's wrong right now: id -> (level, title, detail, seconds before it counts)."""
        car = self.store.get("car")
        problems: dict[str, tuple[str, str, str, float]] = {}
        up = self.active.keys()                   # warnings already on screen

        # Engine temperature: one warning at a time, the worse one wins
        coolant = car.get("coolant_f")
        if coolant is not None:
            if coolant >= DANGER_COOLANT_F or ("overheat" in up and coolant >= DANGER_COOLANT_F - CLEAR_MARGIN_F):
                problems["overheat"] = ("danger", "Engine overheating",
                                        f"{coolant:.0f}°F. Pull over when it's safe, turn the engine off "
                                        "and let it cool. Don't open the radiator cap while it's hot.",
                                        DELAY_DANGER_S)
            elif coolant > HOT_COOLANT_F or ("hot" in up and coolant > HOT_COOLANT_F - CLEAR_MARGIN_F):
                # Straight away if it's the red warning easing off (no gap with nothing shown)
                problems["hot"] = ("warn", "Engine running hot",
                                   f"{coolant:.0f}°F (normal is under {HOT_COOLANT_F}°F)",
                                   0 if "overheat" in up else DELAY_TEMP_S)

        # Charging voltage, only judged with the engine running
        volts = car.get("battery_v")
        running = (car.get("rpm") or 0) > ENGINE_RUNNING_RPM
        if running and volts is not None:
            if volts < LOW_CHARGE_V or ("not_charging" in up and volts < LOW_CHARGE_V + CLEAR_MARGIN_V):
                problems["not_charging"] = ("warn", "Battery not charging",
                                            f"{volts:.1f} V with the engine running (normal is 13.5 to 14.8 V)",
                                            DELAY_VOLTS_S)
            elif volts > HIGH_CHARGE_V or ("overcharging" in up and volts > HIGH_CHARGE_V - CLEAR_MARGIN_V):
                problems["overcharging"] = ("warn", "Charging voltage too high",
                                            f"{volts:.1f} V (normal is 13.5 to 14.8 V)", DELAY_VOLTS_S)

        # Transmission temperature, only once the reading is confirmed on Hamish
        # (the OBD service lists the readings still unverified)
        trans = car.get("trans_f")
        unverified = self.store.value("obd", "unverified")
        if trans is not None and isinstance(unverified, list) and "trans_f" not in unverified:
            if trans > HOT_TRANS_F or ("trans_hot" in up and trans > HOT_TRANS_F - CLEAR_MARGIN_F):
                problems["trans_hot"] = ("warn", "Transmission hot",
                                         f"{trans:.0f}°F (normal is under {HOT_TRANS_F}°F). "
                                         "Ease off; on hills use a lower gear.", DELAY_TEMP_S)

        # Fault codes that weren't there when the drive started.
        # The starting list is only taken from a full, successful read
        # (status "ok"): after a failed or partial read a list can be empty
        # just because it wasn't read, and every old code would then look new.
        codes = self.store.get("codes")
        found = {c["code"]: c.get("text", "") for c in (codes.get("stored") or []) + (codes.get("pending") or [])}
        if self.codes_at_start is None and codes.get("status") == "ok":
            self.codes_at_start = set(found)        # first good read this drive
        if self.codes_at_start is not None:
            for code, text in found.items():
                if code not in self.codes_at_start:
                    problems[f"code-{code}"] = ("warn", f"New fault code {code}",
                                                text or "See Car health for details", 0)

        # Tire pressure (tire sensors, hamish/tpms.py): the lowest tire under the limit
        low = self.store.value("tpms", "low") or []
        if low:
            limit = self.store.value("tpms", "low_psi")
            problems["tire-low"] = ("warn", "Low tire pressure",
                                    f"{min(low):.0f} psi (should be at least {limit:.0f}). "
                                    "Check the tires when it's safe to stop.", DELAY_TEMP_S)

        # Fuel. The shown range already has the hidden reserve taken off.
        rng = self.store.value("fuel", "range_miles")
        if rng is not None:
            if rng <= 0 or ("fuel-empty" in up and rng <= CLEAR_MARGIN_MILES):
                problems["fuel-empty"] = ("warn", "Fuel: fill up now", f"{max(rng, 0)} mi range", 0)
            elif rng <= LOW_FUEL_MILES or ("fuel-low" in up and rng <= LOW_FUEL_MILES + CLEAR_MARGIN_MILES):
                problems["fuel-low"] = ("warn", "Low fuel", f"{rng} mi left", 0)
        return problems

    def _trailer_problems(self) -> dict[str, tuple[str, str, str, float]]:
        """Trailer light faults (hamish/trailer), only while Towing mode is on.
        The trailer monitor has already waited before calling them faults."""
        if not self.store.value("settings", "towing"):
            return {}
        return {f"{TRAILER_PREFIX}{f['id']}": ("warn", f["title"], f["detail"], 0)
                for f in self.store.value("trailer", "faults") or []}

    # ---------------------------------------------------------------- check
    def check(self) -> None:
        """Look at the car once (called every second while the key is on)."""
        now, elapsed = self.clock(), self.timer()
        # Trailer lights come from the Pico and the car's broadcasts, not OBD
        problems = self._trailer_problems()
        if self.store.value("car", "online"):
            problems.update(self._problems())
        else:
            # No live OBD data, so nothing to judge: keep the car warnings that
            # are up exactly as they are. Half-counted ones are forgotten below
            # (they need fresh readings to count).
            for alert_id, alert in self.active.items():
                if not alert_id.startswith(TRAILER_PREFIX):
                    problems[alert_id] = (alert["level"], alert["title"], alert["detail"], 0)
        changed = False

        for alert_id, (level, title, detail, delay) in problems.items():
            first_seen = self.pending.setdefault(alert_id, elapsed)
            if alert_id in self.active:
                # Still up: keep the numbers in the message current
                alert = self.active[alert_id]
                if alert["detail"] != detail or alert["level"] != level:
                    alert.update(detail=detail, level=level)
                    changed = True
            elif elapsed - first_seen >= delay:
                self.active[alert_id] = {"id": alert_id, "level": level, "title": title,
                                         "detail": detail, "since": now, "acked": False}
                changed = True

        # Problems that went away: drop them (into the history if they were up)
        for alert_id in list(self.pending):
            if alert_id not in problems:
                del self.pending[alert_id]
        for alert_id in list(self.active):
            if alert_id not in problems:
                alert = self.active.pop(alert_id)
                self.history.insert(0, {k: alert[k] for k in ("id", "level", "title", "detail", "since")}
                                    | {"until": now})
                del self.history[HISTORY_KEEP:]
                changed = True

        if changed:
            self._publish()

    def acknowledge(self, alert_id: str) -> None:
        """The driver has seen it: stop shouting, keep it listed while it lasts."""
        alert = self.active.get(alert_id)
        if alert and not alert["acked"]:
            alert["acked"] = True
            self._publish()

    def clear(self) -> None:
        """Key off: the drive is over, nothing left to warn about."""
        for alert_id in list(self.active):
            self.pending.pop(alert_id, None)
        self.active.clear()
        self._publish()

    def danger_showing(self) -> bool:
        """Is a red, not yet acknowledged warning up? (CarPlay steps aside for it.)"""
        return any(a["level"] == "danger" and not a["acked"] for a in self.active.values())

    def _publish(self) -> None:
        newest_first = sorted(self.active.values(), key=lambda a: a["since"], reverse=True)
        self.store.update("alerts", active=[dict(a) for a in newest_first],
                          history=[dict(h) for h in self.history])

    async def run(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            if self.store.value("power", "state", "on") == "on":   # only while the key is on
                self.check()
