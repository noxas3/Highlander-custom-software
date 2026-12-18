"""
Tests for the climate side: the Pi<->Pico text protocol, the software AUTO
controller (run against the simulated cabin), and the climate service
talking to the simulated Pico.
"""

import asyncio

import pytest

from hamish.climate import protocol
from hamish.climate.auto import AutoClimate, AutoInputs
from hamish.climate.service import ClimateService
from hamish.config import ClimateConfig
from hamish.sim.pico import SimulatedPico
from hamish.sim.world import World
from hamish.state import StateStore


# ---------------------------------------------------------------- protocol
def test_format_set():
    assert protocol.format_set("fan", 3) == "SET FAN 3"
    assert protocol.format_set("ac", True) == "SET AC 1"
    assert protocol.format_set("rear_defrost", False) == "SET RDEF 0"
    assert protocol.format_set("mode", "feet") == "SET MODE feet"


@pytest.mark.parametrize("name,value", [("fan", 8), ("fan", -1), ("blend", 101), ("mode", "sideways"), ("heat", 1)])
def test_bad_settings_are_rejected(name, value):
    with pytest.raises(ValueError):
        protocol.format_set(name, value)


def test_parse_status_line():
    msg = protocol.parse_line("STATUS fan=3 blend=55 mode=face ac=1 cabin=72.4 acc=1 rev=0 future=7")
    assert msg.kind == "STATUS"
    assert msg.values == {"fan": 3, "blend": 55, "mode": "face", "ac": True, "cabin_f": 72.4,
                          "acc": True, "reverse": False}


def test_status_round_trip():
    values = {"fan": 2, "blend": 10, "mode": "bilevel", "recirc": True, "vent_f": 51.5}
    assert protocol.parse_line(protocol.format_status(values)).values == values


def test_parses_the_exact_line_the_pico_firmware_prints():
    # Copied from host_format_status() in firmware/pico_interceptor/src/host_proto.c,
    # with the extra fields main.c adds. "nan" = vent probe not fitted.
    line = ("STATUS fan=5 blend=100 mode=feet_defrost ac=1 recirc=0 rdef=1 rear=0 "
            "cabin=72.4 hum=41 vent=nan acc=1 rev=0 lights=1 dim=40 bypass=0 lin=ok vbat=14.1 pwr=running")
    v = protocol.parse_line(line).values
    assert v["fan"] == 5 and v["mode"] == "feet_defrost" and v["rear_defrost"] is True
    assert v["cabin_f"] == 72.4 and "vent_f" not in v and v["lin"] == "ok"
    assert v["dash_dim"] == 40   # dash dimmer wheel, for screen brightness
    assert v["lights"] is True   # headlights on (radio plug ILL+), picks the night theme


def test_auto_works_without_a_vent_probe():
    world = World(loop_drive_cycle=False, ambient_f=95, cabin_f=110, coolant_f=190)
    auto = AutoClimate()
    for _ in range(25 * 60):
        out = auto.step(AutoInputs(72, world.cabin_f, None, world.humidity_pct, world.ambient_f, world.coolant_f))
        c = world.climate
        c.fan, c.blend, c.mode, c.ac, c.recirc = out.fan, out.blend, out.mode, out.ac, out.recirc
        world.step(1.0)
    assert abs(world.cabin_f - 72) < 2.5


def test_garbage_lines_do_not_crash():
    assert protocol.parse_line("") is None
    assert protocol.parse_line("STATUS fan=abc =3 junk").values == {}
    assert protocol.parse_line("EVENT DEFROST_BUTTON").text == "DEFROST_BUTTON"


# ------------------------------------------------- AUTO vs simulated cabin
def simulate_auto(ambient, cabin, coolant, minutes, setpoint=72.0, sun=0.6, humidity=55.0):
    """Run AUTO against the pretend cabin. Returns a list of (minute, cabin_f, outputs)."""
    world = World(loop_drive_cycle=False, ambient_f=ambient, cabin_f=cabin, coolant_f=coolant,
                  sun=sun, humidity_pct=humidity)
    auto = AutoClimate()
    auto.reset(50)
    history = []
    for second in range(minutes * 60):
        out = auto.step(AutoInputs(setpoint, world.cabin_f, world.vent_f, world.humidity_pct,
                                   world.ambient_f, world.coolant_f))
        c = world.climate
        c.fan, c.blend, c.mode, c.ac, c.recirc = out.fan, out.blend, out.mode, out.ac, out.recirc
        world.step(1.0)
        history.append((second / 60, world.cabin_f, out))
    return history


def test_auto_cools_a_hot_car():
    history = simulate_auto(ambient=95, cabin=120, coolant=150, minutes=25)
    first = history[0][2]
    assert first.fan == 7 and first.ac and first.mode == "face" and first.recirc
    # within 15 minutes the cabin is within 2 F of 72, and stays there
    for minute, cabin, _ in history:
        if minute >= 15:
            assert abs(cabin - 72) < 2, f"cabin {cabin:.1f} F at {minute:.1f} min"
    assert not history[-1][2].recirc  # back to fresh air once comfortable


def test_auto_heats_a_cold_car_without_blowing_cold_air():
    history = simulate_auto(ambient=20, cabin=20, coolant=20, minutes=30, sun=0)
    # While the engine is cold, the fan stays on 1
    assert history[30][2].fan == 1
    assert history[30][2].mode == "feet"
    assert not history[30][2].ac  # never A/C below freezing
    for minute, cabin, _ in history:
        if minute >= 20:
            assert abs(cabin - 72) < 2, f"cabin {cabin:.1f} F at {minute:.1f} min"


def test_auto_runs_ac_to_dry_humid_air_on_a_mild_day():
    history = simulate_auto(ambient=70, cabin=72, coolant=190, minutes=1, humidity=80)
    assert history[0][2].ac


# ------------------------------------------------ service + simulated Pico
@pytest.fixture
async def climate():
    world = World(loop_drive_cycle=False)
    store = StateStore()
    holder = {}

    def open_transport():
        holder["pico"] = SimulatedPico(world)
        return holder["pico"]

    service = ClimateService(ClimateConfig(enabled=True, link_timeout=0.5), store, open_transport)
    task = asyncio.create_task(service.run())
    await asyncio.sleep(0.5)  # let a few STATUS lines arrive
    yield world, store, service, holder["pico"]
    task.cancel()
    holder["pico"].close()


async def test_status_reaches_the_store(climate):
    world, store, _, _ = climate
    assert store.value("climate", "link") is True
    assert store.value("climate", "cabin_f") == pytest.approx(world.cabin_f, abs=0.2)
    assert store.value("io", "acc") is True


async def test_screen_tap_changes_the_car(climate):
    world, store, service, pico = climate
    service.set("fan", 5)
    service.set("ac", True)
    await asyncio.sleep(0.4)
    assert world.climate.fan == 5 and world.climate.ac
    assert store.value("climate", "fan") == 5   # the screen shows what the car reports
    assert "SET FAN 5" in pico.received


async def test_defrost_toggles_and_restores(climate):
    world, store, service, _ = climate
    service.set("mode", "feet")
    service.set("fan", 2)
    await asyncio.sleep(0.4)
    service.toggle_defrost()
    await asyncio.sleep(0.4)
    assert world.climate.mode == "defrost" and world.climate.ac and world.climate.fan >= 4
    assert store.value("climate", "defrost") is True
    service.toggle_defrost()
    await asyncio.sleep(0.4)
    assert world.climate.mode == "feet" and world.climate.fan == 2


async def test_manual_change_overrides_only_that_setting(climate):
    world, store, service, _ = climate
    service.set_auto(True)
    service.auto_step(1.0)
    service.set("fan", 1)          # driver turns the fan down by hand
    await asyncio.sleep(0.4)
    assert store.value("climate", "overrides") == ["fan"]
    service.auto_step(1.0)
    await asyncio.sleep(0.4)
    assert world.climate.fan == 1  # AUTO left the fan alone
    assert world.climate.ac        # but still runs the A/C (hot car)


async def test_auto_leaves_defrost_alone(climate):
    world, store, service, _ = climate
    service.set_auto(True)
    service.toggle_defrost()
    await asyncio.sleep(0.4)
    for _ in range(3):
        service.auto_step(1.0)
    await asyncio.sleep(0.4)
    assert world.climate.mode == "defrost"


async def test_controls_refused_when_climate_is_disabled():
    store = StateStore()
    service = ClimateService(ClimateConfig(), store, lambda: None)  # default = disabled
    assert store.value("climate", "enabled") is False
    with pytest.raises(ValueError):
        service.set("fan", 3)
    with pytest.raises(ValueError):
        service.toggle_defrost()
    await service.auto_loop()  # returns straight away instead of looping


async def test_link_loss_is_reported(climate):
    world, store, service, pico = climate
    pico._task.cancel()            # the Pico stops talking
    await asyncio.sleep(1.2)
    assert store.value("climate", "link") is False


def test_parses_door_box_temperature_and_power_state():
    # The extra fields the 18 Dec 2026 firmware sends (door wake, heat-safe start)
    line = ("STATUS fan=0 blend=50 mode=face ac=0 recirc=0 rdef=0 rear=0 cabin=nan hum=nan vent=nan "
            "acc=0 rev=0 lights=0 dim=0 bypass=1 lin=lost door=1 tc=49 trl=000 vbat=12.6 pwr=door_wait")
    v = protocol.parse_line(line).values
    assert v["door"] is True and v["board_c"] == 49.0
    assert v["battery_v"] == 12.6 and v["pico_power"] == "door_wait"
    # Wheel button readings come on their own line
    msg = protocol.parse_line("SWC 1 1873")
    assert msg.kind == "SWC" and msg.text == "1 1873"
