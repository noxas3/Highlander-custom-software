"""
The text "language" the Pi and the Pico climate board use to talk.

They're connected by USB, which shows up as a serial port. Every message is
one line of plain text, so you can also type the commands yourself in a
serial terminal (e.g. `minicom` or the Arduino serial monitor) while testing
in the car. The Pico firmware (firmware/pico_interceptor/src/host_proto.c)
speaks exactly the same language.

Pi -> Pico
----------
  SET FAN 3            fan speed 0 (off) .. 7 (max), like the factory knob
  SET BLEND 55         temperature knob 0 (full cold) .. 100 (full hot)
  SET MODE feet        face | bilevel | feet | feet_defrost | defrost
  SET AC 1             A/C compressor on (1) / off (0)
  SET RECIRC 1         recirculate cabin air on / off
  SET RDEF 1           rear window defrost on / off
  SET REAR 1           REAR (rear seat blower) on / off
  HB                   heartbeat, sent twice a second so the Pico knows the Pi is alive
  SHUTDOWN             "I am powering off now": the Pico cuts the Pi's power ~20 s later

Pico -> Pi
----------
  STATUS fan=3 blend=55 mode=face ac=1 recirc=0 rdef=0 rear=0 cabin=72.4 hum=41 vent=55.1 acc=1 rev=0 lights=0 bypass=0 lin=ok trl=1F0
       sent 5 times a second. The climate values are what the car's A/C
       computer REPORTS, not what we asked for, so the screen never lies.
       trl= is the trailer plug (firmware with the trailer light check):
       running lights, left, right, each 0 = off, 1 = on, F = flashing.
  EVENT DEFROST_BUTTON the hidden backup defrost button was pressed
  OK / ERR <reason>    answer to a SET
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

# Allowed values for each setting, used to check commands before sending
MODES = ("face", "bilevel", "feet", "feet_defrost", "defrost")
FAN_MAX = 7

# Setting name used in Python -> command word used on the wire
SETTING_WORDS = {
    "fan": "FAN",
    "blend": "BLEND",
    "mode": "MODE",
    "ac": "AC",
    "recirc": "RECIRC",
    "rear_defrost": "RDEF",
    "rear": "REAR",
}

# Short names in STATUS lines -> the names used in the state store
STATUS_KEYS = {
    "fan": "fan",
    "blend": "blend",
    "mode": "mode",
    "ac": "ac",
    "recirc": "recirc",
    "rdef": "rear_defrost",
    "rear": "rear",
    "cabin": "cabin_f",
    "hum": "humidity_pct",
    "vent": "vent_f",
    "acc": "acc",
    "rev": "reverse",
    "lights": "lights",      # headlights / parking lights (radio plug ILL+), for the night theme
    "dim": "dash_dim",       # dash dimmer: % of the time the dash lamps are lit (screen brightness)
    "bypass": "bypass",
    "lin": "lin",
    "trl": "trailer",        # trailer plug: "1F0" = running lights on, left flashing, right off
    "door": "door",          # driver's door open (firmware with door wake)
    "tc": "board_c",         # box temperature behind the dash (Pico's own chip sensor), deg C
    "vbat": "battery_v",     # car battery volts
    "pwr": "pico_power",     # the Pico's power state: running, key_off, door_wait, heat_wait, ...
}

BOOL_KEYS = {"ac", "recirc", "rear_defrost", "rear", "acc", "reverse", "lights", "bypass", "door"}
INT_KEYS = {"fan", "blend", "dash_dim"}
FLOAT_KEYS = {"cabin_f", "humidity_pct", "vent_f", "board_c", "battery_v"}


def validate_setting(name: str, value) -> None:
    """Raise ValueError if a setting is out of range. Stops bad UI input reaching the car."""
    if name not in SETTING_WORDS:
        raise ValueError(f"unknown climate setting '{name}'")
    if name == "fan" and not (0 <= int(value) <= FAN_MAX):
        raise ValueError("fan must be 0-7")
    if name == "blend" and not (0 <= int(value) <= 100):
        raise ValueError("blend must be 0-100")
    if name == "mode" and value not in MODES:
        raise ValueError(f"mode must be one of {MODES}")


def format_set(name: str, value) -> str:
    """Build a SET line, e.g. format_set("fan", 3) -> "SET FAN 3"."""
    validate_setting(name, value)
    if isinstance(value, bool):
        value = int(value)
    return f"SET {SETTING_WORDS[name]} {value}"


@dataclass
class Message:
    """One line from the Pico, split into its parts."""

    kind: str                                   # "STATUS", "EVENT", "OK", "ERR", ...
    values: dict = field(default_factory=dict)  # for STATUS: the decoded values
    text: str = ""                              # for EVENT / ERR: the rest of the line


def parse_line(line: str) -> Message | None:
    """Turn one line from the Pico into a Message. Returns None for blank lines."""
    line = line.strip()
    if not line:
        return None
    kind, _, rest = line.partition(" ")
    kind = kind.upper()

    if kind != "STATUS":
        return Message(kind=kind, text=rest)

    values: dict = {}
    for pair in rest.split():
        if "=" not in pair:
            continue  # ignore junk rather than crash
        short, raw = pair.split("=", 1)
        key = STATUS_KEYS.get(short)
        if key is None:
            continue  # newer firmware may send extra fields; that's fine
        try:
            if key in BOOL_KEYS:
                values[key] = raw == "1"
            elif key in INT_KEYS:
                values[key] = int(raw)
            elif key in FLOAT_KEYS:
                number = float(raw)
                if not math.isfinite(number):
                    continue  # "nan" = sensor not fitted / not answering ("inf" = garbled)
                values[key] = number
            else:
                values[key] = raw
        except ValueError:
            continue
    return Message(kind="STATUS", values=values)


def format_status(values: dict) -> str:
    """Build a STATUS line (used by the simulated Pico and in tests)."""
    reverse = {v: k for k, v in STATUS_KEYS.items()}
    parts = []
    for key, value in values.items():
        if key not in reverse:
            continue
        if isinstance(value, bool):
            value = int(value)
        elif isinstance(value, float):
            value = f"{value:.1f}"
        parts.append(f"{reverse[key]}={value}")
    return "STATUS " + " ".join(parts)
