"""
Puts all the pieces together.

`HeadUnit` creates every service (OBD, climate, camera, music, power,
CarPlay), in simulation mode also the pretend car, and starts them all as
background tasks. It also owns the "which screen is showing" logic and the
list of commands the touchscreen is allowed to send.

    touchscreen  --(websocket command)-->  HeadUnit.handle_command()
                                               |
                         calls the right service (climate.set, music.next...)
                                               |
    services  --write-->  StateStore  --(websocket push)-->  touchscreen
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from pathlib import Path

from .alerts import AlertWatcher
from .camera.service import CameraService, FfmpegCamera, TestPatternCamera
from .carplay.livi import CarPlayManager
from .climate.service import ClimateService
from .config import Config
from .datalog.logger import DriveLogger
from .datalog.nas import NasUploader
from .fuel.service import FuelService
from .music import library
from .music import usb
from .phone.service import PhoneService, SimPhone, TelephonyBackend
from .music.player import MpvPlayer, MusicService, SimPlayer, WpctlVolume
from .music.sources import AuxSource, BluetoothSource, RadioSource, SimAux, SimBluetooth, SimRadio
from .camera.steering import SteeringReader
from .canbus.listener import BroadcastListener
from .display.brightness import BrightnessService, SimBrightness, pick_backend
from .obd.service import ObdService
from .power.service import PowerService
from .report import DriveReport
from .resume import ResumeService
from .startup_image import StartupImage
from .state import StateStore
from .watchdog import Watchdog
from .wheel import WheelButtons
from .tpms import TpmsService
from .update.service import UpdateService
from .wifi.service import NmcliWifi, SimWifi, WifiService
from .gps.service import GpsService, SimGps
from .trailer.service import TrailerMonitor
from .settings.equalizer import PipeWireEqualizer, SimEqualizer
from .settings.service import SettingsService

log = logging.getLogger(__name__)

VIEWS = ("carplay", "music", "camera", "car", "fuel", "system",
         "climate",   # climate = big dial screen, only used with the climate add-on on
         "trailer")   # trailer light check, only offered when the hitch inputs are fitted


MAX_WAITING_TAPS = 30        # taps of one kind that may queue up behind a slow one


class HeadUnit:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.store = StateStore()
        self.tasks: list[asyncio.Task] = []
        self._jobs: set[asyncio.Task] = set()     # screen commands running in the background
        self._waiting: dict[str, deque] = {}      # taps not done yet, by kind ("music", "nas"...)
        self._carplay_lock = asyncio.Lock()   # one CarPlay show/hide at a time
        self.world = None   # the pretend car, only in simulation mode
        self.sim_ecu = None
        self.sim_pico = None
        self.replay = None      # (recording, clock) when replaying a recorded drive
        self.recorder = None    # records this drive (in the car)

    # ================================================================ setup
    async def start(self) -> None:
        c = self.config
        if c.simulate:
            self._start_simulator()

        self.obd = ObdService(c.obd, self.store)
        # Listens for the steering angle on the same CAN bus (camera guide lines)
        self.steering = SteeringReader(self.store, c.obd.interface, c.obd.channel)
        # Listens (never sends) for the car's own broadcasts: gear, speed,
        # doors, lights, blinkers... decoded with opendbc's Toyota bit map
        self.broadcast = BroadcastListener(self.store, c.obd.interface, c.obd.channel)
        self.fuel = FuelService(c.fuel, self.store)
        self.climate = ClimateService(c.climate, self.store, self._open_climate_transport)
        if c.record.enabled and not c.simulate:
            # Record this drive for desk replays (hamish/replay.py)
            from .replay import Recorder

            self.recorder = Recorder(c.record.folder, c.record.keep, c.record.all_can)
            try:
                self.recorder.open()
                self.recorder.listen_to_can(c.obd.interface, c.obd.channel)
                self.climate.on_raw_line = self.recorder.pico_line
            except OSError as exc:
                log.warning("Can't record this drive: %s", exc)
                self.recorder = None
        self.camera = CameraService(c.camera, self.store)
        self.camera_source = TestPatternCamera(c.camera) if c.simulate else FfmpegCamera(c.camera)
        self.carplay = CarPlayManager(c.carplay, self.store, simulate=c.simulate)

        # Music: the local library plus the other inputs (Bluetooth, AUX, optional radio)
        radio_path = Path(c.settings.path).parent / "radio.json"
        media = c.settings.media_root
        if c.simulate:
            player, volume = SimPlayer(), None
            inputs = [SimBluetooth(self.store), SimAux(self.store)]
            if c.music.radio_enabled:
                inputs.append(SimRadio(self.store, radio_path))

            def scanner(drives):
                # demo songs + made-up songs for each pretend USB stick (sim.usb)
                return [t for d in drives for t in library.sim_usb_tracks(d.name)] + library.demo_library()
        else:
            player, volume = MpvPlayer(c.music.mpv_socket, c.music.loudness), WpctlVolume()
            inputs = [BluetoothSource(self.store), AuxSource(self.store, c.music.aux_capture)]
            if c.music.radio_enabled:
                inputs.append(RadioSource(self.store, radio_path))

            def scanner(drives):
                return library.scan(c.music.folders, drives)
        # The first scan happens straight away in the music loop (USB check)
        # Hands-free calls over Bluetooth (works without CarPlay)
        self.phone = PhoneService(self.store, SimPhone(self.store) if c.simulate else TelephonyBackend())
        self.music = MusicService(c.music, self.store, player, [], sources={s.name: s for s in inputs},
                                  volume=volume, scanner=scanner, list_drives=lambda: usb.list_drives(media))
        if c.simulate:
            # Each simulator run starts with the pretend USB stick pulled out
            (Path(media) / "HAMISH_USB" / ".hamish-sim-drive").unlink(missing_ok=True)

        self.settings = SettingsService(self.store, c.settings.path,
                                        SimEqualizer() if c.simulate else PipeWireEqualizer())
        # Screen brightness: Day / Night / dash dimmer (needs settings + io)
        self.brightness = BrightnessService(self.store, SimBrightness() if c.simulate else pick_backend(c.display.backlight))
        # Steering-wheel buttons, learned on Settings > Wheel (hamish/wheel.py)
        self.wheel = WheelButtons(self.store, Path(c.settings.path).parent / "wheel.json",
                                  self._wheel_action, moving=self.settings.moving)
        self.climate.on_wheel = self.wheel.reading
        self.climate.on_link_lost = self.wheel.link_lost
        # The startup picture is kept next to settings.json
        self.startup_image = StartupImage(self.store, Path(c.settings.path).parent, c.settings.media_root)
        self.update = UpdateService(c.update, self.store, simulate=c.simulate)
        self.report = DriveReport(self.store)
        # Trailer light check: is power reaching the trailer plug? (hitch inputs, schematic rev F)
        self.trailer = TrailerMonitor(self.store, fitted=c.trailer.enabled)
        # Live warnings while driving (overheating, charging, new codes, low fuel, trailer lights)
        self.alerts = AlertWatcher(self.store)
        self.drivelog = DriveLogger(self.store, c.datalog.folder, keep=c.datalog.keep_sent)
        self.nas = NasUploader(self.store, c.datalog.nas_settings, self.drivelog.outbox, self.drivelog.sent)
        # USB GPS: the right time (the Pi has no clock battery), position, and
        # the route in each drive file. The simulator's pretend GPS never
        # touches the clock.
        if c.simulate:
            self.gps = GpsService(c.gps, self.store, open_source=lambda: (SimGps(self.world), "pretend GPS"),
                                  manage_clock=False)
        else:
            self.gps = GpsService(c.gps, self.store, on_clock_set=self.drivelog.retime)
        # Wi-Fi setup from the screen (Settings > Data): NetworkManager on the Pi
        self.wifi = WifiService(self.store, SimWifi() if c.simulate else NmcliWifi())
        self.power = PowerService(c.power, self.store, before_poweroff=self._before_poweroff, simulate=c.simulate,
                                  on_key_off=self._key_off, on_key_on=self._key_on,
                                  keep_alive=self.climate.send_hold)

        # Open on the screen from the last drive. The very first time: CarPlay
        # if it's available, otherwise the music screen.
        self.resume = ResumeService(self.store, c.settings.resume_path, self.music, self.settings)
        self.watchdog = Watchdog(simulate=c.simulate)
        self.tpms = TpmsService(c.tpms, self.store)   # tire pressures (second radio stick)   # systemd + touchscreen freeze checks
        first_time = "carplay" if self.store.value("carplay", "available") else "music"
        self.store.update("ui", view=self.resume.start_view(first_time), simulate=c.simulate)
        self.store.subscribe(self._on_change)

        for service in (
            self.obd.run, self.steering.run, self.broadcast.run, self.phone.run, self.brightness.run,
            self.climate.run, self.climate.heartbeat, self.climate.auto_loop, self.music.run,
            self.carplay.run, self.update.run, self.resume.run, self.fuel.run, self.report.run,
            self.alerts.run, self.drivelog.run, self.nas.run, self.wifi.run, self.gps.run,
            self.trailer.run, self.watchdog.run, self.tpms.run,
        ):
            self.tasks.append(asyncio.create_task(self._keep_running(service)))

    async def _keep_running(self, service) -> None:
        """Run one background service. If it crashes on something nobody
        expected, log it and start it again: without this it would stay dead,
        silently, until the next drive. (Returning normally means it has
        nothing to do, e.g. it's switched off in the settings.)"""
        wait = 1.0
        while True:
            started = time.monotonic()
            try:
                return await service()
            except Exception:
                log.exception("%s crashed; starting it again", getattr(service, "__qualname__", service))
            # Wait longer each time it crashes straight away, up to 30 s
            wait = 1.0 if time.monotonic() - started > 60 else min(30.0, wait * 2)
            await asyncio.sleep(wait / 2)

    def _start_simulator(self) -> None:
        """Create the pretend car, its engine computer and its climate board."""
        from .sim.ecu import SimulatedEcu
        from .sim.world import World

        self.world = World()
        self.world.towing = bool(self.store.value("settings", "towing"))   # saved Towing mode
        if self.config.replay:
            # Replaying a real drive: the recording plays the car's part on
            # the CAN bus instead of the pretend engine computer
            from .replay import ReplayClock, ReplayEcu, load_recording

            recording = load_recording(self.config.replay)
            clock = ReplayClock(self.config.replay_speed)
            self.replay = (recording, clock)
            self.world.loop_drive_cycle = False
            self.sim_ecu = ReplayEcu(recording, clock, channel=self.config.obd.channel)
            log.info("Replaying %s (%.0f s of driving) at %gx", self.config.replay, recording.length,
                     self.config.replay_speed)
        else:
            self.sim_ecu = SimulatedEcu(self.world, channel=self.config.obd.channel)
        self.sim_ecu.start()
        self.tasks.append(asyncio.create_task(self._step_world()))

    async def _step_world(self) -> None:
        while True:
            self.world.step(0.1)
            await asyncio.sleep(0.1)

    def _open_climate_transport(self):
        if self.replay:
            from .replay import ReplayPico

            return ReplayPico(*self.replay)
        if self.config.simulate:
            from .sim.pico import SimulatedPico

            self.sim_pico = SimulatedPico(self.world)
            return self.sim_pico
        from .climate.transport import SerialTransport

        return SerialTransport(self.config.climate.port, self.config.climate.baud)

    def _key_off(self) -> None:
        """Key just went off: show the drive report and pause the music.

        The amp is already off, so music would only play to nobody and lose
        your place. Remember what was playing FIRST, so the next drive picks
        it up, then pause."""
        report = self.report.build()
        self.alerts.clear()
        # Save the drive as a text file and send it to the NAS if it's in reach
        # (it usually is in the driveway). The report stays on screen meanwhile.
        try:
            self.drivelog.finish(report)
        except OSError as exc:
            log.warning("Could not save the drive file: %s", exc)
        self.nas.kick()
        self._was_playing = bool(self.store.value("music", "playing"))
        self.resume.final_save()
        self.fuel.save()
        asyncio.get_running_loop().create_task(self.music.go_quiet())

    def _key_on(self) -> None:
        """Key came back on before the shutdown: carry on, as a new drive
        (the last one is already saved, e.g. after a stop for fuel)."""
        self.resume.unfreeze()
        self.report.reset()
        self.alerts.reset()
        self.trailer.new_drive()
        self.drivelog.begin()
        self.fuel.new_drive()
        asyncio.get_running_loop().create_task(self.music.wake_up(getattr(self, "_was_playing", False)))

    async def _wheel_action(self, action: str) -> None:
        """Carry out what a steering-wheel button was set to do."""
        volume = int(self.store.value("music", "volume") or 0)
        if action == "volume_up":
            await self.music.set_volume(volume + 4)
        elif action == "volume_down":
            await self.music.set_volume(volume - 4)
        elif action == "mute":
            if volume > 0:
                self._volume_before_mute = volume
                await self.music.set_volume(0)
            else:
                await self.music.set_volume(getattr(self, "_volume_before_mute", 30))
        elif action == "next":
            await self.music.next()
        elif action == "prev":
            await self.music.previous()
        elif action == "play_pause":
            await self.music.toggle()
        elif action == "answer_hangup":
            calls = self.store.value("phone", "calls") or []
            if any(c.get("state") in ("incoming", "waiting") for c in calls):
                await self.phone.answer()
            elif calls:
                await self.phone.hangup()
        elif action == "source":
            # Step through the music inputs in the order the screen lists them
            names = [n for n, _ in self.store.value("music", "sources") or []]
            current = self.store.value("music", "source")
            if names:
                nxt = names[(names.index(current) + 1) % len(names)] if current in names else names[0]
                await self.music.set_source(nxt)

    def _before_poweroff(self) -> None:
        # Save the last numbers and tell the Pico we're going down
        self.resume.final_save()       # no-op if already saved at key-off
        self.fuel.save()
        asyncio.get_running_loop().create_task(self.music.go_quiet())
        self.climate.send_shutdown()
        if self.recorder:
            self.recorder.close()      # finish the drive recording properly

    async def stop(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.sim_ecu:
            self.sim_ecu.stop()
        if self.recorder:
            self.recorder.close()

    # ======================================================= screen logic
    def _in_background(self, job) -> None:
        """Run a slow command (a Wi-Fi scan or join) alongside everything
        else, so the screen's other buttons keep working while it runs."""
        task = asyncio.get_running_loop().create_task(job)
        self._jobs.add(task)                       # keep it alive until it's done
        task.add_done_callback(self._jobs.discard)

    def _on_change(self, section: str, data: dict) -> None:
        """Keep the CarPlay window in step with what should be on screen."""
        if section in ("ui", "camera", "power", "phone", "alerts", "carplay"):
            asyncio.get_running_loop().create_task(self._sync_carplay_window())
        if section == "settings" and self.world is not None:
            # Simulator: Towing mode on = the pretend car pulls a pretend trailer
            self.world.towing = bool(self.store.value("settings", "towing"))
        if section == "phone":
            self._phone_and_music()

    def _phone_and_music(self) -> None:
        """Quiet the music while a hands-free call is on, and carry on after.
        (Bluetooth music needs nothing: the phone pauses it itself.)"""
        in_call = bool(self.store.value("phone", "calls"))
        if in_call == getattr(self, "_in_call", False):
            return
        self._in_call = in_call
        loop = asyncio.get_running_loop()
        if in_call:
            source = self.store.value("music", "source")
            self._music_before_call = source != "bluetooth" and (
                source != "local" or bool(self.store.value("music", "playing")))
            if self._music_before_call:
                loop.create_task(self.music.go_quiet())
        elif getattr(self, "_music_before_call", False):
            self._music_before_call = False
            loop.create_task(self.music.wake_up(True))

    def visible_view(self) -> str:
        """The camera always wins while it's active (reversing)."""
        if self.store.value("camera", "active"):
            return "camera"
        return self.store.value("ui", "view", "music")

    async def _sync_carplay_window(self) -> None:
        # Hide CarPlay during the key-off countdown so the message is visible
        # ...and during a Bluetooth call, so the call screen (on the web page) shows
        # ...and while a red warning waits to be acknowledged
        #
        # Moving the window takes a moment. One at a time, and look again after
        # each: if reverse came on while CarPlay was still opening, it must be
        # hidden again, not left covering the camera.
        async with self._carplay_lock:
            while (want := self._carplay_wanted()) != self.store.value("carplay", "visible"):
                await (self.carplay.show() if want else self.carplay.hide())
            # Then full screen or not (only while it's showing). Looked at
            # again after each change, for the same reason as above.
            while (full := self._carplay_full_wanted()) != bool(self.store.value("carplay", "full")):
                await self.carplay.set_full(full)
                if not self._carplay_wanted():
                    break

    def _carplay_full_wanted(self) -> bool:
        """Full-screen CarPlay (Trae, 23 Dec 2026): on by default whenever the
        phone is connected and CarPlay is showing; drops back to the normal
        box (status panel + bar visible) while a warning hasn't been seen yet,
        so the message shows; stays small after the driver taps "exit full
        screen" until they tap full screen again or the phone reconnects."""
        if not self.store.value("carplay", "visible") or not self.store.value("carplay", "connected"):
            return False
        if self.store.value("carplay", "user_small"):
            return False
        alerts = self.store.value("alerts", "active") or []
        return not any(not a.get("acked") for a in alerts)

    def _carplay_wanted(self) -> bool:
        """Should the CarPlay window be on top right now?"""
        return (self.visible_view() == "carplay" and self.store.value("power", "state") == "on"
                and not self.store.value("phone", "calls") and not self.alerts.danger_showing())

    # =================================================== touchscreen commands
    def take_command(self, cmd) -> None:
        """A tap arrived from the screen: get it done without holding up the
        next one. Some take a while ("Test connection" to a NAS that isn't
        there: up to 2 minutes). Taps of the same kind (the part before the
        dot, "music.next") are done in order; different kinds side by side."""
        kind = str(cmd.get("cmd")).split(".")[0] if isinstance(cmd, dict) else ""
        waiting = self._waiting.setdefault(kind, deque())
        if len(waiting) >= MAX_WAITING_TAPS:
            log.warning("Too many %s commands waiting; ignored one", kind)
            return
        waiting.append(cmd)
        if len(waiting) == 1:              # nothing of this kind was running
            self._in_background(self._work_through(kind, waiting))

    async def _work_through(self, kind: str, waiting: deque) -> None:
        """Do the waiting taps of one kind, oldest first, until none are left."""
        while waiting:
            await self.handle_command(waiting[0])
            waiting.popleft()
        del self._waiting[kind]

    async def handle_command(self, cmd: dict) -> None:
        """
        Carry out one command from the touchscreen.
        Every command is a small JSON object, e.g. {"cmd": "climate.set", "name": "fan", "value": 4}.
        Unknown or bad commands are logged and ignored, never crash the program.
        """
        if not isinstance(cmd, dict) or not isinstance(cmd.get("cmd"), str):
            log.warning("Not a command: %s", cmd)
            return
        name = cmd["cmd"]
        try:
            if name == "ui.ping":
                self.watchdog.screen_ping()   # the page is alive (crash watchdog)
            elif name == "view.set" and cmd.get("view") in VIEWS:
                if cmd["view"] == "climate" and not self.config.climate.enabled:
                    # Climate is set aside (Trae, 18 Dec 2026: hidden until it's
                    # built into the car), so its dial screen never opens
                    log.info("Ignored: the climate screen is off in the settings")
                    return
                if cmd["view"] == "camera":
                    self.camera.set_manual(True)
                elif self.store.value("camera", "reason") == "manual":
                    self.camera.set_manual(False)
                self.store.update("ui", view=cmd["view"])
            elif name == "climate.set":
                self.climate.set(cmd["name"], cmd["value"])
            elif name == "climate.auto":
                self.climate.set_auto(bool(cmd["on"]))
            elif name == "climate.setpoint":
                self.climate.set_setpoint(cmd["value"])
            elif name == "climate.defrost":
                self.climate.toggle_defrost()
            elif name == "music.play":
                await self.music.play(cmd.get("index"))
            elif name == "music.toggle":
                await self.music.toggle()
            elif name == "music.next":
                await self.music.next()
            elif name == "music.prev":
                await self.music.previous()
            elif name == "phone.dial":
                await self.phone.dial(cmd["number"])
            elif name == "phone.answer":
                await self.phone.answer()
            elif name == "phone.hangup":
                await self.phone.hangup()
            elif name == "phone.mute":
                await self.phone.toggle_mute()
            elif name == "phone.key":
                await self.phone.keypad(str(cmd["key"]))
            elif name == "phone.sync":
                await self.phone.sync()
            elif name == "music.source":
                await self.music.set_source(cmd["name"])
            elif name == "bt.pair":
                await self.music.sources["bluetooth"].pair()
            elif name == "radio.step":
                await self.music.sources["radio"].step(int(cmd["dir"]))
            elif name == "radio.tune":
                await self.music.sources["radio"].tune(float(cmd["freq"]))
            elif name == "radio.preset":
                self.music.sources["radio"].toggle_preset()
            elif name == "music.volume":
                await self.music.set_volume(cmd["value"])
            elif name == "alerts.ack":
                self.alerts.acknowledge(str(cmd.get("id", "")))
            elif name == "tpms.relearn":
                self.tpms.relearn()
            elif name == "wheel.learn":
                self.wheel.start_learning()
            elif name == "wheel.assign":
                self.wheel.assign(str(cmd["action"]))
            elif name == "wheel.forget":
                self.wheel.forget(int(cmd["index"]))
            elif name == "wheel.done":
                self.wheel.stop_learning()
            elif name == "settings.set":
                self.settings.change(cmd["key"], cmd["value"])
            elif name == "settings.save_theme":
                self.settings.save_theme(cmd["colors"], cmd.get("id"), cmd.get("slot", "day"))
            elif name == "settings.delete_theme":
                self.settings.delete_theme(cmd["id"])
            elif name == "startup.load_image":
                if self.settings.moving():   # same driving lock as the other settings
                    self.store.update("settings", message="Settings are locked while driving")
                else:
                    await asyncio.to_thread(self.startup_image.load_from_usb)
            elif name == "settings.reset_layout":
                self.settings.reset_layout()
            elif name == "ui.main_rect":
                # The screen reports where its main area is, for the CarPlay window
                full = (cmd["fx"], cmd["fy"], cmd["fw"], cmd["fh"]) if "fw" in cmd else None
                await self.carplay.set_main_rect(cmd["x"], cmd["y"], cmd["w"], cmd["h"], full)
            elif name == "carplay.full":
                # The "exit full screen" / "full screen" button
                self.store.update("carplay", user_small=not cmd.get("on", True))
            elif name == "update.check":
                await self.update.check()
            elif name == "update.install":
                await self.update.install()
            elif name == "update.rollback":
                await self.update.roll_back()
            elif name == "power.keep":
                self.power.keep_showing()
            elif name == "power.shutdown_now":
                self.power.shut_down_now()
            elif name == "nas.save":
                # Typing in server names isn't something to do on the move
                if self.settings.moving():
                    self.store.update("nas", message="Settings are locked while driving")
                else:
                    self.nas.change(cmd["values"])
            elif name == "nas.test":
                await self.nas.test()
            elif name == "nas.upload":
                await self.nas.upload_now()
            elif name == "wifi.scan":
                self._in_background(self.wifi.scan())
            elif name in ("wifi.connect", "wifi.forget"):
                # Typing a Wi-Fi password isn't something to do on the move
                if self.settings.moving():
                    self.store.update("wifi", message="Wi-Fi changes are locked while driving")
                elif name == "wifi.connect":
                    self._in_background(self.wifi.connect(str(cmd.get("ssid", "")), str(cmd.get("password", ""))))
                else:
                    self._in_background(self.wifi.forget(str(cmd.get("ssid", ""))))
            elif name == "fuel.reset_trip":
                self.fuel.reset_trip()
            elif name == "trailer.check_reset":
                self.trailer.reset_check()      # the light check's "Start again"
            elif name == "codes.read":
                await self.obd.refresh_codes()
            elif name == "codes.clear":
                await self.obd.clear_codes()
            elif name.startswith("sim.") and self.world is not None:
                self._sim_command(name, cmd)
            else:
                log.warning("Unknown command: %s", cmd)
        except (KeyError, ValueError, TypeError) as exc:
            log.warning("Bad command %s: %s", cmd, exc)
        except Exception:
            # e.g. the music player or the phone link is down. An error here
            # would close the screen's connection, so note it and carry on.
            log.exception("Command %s failed", name)

    def _sim_command(self, name: str, cmd: dict | None = None) -> None:
        """Buttons on the simulator's dev bar, to test things a car would do."""
        w = self.world
        if name == "sim.reverse":
            w.loop_drive_cycle = False
            self.store.update("ui", sim_drive="manual")
            w.gear = "P" if w.gear == "R" else "R"
            w.speed_mph = 2.0 if w.gear == "R" else 0.0
        elif name == "sim.key":
            w.acc_on = not w.acc_on
        elif name == "sim.usb":
            # Plug in / pull out a pretend USB stick with a few songs on it
            drive = Path(self.config.settings.media_root) / "HAMISH_USB"
            marker = drive / ".hamish-sim-drive"
            if marker.exists():
                marker.unlink()
            else:
                drive.mkdir(parents=True, exist_ok=True)
                marker.touch()
        elif name == "sim.call":
            # A pretend incoming call. Pairs the pretend phone first if needed.
            if not self.store.value("bluetooth", "device"):
                self.store.update("bluetooth", device="Trae's iPhone (pretend)")
            self.phone.backend.ring()
        elif name == "sim.steer":
            # Turn the pretend steering wheel: left / right by 90 degrees, or centre
            step = {"left": 90, "right": -90}.get((cmd or {}).get("dir"), None)
            w.steer_deg = 0.0 if step is None else max(-540.0, min(540.0, w.steer_deg + step))
        elif name == "sim.dimmer":
            # Roll the pretend dash dimmer wheel down a step (wraps back to full)
            w.dash_dim = 100 if w.dash_dim <= 10 else w.dash_dim - 30
        elif name == "sim.lights":
            w.headlights = not w.headlights
        elif name == "sim.carplay":
            # Pretend an iPhone's CarPlay connected / disconnected. A fresh
            # connection starts in full screen again (forgets "exit full screen").
            on = not self.store.value("carplay", "connected")
            self.store.update("carplay", connected=on, user_small=False)
        elif name == "sim.signal":
            # Turn signal stalk: left / right (the same again cancels it)
            side = (cmd or {}).get("dir")
            w.blinker = "none" if side == w.blinker or side not in ("left", "right") else side
            self.store.update("ui", sim_signal=w.blinker)
        elif name == "sim.hazard":
            w.hazard = not w.hazard
            self.store.update("ui", sim_hazard=w.hazard)
        elif name == "sim.brake":
            w.brake_pedal = not w.brake_pedal      # hold the brake down (or let it go)
            self.store.update("ui", sim_brake=w.brake_pedal)
        elif name == "sim.trailer_fault":
            # Pretend the trailer plug's left wire has died (blown fuse, bad pin)
            w.trailer_fault = "" if w.trailer_fault else "left"
            self.store.update("ui", sim_trailer_fault=bool(w.trailer_fault))
        elif name == "sim.overheat":
            w.overheat = not w.overheat   # coolant creeps up to 250 F (or back to normal)
            self.store.update("ui", sim_overheat=w.overheat)
        elif name == "sim.wheel" and self.sim_pico:
            # Pretend a steering-wheel button wire settled at this reading. The
            # sim bar's "Wheel btn" sends none: step through 6 pretend buttons.
            if "reading" not in cmd:
                self._sim_wheel = (getattr(self, "_sim_wheel", -1) + 1) % 6
                cmd = {"wire": 1, "reading": (600, 1200, 1800, 2400, 3000, 3500)[self._sim_wheel]}
                self.sim_pico.wheel(1, cmd["reading"])
                self.sim_pico.wheel(1, 3990)   # ...and let go again
                return
            self.sim_pico.wheel(int(cmd["wire"]), int(cmd["reading"]))
        elif name == "sim.tire":
            # Let air out of a pretend tire (or pump it back up): low-tire warning
            if not self.tpms.ours:
                self.tpms.ours = ["sim-a", "sim-b", "sim-c", "sim-d"]
                for tire in self.tpms.ours:
                    self.tpms.heard({"id": tire, "psi": 35.0, "temp_c": 20})
            low = (self.store.value("tpms", "low") or [])
            self.tpms.heard({"id": "sim-b", "psi": 35.0 if low else 26.5, "temp_c": 20})
        elif name == "sim.defrost_button" and self.sim_pico:
            self.sim_pico.press_backup_defrost()
        elif name in ("sim.drive", "sim.drive_slow", "sim.drive_moderate", "sim.drive_fast", "sim.stop"):
            style = {"sim.drive": "loop", "sim.drive_slow": "slow", "sim.drive_moderate": "moderate",
                     "sim.drive_fast": "fast", "sim.stop": "stop"}[name]
            w.set_style(style)
            self.store.update("ui", sim_drive=style)   # lights up the matching simulator button
