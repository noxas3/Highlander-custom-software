"""
OBD2 "PIDs": the standard questions you can ask a car's engine computer.

How OBD2 over CAN works, in short:
  1. We send a CAN message with ID 0x7DF ("anyone listening?").
     Its data says which "service" (mode) and which PID we want,
     e.g. service 0x01 (live data), PID 0x0D (vehicle speed).
  2. The engine computer answers on ID 0x7E8 with service + 0x40
     (so 0x41), the same PID, then the raw value bytes (called A, B, ...).
  3. We turn those raw bytes into a real number with a formula from the
     SAE J1979 standard. Those formulas are written out below.

Every car since 2008 in the US supports these, so nothing here is specific to
Hamish. Toyota-only data (like the exact gear) would need Toyota's own codes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Pid:
    pid: int                 # the PID number, e.g. 0x0D
    key: str                 # the name used in the state store / on screen
    label: str               # human-friendly name
    unit: str                # what the number means
    length: int              # how many data bytes the answer has
    decode: Callable[[bytes], float]  # turns raw bytes into a number
    every: int = 1           # poll every Nth round (slow-changing values less often)


def _c_to_f(celsius: float) -> float:
    """Convert Celsius to Fahrenheit (the car speaks metric, the screen shows F)."""
    return round(celsius * 9 / 5 + 32, 1)


# ---------------------------------------------------------------------------
# The live-data PIDs the head unit asks for. "d" is the data bytes: d[0] is A,
# d[1] is B, exactly as the standard writes them.
# ---------------------------------------------------------------------------
LIVE_PIDS: list[Pid] = [
    # Speed is sent in km/h. We convert to mph for the screen.
    Pid(0x0D, "speed_mph", "Speed", "mph", 1, lambda d: round(d[0] * 0.621371, 1)),
    # RPM = (256*A + B) / 4
    Pid(0x0C, "rpm", "Engine speed", "rpm", 2, lambda d: (d[0] * 256 + d[1]) / 4),
    # Coolant temperature = A - 40 (degrees C)
    Pid(0x05, "coolant_f", "Coolant", "F", 1, lambda d: _c_to_f(d[0] - 40), every=4),
    # Engine computer's supply voltage = (256*A + B) / 1000 volts.
    # This is basically the battery / charging voltage.
    Pid(0x42, "battery_v", "Battery", "V", 2, lambda d: round((d[0] * 256 + d[1]) / 1000, 2), every=4),
    # Outside air temperature = A - 40 (degrees C). Used by AUTO climate.
    Pid(0x46, "ambient_f", "Outside", "F", 1, lambda d: _c_to_f(d[0] - 40), every=8),
    # Intake air temperature = A - 40 (degrees C)
    Pid(0x0F, "intake_f", "Intake air", "F", 1, lambda d: _c_to_f(d[0] - 40), every=8),
    # Throttle position = A * 100 / 255 (%)
    Pid(0x11, "throttle_pct", "Throttle", "%", 1, lambda d: round(d[0] * 100 / 255), every=2),
    # Fuel level = A * 100 / 255 (%). Kept to one decimal: the range estimate uses it.
    Pid(0x2F, "fuel_pct", "Fuel", "%", 1, lambda d: round(d[0] * 100 / 255, 1), every=16),
    # Mass air flow = (256*A + B) / 100 grams of air per second.
    # The engine burns 1 g of fuel per 14.7 g of air, so this tells us how
    # much fuel is being used right now (see hamish/fuel/service.py).
    Pid(0x10, "maf_gps", "Air flow", "g/s", 2, lambda d: (d[0] * 256 + d[1]) / 100),
    # Engine load = A * 100 / 255 (%)
    Pid(0x04, "load_pct", "Engine load", "%", 1, lambda d: round(d[0] * 100 / 255), every=2),
]

# Quick lookup: PID number -> Pid
PID_BY_NUMBER = {p.pid: p for p in LIVE_PIDS}

# PID 0x01 is special: "monitor status since codes cleared".
# Bit 7 of A = check engine light on; bits 0-6 of A = number of stored codes.
PID_MONITOR_STATUS = 0x01


def decode_monitor_status(data: bytes) -> tuple[bool, int]:
    """Return (check_engine_light_on, number_of_stored_codes)."""
    a = data[0]
    return bool(a & 0x80), a & 0x7F


# ---------------------------------------------------------------------------
# Fault codes (DTCs), e.g. "P0420".
# Each code is sent as 2 bytes. The first 2 bits pick the letter, the next
# 2 bits the first digit, and the remaining 12 bits are 3 hex digits.
# ---------------------------------------------------------------------------
_DTC_LETTERS = "PCBU"  # Powertrain, Chassis, Body, network (U)


def decode_dtc(high: int, low: int) -> str | None:
    """Turn 2 raw bytes into a code like 'P0301'. Returns None for padding (00 00)."""
    if high == 0 and low == 0:
        return None
    letter = _DTC_LETTERS[(high >> 6) & 0x03]
    first_digit = (high >> 4) & 0x03
    return f"{letter}{first_digit}{high & 0x0F:X}{low >> 4:X}{low & 0x0F:X}"


def encode_dtc(code: str) -> bytes:
    """The reverse of decode_dtc. Used by the simulator and the tests."""
    letter = _DTC_LETTERS.index(code[0].upper())
    first_digit = int(code[1])
    rest = int(code[2:], 16)
    high = (letter << 6) | (first_digit << 4) | (rest >> 8)
    return bytes([high, rest & 0xFF])


def decode_dtc_list(payload: bytes) -> list[str]:
    """
    Decode the answer to service 03/07 ("read stored/pending codes").

    On CAN the answer is: [number of codes] then 2 bytes per code.
    """
    if not payload:
        return []
    count = payload[0]
    codes: list[str] = []
    body = payload[1:]
    for i in range(0, min(len(body), count * 2), 2):
        if i + 1 < len(body):
            code = decode_dtc(body[i], body[i + 1])
            if code:
                codes.append(code)
    return codes


# A few common descriptions so the screen can say more than just "P0420".
# The full list is thousands long; unknown codes just show the number.
DTC_DESCRIPTIONS = {
    "P0171": "System too lean (bank 1)",
    "P0300": "Random/multiple cylinder misfire",
    "P0301": "Cylinder 1 misfire",
    "P0420": "Catalyst efficiency below threshold (bank 1)",
    "P0441": "EVAP purge flow incorrect",
    "P0455": "EVAP large leak (check gas cap)",
    "P0456": "EVAP very small leak",
    "P0505": "Idle control system malfunction",
    "P0128": "Coolant below thermostat temperature",
    "P0500": "Vehicle speed sensor",
    "C1201": "Engine control system malfunction (Toyota VSC)",
    "U0100": "Lost communication with engine computer",
}


def describe_dtc(code: str) -> str:
    return DTC_DESCRIPTIONS.get(code, "See a service manual for this code")
