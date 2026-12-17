"""
What the car's own CAN messages mean: a small "signal dictionary".

Toyota computers chatter on the CAN bus all the time, whether anyone asks
or not (speed, RPM, gear, lights, doors...). This is different from OBD2,
where we ASK the engine computer for a value and wait for the answer.
Listening is free: it adds no traffic to the car and is instant.

Where the numbers come from
---------------------------
Every bit position below is copied from comma.ai's opendbc project
(https://github.com/commaai/opendbc, MIT licence). openpilot lists the
"Toyota Highlander 2017-19" as platform TOYOTA_HIGHLANDER, which uses the
file toyota_tnga_k_pt_generated.dbc. That file is built from two pieces:
  opendbc/dbc/generator/toyota/_toyota_2017.dbc      (most messages here)
  opendbc/dbc/generator/toyota/toyota_tnga_k_pt.dbc  (BRAKE_MODULE 0x226)
(checked against opendbc commit 8dfad63, 14 Dec 2026).

We copy the few signals we use instead of loading the whole DBC file, so
the head unit needs no extra library and the code shows exactly what each
bit means. Each signal is written the way a DBC file writes it:

    start bit | length @ byte order  (scale, offset)

Byte order "big" is DBC "@0" (Motorola, what Toyota uses almost
everywhere); "little" is DBC "@1" (Intel).

UNVERIFIED on Hamish: these come from other owners' Highlanders and similar
Toyotas. The body messages (0x610-0x638: doors, lights, locks) come from
the body computer and might not reach the OBD port on every car.
"""

from __future__ import annotations

from dataclasses import dataclass, field

KPH_TO_MPH = 0.621371


@dataclass(frozen=True)
class Signal:
    """One value packed inside a CAN message (like a DBC "SG_" line)."""
    name: str
    start: int             # DBC start bit
    length: int            # how many bits
    order: str = "big"     # "big" = DBC @0 (Motorola), "little" = DBC @1 (Intel)
    signed: bool = False
    scale: float = 1.0
    offset: float = 0.0


@dataclass(frozen=True)
class Message:
    """One CAN message ID and the signals inside it (like a DBC "BO_" line)."""
    can_id: int
    name: str
    signals: tuple[Signal, ...] = field(default_factory=tuple)

    def signal(self, name: str) -> Signal:
        return next(s for s in self.signals if s.name == name)


# ---------------------------------------------------------------- bit maths
def _motorola_shift(sig: Signal) -> int:
    """For a big-endian (Motorola) signal: how far to shift the message,
    read as one 64-bit number, so the signal's lowest bit lands at bit 0.

    DBC numbers Motorola start bits oddly: bit 7 is the TOP bit of byte 0,
    bit 0 its bottom bit, bit 15 the top of byte 1, and so on. The start
    bit names the signal's most significant bit. Turn that into "how many
    bits from the left edge of the message", then count from the right."""
    from_left = (sig.start // 8) * 8 + (7 - sig.start % 8)
    return 64 - from_left - sig.length


def extract(data: bytes, sig: Signal) -> float:
    """Pull one signal out of a message's data bytes and scale it."""
    data = bytes(data).ljust(8, b"\x00")[:8]      # short messages: pad with zeros
    mask = (1 << sig.length) - 1
    if sig.order == "big":
        raw = (int.from_bytes(data, "big") >> _motorola_shift(sig)) & mask
    else:
        raw = (int.from_bytes(data, "little") >> sig.start) & mask
    if sig.signed and raw & (1 << (sig.length - 1)):
        raw -= 1 << sig.length                    # two's complement negative
    return raw * sig.scale + sig.offset


def insert(data: bytearray, sig: Signal, value: float) -> None:
    """The opposite of extract(): write a value into message bytes.
    Only used by the simulated car and the tests (we never transmit)."""
    raw = round((value - sig.offset) / sig.scale) & ((1 << sig.length) - 1)
    mask = (1 << sig.length) - 1
    if sig.order == "big":
        shift = _motorola_shift(sig)
        whole = int.from_bytes(data, "big")
        whole = (whole & ~(mask << shift)) | (raw << shift)
        data[:] = whole.to_bytes(8, "big")
    else:
        whole = int.from_bytes(data, "little")
        whole = (whole & ~(mask << sig.start)) | (raw << sig.start)
        data[:] = whole.to_bytes(8, "little")


# ------------------------------------------------------- Hamish's messages
S = Signal
MESSAGES: dict[int, Message] = {m.can_id: m for m in [
    # Vehicle speed from the ABS computer, km/h (also has a checksum we ignore)
    Message(0x0B4, "SPEED", (S("SPEED", 47, 16, scale=0.01),)),
    # Engine speed
    Message(0x1C4, "ENGINE_RPM", (S("RPM", 7, 16, signed=True, scale=0.78125),
                                  S("ENGINE_RUNNING", 27, 1))),
    # Brake pedal (the file openpilot uses for 2017-19 Highlanders)
    Message(0x226, "BRAKE_MODULE", (S("BRAKE_PRESSED", 37, 1),)),
    # Gear selector: 32 = P, 16 = R, 8 = N, 0 = D, 1 = S
    Message(0x3BC, "GEAR_PACKET", (S("GEAR", 13, 6), S("SPORT_ON", 2, 1), S("ECON_ON", 40, 1))),
    # Climate set point (raw number; meaning on a manual panel still unknown)
    Message(0x382, "AIR_CONDITIONER", (S("CLIMATE_SET_POINT", 5, 6),)),
    # Dash brightness slider and display units
    Message(0x610, "BODY_CONTROL_STATE_2", (S("METER_SLIDER_BRIGHTNESS_PCT", 30, 7),
                                            S("METER_SLIDER_DIMMED", 38, 1))),
    # Odometer, in the dash's units (UNITS: 1 = km, 2 = miles)
    Message(0x611, "UI_SETTING", (S("UNITS", 26, 2), S("ODOMETER", 39, 32))),
    # Turn signals: 1 = left, 2 = right, 3 = none
    Message(0x614, "BLINKERS_STATE", (S("HAZARD_LIGHT", 27, 1), S("TURN_SIGNALS", 29, 2))),
    # Doors, seatbelt, parking brake, dash dimmed
    Message(0x620, "BODY_CONTROL_STATE", (S("METER_DIMMED", 38, 1), S("PARKING_BRAKE", 60, 1),
                                          S("SEATBELT_DRIVER_UNLATCHED", 62, 1),
                                          S("DOOR_OPEN_FL", 45, 1), S("DOOR_OPEN_FR", 44, 1),
                                          S("DOOR_OPEN_RL", 42, 1), S("DOOR_OPEN_RR", 43, 1))),
    # Light stalk and what the lights are doing
    Message(0x622, "LIGHT_STALK", (S("HEADLIGHT_MODE", 21, 3, order="little"),
                                   S("TAIL_LIGHT", 19, 1), S("FRONT_FOG", 27, 1),
                                   S("LOW_BEAM", 29, 1), S("HIGH_BEAM", 30, 1))),
    # Door locks: LOCK_STATUS 0 = locked, 1 = unlocked
    Message(0x638, "DOOR_LOCKS", (S("LOCK_STATUS", 20, 1),)),
]}
del S

# opendbc's value tables (DBC "VAL_" lines), turned into what the screen shows
GEARS = {32: "P", 16: "R", 8: "N", 0: "D", 1: "S"}
BLINKERS = {1: "left", 2: "right", 3: "none"}
HEADLIGHT_MODES = {0: "off", 2: "parking", 4: "low", 6: "auto", 7: "auto"}


def decode(can_id: int, data: bytes) -> dict[str, float]:
    """Raw message -> {signal name: number}. Unknown IDs give {}."""
    msg = MESSAGES.get(can_id)
    if msg is None:
        return {}
    return {s.name: extract(data, s) for s in msg.signals}


def encode(can_id: int, **values: float) -> bytes:
    """Build message bytes from signal values (simulator and tests only)."""
    msg = MESSAGES[can_id]
    data = bytearray(8)
    for name, value in values.items():
        insert(data, msg.signal(name), value)
    return bytes(data)


def to_state(can_id: int, data: bytes) -> dict:
    """Raw message -> friendly values for the state store's "bus" section.

    Turns raw numbers into what people read on the screen: mph instead of
    km/h, "P" instead of 32, True/False instead of 1/0."""
    v = decode(can_id, data)
    if not v:
        return {}
    if can_id == 0x0B4:
        return {"speed_mph": round(v["SPEED"] * KPH_TO_MPH, 1)}
    if can_id == 0x1C4:
        return {"rpm": max(0, round(v["RPM"])), "engine_running": bool(v["ENGINE_RUNNING"])}
    if can_id == 0x226:
        return {"brake": bool(v["BRAKE_PRESSED"])}
    if can_id == 0x3BC:
        # An unlisted number (e.g. while shifting) shows as "-" rather than a guess
        return {"gear": GEARS.get(int(v["GEAR"]), "-"), "sport": bool(v["SPORT_ON"]),
                "eco": bool(v["ECON_ON"])}
    if can_id == 0x382:
        return {"climate_set_point_raw": int(v["CLIMATE_SET_POINT"])}
    if can_id == 0x610:
        return {"dash_brightness_pct": int(v["METER_SLIDER_BRIGHTNESS_PCT"]),
                "dash_slider_dimmed": bool(v["METER_SLIDER_DIMMED"])}
    if can_id == 0x611:
        odo = v["ODOMETER"]
        # UNITS 1 = km: convert so the screen always shows miles
        miles = odo * KPH_TO_MPH if int(v["UNITS"]) == 1 else odo
        return {"odometer_mi": round(miles)}
    if can_id == 0x614:
        return {"blinker": BLINKERS.get(int(v["TURN_SIGNALS"]), "none"), "hazard": bool(v["HAZARD_LIGHT"])}
    if can_id == 0x620:
        doors = {k: bool(v[f"DOOR_OPEN_{k.upper()}"]) for k in ("fl", "fr", "rl", "rr")}
        return {"doors_open": [k for k, is_open in doors.items() if is_open],
                "seatbelt_unbuckled": bool(v["SEATBELT_DRIVER_UNLATCHED"]),
                "parking_brake": bool(v["PARKING_BRAKE"]), "dash_dimmed": bool(v["METER_DIMMED"])}
    if can_id == 0x622:
        return {"headlight_switch": HEADLIGHT_MODES.get(int(v["HEADLIGHT_MODE"]), "off"),
                "tail_lights": bool(v["TAIL_LIGHT"]), "low_beam": bool(v["LOW_BEAM"]),
                "high_beam": bool(v["HIGH_BEAM"]), "fog_lights": bool(v["FRONT_FOG"])}
    if can_id == 0x638:
        return {"locked": not v["LOCK_STATUS"]}
    return {}
