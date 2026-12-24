"""
Whole-system tests: start the complete head unit in simulation mode and
check the pieces work together (reverse -> camera, key off -> shutdown,
music, fault codes, the web server and websocket).
"""

import asyncio
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from hamish.app import HeadUnit
from hamish.config import load_config
from hamish.server import build_app


@pytest.fixture
async def unit(request, tmp_path):
    config = load_config(simulate=True)
    # Each test gets its own settings and resume files, so tests don't leak into each other
    config.settings.path = str(tmp_path / "settings.json")
    config.settings.resume_path = str(tmp_path / "resume.json")
    config.settings.media_root = str(tmp_path / "usb")     # a private pretend USB port
    config.obd.channel = "system-test"
    config.power.shutdown_delay = 1.0
    config.camera.linger_seconds = 0.3
    config.climate.enabled = getattr(request, "param", True)
    u = HeadUnit(config)
    await u.start()
    u.world.loop_drive_cycle = False
    await asyncio.sleep(1.0)
    yield u
    await u.stop()


async def test_everything_comes_online(unit):
    s = unit.store
    assert s.value("car", "online") is True
    assert s.value("climate", "link") is True
    for _ in range(80):  # reading codes waits for every computer to answer
        if s.value("codes", "stored"):
            break
        await asyncio.sleep(0.1)
    assert s.value("codes", "stored")[0]["code"] == "P0455"
    assert s.value("power", "state") == "on"


async def test_reverse_shows_camera_then_returns(unit):
    unit.store.update("ui", view="music")
    await unit.handle_command({"cmd": "sim.reverse"})
    await asyncio.sleep(0.5)
    assert unit.visible_view() == "camera"
    await unit.handle_command({"cmd": "sim.reverse"})
    await asyncio.sleep(0.9)  # linger time + a STATUS update
    assert unit.visible_view() == "music"


async def test_screen_learns_which_data_the_car_has(unit):
    # The OBD service asks the car which PIDs it has and reads Toyota's
    # transmission temperature, so the tile checklists can mark the rest.
    for _ in range(40):
        if "trans_f" in unit.store.value("obd", "supported"):
            break
        await asyncio.sleep(0.25)
    assert "trans_f" in unit.store.value("obd", "supported")
    assert "oil_f" in unit.store.value("obd", "unsupported")
    assert unit.store.value("car", "trans_f") is not None


async def test_usb_stick_songs_show_up_and_go_away(unit):
    unit.store.update("ui", view="car")
    before = len(unit.store.value("music", "library"))
    await unit.handle_command({"cmd": "sim.usb"})        # plug in
    await asyncio.sleep(3.6)                             # the music service looks every 3 s
    library = unit.store.value("music", "library")
    assert len(library) == before + 4
    assert library[0]["drive"] == "HAMISH_USB"           # USB songs listed first
    assert unit.visible_view() == "music"                # "pull that up"
    await unit.handle_command({"cmd": "music.play", "index": 0})
    await unit.handle_command({"cmd": "sim.usb"})        # pull it out mid-song
    await asyncio.sleep(3.6)
    assert len(unit.store.value("music", "library")) == before
    assert unit.store.value("music", "playing") is False  # its song stopped


async def test_switching_music_inputs(unit):
    await unit.handle_command({"cmd": "music.play", "index": 1})
    # Radio: local music pauses, the radio plays, presets are saved
    await unit.handle_command({"cmd": "music.source", "name": "radio"})
    assert unit.store.value("music", "playing") is False
    assert unit.store.value("radio", "playing") is True
    await unit.handle_command({"cmd": "radio.tune", "freq": 101.0})   # not a US station
    assert unit.store.value("radio", "freq") == 101.1
    await unit.handle_command({"cmd": "radio.preset"})
    await unit.handle_command({"cmd": "radio.step", "dir": 1})
    assert unit.store.value("radio", "freq") == 101.3
    await unit.handle_command({"cmd": "music.next"})                  # next preset (wraps round)
    assert unit.store.value("radio", "freq") == 101.1
    # AUX: the radio goes quiet
    await unit.handle_command({"cmd": "music.source", "name": "aux"})
    assert unit.store.value("radio", "playing") is False
    assert unit.store.value("aux", "playing") is True
    # Bluetooth: pair the pretend phone, then it plays and skips
    await unit.handle_command({"cmd": "music.source", "name": "bluetooth"})
    assert unit.store.value("aux", "playing") is False
    await unit.handle_command({"cmd": "bt.pair"})
    await asyncio.sleep(3.6)
    assert unit.store.value("bluetooth", "device")
    assert unit.store.value("bluetooth", "playing") is True
    title = unit.store.value("bluetooth", "title")
    await unit.handle_command({"cmd": "music.next"})
    await asyncio.sleep(0.6)
    assert unit.store.value("bluetooth", "title") != title
    # Tapping a song in the library goes back to local music
    await unit.handle_command({"cmd": "music.play", "index": 0})
    assert unit.store.value("music", "source") == "local"
    assert unit.store.value("bluetooth", "playing") is False


async def test_steering_wheel_reaches_the_camera_lines(unit):
    # The pretend car broadcasts its steering angle on CAN ID 0x025, like a Toyota
    await unit.handle_command({"cmd": "sim.steer", "dir": "left"})
    await asyncio.sleep(0.8)
    assert unit.store.value("steering", "seen") is True
    assert unit.store.value("steering", "angle_deg") == 90.0


async def test_call_pauses_music_and_hides_carplay(unit):
    await unit.handle_command({"cmd": "music.play", "index": 0})
    await unit.handle_command({"cmd": "sim.call"})          # someone rings
    await asyncio.sleep(0.8)
    assert unit.store.value("phone", "calls")[0]["state"] == "incoming"
    assert unit.store.value("music", "playing") is False   # music paused for the call
    await unit.handle_command({"cmd": "phone.answer"})
    await unit.handle_command({"cmd": "phone.hangup"})
    await asyncio.sleep(0.8)
    assert unit.store.value("music", "playing") is True    # and back on afterwards


async def test_headlights_reach_the_screen(unit):
    # The Pico's lights= field ends up in io.lights, which picks the night theme
    assert unit.store.value("io", "lights") is False
    await unit.handle_command({"cmd": "sim.lights"})
    await asyncio.sleep(0.5)
    assert unit.store.value("io", "lights") is True
    # ...and the screen brightness drops to the Night level, scaled by the dash dimmer
    await unit.handle_command({"cmd": "sim.dimmer"})        # 100 -> 70 %
    await asyncio.sleep(1.2)
    assert unit.store.value("display", "reason") == "dash"
    assert unit.store.value("display", "brightness") == round(60 * (0.2 + 0.8 * 0.7))


async def test_key_off_shuts_down_and_key_on_cancels(unit):
    await unit.handle_command({"cmd": "sim.key"})          # key off
    await asyncio.sleep(0.5)
    assert unit.store.value("power", "state") == "shutting_down"
    await unit.handle_command({"cmd": "sim.key"})          # key back on in time
    await asyncio.sleep(0.5)
    assert unit.store.value("power", "state") == "on"

    await unit.handle_command({"cmd": "sim.key"})          # key off for good
    await asyncio.sleep(2.0)
    assert unit.store.value("power", "state") == "off"
    assert unit.sim_pico.shutdown_requested                # Pico was told


async def test_music_controls(unit):
    await unit.handle_command({"cmd": "music.play", "index": 2})
    assert unit.store.value("music", "playing") is True
    assert unit.store.value("music", "title") == "Coastal Highway"
    await unit.handle_command({"cmd": "music.next"})
    assert unit.store.value("music", "index") == 3
    await unit.handle_command({"cmd": "music.toggle"})
    assert unit.store.value("music", "playing") is False
    await unit.handle_command({"cmd": "music.volume", "value": 150})
    assert unit.store.value("music", "volume") == 100      # clamped


async def test_clear_codes_from_screen(unit):
    unit.world.speed_mph = 0
    await asyncio.sleep(0.5)
    await unit.handle_command({"cmd": "codes.clear"})
    assert unit.store.value("codes", "stored") == []
    assert unit.store.value("codes", "message") == "Codes cleared"


async def test_bad_commands_are_ignored(unit):
    await unit.handle_command({"cmd": "climate.set", "name": "fan", "value": "lots"})
    await unit.handle_command({"cmd": "no.such.thing"})
    await unit.handle_command({})
    assert unit.store.value("climate", "link") is True     # still alive


async def test_climate_dial_screen_opens_and_its_taps_work(unit):
    # Tapping the temperature in the climate bar opens the big dial screen
    await unit.handle_command({"cmd": "view.set", "view": "climate"})
    assert unit.visible_view() == "climate"
    # The dial and tiles send the same commands as the small climate bar
    await unit.handle_command({"cmd": "climate.auto", "on": True})
    await unit.handle_command({"cmd": "climate.setpoint", "value": 77})
    await unit.handle_command({"cmd": "climate.set", "name": "mode", "value": "feet"})
    await asyncio.sleep(0.6)    # the mode change goes through the (pretend) Pico first
    assert unit.store.value("climate", "setpoint_f") == 77
    assert unit.store.value("climate", "mode") == "feet"


async def test_overheating_warning_goes_red_and_carplay_steps_aside(unit):
    await unit.handle_command({"cmd": "view.set", "view": "carplay"})
    await asyncio.sleep(0.3)
    unit.world.overheat = True          # the simulator's "Overheat" button
    unit.world.coolant_f = 248.0        # ...skipping the minute it takes to heat up
    for _ in range(100):                # OBD reads it, then the warning waits 3 s
        await asyncio.sleep(0.1)
        if unit.alerts.danger_showing():
            break
    assert [a["id"] for a in unit.store.value("alerts", "active")] == ["overheat"]
    await asyncio.sleep(0.2)
    assert unit.store.value("carplay", "visible") is not True   # red card on top
    await unit.handle_command({"cmd": "alerts.ack", "id": "overheat"})
    assert not unit.alerts.danger_showing()
    assert unit.store.value("alerts", "active")[0]["acked"] is True


@pytest.mark.parametrize("unit", [False], indirect=True)
async def test_default_setup_without_climate_still_does_reverse_and_shutdown(unit):
    # Climate set aside: taps are ignored, but the Pico link still gives key + reverse
    await unit.handle_command({"cmd": "climate.set", "name": "fan", "value": 6})
    await asyncio.sleep(0.5)
    assert unit.world.climate.fan == 0
    assert unit.store.value("climate", "enabled") is False
    # The climate controls stay hidden: the dial screen won't open, the target won't move
    unit.store.update("ui", view="music")
    target = unit.store.value("climate", "setpoint_f")
    await unit.handle_command({"cmd": "view.set", "view": "climate"})
    await unit.handle_command({"cmd": "climate.setpoint", "value": 80})
    assert unit.visible_view() == "music"
    assert unit.store.value("climate", "setpoint_f") == target
    await unit.handle_command({"cmd": "sim.reverse"})
    await asyncio.sleep(0.5)
    assert unit.visible_view() == "camera"
    await unit.handle_command({"cmd": "sim.key"})
    await asyncio.sleep(0.5)
    assert unit.store.value("power", "state") == "shutting_down"


async def test_web_page_and_websocket(unit):
    async with TestClient(TestServer(build_app(unit))) as client:
        page = await client.get("/")
        assert page.status == 200 and "Hamish" in await page.text()
        ws = await client.ws_connect("/ws")
        first = json.loads((await ws.receive()).data)
        assert "car" in first and "climate" in first
        await ws.send_str(json.dumps({"cmd": "climate.set", "name": "fan", "value": 6}))
        for _ in range(30):  # wait for the car to report the new fan speed
            state = json.loads((await ws.receive(timeout=2)).data)
            if state["climate"].get("fan") == 6:
                break
        assert state["climate"]["fan"] == 6
        await ws.close()


async def test_camera_stream_sends_jpegs(unit):
    async with TestClient(TestServer(build_app(unit))) as client:
        resp = await client.get("/camera.mjpg")
        chunk = await resp.content.read(4096)
        assert b"Content-Type: image/jpeg" in chunk and b"\xff\xd8" in chunk
        resp.close()


async def test_next_drive_picks_up_the_song_and_screen(unit):
    """Play a local song, key off, then start a new head unit with the same files."""
    await unit.handle_command({"cmd": "music.play", "index": 2})
    await unit.handle_command({"cmd": "music.volume", "value": 55})
    await unit.handle_command({"cmd": "view.set", "view": "car"})
    await unit.music.player.seek(42.0)
    await asyncio.sleep(0.6)                      # let the progress bar catch up
    unit._key_off()                               # what turning the key off does
    await asyncio.sleep(0.1)
    assert unit.store.value("music", "playing") is False   # music stopped for shutdown...

    saved = json.loads(open(unit.config.settings.resume_path).read())
    assert saved["playing"] is True and saved["view"] == "car"   # ...but remembered as playing

    again = HeadUnit(unit.config)
    await again.start()
    try:
        await asyncio.sleep(0.5)
        m = again.store.get("music")
        assert again.store.value("ui", "view") == "car"
        assert m["index"] == 2 and m["playing"] is True
        assert 39 <= m["position"] <= 42              # a couple of seconds early
        assert m["volume"] == 40                      # default: fixed startup volume
    finally:
        await again.stop()


async def test_volume_can_follow_the_last_drive(unit):
    assert unit.settings.change("volume_mode", "last")
    await unit.handle_command({"cmd": "music.volume", "value": 90})
    await unit.handle_command({"cmd": "view.set", "view": "carplay"})
    unit.resume.final_save()
    again = HeadUnit(unit.config)
    await again.start()
    try:
        await asyncio.sleep(0.3)
        assert again.store.value("music", "volume") == 75     # last volume, capped for safety
        assert again.store.value("ui", "view") == "carplay"   # CarPlay was last, so CarPlay again
        assert again.store.value("music", "playing") is False # local music wasn't playing
    finally:
        await again.stop()


async def test_fuel_page_numbers_come_from_the_car(unit):
    unit.world.loop_drive_cycle = False
    unit.world.gear, unit.world.speed_mph, unit.world.throttle_pct = "D", 40.0, 40.0
    await asyncio.sleep(2.5)
    f = unit.store.get("fuel")
    assert f["instant_mpg"] == pytest.approx(22, abs=2)
    assert f["range_miles"] is not None and f["level_pct"] > 0
    await unit.handle_command({"cmd": "fuel.reset_trip"})
    assert unit.store.value("fuel", "trip_miles") == 0.0


async def test_key_off_shows_report_keep_showing_and_shut_down_now(unit):
    unit.config.power.shutdown_delay = 1.0
    unit.power.config.max_hold = 30.0
    await asyncio.sleep(1.5)                                # let the report gather a little
    await unit.handle_command({"cmd": "sim.key"})          # key off
    await asyncio.sleep(0.3)
    assert unit.store.value("report", "ready") is True
    assert unit.store.value("power", "state") == "shutting_down"
    await unit.handle_command({"cmd": "power.keep"})       # "Keep showing"
    await asyncio.sleep(1.5)                                # longer than the countdown
    assert unit.store.value("power", "state") == "holding"
    assert unit.sim_pico.holds >= 1                         # asked the Pico for more time
    await unit.handle_command({"cmd": "power.shutdown_now"})
    await asyncio.sleep(0.3)
    assert unit.store.value("power", "state") == "off"


async def test_key_back_on_while_holding_carries_on(unit):
    await unit.handle_command({"cmd": "sim.key"})
    await asyncio.sleep(0.3)
    await unit.handle_command({"cmd": "power.keep"})
    await asyncio.sleep(0.2)
    await unit.handle_command({"cmd": "sim.key"})          # key back on
    await asyncio.sleep(0.5)
    assert unit.store.value("power", "state") == "on"


async def test_car_broadcasts_reach_the_screen(unit):
    # The pretend car broadcasts gear, doors, lights... like a Toyota; the
    # listen-only decoder (hamish/canbus) should put them in state "bus"
    unit.world.loop_drive_cycle = False
    unit.world.gear, unit.world.doors_open, unit.world.headlights = "R", ["fl"], True
    await asyncio.sleep(0.8)
    bus = unit.store.get("bus")
    assert bus["seen"] is True
    assert bus["gear"] == "R" and bus["doors_open"] == ["fl"] and bus["low_beam"] is True
    assert bus["odometer_mi"] > 0


async def test_towing_mode_reaches_the_range_and_the_pretend_car(unit):
    await unit.handle_command({"cmd": "settings.set", "key": "towing", "value": True})
    assert unit.store.value("settings", "towing") is True
    assert unit.world.towing is True                 # the simulator now pulls a pretend trailer
    await asyncio.sleep(1.2)                         # the fuel numbers update once a second
    assert unit.store.value("fuel", "towing") is True
    await unit.handle_command({"cmd": "settings.set", "key": "towing", "value": False})
    assert unit.world.towing is False


async def test_wifi_join_runs_alongside_and_is_locked_while_driving(unit):
    unit.store.update("car", online=True, speed_mph=40)
    await unit.handle_command({"cmd": "wifi.connect", "ssid": "Phone hotspot", "password": "goodpassword"})
    assert "locked while driving" in unit.store.value("wifi", "message")
    unit.store.update("car", online=True, speed_mph=0)
    # The join takes a while; the command returns straight away so other buttons keep working
    await unit.handle_command({"cmd": "wifi.connect", "ssid": "Phone hotspot", "password": "goodpassword"})
    await asyncio.sleep(0.1)
    assert unit.store.value("wifi", "busy") is True
    for _ in range(30):
        await asyncio.sleep(0.1)
        if unit.store.value("wifi", "connected") == "Phone hotspot":
            break
    assert unit.store.value("wifi", "connected") == "Phone hotspot"


async def test_pretend_gps_gets_a_fix(unit):
    for _ in range(40):                      # the pretend GPS reports once a second
        await asyncio.sleep(0.1)
        if unit.store.value("gps", "fix"):
            break
    gps = unit.store.get("gps")
    assert gps["present"] and gps["fix"]
    assert gps["lat"] == pytest.approx(39.83, abs=0.05) and gps["clock_set_at"] is None


async def test_trailer_plug_reaches_the_light_check(unit):
    # The pretend Pico reports the pretend trailer plug (trl=...). Signalling
    # left should flash its left pin and tick the light check's left step.
    unit.world.loop_drive_cycle = False
    assert unit.store.value("trailer", "fitted") is True        # the simulator has the hitch inputs
    await unit.handle_command({"cmd": "view.set", "view": "trailer"})
    assert unit.visible_view() == "trailer"
    await unit.handle_command({"cmd": "sim.signal", "dir": "left"})
    for _ in range(30):
        await asyncio.sleep(0.1)
        if unit.store.value("trailer", "checks")["left"]:
            break
    trailer = unit.store.get("trailer")
    assert trailer["checks"]["left"] is True
    assert trailer["plug"]["left"] == "flashing" and trailer["link"] is True
    assert trailer["car"]["left"] in ("flashing", "power")      # heard on the pretend car's CAN
    assert unit.store.value("io", "trailer")[1] == "F"
    await unit.handle_command({"cmd": "sim.signal", "dir": "left"})   # same again cancels it
    assert unit.world.blinker == "none"
    await unit.handle_command({"cmd": "trailer.check_reset"})         # "Start again"
    assert not any(unit.store.value("trailer", "checks").values())


async def test_broken_trailer_wire_warns_only_while_towing(unit):
    unit.world.loop_drive_cycle = False
    await unit.handle_command({"cmd": "sim.trailer_fault"})           # the left wire "dies"
    await unit.handle_command({"cmd": "sim.signal", "dir": "left"})
    for _ in range(50):                                               # it waits 3 s before calling it a fault
        await asyncio.sleep(0.1)
        if unit.store.value("trailer", "faults"):
            break
    assert [f["id"] for f in unit.store.value("trailer", "faults")] == ["left-turn"]
    alerts = lambda: [a["id"] for a in unit.store.value("alerts", "active")]   # noqa: E731
    assert "trailer-left-turn" not in alerts()                        # Towing mode is off
    await unit.handle_command({"cmd": "settings.set", "key": "towing", "value": True})
    for _ in range(25):                                               # live warnings look once a second
        await asyncio.sleep(0.1)
        if "trailer-left-turn" in alerts():
            break
    assert "trailer-left-turn" in alerts()


async def test_carplay_goes_full_screen_steps_out_for_warnings_and_can_be_exited(unit):
    """Trae, 23 Dec 2026: CarPlay connected = full screen by default; a warning
    brings back the normal layout so the message shows; a button exits."""
    await unit.handle_command({"cmd": "view.set", "view": "carplay"})
    await unit.handle_command({"cmd": "sim.carplay"})          # phone connects
    await asyncio.sleep(0.05)
    assert unit.store.value("carplay", "full") is True
    # a warning the driver hasn't seen yet: out of full screen
    unit.store.update("alerts", active=[{"id": "low_fuel", "level": "warn", "title": "Low fuel",
                                         "detail": "", "since": 0, "acked": False}])
    await asyncio.sleep(0.05)
    assert unit.store.value("carplay", "full") is False
    # seen (X tapped): back to full screen
    unit.store.update("alerts", active=[{"id": "low_fuel", "level": "warn", "title": "Low fuel",
                                         "detail": "", "since": 0, "acked": True}])
    await asyncio.sleep(0.05)
    assert unit.store.value("carplay", "full") is True
    # exit button: stays small until "full screen" is tapped again
    await unit.handle_command({"cmd": "carplay.full", "on": False})
    await asyncio.sleep(0.05)
    assert unit.store.value("carplay", "full") is False
    await unit.handle_command({"cmd": "carplay.full", "on": True})
    await asyncio.sleep(0.05)
    assert unit.store.value("carplay", "full") is True
    # another app: CarPlay hides and leaves full screen
    await unit.handle_command({"cmd": "view.set", "view": "music"})
    await asyncio.sleep(0.05)
    assert unit.store.value("carplay", "full") is False


def test_labwc_rules_add_full_screen_keys_only_when_told_where():
    from hamish.carplay.livi import labwc_rules
    assert "W-F11" not in labwc_rules(10, 10, 900, 600)
    xml = labwc_rules(10, 10, 900, 600, full=(0, 0, 1280, 736))
    assert 'key="W-F11"' in xml and 'width="1280" height="736"' in xml and 'key="W-F12"' in xml
