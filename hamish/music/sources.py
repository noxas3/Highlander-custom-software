"""
Music inputs other than the local library (Trae: "aux, bluetooth, optional
radio, local music"). Only one input plays at a time; MusicService switches
between them.

  * Bluetooth: the Pi acts as a Bluetooth speaker (A2DP sink). A phone
    pairs with "Hamish", plays to it, and the screen shows the song and
    has play/pause/skip buttons that control the phone. Uses BlueZ (the
    Linux Bluetooth stack) through `bluetoothctl`, and `playerctl` to read
    the song and send the buttons (BlueZ's `mpris-proxy` makes the phone
    look like a normal media player to playerctl).
    Note: wireless CarPlay uses the Carlinkit dongle's own Bluetooth, so
    this doesn't get in its way.
  * AUX: a cheap USB sound card with a line-in jack. While AUX is on,
    `pw-loopback` sends whatever comes in straight to the speakers.
  * Radio (optional): an RTL-SDR USB tuner stick. `rtl_fm` tunes and
    decodes FM, `aplay` plays it. Switched on in config ([music]
    radio_enabled = true) only once the stick is fitted.

Each input has a real version (runs those programs) and a Sim version for
the desk simulator and tests. They all publish their state to their own
section of the state store ("bluetooth", "aux", "radio") for the screen.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import signal
import time
from pathlib import Path

from ..state import StateStore

log = logging.getLogger(__name__)

PAIRING_SECONDS = 120          # how long "Pair a phone" keeps the Pi visible
BT_NAME = "Hamish"             # what phones see in their Bluetooth list

# US FM band. Stations are on odd tenths (88.1, 88.3 ... 107.9).
FM_MIN, FM_MAX, FM_STEP = 87.9, 107.9, 0.2
MAX_PRESETS = 6


async def _run(*args: str, timeout: float = 5.0) -> str:
    """Run a command and return what it printed ("" if it failed)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        return out.decode(errors="replace")
    except (OSError, asyncio.TimeoutError) as exc:
        log.debug("%s failed: %s", args[0], exc)
        return ""


async def _stop_process(proc: asyncio.subprocess.Process | None) -> None:
    """Stop a background program (and anything it started) politely."""
    if proc is None or proc.returncode is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)    # the whole group: rtl_fm AND aplay
    except (ProcessLookupError, PermissionError):
        pass
    try:
        await asyncio.wait_for(proc.wait(), 2)
    except asyncio.TimeoutError:
        proc.kill()


class Source:
    """What every input can do. MusicService calls these."""
    name = ""
    label = ""

    def __init__(self, store: StateStore) -> None:
        self.store = store
        self.active = False

    async def activate(self) -> None:
        """This input was picked: start playing it."""
        self.active = True

    async def deactivate(self) -> None:
        """Another input was picked: go quiet."""
        self.active = False

    async def toggle(self) -> None: ...
    async def next(self) -> None: ...
    async def previous(self) -> None: ...

    async def run(self) -> None:
        """Background loop (e.g. reading the phone's song). Runs forever."""
        while True:
            await asyncio.sleep(3600)


# ============================================================ Bluetooth
class BluetoothSource(Source):
    name, label = "bluetooth", "Bluetooth"

    def __init__(self, store: StateStore) -> None:
        super().__init__(store)
        self._pair_until = 0.0
        store.update("bluetooth", device="", pairing=False, seconds_left=0,
                     title="", artist="", playing=False, position=0.0, duration=0.0)

    async def pair(self) -> None:
        """Make the Pi visible as "Hamish" for 2 minutes so a phone can pair.
        (An auto-accept agent from deploy/install.sh says yes to the phone.)"""
        await _run("bluetoothctl", "system-alias", BT_NAME)
        await _run("bluetoothctl", "pairable", "on")
        await _run("bluetoothctl", "discoverable-timeout", str(PAIRING_SECONDS))
        await _run("bluetoothctl", "discoverable", "on")
        self._pair_until = time.monotonic() + PAIRING_SECONDS

    async def _player(self) -> str | None:
        """The phone as playerctl sees it (anything that isn't a local app)."""
        for name in (await _run("playerctl", "--list-all")).split():
            if not name.startswith(("mpv", "chromium", "firefox")):
                return name
        return None

    async def _playerctl(self, command: str) -> None:
        player = await self._player()
        if player:
            await _run("playerctl", "--player", player, command)

    async def toggle(self) -> None:
        await self._playerctl("play-pause")

    async def next(self) -> None:
        await self._playerctl("next")

    async def previous(self) -> None:
        await self._playerctl("previous")

    async def deactivate(self) -> None:
        # Pause the phone so it doesn't keep playing into a muted input
        await self._playerctl("pause")
        await super().deactivate()

    async def run(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            left = max(0, round(self._pair_until - time.monotonic()))
            # "Device AA:BB:CC:DD:EE:FF Trae's iPhone" -> "Trae's iPhone"
            connected = (await _run("bluetoothctl", "devices", "Connected")).strip().splitlines()
            device = connected[0].split(" ", 2)[2] if connected and connected[0].count(" ") >= 2 else ""
            info = {"device": device, "pairing": left > 0, "seconds_left": left}
            if device and self.active:
                player = await self._player()
                if player:
                    fmt = "{{title}}\t{{artist}}\t{{status}}\t{{position}}\t{{mpris:length}}"
                    parts = (await _run("playerctl", "--player", player, "metadata", "--format", fmt)).rstrip("\n").split("\t")
                    if len(parts) == 5:
                        title, artist, status, pos, length = parts
                        info.update(title=title, artist=artist, playing=status == "Playing",
                                    position=round(int(pos or 0) / 1e6, 1), duration=round(int(length or 0) / 1e6, 1))
            self.store.update("bluetooth", **info)


class SimBluetooth(BluetoothSource):
    """Pretend phone: pairs 3 s after "Pair a phone" and plays made-up songs."""

    SONGS = [("Podcast: Road Trip Stories", "Episode 12", 1800), ("Blue Highway", "The Signals", 213),
             ("Paired Up", "Wireless", 187)]

    def __init__(self, store: StateStore) -> None:
        super().__init__(store)
        self.song, self.playing, self._started, self._offset = 0, False, 0.0, 0.0

    async def pair(self) -> None:
        self._pair_until = time.monotonic() + PAIRING_SECONDS

    def _pos(self) -> float:
        return self._offset + (time.monotonic() - self._started if self.playing else 0.0)

    async def toggle(self) -> None:
        self._offset, self._started, self.playing = self._pos(), time.monotonic(), not self.playing

    async def next(self) -> None:
        self.song, self._offset, self._started = (self.song + 1) % len(self.SONGS), 0.0, time.monotonic()

    async def previous(self) -> None:
        self.song, self._offset, self._started = (self.song - 1) % len(self.SONGS), 0.0, time.monotonic()

    async def activate(self) -> None:
        await super().activate()
        if self.store.value("bluetooth", "device"):
            self._started, self.playing = time.monotonic(), True

    async def deactivate(self) -> None:
        self._offset, self.playing = self._pos(), False
        self.store.update("bluetooth", playing=False)
        await Source.deactivate(self)

    async def run(self) -> None:
        while True:
            await asyncio.sleep(0.5)
            left = max(0, round(self._pair_until - time.monotonic()))
            device = self.store.value("bluetooth", "device")
            if not device and 0 < left <= PAIRING_SECONDS - 3:
                device, self._pair_until, left = "Trae's iPhone (pretend)", 0.0, 0   # paired!
                if self.active:
                    self._started, self.playing = time.monotonic(), True
            title, artist, length = self.SONGS[self.song]
            self.store.update("bluetooth", device=device, pairing=left > 0, seconds_left=left,
                              title=title if device else "", artist=artist if device else "",
                              playing=self.playing and bool(device), position=round(self._pos(), 1),
                              duration=length)


# ============================================================ AUX
class AuxSource(Source):
    """Line-in on a USB sound card, looped to the speakers while AUX is on."""
    name, label = "aux", "AUX"

    def __init__(self, store: StateStore, capture: str = "") -> None:
        super().__init__(store)
        self.capture = capture    # PipeWire input name; "" = the default input
        self._proc: asyncio.subprocess.Process | None = None
        store.update("aux", playing=False)

    async def _start(self) -> None:
        args = ["pw-loopback"] + (["--capture", self.capture] if self.capture else [])
        try:
            self._proc = await asyncio.create_subprocess_exec(*args, start_new_session=True)
        except OSError as exc:
            log.warning("AUX: couldn't start pw-loopback: %s", exc)
            return
        self.store.update("aux", playing=True)

    async def _stop(self) -> None:
        await _stop_process(self._proc)
        self._proc = None
        self.store.update("aux", playing=False)

    async def activate(self) -> None:
        await super().activate()
        await self._start()

    async def deactivate(self) -> None:
        await self._stop()
        await super().deactivate()

    async def toggle(self) -> None:
        await (self._stop() if self.store.value("aux", "playing") else self._start())


class SimAux(AuxSource):
    async def _start(self) -> None:
        self.store.update("aux", playing=True)

    async def _stop(self) -> None:
        self.store.update("aux", playing=False)


# ============================================================ FM radio
class RadioSource(Source):
    """FM radio through an RTL-SDR stick. Presets are saved in radio.json."""
    name, label = "radio", "Radio"

    def __init__(self, store: StateStore, path: str | Path) -> None:
        super().__init__(store)
        self.path = Path(path)
        self._proc: asyncio.subprocess.Process | None = None
        saved = self._load()
        self.freq = saved.get("freq", 101.1)
        self.presets = saved.get("presets", [])
        store.update("radio", freq=self.freq, presets=self.presets, playing=False, message="",
                     station="", radiotext="")
        self._rds_task: asyncio.Task | None = None

    # --- saving the station and presets (no driving lock: radio buttons are for driving)
    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text())
            freq = float(data.get("freq", 101.1))
            presets = [round(float(f), 1) for f in data.get("presets", [])][:MAX_PRESETS]
            return {"freq": clamp_freq(freq), "presets": [clamp_freq(f) for f in presets]}
        except (OSError, ValueError, TypeError, AttributeError):
            return {}

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"freq": self.freq, "presets": self.presets}))
            os.replace(tmp, self.path)
        except OSError as exc:
            log.warning("Couldn't save radio presets: %s", exc)

    # --- playing
    async def _start(self) -> None:
        if not shutil.which("rtl_fm"):
            self.store.update("radio", playing=False, message="No radio tuner found (RTL-SDR stick)")
            return
        # The frequency is a number we checked, so it is safe in these command lines.
        self.store.update("radio", station="", radiotext="")   # the new station says its own name
        if shutil.which("redsea") and shutil.which("sox"):
            # With station names (RDS): rtl_fm gives the whole FM signal at
            # 171 kHz. tee sends one copy to sox, which keeps the sound (under
            # 15 kHz, with the FM treble cut put back) for aplay, and the other
            # copy to redsea, which reads the station name and song text
            # carried above the sound. redsea's JSON lines come back to us.
            cmd = (f"rtl_fm -M fm -l 0 -A std -p 0 -s 171k -g 40 -F 9 -f {self.freq:.1f}e6 - 2>/dev/null"
                   " | tee >(sox -t raw -r 171k -e signed -b 16 -c 1 - -t raw -r 48k -e signed -b 16 -c 1 -"
                   " lowpass 15k treble -8 2.1k 2>/dev/null | aplay -q -r 48000 -f S16_LE -t raw -c 1)"
                   " | redsea -u 2>/dev/null")
            self._proc = await asyncio.create_subprocess_shell(
                cmd, start_new_session=True, executable="/bin/bash", stdout=asyncio.subprocess.PIPE)
            self._rds_task = asyncio.get_running_loop().create_task(self._read_rds(self._proc))
        else:
            # Without redsea: rtl_fm decodes FM to 48 kHz sound straight away; aplay plays it
            cmd = (f"rtl_fm -f {self.freq:.1f}e6 -M wbfm -s 200000 -r 48000 - 2>/dev/null"
                   " | aplay -q -r 48000 -f S16_LE -t raw -c 1")
            self._proc = await asyncio.create_subprocess_shell(cmd, start_new_session=True)
        self.store.update("radio", playing=True, message="")

    async def _read_rds(self, proc) -> None:
        """Station name and text from redsea, as they arrive."""
        try:
            async for raw in proc.stdout:
                update = parse_rds(raw.decode(errors="replace"))
                if update:
                    self.store.update("radio", **update)
        except asyncio.CancelledError:
            pass

    async def _stop(self) -> None:
        if self._rds_task:
            self._rds_task.cancel()
            self._rds_task = None
        await _stop_process(self._proc)
        self._proc = None
        self.store.update("radio", playing=False)

    async def activate(self) -> None:
        await super().activate()
        await self._start()

    async def deactivate(self) -> None:
        await self._stop()
        await super().deactivate()

    async def toggle(self) -> None:
        await (self._stop() if self.store.value("radio", "playing") else self._start())

    async def tune(self, freq: float) -> None:
        """Go to a station. Restarts the tuner if it was playing."""
        self.freq = clamp_freq(freq)
        self.store.update("radio", freq=self.freq)
        self._save()
        if self.store.value("radio", "playing"):
            await self._stop()
            await self._start()

    async def step(self, direction: int) -> None:
        """Tune up or down one station (0.2 MHz), wrapping round the band."""
        freq = self.freq + FM_STEP * (1 if direction > 0 else -1)
        if freq > FM_MAX + 0.01:
            freq = FM_MIN
        elif freq < FM_MIN - 0.01:
            freq = FM_MAX
        await self.tune(freq)

    def toggle_preset(self) -> None:
        """★ button: save this station as a preset, or remove it if it is one."""
        if self.freq in self.presets:
            self.presets = [f for f in self.presets if f != self.freq]
        elif len(self.presets) >= MAX_PRESETS:
            self.store.update("radio", message=f"Up to {MAX_PRESETS} presets: remove one first")
            return
        else:
            self.presets = sorted(self.presets + [self.freq])
        self.store.update("radio", presets=list(self.presets), message="")
        self._save()

    # Next / previous on the main buttons = next / previous preset
    async def next(self) -> None:
        later = [f for f in self.presets if f > self.freq]
        if self.presets:
            await self.tune(later[0] if later else self.presets[0])

    async def previous(self) -> None:
        earlier = [f for f in self.presets if f < self.freq]
        if self.presets:
            await self.tune(earlier[-1] if earlier else self.presets[-1])


class SimRadio(RadioSource):
    async def _start(self) -> None:
        # Pretend every station sends its name (RDS), like most real ones
        self.store.update("radio", playing=True, message="", station=f"FM {self.freq:.1f}",
                          radiotext="Pretend radio: station name and song text show here")

    async def _stop(self) -> None:
        self.store.update("radio", playing=False)


def parse_rds(line: str) -> dict:
    """One JSON line from redsea -> what changed: {"station": "WXRT", "radiotext": "..."}.
    Text is shown as it is, never scrolled (no moving text while driving)."""
    try:
        msg = json.loads(line)
    except ValueError:
        return {}
    if not isinstance(msg, dict):
        return {}
    update = {}
    if isinstance(msg.get("ps"), str) and msg["ps"].strip():
        update["station"] = msg["ps"].strip()
    if isinstance(msg.get("radiotext"), str) and msg["radiotext"].strip():
        update["radiotext"] = msg["radiotext"].strip()[:64]
    return update


def clamp_freq(freq: float) -> float:
    """Keep a frequency inside the FM band, on a real station (odd tenth)."""
    freq = min(FM_MAX, max(FM_MIN, float(freq)))
    tenths = round(freq * 10)
    if tenths % 2 == 0:      # even tenth (e.g. 101.0): not a US station, go up one
        tenths += 1
    return round(min(FM_MAX * 10, tenths) / 10, 1)
