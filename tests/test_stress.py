"""
Stress tests: the bad days.

Each test does something nasty that can really happen in the car (a full SD
card, a file damaged by a power cut, a pulled USB cable, a crashed music
player, a network drive that hangs...) and checks that the head unit keeps
going. Most of all the reverse camera, the key and the warnings, which must
never depend on something less important working.

Added with the 22 Dec 2026 stress-test fixes.
"""

import asyncio
import json
import os
import pty
import random
import threading
import time
import tty

import can
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from hamish import server
from hamish.alerts import AlertWatcher
from hamish.app import HeadUnit
from hamish.climate import protocol
from hamish.climate.transport import SerialTransport
from hamish.config import GpsConfig, MusicConfig, ObdConfig, load_config
from hamish.datalog import nas
from hamish.gps import nmea
from hamish.gps.service import GpsService
from hamish.music.library import Track, demo_library
from hamish.music.player import MusicService, SimPlayer
from hamish.obd.service import ObdService
from hamish.replay import Recorder
from hamish.sim.ecu import SimulatedEcu
from hamish.sim.world import World
from hamish.state import StateStore
from hamish.tpms import parse_message


def sim_config(folder, channel="stress"):
    """Simulator settings with every saved file inside the test's own folder."""
    c = load_config(simulate=True)
    c.settings.path = str(folder / "settings.json")
    c.settings.resume_path = str(folder / "resume.json")
    c.settings.media_root = str(folder / "usb")
    c.fuel.path = str(folder / "fuel.json")
    c.datalog.folder = str(folder / "drives")
    c.datalog.nas_settings = str(folder / "nas.json")
    c.tpms.path = str(folder / "tpms.json")
    c.update.base_dir = str(folder / "base")
    c.obd.channel = channel
    return c


async def wait_until(check, seconds=5.0):
    """Wait for something to become true (True), or give up (False)."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        await asyncio.sleep(0.02)
    return False


def no_space(*_args, **_kwargs):
    """Stands in for any write to a full SD card."""
    raise OSError(28, "No space left on device")


# ------------------------------------------------------------ garbage data
def test_impossible_numbers_from_the_pico_are_dropped():
    # "inf" isn't valid JSON: one of these would stop the whole screen updating
    assert protocol.parse_line("STATUS vbat=1e999 cabin=-inf fan=2").values == {"fan": 2}


def test_garbled_gps_lines_never_stop_the_gps():
    rnd = random.Random(1)      # same "random" garbage every run
    gps = GpsService(GpsConfig(), StateStore(), open_source=lambda: None, manage_clock=False)
    good = ["GNRMC,061523.00,A,3949.69800,N,09834.77000,W,0.03,12.0,181226,,,A",
            "GNGGA,061523.00,3949.69800,N,09834.77000,W,1,08,1.02,450.1,M,-24.0,M,,"]
    for _ in range(5000):
        text = list(rnd.choice(good))
        for _ in range(rnd.randint(1, 5)):
            text[rnd.randrange(len(text))] = chr(rnd.randint(32, 126))
        # A one-byte checksum passes 1 garbled line in 256, so test with it right
        gps.feed(nmea.make_sentence("".join(text).replace("*", "")))


@pytest.mark.parametrize("pressure", [None, "x", [], float("inf")])
def test_odd_tire_messages_are_ignored(pressure):
    assert parse_message(json.dumps({"type": "TPMS", "model": "Toyota", "id": 1, "pressure_PSI": pressure})) is None


# ------------------------------------------------------ damaged saved files
DAMAGED = [
    ("settings.json", b"[1, 2]"), ("settings.json", b"null"),
    ("settings.json", b'{"app_order": [[1]], "theme": [], "custom_themes": 5}'),
    ("resume.json", b'{"view": [], "track_path": 5, "position": "x", "volume": "loud", "source": []}'),
    ("wheel.json", b'{"idle": {"1": 4000}, "buttons": [{"action": "next"}, 5]}'),
    ("tpms.json", b'{"sensors": 5}'), ("nas.json", b"null"),
    ("nas.json", b'{"enabled": true, "server": 5, "share": null}'),
    ("drives/current-drive.part", bytes(range(128, 256))), ("base/state.json", b"[1]"),
]


@pytest.mark.parametrize("name,content", DAMAGED, ids=[f"{n}-{i}" for i, (n, _) in enumerate(DAMAGED)])
async def test_starts_with_a_damaged_file(tmp_path, name, content):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    unit = HeadUnit(sim_config(tmp_path))
    await unit.start()
    try:
        assert await wait_until(lambda: unit.store.value("climate", "link"))
        await asyncio.sleep(0.3)
        assert [t for t in unit.tasks if t.done() and t.exception()] == []
        unit.climate._handle_line("SWC 1 1000")         # a wheel press must not trip over wheel.json
    finally:
        await unit.stop()


# ------------------------------------------------------------- full SD card
async def test_full_sd_card_keeps_reverse_and_key_working(tmp_path):
    unit = HeadUnit(sim_config(tmp_path))
    await unit.start()
    unit.world.loop_drive_cycle = False
    recorder = Recorder(str(tmp_path / "rec"))
    recorder.open()
    unit.climate.on_raw_line = recorder.pico_line       # record like the car does
    await asyncio.sleep(0.3)
    recorder._file.write = no_space                     # the card fills up mid-drive
    opened = []
    connect = unit.climate.open_transport
    unit.climate.open_transport = lambda: opened.append(1) or connect()
    try:
        unit.world.gear = "R"
        assert await wait_until(lambda: unit.store.value("camera", "active"), 2)
        await asyncio.sleep(0.5)
        assert opened == []                             # the Pico link never dropped
    finally:
        await unit.stop()


async def test_starts_and_takes_taps_with_a_full_sd_card(tmp_path, monkeypatch):
    unit = HeadUnit(sim_config(tmp_path))
    monkeypatch.setattr("pathlib.Path.write_text", no_space)
    monkeypatch.setattr("hamish.settings.service.os.replace", no_space)
    await unit.start()
    try:
        await unit.handle_command({"cmd": "settings.set", "key": "theme", "value": "ocean"})
        assert unit.store.value("settings", "theme") == "ocean"          # still applies for this drive
        assert "save" in unit.store.value("settings", "message").lower()  # and says it isn't saved
        await unit.handle_command({"cmd": "nas.save", "values": {"server": "nas.local"}})
        unit._key_off()                                                   # key-off still works too
        assert unit.store.value("report", "ready")
    finally:
        await unit.stop()


# -------------------------------------------------------- things that crash
async def test_a_crashed_service_is_started_again(tmp_path):
    unit = HeadUnit(sim_config(tmp_path))
    runs = []

    async def flaky():
        runs.append(1)
        if len(runs) == 1:
            raise RuntimeError("bug")
        await asyncio.Event().wait()

    task = asyncio.create_task(unit._keep_running(flaky))
    assert await wait_until(lambda: len(runs) == 2, 4)
    task.cancel()


@pytest.mark.parametrize("command", [5, None, [1], {"cmd": 5}, {"cmd": ["a"]}, {}])
async def test_nonsense_from_the_screen_is_ignored(tmp_path, command):
    await HeadUnit(sim_config(tmp_path)).handle_command(command)


async def test_music_comes_back_after_the_player_crashes():
    class Player(SimPlayer):
        starts, broken = 0, False

        async def start(self):
            self.starts, self.broken = self.starts + 1, False

        async def position(self):
            if self.broken:
                raise BrokenPipeError("mpv died")
            return await super().position()

    store, player = StateStore(), Player()
    music = MusicService(MusicConfig(), store, player, demo_library())
    task = asyncio.create_task(music.run())
    await music.ready.wait()
    await music.play(2)
    player.broken, player.path = True, None
    assert await wait_until(lambda: player.starts == 2 and player.path == music.tracks[2].path)
    assert not player.paused                            # the same song carries on
    task.cancel()


async def test_no_music_player_at_all_still_leaves_the_other_inputs():
    class Missing(SimPlayer):
        async def start(self):
            raise FileNotFoundError("mpv")

    music = MusicService(MusicConfig(), StateStore(), Missing(), demo_library())
    task = asyncio.create_task(music.run())
    await asyncio.wait_for(music.ready.wait(), 2)       # start-up volume and Bluetooth wait for this
    assert not task.done()
    task.cancel()


async def test_camera_picture_comes_back_after_the_grabber_drops_out(tmp_path):
    unit = HeadUnit(sim_config(tmp_path))
    tries = []

    class Grabber:
        async def frames(self):
            tries.append(1)
            if len(tries) == 2:
                raise FileNotFoundError("/dev/video0")
            yield b"\xff\xd8picture%d\xff\xd9" % len(tries)   # one picture, then the USB stick drops out

    unit.camera_source = Grabber()
    async with TestClient(TestServer(server.build_app(unit))) as client:
        async with client.get("/camera.mjpg") as response:
            got = b""
            while b"picture3" not in got:
                got += await asyncio.wait_for(response.content.read(100), 5)


async def test_obd_comes_back_after_one_can_read_error(tmp_path):
    ecu = SimulatedEcu(World(), "stress-deaf")
    ecu.start()
    store = StateStore()
    obd = ObdService(ObdConfig(interface="virtual", channel="stress-deaf", vin_lookup=False, timeout=0.05,
                               poll_interval=0.02, vin_file=str(tmp_path / "vin.json")), store)
    task = asyncio.create_task(obd.run())
    assert await wait_until(lambda: store.value("car", "online"))

    bus, working, errors = obd._bus, obd._bus.recv, []

    def one_error(*args, **kwargs):
        # Between two questions: the error used to be thrown away with the old messages
        if not errors and not obd.client._lock.locked():
            errors.append(1)
            raise can.CanOperationError("Network is down")
        return working(*args, **kwargs)

    bus.recv = one_error                                # python-can's reader thread stops for good
    assert await wait_until(lambda: store.value("car", "online") is False)
    assert await wait_until(lambda: store.value("car", "online"), 20)
    task.cancel()
    ecu.stop()


# -------------------------------------------------------- things that hang
async def test_a_pico_that_stops_listening_cannot_freeze_the_program():
    _far_end, near_end = pty.openpty()                  # a serial port nobody reads from
    tty.setraw(near_end)
    link = SerialTransport(os.ttyname(near_end))
    worst = await asyncio.to_thread(_longest_write, link)
    link.close()
    assert worst < 0.5


def _longest_write(link) -> float:
    """Fill the port right up and time the slowest single write."""
    result = [99.0]

    def fill():
        longest = 0.0
        for _ in range(2000):
            start = time.monotonic()
            try:
                link.write("HB" + "x" * 60)
            except OSError:
                result[0] = max(longest, time.monotonic() - start)
                return
            longest = max(longest, time.monotonic() - start)

    thread = threading.Thread(target=fill, daemon=True)
    thread.start()
    thread.join(5)
    return result[0]


async def test_a_nas_that_hangs_uses_only_one_thread(tmp_path, monkeypatch):
    monkeypatch.setattr(nas, "STEP_TIMEOUT", 0.05)
    monkeypatch.setattr(nas, "RETRY_EVERY", 0.05)
    outbox, sent, release, stuck = tmp_path / "outbox", tmp_path / "sent", threading.Event(), []
    outbox.mkdir()
    (outbox / "drive-1.txt").write_text("x")

    class HungNas:
        def __init__(self, *_args): pass
        def connect(self): stuck.append(1); release.wait()
        def close(self): pass

    uploader = nas.NasUploader(StateStore(), tmp_path / "nas.json", outbox, sent, HungNas)
    uploader.values.update(enabled=True, server="a", share="b")
    task = asyncio.create_task(uploader.run())
    await asyncio.sleep(1.0)
    assert len(stuck) == 1
    release.set()
    task.cancel()


async def test_a_slow_command_does_not_hold_up_the_other_buttons(tmp_path):
    unit = HeadUnit(sim_config(tmp_path))
    unit.store.update("ui", view="music")
    done, slow = [], asyncio.Event()

    async def handle(cmd):
        if cmd["cmd"] == "nas.test":
            await slow.wait()                           # a NAS that isn't answering
        done.append(cmd["cmd"])

    unit.handle_command = handle
    async with TestClient(TestServer(server.build_app(unit))) as client:
        ws = await client.ws_connect("/ws")
        for name in ("nas.test", "nas.save", "ui.ping", "music.next", "music.prev"):
            await ws.send_json({"cmd": name})
        assert await wait_until(lambda: len(done) == 3, 2)
        assert [n for n in done if n.startswith("music")] == ["music.next", "music.prev"]   # still in order
        slow.set()
        assert await wait_until(lambda: done[-2:] == ["nas.test", "nas.save"], 2)


# ------------------------------------------------------- races and clocks
async def test_carplay_never_ends_up_over_the_camera(tmp_path):
    unit = HeadUnit(sim_config(tmp_path))
    await unit.start()
    unit.world.loop_drive_cycle = False
    on_top = []

    async def slow_window(action):                      # wlrctl takes a moment on a busy Pi
        await asyncio.sleep(0.2)
        on_top.append(action)

    unit.carplay._window = slow_window
    try:
        unit.store.update("ui", view="music")
        await asyncio.sleep(0.5)
        unit.store.update("ui", view="carplay")         # CarPlay starts to open...
        await asyncio.sleep(0.05)
        unit.store.update("camera", active=True, reason="manual")   # ...and the camera comes on
        await asyncio.sleep(0.8)
        assert on_top[-1] == "minimize"
        assert unit.store.value("carplay", "visible") is False
    finally:
        await unit.stop()


async def test_a_change_during_a_slow_update_still_reaches_the_screen(tmp_path, monkeypatch):
    unit = HeadUnit(sim_config(tmp_path))
    unit.store.update("ui", view="music")
    send, first = web.WebSocketResponse.send_str, [True]

    async def slow_first_send(self, text):
        if first.pop() if first else False:
            await asyncio.sleep(0.2)
        await send(self, text)

    monkeypatch.setattr(web.WebSocketResponse, "send_str", slow_first_send)
    async with TestClient(TestServer(server.build_app(unit))) as client:
        ws = await client.ws_connect("/ws")
        await asyncio.sleep(0.1)
        unit.store.update("camera", active=True)        # reverse, while the last update is still going out
        while not (await ws.receive_json(timeout=2)).get("camera", {}).get("active"):
            pass


async def test_big_music_library_is_sent_once_not_ten_times_a_second(tmp_path):
    unit = HeadUnit(sim_config(tmp_path))
    songs = [Track(f"/media/{i}.mp3", f"Song {i}").to_dict() for i in range(5000)]
    unit.store.update("music", library=songs, position=0.0)
    async with TestClient(TestServer(server.build_app(unit))) as client:
        ws = await client.ws_connect("/ws", max_msg_size=0)
        assert len((await ws.receive_json(timeout=2))["music"]["library"]) == 5000
        unit.store.update("music", position=1.0)
        update = (await ws.receive_json(timeout=2))["music"]
        assert update["position"] == 1.0 and "library" not in update
        unit.store.update("music", library=songs[:3])   # stick pulled out: the new list is sent
        assert len((await ws.receive_json(timeout=2))["music"]["library"]) == 3


def test_overheat_warning_survives_the_clock_being_corrected():
    # GPS or Wi-Fi can move the Pi's clock by months, in either direction
    store, wall, timer = StateStore(), [1_000_000.0], [50.0]
    watcher = AlertWatcher(store, clock=lambda: wall[0], timer=lambda: timer[0])
    store.update("car", online=True, coolant_f=250, rpm=900)
    watcher.check()
    wall[0] += 86_400                                   # forward: one odd reading must not alarm
    watcher.check()
    assert store.value("alerts", "active") == []
    wall[0] -= 200_000                                  # back: a real overheat must still alarm
    timer[0] += 5
    watcher.check()
    assert store.value("alerts", "active")[0]["id"] == "overheat"


async def test_volume_stops_climbing_when_the_pico_is_unplugged(tmp_path):
    (tmp_path / "wheel.json").write_text(json.dumps(
        {"idle": {"1": 4000}, "buttons": [{"wire": 1, "reading": 1000, "action": "volume_up"}]}))
    unit = HeadUnit(sim_config(tmp_path))
    await unit.start()
    try:
        await asyncio.sleep(0.4)
        await unit.music.set_volume(10)
        unit.sim_pico.wheel(1, 1000)                    # Volume + pressed...
        await asyncio.sleep(0.2)
        unit.climate._mark_link(False)                  # ...and the cable comes out before it's let go
        await asyncio.sleep(1.5)
        assert unit.store.value("music", "volume") <= 18
    finally:
        await unit.stop()
