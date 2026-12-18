"""
A pretend car, so the head unit can run on a desk.

This "world" keeps track of everything the real car would: speed, engine
speed, coolant temperature, gear, the key position, fault codes, and the
air temperature inside the cabin. The simulated ECU (ecu.py) and the
simulated climate board (pico.py) read from and write to it.

How it drives is picked with the simulator bar's buttons (drive_style):

  "loop"      the starting demo, repeating every 4 minutes:
                0-15 s   parked, engine warming up
                15-25 s  reversing out of the driveway (backup camera pops up)
                25-30 s  parked again
                30 s+    driving around town, speeding up and slowing down
  "slow"      city streets: 15-30 mph with a red light every 1.5 minutes
  "moderate"  suburban roads: around 35-50 mph, the odd slow-down
  "fast"      highway: around 65-72 mph
  "stop"      brakes gently to a stop and shifts into Park

Speed changes smoothly (a car can't jump from 0 to 70), and throttle,
engine speed, air flow and fuel use follow from speed and acceleration, so
the MPG and range on the Fuel page react like the real thing: best on the
highway, worst in stop-and-go traffic, and briefly 99 mpg while coasting.

The physics is deliberately simple. It only needs to behave like a car well
enough to test the software, not to be accurate.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field


def f_to_c(f: float) -> float:
    return (f - 32) * 5 / 9


def c_to_f(c: float) -> float:
    return c * 9 / 5 + 32


@dataclass
class ClimateOutputs:
    """What the climate system is currently set to (what the A/C computer is doing)."""

    fan: int = 0            # 0 = off, 1..7 like the factory knob
    blend: int = 50         # 0 = full cold, 100 = full hot (the temperature knob)
    mode: str = "face"      # face, bilevel, feet, feet_defrost, defrost
    ac: bool = False
    recirc: bool = False
    rear_defrost: bool = False
    rear: bool = False      # the REAR button (rear seat blower)


@dataclass
class World:
    # ---- engine and driving
    t: float = 0.0                 # seconds since the simulation started
    speed_mph: float = 0.0
    rpm: float = 0.0
    coolant_f: float = 60.0        # starts cold
    ambient_f: float = 88.0        # a hot day, so the A/C has work to do
    battery_v: float = 12.6
    steer_deg: float = 0.0         # steering wheel angle, + = turned left (sim buttons)
    trans_f: float = 75.0          # transmission fluid: warms slower than coolant
    overheat: bool = False         # simulator button: pretend the cooling has failed
    towing: bool = False           # follows the screen's Towing mode: pretend there's a trailer
    throttle_pct: float = 0.0
    fuel_pct: float = 64.0
    maf_gps: float = 0.0           # mass air flow, grams of air per second
    tank_gallons: float = 19.2
    gear: str = "P"                # P, R, N, D
    acc_on: bool = True            # key in accessory/on
    vin: str = "5TDJZRFH0KS123456"  # a made-up VIN shaped like a 2019 Toyota SUV's
    trans_old_style: bool = False  # True = transmission only answers Toyota's older 0x21 0x82
    headlights: bool = False       # simulator button: lights on = night theme
    dash_dim: int = 100            # dash dimmer wheel, % (simulator button steps it down)
    # ---- body things the real car broadcasts on CAN (hamish/canbus)
    odometer_mi: float = 48_210.0
    doors_open: list[str] = field(default_factory=list)   # "fl", "fr", "rl", "rr"
    blinker: str = "none"          # "left", "right" or "none" (simulator buttons)
    hazard: bool = False           # hazard lights (simulator button)
    brake: bool = False            # brake pedal down: slowing down, holding still in D, or the button
    brake_pedal: bool = False      # simulator button: hold the brake down (the parked light check)
    trailer_fault: str = ""        # simulator button: "" = trailer wiring fine, "left" = left wire dead
    seatbelt_on: bool = True
    locked: bool = False
    loop_drive_cycle: bool = True  # set False in tests to control things by hand
    drive_style: str = "loop"      # loop, slow, moderate, fast or stop (see top of file)
    style_t: float = 0.0           # seconds since the current style was picked

    def trailer_plug(self) -> str:
        """What the trailer plug's wires are doing, as the real Pico reports it
        ("trl=" letters: running lights, left, right; 0 off, 1 on, F flashing).
        Like the converter box in a real car: a side flashes for its turn
        signal or the hazards, and is steadily on for the brake."""
        def side(name: str) -> str:
            if self.trailer_fault == name:
                return "0"                       # pretend broken wire: never any power
            if self.blinker == name or self.hazard:
                return "F"
            return "1" if self.brake else "0"
        return ("1" if self.headlights else "0") + side("left") + side("right")

    # ---- fault codes the pretend car has stored
    refuse_clear: bool = False     # tests: act like an engine computer that says no
    stored_codes: list[str] = field(default_factory=lambda: ["P0455"])
    pending_codes: list[str] = field(default_factory=lambda: ["P0128"])

    # ---- cabin air
    cabin_f: float = 95.0          # car has been sitting in the sun
    humidity_pct: float = 55.0
    vent_f: float = 95.0           # air temperature coming out of the vents
    sun: float = 0.6               # 0 = night, 1 = full sun on the glass
    climate: ClimateOutputs = field(default_factory=ClimateOutputs)

    # ------------------------------------------------------------------ step
    def step(self, dt: float) -> None:
        """Move the world forward by dt seconds."""
        self.t += dt
        before = self.speed_mph
        if self.loop_drive_cycle:
            self._drive_cycle(dt)
        # The brake lights: the pedal button, or slowing down faster than
        # coasting would, or holding the car still in Drive
        slowing = dt > 0 and (before - self.speed_mph) / dt > 1.0
        self.brake = self.acc_on and (self.brake_pedal or slowing or (self.speed_mph == 0 and self.gear == "D"))
        self._engine(dt)
        self._cabin(dt)

    def set_style(self, style: str) -> None:
        """Simulator bar button: change how the pretend car drives."""
        self.drive_style, self.style_t, self.loop_drive_cycle = style, 0.0, True
        if style != "loop" and self.gear in ("P", "R"):
            self.gear = "D" if style != "stop" else self.gear

    def _drive_cycle(self, dt: float) -> None:
        before = self.speed_mph
        self.style_t += dt
        if not self.acc_on:
            self.gear, self.speed_mph = "P", 0.0
        elif self.drive_style == "loop":
            self._loop_cycle()
        else:
            # Head toward the style's target speed, no faster than a real car:
            # speeding up about 5 mph per second, braking about 8 mph per second
            target = self._target_speed()
            change = max(-8.0 * dt, min(5.0 * dt, target - self.speed_mph))
            self.speed_mph = max(0.0, self.speed_mph + change)
            if self.drive_style == "stop" and self.speed_mph == 0:
                self.gear = "P"
            elif self.speed_mph > 0 or target > 0:
                self.gear = "D"
        accel = (self.speed_mph - before) / dt if dt else 0.0   # mph per second
        self.throttle_pct = self._throttle(accel)

    def _loop_cycle(self) -> None:
        t = self.t % 240  # the demo cycle repeats every 4 minutes
        if t < 15:
            self.gear, self.speed_mph = "P", 0.0
        elif t < 25:
            self.gear, self.speed_mph = "R", 3.0
        elif t < 30:
            self.gear, self.speed_mph = "P", 0.0
        else:
            self.gear = "D"
            # gentle waves between 0 and ~45 mph, like town driving
            self.speed_mph = max(0.0, 22 + 24 * math.sin((t - 30) / 18) - 3)

    def _target_speed(self) -> float:
        t = self.style_t
        if self.drive_style == "slow":
            # 90 s blocks: 12 s waiting at a red light, then 15-30 mph
            if t % 90 > 78:
                return 0.0
            return 22 + 7 * math.sin(t / 9)
        if self.drive_style == "moderate":
            # around 42 mph; once every 2 minutes slow to 25 for a curve or turn
            if t % 120 > 105:
                return 25.0
            return 42 + 7 * math.sin(t / 14)
        if self.drive_style == "fast":
            return 68 + 4 * math.sin(t / 25)
        return 0.0   # "stop"

    def _throttle(self, accel: float) -> float:
        """Rough accelerator pedal: enough to hold the speed, more to speed up,
        nothing while slowing down (the engine then just idles)."""
        if self.speed_mph <= 0 and accel <= 0:
            return 0.0
        if accel < -0.5:
            return 0.0     # coasting or braking
        cruise = self.speed_mph * 0.8 + (8 if self.speed_mph else 0)
        return max(0.0, min(100.0, cruise + accel * 9))

    def _engine(self, dt: float) -> None:
        self.odometer_mi += self.speed_mph * dt / 3600.0
        running = self.acc_on
        if running:
            # rpm: idle at 700, rises with speed (very rough "gearbox")
            # (above 20 mph the gearbox has shifted up, so rpm climbs more slowly)
            if self.gear == "D":
                self.rpm = 700 + self.speed_mph * 38 if self.speed_mph < 20 else 1100 + self.speed_mph * 18
            else:
                self.rpm = 700 + self.speed_mph * 60
            # coolant warms toward 195 F like a real thermostat (or creeps
            # up to 250 F with the simulator's pretend cooling fault)
            # (the fault heats it faster, so it's over 240 F within about a minute)
            self.coolant_f += ((250 - self.coolant_f) * 0.04 if self.overheat
                               else (195 - self.coolant_f) * 0.005) * dt
            # Transmission fluid settles around 175 F, a bit hotter when working
            # hard, and hotter again pulling a trailer
            self.trans_f += (165 + self.throttle_pct * 0.4 + (25 if self.towing else 0)
                             - self.trans_f) * 0.002 * dt
            self.battery_v = 14.1  # alternator charging
            # Air flow: ~2.5 g/s at idle, more with throttle. Tuned so steady
            # town driving gives about 22 MPG, like the real V6.
            # A trailer needs about 40% more throttle air for the same speed
            # (roughly 16 MPG instead of 22)
            self.maf_gps = 2.5 + 0.45 * self.throttle_pct * (1.4 if self.towing else 1.0)
            # Burn the matching fuel out of the tank (14.7 g air per g fuel)
            gallons = self.maf_gps * dt / (14.7 * 2748.0)
            self.fuel_pct = max(0.0, self.fuel_pct - gallons / self.tank_gallons * 100)
        else:
            self.rpm = 0
            self.coolant_f += (self.ambient_f - self.coolant_f) * 0.001 * dt
            self.trans_f += (self.ambient_f - self.trans_f) * 0.001 * dt
            self.battery_v = 12.5
            self.maf_gps = 0.0

    def _cabin(self, dt: float) -> None:
        c = self.climate
        airflow = c.fan / 7.0  # 0..1

        # Air entering the system: outside air, or cabin air on recirculate
        inlet_f = self.cabin_f if c.recirc else self.ambient_f
        # A/C cools it (the evaporator sits at roughly 40 F when the compressor runs)
        cold_f = min(inlet_f, 40.0) if c.ac else inlet_f
        # The heater core is only as warm as the engine coolant
        hot_f = max(cold_f, self.coolant_f - 15)
        # The temperature knob (blend door) mixes cold and hot air
        self.vent_f = cold_f + (hot_f - cold_f) * (c.blend / 100.0)

        # Cabin temperature: vent air pushes it toward vent temperature
        # (stronger with more fan), it leaks toward the outside temperature,
        # and the sun warms it.
        vent_effect = 0.006 * airflow * (self.vent_f - self.cabin_f)
        leak_effect = 0.001 * (self.ambient_f - self.cabin_f)
        sun_effect = 0.01 * self.sun
        self.cabin_f += (vent_effect + leak_effect + sun_effect) * dt

        # A/C dries the air; outside air slowly brings humidity back
        if c.ac and c.fan:
            self.humidity_pct += (35 - self.humidity_pct) * 0.01 * dt
        else:
            self.humidity_pct += (60 - self.humidity_pct) * 0.002 * dt
