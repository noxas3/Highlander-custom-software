"""
The music player: plays the offline library when no phone is connected.

The actual audio decoding is done by `mpv`, a small, reliable media player
that runs in the background with no window. We control it through its
"IPC socket": we send small JSON commands like
    {"command": ["loadfile", "/home/pi/Music/song.mp3"]}
and it tells us what it's doing.

For the desk simulator, SimPlayer pretends to play (it just counts seconds),
so no speakers or mpv are needed.

MusicService sits on top of either player and keeps the queue (the list of
songs and which one is playing) and the state store up to date.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time

from ..config import MusicConfig
from ..state import StateStore
from .library import Track

log = logging.getLogger(__name__)


ANSWER_TIMEOUT = 5.0         # seconds mpv gets to answer a command


# ============================================================ players
class SimPlayer:
    """Pretend player for the simulator and tests."""

    def __init__(self) -> None:
        self.path: str | None = None
        self.paused = True
        self._started = 0.0       # when play last started (time.monotonic)
        self._offset = 0.0        # seconds played before that
        self.volume = 60

    async def start(self) -> None:
        pass

    async def load(self, path: str, start: float = 0.0, paused: bool = False) -> None:
        self.path, self.paused, self._offset, self._started = path, paused, start, time.monotonic()

    async def set_paused(self, paused: bool) -> None:
        if paused and not self.paused:
            self._offset = await self.position()
        elif not paused and self.paused:
            self._started = time.monotonic()
        self.paused = paused

    async def seek(self, seconds: float) -> None:
        self._offset, self._started = seconds, time.monotonic()

    async def set_volume(self, volume: int) -> None:
        self.volume = volume

    async def position(self) -> float:
        if self.paused:
            return self._offset
        return self._offset + time.monotonic() - self._started


class MpvPlayer:
    """Controls a background mpv process through its JSON IPC socket."""

    def __init__(self, socket_path: str, loudness: str = "live") -> None:
        self.socket_path = socket_path
        self.loudness = loudness          # even loudness between songs, see loudness_args()
        self._process: asyncio.subprocess.Process | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._reader: asyncio.StreamReader | None = None
        self._lock = asyncio.Lock()
        self._request_id = 0

    async def start(self) -> None:
        """Start mpv and connect to it (again, if it was running before)."""
        await self._stop_old()
        os.makedirs(os.path.dirname(self.socket_path), exist_ok=True)
        self._process = await asyncio.create_subprocess_exec(
            "mpv", "--idle=yes", "--no-video", "--no-terminal", "--volume=100",   # main volume does the rest
            f"--input-ipc-server={self.socket_path}", *loudness_args(self.loudness),
        )
        # Wait (up to 5 s) for mpv to create its socket, then connect
        for _ in range(50):
            if os.path.exists(self.socket_path):
                break
            await asyncio.sleep(0.1)
        self._reader, self._writer = await asyncio.open_unix_connection(self.socket_path)

    async def _stop_old(self) -> None:
        """Clear away a crashed or stuck mpv and the socket file it left behind."""
        if self._writer:
            self._writer.close()
        self._reader = self._writer = None
        if self._process and self._process.returncode is None:
            self._process.kill()
            await self._process.wait()
        if os.path.exists(self.socket_path):
            os.unlink(self.socket_path)

    async def _command(self, *args):
        """Send one command and wait for its answer. Raises an OSError if mpv
        has gone, or doesn't answer within ANSWER_TIMEOUT."""
        return await asyncio.wait_for(self._ask(*args), ANSWER_TIMEOUT)

    async def _ask(self, *args):
        async with self._lock:
            if self._writer is None:
                raise ConnectionError("the music player isn't running")
            self._request_id += 1
            rid = self._request_id
            self._writer.write((json.dumps({"command": list(args), "request_id": rid}) + "\n").encode())
            await self._writer.drain()
            # mpv also sends "event" lines; skip them until our answer arrives
            while True:
                line = await self._reader.readline()
                if not line:
                    raise ConnectionError("the music player stopped")
                reply = json.loads(line)
                if reply.get("request_id") == rid:
                    return reply.get("data")

    async def load(self, path: str, start: float = 0.0, paused: bool = False) -> None:
        """Play a file, optionally from `start` seconds in and/or paused."""
        # Set pause first so a resumed-but-paused song never makes a sound
        await self._command("set_property", "pause", paused)
        await self._command("loadfile", path, "replace")
        if start > 0:
            # mpv opens the file in the background; seeking only works once it
            # knows the length, so wait for that (up to about 5 s)
            for _ in range(50):
                if await self._command("get_property", "duration") is not None:
                    await self._command("seek", start, "absolute")
                    break
                await asyncio.sleep(0.1)

    async def set_paused(self, paused: bool) -> None:
        await self._command("set_property", "pause", paused)

    async def seek(self, seconds: float) -> None:
        await self._command("seek", seconds, "absolute")

    async def set_volume(self, volume: int) -> None:
        await self._command("set_property", "volume", volume)

    async def position(self) -> float:
        return float(await self._command("get_property", "time-pos") or 0.0)


def loudness_args(mode: str) -> list[str]:
    """mpv options for even loudness between songs ([music] loudness)."""
    if mode == "live":
        # EBU R128 loudness filter: aims every song at the same loudness
        # (-16 LUFS, what streaming apps use) with peaks kept under -1.5 dB.
        # Tags are used too, so tagged files start at the right level.
        return ["--replaygain=track", "--af=lavfi=[loudnorm=I=-16:TP=-1.5:LRA=11]"]
    if mode == "tags":
        # ReplayGain tags in the files; --replaygain-clip=no stops loud tags clipping
        return ["--replaygain=track", "--replaygain-clip=no"]
    return []


# ============================================================ volume
class WpctlVolume:
    """The volume knob on screen sets the Pi's MAIN volume (PipeWire's default
    output), so it turns everything up or down: local music, Bluetooth, AUX,
    radio and CarPlay alike. mpv itself stays at 100%."""

    async def set_volume(self, volume: int) -> None:
        proc = await asyncio.create_subprocess_exec(
            "wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{volume / 100:.2f}",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        await proc.wait()


# ============================================================ service
USB_CHECK_SECONDS = 3.0      # how often to look for a USB stick going in or out
PLAYER_RETRY_SECONDS = 5.0   # how long to wait before trying a broken player again


class MusicService:
    """
    The music screen's brain:
      * the local library (SD card folder + USB sticks), played by mpv
      * the other inputs (Bluetooth, AUX, radio: see sources.py)
      * which input is on ("source"), and the play/pause/skip buttons,
        which go to whichever input is on
      * watching for USB sticks: plug one in and its songs appear
    """

    def __init__(self, config: MusicConfig, store: StateStore, player, tracks: list[Track],
                 sources: dict | None = None, volume=None, scanner=None, list_drives=None) -> None:
        self.config = config
        self.store = store
        self.player = player
        self.tracks = tracks
        self.index = 0
        self.playing = False
        self.ready = asyncio.Event()   # set once the player is running (resume waits for it)
        # Other inputs by name, e.g. {"bluetooth": BluetoothSource(...)}. Local is built in.
        self.sources = sources or {}
        self.source = "local"
        # Where the volume goes: the main volume on the Pi, the player in the simulator
        self.volume = volume or player
        # scanner(drives) -> tracks, and list_drives() -> USB drives (swapped in the simulator)
        self.scanner = scanner
        self.list_drives = list_drives
        self.drives: list[str] | None = None   # None = not scanned yet
        store.update(
            "music",
            library=[t.to_dict() for t in tracks],
            index=0,
            playing=False,
            position=0.0,
            volume=60,
            source="local",
            # The input buttons along the top of the music screen
            sources=[["local", "Music"]] + [[name, src.label] for name, src in self.sources.items()],
            drives=[],
            message="",
        )
        self._publish_current()

    def _publish_current(self) -> None:
        track = self.tracks[self.index] if self.tracks else None
        self.store.update(
            "music",
            index=self.index,
            playing=self.playing,
            title=track.title if track else "No music found",
            artist=track.artist if track else "Plug in a USB stick with music on it",
            duration=track.duration if track else 0,
            drive=track.drive if track else "",
        )

    async def run(self) -> None:
        """Every half second: update the progress bar and move to the next song at the end.
        Every few seconds: look for USB sticks going in or out."""
        player_ok = await self._start_player()
        if self.scanner and self.list_drives:
            await self.check_usb()    # first scan, before resume looks for the last song
        self.ready.set()
        for src in self.sources.values():
            asyncio.create_task(src.run(), name=f"music-{src.name}")
        since_usb = since_retry = 0.0
        while True:
            await asyncio.sleep(0.5)
            since_usb += 0.5
            since_retry += 0.5
            if since_usb >= USB_CHECK_SECONDS and self.scanner and self.list_drives:
                since_usb = 0.0
                await self.check_usb()
            if not player_ok:
                if since_retry >= PLAYER_RETRY_SECONDS:
                    since_retry = 0.0
                    player_ok = await self._start_player()
                continue
            if not self.playing or not self.tracks:
                continue
            try:
                position = await self.player.position()
                self.store.update("music", position=round(position, 1))
                duration = self.tracks[self.index].duration
                if duration and position >= duration:
                    await self.next()
            except (OSError, ValueError) as exc:    # mpv crashed, hung or sent rubbish
                log.warning("Music player problem (%s): starting it again", exc)
                since_retry = 0.0
                player_ok = await self._start_player()

    async def _start_player(self) -> bool:
        """Start (or restart) the player. After a crash the same song carries
        on from the same spot. Returns False if it won't start; the other
        inputs (Bluetooth, radio...) work without it."""
        try:
            await self.player.start()
            if self.playing and self.tracks:
                await self.player.load(self.tracks[self.index].path, start=self.store.value("music", "position", 0.0))
        except (OSError, ValueError) as exc:
            log.warning("Music player won't start: %s", exc)
            self.store.update("music", message="The music player isn't working. Trying again...")
            return False
        if self.store.value("music", "message", "").startswith("The music player"):
            self.store.update("music", message="")
        return True

    # ------------------------------------------------------- USB sticks
    async def check_usb(self) -> None:
        """If the USB sticks plugged in changed, scan the library again."""
        drives = await asyncio.to_thread(self.list_drives)
        names = [d.name for d in drives]
        if names == self.drives:
            return
        first_scan = self.drives is None
        added = [n for n in names if n not in (self.drives or [])]
        self.drives = names
        # Scanning a big stick takes a while, so do it off the main thread
        tracks = await asyncio.to_thread(self.scanner, drives)
        await self.set_library(tracks)
        self.store.update("music", drives=names)
        if first_scan:
            return   # sticks already in at start-up: no announcement
        on_new = [t for t in tracks if t.drive in added]
        if on_new:
            # "pull that up" (Trae): show the stick's songs in Music. Not while
            # CarPlay or the camera is on screen: just a note then.
            self.store.update("music", message=f"USB drive {added[0]}: {len(on_new)} songs")
            await self.set_source("local")
            if self.store.value("ui", "view") not in ("carplay", "camera"):
                self.store.update("ui", view="music")
        elif added:
            self.store.update("music", message=f"USB drive {added[0]}: no music found")
        else:
            self.store.update("music", message="USB drive removed")

    async def set_library(self, tracks: list[Track]) -> None:
        """Swap in a new song list, staying on the same song if it's still there."""
        current = self.tracks[self.index].path if self.tracks else None
        self.tracks = tracks
        keep = [i for i, t in enumerate(tracks) if t.path == current]
        if keep:
            self.index = keep[0]
        else:
            # The song that was on is gone (its stick was pulled out): stop
            if self.playing:
                await self.player.set_paused(True)
                self.playing = False
            self.index = 0
            self.store.update("music", position=0.0)
        self.store.update("music", library=[t.to_dict() for t in tracks])
        self._publish_current()

    # ------------------------------------------------------- key off / on
    async def go_quiet(self) -> None:
        """Key-off: silence whatever input is on (it stays picked)."""
        if self.source == "local":
            await self.pause()
        else:
            await self.sources[self.source].deactivate()

    async def wake_up(self, was_playing: bool) -> None:
        """Key back on before shutdown: carry on with the same input."""
        if self.source != "local":
            await self.sources[self.source].activate()
        elif was_playing:
            await self.play()

    # ------------------------------------------------------- inputs
    async def set_source(self, name: str) -> None:
        """Switch input: the old one goes quiet, the new one starts.
        (Local music waits for Play, so a song never blasts out unasked.)"""
        if name != "local" and name not in self.sources:
            return
        if name == self.source:
            return
        if self.source == "local":
            if self.playing:
                await self.pause()
        else:
            await self.sources[self.source].deactivate()
        self.source = name
        self.store.update("music", source=name)
        if name != "local":
            await self.sources[name].activate()

    # ------------------------------------------------- controls from screen
    async def play(self, index: int | None = None) -> None:
        if not self.tracks:
            return
        if self.source != "local":
            await self.set_source("local")   # tapping a song switches back to local music
        if index is not None:
            self.index = index % len(self.tracks)
            await self.player.load(self.tracks[self.index].path)
        elif self.store.value("music", "position", 0) == 0 and not self.playing:
            await self.player.load(self.tracks[self.index].path)
        else:
            await self.player.set_paused(False)
        self.playing = True
        self._publish_current()

    async def pause(self) -> None:
        await self.player.set_paused(True)
        self.playing = False
        self._publish_current()

    async def toggle(self) -> None:
        if self.source != "local":
            return await self.sources[self.source].toggle()
        await (self.pause() if self.playing else self.play())

    async def next(self) -> None:
        if self.source != "local":
            return await self.sources[self.source].next()
        await self.play(self.index + 1)

    async def previous(self) -> None:
        if self.source != "local":
            return await self.sources[self.source].previous()
        # Like most players: more than 3 s in -> restart this song, else go back one
        if self.store.value("music", "position", 0) > 3:
            await self.player.seek(0)
            self.store.update("music", position=0.0)
        else:
            await self.play(self.index - 1)

    async def resume(self, path: str, position: float, playing: bool) -> bool:
        """Go back to a song from the last drive. False if it's gone (USB stick removed)."""
        match = [i for i, t in enumerate(self.tracks) if t.path == path]
        if not match:
            return False
        self.index = match[0]
        # Start a couple of seconds early so you hear where you were
        position = max(0.0, float(position) - 2.0)
        await self.player.load(path, start=position, paused=not playing)
        self.playing = playing
        self.store.update("music", position=round(position, 1))
        self._publish_current()
        return True

    async def set_volume(self, volume: int) -> None:
        volume = max(0, min(100, int(volume)))
        await self.volume.set_volume(volume)
        self.store.update("music", volume=volume)
