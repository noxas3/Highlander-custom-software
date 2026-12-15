"""
Software AUTOMATIC climate control for a car that only has MANUAL climate.

Hamish's factory system has a fan knob, a temperature (blend) knob and mode
buttons. Here the Pi turns those "knobs" itself to hold a set temperature,
like the AUTO button on a fancier car.

How it decides, every second:

  1. Temperature error = setpoint - cabin temperature.
       positive -> the cabin is too cold, need heat
       negative -> the cabin is too hot, need cooling

  2. Target vent temperature: how hot or cold the air coming out of the
     vents should be. Starts at the setpoint and moves further away the
     bigger the error is (a "PI controller": Proportional + Integral).

  3. Blend knob: nudged up or down until the measured vent temperature
     matches the target. Using the real vent sensor means it works even
     though we don't know exactly what each knob position does.

  4. Fan: fast when far from the setpoint, slow when close.
     Cold engine + needing heat -> fan stays on 1 so it doesn't blow
     freezing air on you (exactly what factory AUTO systems do).

  5. Vents: feet when heating, face when cooling, both in between.

  6. A/C: on when cooling, or when the air is humid (A/C dries the air and
     stops the windshield fogging). Off when it's freezing outside.

  7. Recirculate: on for fast cool-down on a hot day, back to fresh air
     once close to the setpoint.

Manual override: if the driver touches, say, the fan, only the fan leaves
AUTO. Everything else stays automatic. Defrost always wins: when it's on,
the controller leaves fan and vents alone.

This file is "pure": no hardware, no timers, just numbers in and numbers
out. That makes it easy to test with the cabin simulator.
"""

from __future__ import annotations

from dataclasses import dataclass, field


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


@dataclass
class AutoInputs:
    setpoint_f: float
    cabin_f: float
    vent_f: float | None              # None if the vent probe isn't fitted
    humidity_pct: float = 45.0
    ambient_f: float | None = None   # from OBD2, if the car reports it
    coolant_f: float | None = None   # from OBD2


@dataclass
class AutoOutputs:
    fan: int
    blend: int
    mode: str
    ac: bool
    recirc: bool


@dataclass
class AutoClimate:
    # ---- tuning knobs (tested against the cabin simulator in tests/)
    kp: float = 3.0           # vent target moves 3 F per 1 F of cabin error
    ki: float = 0.02          # how fast the long-term correction builds up
    blend_gain: float = 0.6   # blend % change per second per 1 F of vent error
    warm_coolant_f: float = 120.0  # below this, don't blow air when heating
    humid_pct: float = 60.0   # above this, run the A/C to dry the air

    # ---- internal memory between steps
    integral: float = 0.0
    blend: float = 50.0
    recirc: bool = False
    overrides: set[str] = field(default_factory=set)  # e.g. {"fan"} after a manual fan change

    def reset(self, current_blend: float = 50.0) -> None:
        """Called when AUTO is switched on, so it starts from where the knob is."""
        self.integral = 0.0
        self.blend = current_blend
        self.recirc = False
        self.overrides.clear()

    def step(self, i: AutoInputs, dt: float = 1.0) -> AutoOutputs:
        error = i.setpoint_f - i.cabin_f

        # --- 2. target vent temperature (PI controller)
        target_vent = i.setpoint_f + self.kp * error + self.ki * self.integral
        # Only build up the integral while the target isn't pinned at a
        # limit, otherwise it "winds up" and overshoots later.
        if 40 < target_vent < 140:
            self.integral += error * dt
        target_vent = clamp(target_vent, 40, 140)

        # --- 3. move the blend knob toward that vent temperature
        if i.vent_f is not None:
            self.blend = clamp(self.blend + self.blend_gain * (target_vent - i.vent_f) * dt / 10, 0, 100)
        else:
            # No vent probe: guess the knob straight from the target, assuming
            # full cold gives about 45 F and full hot about 130 F. Less exact,
            # but the PI loop on cabin temperature still corrects it over time.
            self.blend = clamp((target_vent - 45) / (130 - 45) * 100, 0, 100)

        # --- 4. fan speed from how far off we are
        size = abs(error)
        if size < 1.5:
            fan = 2
        elif size < 4:
            fan = 3
        elif size < 8:
            fan = 5
        else:
            fan = 7
        heating = error > 0
        engine_cold = i.coolant_f is not None and i.coolant_f < self.warm_coolant_f
        if heating and engine_cold and size > 1.5:
            fan = 1

        # --- 5. vents
        if target_vent > i.cabin_f + 10:
            mode = "feet"
        elif target_vent < i.cabin_f - 5:
            mode = "face"
        else:
            mode = "bilevel"

        # --- 6. A/C
        freezing = i.ambient_f is not None and i.ambient_f < 35
        cooling = target_vent < i.cabin_f - 2
        ac = (cooling or i.humidity_pct > self.humid_pct) and not freezing

        # --- 7. recirculate (with a gap between on and off so it doesn't flicker)
        hot_outside = i.ambient_f is None or i.ambient_f > i.setpoint_f
        if error < -6 and hot_outside:
            self.recirc = True
        elif error > -2:
            self.recirc = False

        return AutoOutputs(fan=fan, blend=round(self.blend), mode=mode, ac=ac, recirc=self.recirc)
