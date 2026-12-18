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
    core: bool = True        # True = always read (fuel, report and status panel need it);
                             # False = extra, only read when the car says it has it
    decimals: int = 0        # how many decimals the screen shows


def _km_to_mi(km: float) -> float:
    return round(km * 0.621371, 1)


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
    Pid(0x42, "battery_v", "Battery", "V", 2, lambda d: round((d[0] * 256 + d[1]) / 1000, 2), every=4, decimals=1),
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

    # ---- Extras: shown only if picked on screen AND the car supports them.
    # Read less often (every 8th round) so the important values stay quick.
    # Fuel trims = A*100/128 - 100 (%). Near 0 is healthy; big numbers mean
    # the engine is adding/removing fuel to fix something (vacuum leak etc).
    Pid(0x06, "stft_pct", "Short fuel trim", "%", 1, lambda d: round(d[0] * 100 / 128 - 100, 1), every=8, core=False, decimals=1),
    Pid(0x07, "ltft_pct", "Long fuel trim", "%", 1, lambda d: round(d[0] * 100 / 128 - 100, 1), every=8, core=False, decimals=1),
    # Intake manifold pressure = A kPa. Shown in psi.
    Pid(0x0B, "map_psi", "Manifold pressure", "psi", 1, lambda d: round(d[0] * 0.145038, 1), every=8, core=False, decimals=1),
    # Ignition timing advance = A/2 - 64 degrees
    Pid(0x0E, "timing_deg", "Timing advance", "°", 1, lambda d: d[0] / 2 - 64, every=8, core=False, decimals=1),
    # Time since the engine started = 256A+B seconds. Shown in minutes.
    Pid(0x1F, "run_min", "Engine run time", "min", 2, lambda d: round((d[0] * 256 + d[1]) / 60), every=8, core=False),
    # Distance driven with the check engine light on = 256A+B km
    Pid(0x21, "mil_miles", "Miles with check engine on", "mi", 2, lambda d: _km_to_mi(d[0] * 256 + d[1]), every=8, core=False),
    # Distance since fault codes were last cleared = 256A+B km
    Pid(0x31, "cleared_miles", "Miles since codes cleared", "mi", 2, lambda d: _km_to_mi(d[0] * 256 + d[1]), every=8, core=False),
    # Air pressure outside = A kPa. Shown in inHg like a weather report.
    Pid(0x33, "baro_inhg", "Air pressure", "inHg", 1, lambda d: round(d[0] * 0.2953, 2), every=8, core=False, decimals=2),
    # Catalytic converter temperature (bank 1, sensor 1) = (256A+B)/10 - 40 C
    Pid(0x3C, "cat_f", "Catalytic converter", "F", 2, lambda d: _c_to_f((d[0] * 256 + d[1]) / 10 - 40), every=8, core=False),
    # Commanded air/fuel ratio as lambda = 2/65536 * (256A+B). 1.00 = perfect mix.
    Pid(0x44, "lambda", "Commanded air/fuel", "λ", 2, lambda d: round((d[0] * 256 + d[1]) * 2 / 65536, 3), every=8, core=False, decimals=2),
    # Gas pedal position = A*100/255 (%)
    Pid(0x49, "pedal_pct", "Gas pedal", "%", 1, lambda d: round(d[0] * 100 / 255), every=8, core=False),
    # Engine oil temperature = A - 40 C (many Toyotas don't report this one)
    Pid(0x5C, "oil_f", "Oil temperature", "F", 1, lambda d: _c_to_f(d[0] - 40), every=8, core=False),
    # Fuel used right now = (256A+B)/20 litres per hour. Shown in gallons per hour.
    Pid(0x5E, "fuel_gph", "Fuel flow", "gal/h", 2, lambda d: round((d[0] * 256 + d[1]) / 20 * 0.264172, 2), every=8, core=False, decimals=2),
    # Odometer = (A<<24 | B<<16 | C<<8 | D) / 10 km (newer cars only)
    Pid(0xA6, "odometer_mi", "Odometer", "mi", 4, lambda d: round(int.from_bytes(d[:4], "big") / 10 * 0.621371), every=16, core=False),
]


# ---------------------------------------------------------------------------
# Which PIDs does this car have? Asking PID 0x00 returns 4 bytes = 32 yes/no
# bits for PIDs 0x01-0x20. The very first bit (the top bit of A) is PID 0x01,
# the last bit is PID 0x20. If 0x20 itself is "yes", ask 0x20 for the next 32
# (0x21-0x40), and so on.
# ---------------------------------------------------------------------------
SUPPORT_PIDS = (0x00, 0x20, 0x40, 0x60, 0x80, 0xA0)


def decode_supported(base: int, data: bytes) -> set[int]:
    """Turn a 4-byte 'which PIDs' answer into a set of PID numbers."""
    bits = int.from_bytes(data[:4], "big")
    return {base + i + 1 for i in range(32) if bits & (1 << (31 - i))}


def encode_supported(base: int, pids: set[int]) -> bytes:
    """The opposite of decode_supported (used by the simulated car)."""
    bits = 0
    for pid in pids:
        if base < pid <= base + 32:
            bits |= 1 << (31 - (pid - base - 1))
    return bits.to_bytes(4, "big")


# ---------------------------------------------------------------------------
# Toyota-only: transmission fluid temperature.
#
# Not part of the OBD2 standard, so the car is asked with Toyota's own
# service 0x22 ("read data by ID") straight to the transmission computer.
# UNVERIFIED for the 2019 Highlander: these numbers come from 3rd-gen Tacoma
# owners (tacomaworld.com, "Transmission Fluid Temperature PIDs"): data ID
# 0x1627 (pan temperature), sent to module 0x701, formula
# (A*459/255)+(B*1.6/255)-40 in F. We also try 0x7E1, the usual Toyota
# transmission computer address. Whichever answers first is kept; if neither
# does, the screen marks it "not on this car".
#
# Because it is UNVERIFIED (verified=False below), a number that comes back
# is shown on screen marked "unverified" and is NOT used for the drive
# report's pass/fail checks. The Tacoma's gearbox (6-speed) is not the one
# in a 2019 Highlander V6 (8-speed), so the data ID and formula may differ.
# Only flip verified to True after checking the address, data ID and formula
# on Hamish against a trustworthy source (Toyota Techstream, or a scan tool
# that shows ATF temp, compared side by side with this reading).
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class EnhancedPid:
    key: str
    label: str
    unit: str
    service: int
    data_id: int                        # 2-byte data ID, e.g. 0x1627
    request_ids: tuple[int, ...]        # computers to try, in order
    decode: Callable[[bytes], float]
    every: int = 8
    decimals: int = 0
    length: int = 2          # how many data bytes the answer must carry after the data ID
    verified: bool = False   # True only once checked on Hamish itself (see above)
    id_bytes: int = 2        # 2 for service 0x22 data IDs, 1 for Toyota's older service 0x21
    # Other ways to ask for the same value, tried when this one gets no answer
    backups: tuple["EnhancedPid", ...] = ()
    for_engine: str = ""     # "v6" / "4cyl": which engine this way of asking is known from


# BACKUP way to ask (added 18 Dec 2026): Toyota's older service 0x21 with
# local ID 0x82. Known from a 2018 4-cylinder Tacoma and a Lexus GX460:
# bytes A,B = pan temperature, C,D = torque converter, C = (256A+B)/256 - 40.
# Tried when 0x22 0x1627 gets no answer. Also UNVERIFIED on Hamish.
TRANS_TEMP_21 = EnhancedPid(
    "trans_f", "Transmission temp", "F", 0x21, 0x82, (0x7E1, 0x701),
    lambda d: round(((d[0] * 256 + d[1]) / 256 - 40) * 9 / 5 + 32, 1),
    length=2, id_bytes=1, for_engine="4cyl",
)

TRANS_TEMP = EnhancedPid(
    "trans_f", "Transmission temp", "F", 0x22, 0x1627, (0x7E1, 0x701),
    # Same as (A*459/255)+(B*1.6/255)-40, i.e. Celsius = A + B/256 - 40, shown in F
    lambda d: round((d[0] * 459 / 255) + (d[1] * 1.6 / 255) - 40, 1),
    backups=(TRANS_TEMP_21,), for_engine="v6",
)
ENHANCED_PIDS: list[EnhancedPid] = [TRANS_TEMP]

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
