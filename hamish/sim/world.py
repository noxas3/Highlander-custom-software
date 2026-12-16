"""
A pretend car, so the head unit can run on a desk.

This "world" keeps track of everything the real car would: speed, engine
speed, coolant temperature, gear, the key position, fault codes, and the
air temperature inside the cabin. The simulated ECU (ecu.py) and the
simulated climate board (pico.py) read from and write to it.

It follows a looping "drive cycle" so the screen has something to show:

    0-15 s   parked, engine warming up
    15-25 s  reversing out of the driveway  (the backup camera should pop up)
    25-30 s  parked again
    30 s+    driving around town, speeding up and slowing down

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
    throttle_pct: float = 0.0
    fuel_pct: float = 64.0
    maf_gps: float = 0.0           # mass air flow, grams of air per second
    tank_gallons: float = 19.2
    gear: str = "P"                # P, R, N, D
    acc_on: bool = True            # key in accessory/on
    loop_drive_cycle: bool = True  # set False in tests to control things by hand

    # ---- fault codes the pretend car has stored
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
        if self.loop_drive_cycle:
            self._drive_cycle()
        self._engine(dt)
        self._cabin(dt)

    def _drive_cycle(self) -> None:
        t = self.t % 240  # the cycle repeats every 4 minutes
        if not self.acc_on:
            self.gear, self.speed_mph = "P", 0.0
        elif t < 15:
            self.gear, self.speed_mph = "P", 0.0
        elif t < 25:
            self.gear, self.speed_mph = "R", 3.0
        elif t < 30:
            self.gear, self.speed_mph = "P", 0.0
        else:
            self.gear = "D"
            # gentle waves between 0 and ~45 mph, like town driving
            self.speed_mph = max(0.0, 22 + 24 * math.sin((t - 30) / 18) - 3)
        self.throttle_pct = min(100.0, self.speed_mph * 0.8 + (8 if self.speed_mph else 0))

    def _engine(self, dt: float) -> None:
        running = self.acc_on
        if running:
            # rpm: idle at 700, rises with speed (very rough "gearbox")
            self.rpm = 700 + self.speed_mph * 38 if self.gear == "D" else 700 + self.speed_mph * 60
            # coolant warms toward 195 F like a real thermostat
            self.coolant_f += (195 - self.coolant_f) * 0.005 * dt
            self.battery_v = 14.1  # alternator charging
            # Air flow: ~2.5 g/s at idle, more with throttle. Tuned so steady
            # town driving gives about 22 MPG, like the real V6.
            self.maf_gps = 2.5 + 0.45 * self.throttle_pct
            # Burn the matching fuel out of the tank (14.7 g air per g fuel)
            gallons = self.maf_gps * dt / (14.7 * 2748.0)
            self.fuel_pct = max(0.0, self.fuel_pct - gallons / self.tank_gallons * 100)
        else:
            self.rpm = 0
            self.coolant_f += (self.ambient_f - self.coolant_f) * 0.001 * dt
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
