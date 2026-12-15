"""
Tests for the OBD2 code: decoding formulas, fault code parsing, multi-frame
messages, and a full round trip against the simulated engine computer.
"""

import asyncio
import uuid

import can
import pytest

from hamish.obd import isotp
from hamish.obd.client import ObdClient
from hamish.obd.pids import PID_BY_NUMBER, decode_dtc, decode_dtc_list, encode_dtc
from hamish.sim.ecu import SimulatedEcu
from hamish.sim.world import World


# ---------------------------------------------------------------- formulas
def test_rpm_formula():
    # 0x1AF8 / 4 = 1726 rpm (example straight from the SAE standard)
    assert PID_BY_NUMBER[0x0C].decode(bytes([0x1A, 0xF8])) == 1726


def test_speed_converts_kmh_to_mph():
    assert PID_BY_NUMBER[0x0D].decode(bytes([100])) == pytest.approx(62.1, abs=0.1)


def test_coolant_converts_to_fahrenheit():
    # raw 130 -> 90 C -> 194 F
    assert PID_BY_NUMBER[0x05].decode(bytes([130])) == 194.0


def test_battery_voltage():
    assert PID_BY_NUMBER[0x42].decode(bytes([0x37, 0x14])) == 14.1


# ------------------------------------------------------------- fault codes
@pytest.mark.parametrize("code", ["P0301", "P0420", "C1201", "B1A00", "U0100", "P2A0F"])
def test_dtc_round_trip(code):
    assert decode_dtc(*encode_dtc(code)) == code


def test_known_dtc_bytes():
    # 0x01 0x33 is the textbook example for P0133
    assert decode_dtc(0x01, 0x33) == "P0133"


def test_dtc_list_skips_padding():
    assert decode_dtc_list(bytes([2, 0x01, 0x33, 0x04, 0x20, 0, 0])) == ["P0133", "P0420"]


# ------------------------------------------------------------------ ISO-TP
def test_isotp_split_and_reassemble():
    payload = bytes(range(20))
    frames = isotp.split_into_frames(payload)
    assert len(frames) == 3  # 6 + 7 + 7 bytes
    r = isotp.Reassembler()
    assert r.feed(frames[0]) == "flow_control"
    assert r.feed(frames[1]) is None
    assert r.feed(frames[2]) == payload


def test_isotp_out_of_order_is_caught():
    frames = isotp.split_into_frames(bytes(30))
    r = isotp.Reassembler()
    r.feed(frames[0])
    with pytest.raises(ValueError):
        r.feed(frames[2])


# --------------------------------------------------- against simulated car
@pytest.fixture
async def car():
    """A simulated car and an OBD client sharing a private virtual CAN bus."""
    channel = f"test-{uuid.uuid4()}"
    world = World(loop_drive_cycle=False, speed_mph=31, rpm=1850)
    ecu = SimulatedEcu(world, channel=channel)
    ecu.start()
    bus = can.Bus(interface="virtual", channel=channel)
    client = ObdClient(bus, timeout=0.3)
    yield world, client
    client.close()
    bus.shutdown()
    ecu.stop()


async def test_live_data_from_simulated_car(car):
    world, client = car
    rpm = PID_BY_NUMBER[0x0C].decode(await client.read_pid(0x0C))
    assert rpm == 1850
    speed = PID_BY_NUMBER[0x0D].decode(await client.read_pid(0x0D))
    assert speed == pytest.approx(31, abs=0.7)  # km/h rounding


async def test_read_many_codes_uses_multi_frame(car):
    world, client = car
    # 5 codes = 12 bytes, which forces the multi-frame path
    world.stored_codes[:] = ["P0301", "P0302", "P0303", "P0420", "P0455"]
    codes = await client.read_codes()
    assert codes["stored"] == ["P0301", "P0302", "P0303", "P0420", "P0455"]
    assert codes["pending"] == ["P0128"]
    mil, count = await client.read_monitor_status()
    assert mil and count == 5


async def test_clear_codes_refused_while_moving_then_allowed(car):
    world, client = car
    assert await client.clear_codes() is False   # moving at 31 mph
    world.speed_mph = 0
    assert await client.clear_codes() is True
    assert (await client.read_codes())["stored"] == []
