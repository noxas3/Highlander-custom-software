"""
Everything the screen can show as a number: the "data catalog".

Used in two places the driver can customise (Trae asked for both):
  * the Car health tiles   (setting "car_tiles")
  * the status panel rows  (setting "panel_items")

Each item says where its number lives in the state store ("car" = OBD
data, "fuel" = the fuel page's maths, "climate" = the cabin sensor, "bus" =
the car's own CAN broadcasts), so the screen can look it up. OBD items come
straight from hamish/obd/pids.py, so adding a PID there makes it appear in
the checklists automatically.

Whether THIS car actually has an OBD item is found out at run time (the car
is asked which PIDs it supports) and published as state "obd.supported".
"""

from __future__ import annotations

from .obd.pids import ENHANCED_PIDS, LIVE_PIDS


def _item(key, label, unit, source, decimals=0, note=""):
    return {"key": key, "label": label, "unit": unit, "source": source, "decimals": decimals, "note": note}


# Units on screen: "F" is shown as °F
ITEMS: list[dict] = (
    [_item(p.key, p.label, p.unit, "car", p.decimals) for p in LIVE_PIDS if p.key != "maf_gps"]
    # Maker-specific readings: unverified ones are labelled so on screen
    + [_item(p.key, p.label, p.unit, "car", p.decimals,
             "Toyota only, confirmed on Hamish" if p.verified else "Toyota only, unverified (Tacoma data)")
       for p in ENHANCED_PIDS]
    + [
        _item("maf_gps", "Air flow", "g/s", "car", 1),
        _item("cabin_f", "Inside", "F", "climate"),           # needs the cabin sensor (climate add-on)
        _item("range_miles", "Range", "mi", "fuel"),
        _item("instant_mpg", "MPG now", "mpg", "fuel", 1),
        _item("drive_mpg", "MPG this drive", "mpg", "fuel", 1),
        _item("average_mpg", "Average MPG", "mpg", "fuel", 1),
        # From the car's own CAN broadcasts, not OBD (hamish/canbus/signals.py)
        _item("odometer_mi", "Odometer", "mi", "bus", 0, "From the car's own messages, untested on Hamish"),
        # From the tire sensors, heard with a second radio stick (hamish/tpms.py)
        _item("lowest_psi", "Lowest tire", "psi", "tpms", 1, "Needs the tire-pressure radio stick"),
    ]
)
ITEM_KEYS = [i["key"] for i in ITEMS]

# Picked by default (what the screen showed before these became choices)
DEFAULT_TILES = ["speed_mph", "rpm", "coolant_f", "battery_v", "throttle_pct", "load_pct", "intake_f", "fuel_pct"]
DEFAULT_PANEL = ["clock", "speed", "rpm_bar", "coolant_f", "battery_v", "ambient_f", "cabin_f", "fuel_pct", "range_miles"]
MAX_TILES = 12      # fits the Car health page above the fault codes
MAX_PANEL = 8       # number rows that fit the status panel without scrolling

# Extra things in the status panel that aren't numbers, which can be hidden too
PANEL_EXTRAS = ["clock", "speed", "rpm_bar"]


def check_list(value, allowed: list[str], max_numbers: int) -> list[str]:
    """Clean up a picked list (tiles or panel rows). Raises ValueError if bad."""
    if not isinstance(value, list) or any(v not in allowed for v in value):
        raise ValueError("unknown item in the list")
    if len(set(value)) != len(value):
        raise ValueError("an item is listed twice")
    if len([v for v in value if v in ITEM_KEYS]) > max_numbers:
        raise ValueError(f"up to {max_numbers} items")
    return list(value)
