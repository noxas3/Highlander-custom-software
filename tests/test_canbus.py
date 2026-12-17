"""
Tests for the listen-only CAN decoder (hamish/canbus): the bit maths, each
message's meaning, and the listener's publish / timeout behaviour.
"""

import can
import pytest

from hamish.camera.steering import decode_angle, encode_angle
from hamish.canbus.listener import SIGNAL_TIMEOUT, BroadcastListener
from hamish.canbus.signals import MESSAGES, Signal, decode, encode, extract, to_state
from hamish.state import StateStore


# ------------------------------------------------------------ bit maths
@pytest.mark.parametrize("deg", [0.0, 1.5, -1.5, 90.0, -540.0])
def test_motorola_matches_the_hand_written_steering_decoder(deg):
    # opendbc writes Toyota's steering angle as "3|12@0- (1.5,0)". The
    # generic decoder must agree with the steering code that's already in use.
    sig = Signal("STEER_ANGLE", 3, 12, signed=True, scale=1.5)
    assert extract(encode_angle(deg), sig) == deg == decode_angle(encode_angle(deg))


def test_speed_bytes_from_a_known_frame():
    # SPEED is "47|16@0+ (0.01,0)": bytes 5-6, big-endian. 0x1F40 = 8000 -> 80.00 km/h
    data = bytes([0, 0, 0, 0, 0, 0x1F, 0x40, 0])
    assert decode(0x0B4, data)["SPEED"] == pytest.approx(80.0)
    assert to_state(0x0B4, data)["speed_mph"] == pytest.approx(49.7, abs=0.1)


def test_little_endian_signal():
    # HEADLIGHT_MODE is "21|3@1+": bits 21-23, i.e. the top 3 bits of byte 2
    data = bytes([0, 0, 0b1000_0000, 0, 0, 0, 0, 0])     # bit 23 only -> 4
    assert decode(0x622, data)["HEADLIGHT_MODE"] == 4


@pytest.mark.parametrize("can_id", sorted(MESSAGES))
def test_every_signal_round_trips(can_id):
    # Put a distinctive value in each signal at once; none may overwrite another
    msg = MESSAGES[can_id]
    values = {s.name: ((1 << s.length) - 1) // 3 * s.scale for s in msg.signals}
    out = decode(can_id, encode(can_id, **values))
    for name, value in values.items():
        assert out[name] == pytest.approx(value), name


# ------------------------------------------------------- friendly values
@pytest.mark.parametrize("raw,gear", [(32, "P"), (16, "R"), (8, "N"), (0, "D"), (1, "S"), (5, "-")])
def test_gear_names(raw, gear):
    assert to_state(0x3BC, encode(0x3BC, GEAR=raw))["gear"] == gear


def test_doors_seatbelt_parking_brake():
    v = to_state(0x620, encode(0x620, DOOR_OPEN_FL=1, DOOR_OPEN_RR=1, SEATBELT_DRIVER_UNLATCHED=1, PARKING_BRAKE=1))
    assert v["doors_open"] == ["fl", "rr"]
    assert v["seatbelt_unbuckled"] is True and v["parking_brake"] is True


def test_blinkers_lights_locks_odometer():
    assert to_state(0x614, encode(0x614, TURN_SIGNALS=1))["blinker"] == "left"
    assert to_state(0x614, encode(0x614, TURN_SIGNALS=3))["blinker"] == "none"
    lights = to_state(0x622, encode(0x622, HEADLIGHT_MODE=7, LOW_BEAM=1))
    assert lights["headlight_switch"] == "auto" and lights["low_beam"] is True and lights["high_beam"] is False
    assert to_state(0x638, encode(0x638, LOCK_STATUS=0))["locked"] is True
    assert to_state(0x611, encode(0x611, UNITS=2, ODOMETER=48210))["odometer_mi"] == 48210
    assert to_state(0x611, encode(0x611, UNITS=1, ODOMETER=100000))["odometer_mi"] == 62137   # km -> miles


def test_unknown_ids_are_ignored():
    assert to_state(0x123, bytes(8)) == {}


# ------------------------------------------------------------ listener
def test_listener_publishes_then_times_out():
    store = StateStore()
    listener = BroadcastListener(store, "virtual", "unused")
    listener.handle(can.Message(arbitration_id=0x3BC, data=encode(0x3BC, GEAR=16), is_extended_id=False), now=10.0)
    # Extended IDs and IDs we don't know are skipped
    listener.handle(can.Message(arbitration_id=0x3BC, data=bytes(8), is_extended_id=True), now=10.0)
    listener.flush(10.1)
    assert store.value("bus", "seen") is True and store.value("bus", "gear") == "R"
    listener.flush(10.0 + SIGNAL_TIMEOUT / 2)
    assert store.value("bus", "seen") is True            # quiet for a moment: still trusted
    listener.flush(10.0 + SIGNAL_TIMEOUT + 0.1)
    assert store.value("bus", "seen") is False           # silence: the screen stops using it
