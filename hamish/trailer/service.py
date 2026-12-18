"""
Trailer light check.

TrailCurrent (github.com/trailcurrentoss, MIT licence) has a module called
Aftline that watches a trailer's plug, and a small screen called Spotter
that shows the trailer's lights while towing. This is the same idea for
Hamish's 4-way flat trailer plug. No TrailCurrent code is used.

Where the readings come from
----------------------------
At the trailer plug (what the trailer is being sent):
    a plug-in Y-splitter at the hitch -> opto board U34 -> Pico GP22/GP4/GP5
    (schematic rev F). The Pico sorts each wire into off / on / flashing
    and adds "trl=1F0" to its STATUS line: running lights, left, right,
    0 = off, 1 = on, F = flashing. The climate service files it as
    io.trailer.
What the car is doing:
    running lights   io.lights      the Pico's ILL+ tap (parking lights or headlights on)
    turn signals     bus.blinker    the car's own CAN broadcasts (hamish/canbus),
                     bus.hazard     not yet checked on Hamish
    brake pedal      bus.brake      ditto

On a 4-way flat plug the brake and the turn signal share one wire per side
(the converter box in the car mixes them): a side that FLASHES is that turn
signal or the hazards, and a side that is steadily ON is the brake.
Signalling AND braking on the same side is the odd one out: some cars and
converter boxes keep flashing, others go steady. So while the brake is on
(or not heard), a signalling side only needs power at the plug, flashing
or steady.

What it can and can't see
-------------------------
It sees whether power reaches the trailer PLUG. That catches a dead
converter, a blown trailer fuse or a bad connection on the car's side. It
can't see the trailer's own bulbs or its ground wire.

Faults
------
A fault is the car sending power to a trailer wire (lights on, signalling,
braking) while the plug has none, for MISSING_AFTER_S seconds in a row.
The wait covers the Pico needing about a second to call a wire "flashing"
(two flashes) and the headlight input being smoothed over a second. A fault
stays up until that wire is seen working again (so a bad signal doesn't
come and go with every flash), until "Start again" is tapped, or until the
next drive. Nothing is judged
while either side is unknown: no Pico link, or no turn-signal broadcasts
heard (then only the running lights can be judged).

The live warnings (hamish/alerts.py) chime for faults only while Towing
mode is on. The trailer page shows them either way.

The state it publishes ("trailer")
----------------------------------
    fitted    the hitch inputs are wired ([trailer] enabled)
    link      the Pico is reporting, so the plug can be seen
    plug      {"tail": "on", "left": "flashing", "right": "off"}, or None
    car       what the car is sending: same shape, None per wire = not known
    car_data  the car's turn signal and brake broadcasts are being heard
    brake     the plug shows the brake lights on (both sides steadily on)
    checks    the light check: {"tail", "left", "right", "brake"} -> seen working
    faults    [{"id": "left-turn", "title": ..., "detail": ...}, ...]
"""

from __future__ import annotations

import asyncio
import time

from ..state import StateStore

CIRCUITS = ("tail", "left", "right")             # running lights, left stop/turn, right stop/turn
LETTERS = {"0": "off", "1": "on", "F": "flashing"}
# What the car can be sending to a wire (car_sends): "on" (steady), "flashing",
# "power" (a turn signal while the brake may be on: flashing or steady both
# fine), "off", or None (can't tell). The first three mean "should have power".
POWERED = ("on", "flashing", "power")

# Seconds the car must send power to a wire, with none at the plug, before it's a fault
MISSING_AFTER_S = 3.0
# The car's turn-signal broadcast may follow the stalk (steady) or each flash
# (on, off, on...). Either way, a side counts as signalling until this long
# after it was last reported, so the flashes in between don't look like
# "stopped signalling". (Not yet checked on Hamish.)
SIGNAL_HOLD_S = 1.5
# Seconds a faulty wire must work again before its fault clears
CLEAR_AFTER_S = 1.0
STEP_S = 0.25                                    # how often the loop looks

# What each fault says. Plain words; the driver may be reading at a stop.
CHECK_WIRING = "Check the trailer fuse and the converter box in the back of Hamish."
FAULT_TEXT = {
    "tail": ("Trailer running lights not working",
             "Hamish's lights are on, but the trailer plug's running-light pin has no power. " + CHECK_WIRING),
    "left-turn": ("Trailer left signal not working",
                  "Hamish is signalling left, but the trailer plug's left pin isn't flashing. " + CHECK_WIRING),
    "right-turn": ("Trailer right signal not working",
                   "Hamish is signalling right, but the trailer plug's right pin isn't flashing. " + CHECK_WIRING),
    "left-brake": ("Trailer brake light not working (left)",
                   "The brake is on, but the trailer plug's left pin has no power. " + CHECK_WIRING),
    "right-brake": ("Trailer brake light not working (right)",
                    "The brake is on, but the trailer plug's right pin has no power. " + CHECK_WIRING),
}
SWAPPED = ("Trailer left and right look swapped",
           "Hamish is signalling {side}, but the plug's {other} pin is flashing instead. "
           "Check how the converter box (or the sense cable) is wired.")


def decode_plug(raw) -> dict | None:
    """The Pico's "trl=" letters -> {"tail": "on", "left": "flashing", "right": "off"}.
    None if there's no reading or it isn't three of 0 / 1 / F."""
    if not isinstance(raw, str) or len(raw) != 3 or any(ch not in LETTERS for ch in raw):
        return None
    return {circuit: LETTERS[ch] for circuit, ch in zip(CIRCUITS, raw)}


def car_sends(lights: bool | None, signalling: set | None, brake: bool | None) -> dict:
    """What the car is sending to each trailer wire right now:
    "on", "flashing", "power", "off", or None when we can't tell (see POWERED).

    lights      running lights on (None = no Pico link)
    signalling  the sides the turn signals / hazards are flashing,
                e.g. {"left"} (None = the car's broadcasts aren't heard)
    brake       brake pedal down (None = not heard)"""
    out: dict = {"tail": None if lights is None else ("on" if lights else "off")}
    for side in ("left", "right"):
        if signalling is not None and side in signalling:
            # This turn signal (or the hazards). If the brake is on, or not
            # heard, the wire may be steady instead (the car or converter
            # box decides which wins), so any power will do.
            out[side] = "flashing" if brake is False else "power"
        elif brake:
            out[side] = "on"                # braking, not signalling this way
        elif signalling is not None and brake is not None:
            out[side] = "off"
        else:
            out[side] = None                # not enough heard to know
    return out


def fault_id(circuit: str, sending: str) -> str:
    """Which fault a dead wire means: "tail", "left-turn", "right-brake"..."""
    if circuit == "tail":
        return "tail"
    return f"{circuit}-{'turn' if sending in ('flashing', 'power') else 'brake'}"


def works(sending: str, at_plug: str | None) -> bool:
    """Does the plug show what the car is sending? A turn signal must flash;
    the brake, the running lights and a turn signal while braking ("power")
    just need power (on, or flashing when the brake and a turn signal share
    the wire)."""
    if sending == "flashing":
        return at_plug == "flashing"
    return at_plug in ("on", "flashing")


class TrailerMonitor:
    def __init__(self, store: StateStore, fitted: bool, clock=time.monotonic) -> None:
        self.store = store
        self.fitted = fitted
        self.clock = clock
        self.faults: dict[str, dict] = {}          # fault id -> what the screen shows
        self._bad_since: dict[str, float] = {}     # fault id -> when the plug first came up short
        self._good_since: dict[str, float] = {}    # fault id -> when its wire first worked again
        self.checks = dict.fromkeys(("tail", "left", "right", "brake"), False)
        self._signal_at: dict[str, float] = {}     # side -> last time the car said it was signalling
        self._publish(link=False, plug=None, car=dict.fromkeys(CIRCUITS), car_data=False, brake=False)
        # Hear every turn-signal report the moment it arrives, so short flashes
        # aren't missed between two looks
        store.subscribe(self._on_change)

    # --------------------------------------------------- the car's signals
    def _on_change(self, section: str, data: dict) -> None:
        if section == "bus":
            self._note_signals(data, self.clock())

    def _note_signals(self, bus: dict, now: float) -> None:
        """Remember when each side was last reported signalling (or hazards)."""
        if not bus.get("seen") or bus.get("blinker") is None:
            return
        for side in ("left", "right"):
            if bus.get("blinker") == side or bus.get("hazard"):
                self._signal_at[side] = now

    def _signalling(self, bus: dict, now: float) -> set | None:
        """The sides flashing now, or None if the car's turn signals aren't heard."""
        if not bus.get("seen") or bus.get("blinker") is None:
            return None
        self._note_signals(bus, now)
        return {side for side, at in self._signal_at.items() if now - at < SIGNAL_HOLD_S}

    # ------------------------------------------------------------ the check
    def reset_check(self) -> None:
        """The light check's "Start again": untick everything and forget the
        faults. The driver may have just fixed something (a fuse, a loose
        plug); a wire that is still dead is found again a few seconds after
        the car next sends to it."""
        self.checks = dict.fromkeys(self.checks, False)
        self.faults.clear()
        self._bad_since.clear()
        self._good_since.clear()
        self.store.update("trailer", checks=dict(self.checks), faults=[])

    def new_drive(self) -> None:
        """Key on: a new drive, maybe with a different trailer. Start fresh."""
        self.reset_check()

    def _tick_checks(self, plug: dict, car: dict) -> None:
        """Tick each light once it has been seen working at the plug. When the
        car's turn signals are heard, a flashing side only counts while the
        car is signalling that way (so pumping the brake doesn't tick it)."""
        if plug["tail"] == "on":
            self.checks["tail"] = True
        for side in ("left", "right"):
            if plug[side] == "flashing" and car[side] in (None, "flashing", "power"):
                self.checks[side] = True
        if plug["left"] == "on" and plug["right"] == "on":
            self.checks["brake"] = True

    # ----------------------------------------------------------- the faults
    def _judge(self, plug: dict, car: dict, now: float) -> bool:
        """Raise or clear faults. Returns True if the list changed."""
        changed = False
        for circuit in CIRCUITS:
            sending, at_plug = car[circuit], plug[circuit]
            if sending not in POWERED:
                continue                                   # nothing sent (or not known): nothing to judge
            fid = fault_id(circuit, sending)
            if works(sending, at_plug):
                self._bad_since.pop(fid, None)
                since = self._good_since.setdefault(fid, now)
                if fid in self.faults and now - since >= CLEAR_AFTER_S:
                    del self.faults[fid]                   # seen working again: fixed
                    changed = True
            else:
                self._good_since.pop(fid, None)
                since = self._bad_since.setdefault(fid, now)
                if fid not in self.faults and now - since >= MISSING_AFTER_S:
                    self.faults[fid] = self._describe(fid, circuit, plug, car)
                    changed = True
        # A wire the car has stopped sending to: forget half-counted problems
        # (it has to fail for MISSING_AFTER_S in a row), keep raised faults
        live = {fault_id(c, car[c]) for c in CIRCUITS if car[c] in POWERED}
        for pending in (self._bad_since, self._good_since):
            for fid in [f for f in pending if f not in live]:
                del pending[fid]
        return changed

    @staticmethod
    def _describe(fid: str, circuit: str, plug: dict, car: dict) -> dict:
        """The words for one fault. A turn signal flashing on the OTHER side
        of the plug means left and right are crossed somewhere."""
        title, detail = FAULT_TEXT[fid]
        if fid.endswith("-turn"):
            other = "right" if circuit == "left" else "left"
            if plug[other] == "flashing" and car[other] not in ("flashing", "power", None):
                title, detail = SWAPPED[0], SWAPPED[1].format(side=circuit, other=other)
        return {"id": fid, "title": title, "detail": detail}

    # ------------------------------------------------------------- one look
    def step(self) -> None:
        """Look at the plug and the car once (every STEP_S)."""
        if not self.fitted:
            return
        now = self.clock()
        io, bus = self.store.get("io"), self.store.get("bus")
        link = bool(self.store.value("climate", "link"))
        plug = decode_plug(io.get("trailer")) if link else None
        heard = bool(bus.get("seen"))
        car = car_sends(io.get("lights") if link else None, self._signalling(bus, now),
                        bus.get("brake") if heard else None)
        changed = False
        if plug is not None:
            self._tick_checks(plug, car)
            changed = self._judge(plug, car, now)
        # (no plug reading: hold the faults as they are until it comes back)
        self._publish(link=plug is not None, plug=plug, car=car,
                      car_data=heard and bus.get("blinker") is not None,
                      brake=bool(plug) and plug["left"] == "on" and plug["right"] == "on",
                      faults_changed=changed)

    def _publish(self, faults_changed: bool = True, **values) -> None:
        values.update(fitted=self.fitted, checks=dict(self.checks))
        if faults_changed:
            values["faults"] = [dict(f) for f in self.faults.values()]
        self.store.update("trailer", **values)

    async def run(self) -> None:
        while True:
            await asyncio.sleep(STEP_S)
            self.step()
