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
        self.volume = volume

    async def position(self) -> float:
        if self.paused:
            return self._offset
        return self._offset + time.monotonic() - self._started


class MpvPlayer:
    """Controls a background mpv process through its JSON IPC socket."""

    def __init__(self, socket_path: str) -> None:
        self.socket_path = socket_path
        self._process: asyncio.subprocess.Process | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._reader: asyncio.StreamReader | None = None
        self._lock = asyncio.Lock()
        self._request_id = 0

    async def start(self) -> None:
        os.makedirs(os.path.dirname(self.socket_path), exist_ok=True)
        self._process = await asyncio.create_subprocess_exec(
            "mpv", "--idle=yes", "--no-video", "--no-terminal",
            f"--input-ipc-server={self.socket_path}",
        )
        # Wait (up to 5 s) for mpv to create its socket, then connect
        for _ in range(50):
            if os.path.exists(self.socket_path):
                break
            await asyncio.sleep(0.1)
        self._reader, self._writer = await asyncio.open_unix_connection(self.socket_path)

    async def _command(self, *args):
        """Send one command and wait for its answer."""
        async with self._lock:
            self._request_id += 1
            rid = self._request_id
            self._writer.write((json.dumps({"command": list(args), "request_id": rid}) + "\n").encode())
            await self._writer.drain()
            # mpv also sends "event" lines; skip them until our answer arrives
            while True:
                reply = json.loads(await self._reader.readline())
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
        await self._command("set_property", "volume", volume)

    async def position(self) -> float:
        return float(await self._command("get_property", "time-pos") or 0.0)


# ============================================================ service
class MusicService:
    def __init__(self, config: MusicConfig, store: StateStore, player, tracks: list[Track]) -> None:
        self.config = config
        self.store = store
        self.player = player
        self.tracks = tracks
        self.index = 0
        self.playing = False
        self.ready = asyncio.Event()   # set once the player is running (resume waits for it)
        store.update(
            "music",
            library=[t.to_dict() for t in tracks],
            index=0,
            playing=False,
            position=0.0,
            volume=60,
        )
        self._publish_current()

    def _publish_current(self) -> None:
        track = self.tracks[self.index] if self.tracks else None
        self.store.update(
            "music",
            index=self.index,
            playing=self.playing,
            title=track.title if track else "No music found",
            artist=track.artist if track else "Plug in a USB stick",
            duration=track.duration if track else 0,
        )

    async def run(self) -> None:
        """Every half second: update the progress bar and move to the next song at the end."""
        await self.player.start()
        self.ready.set()
        while True:
            await asyncio.sleep(0.5)
            if not self.playing or not self.tracks:
                continue
            position = await self.player.position()
            self.store.update("music", position=round(position, 1))
            duration = self.tracks[self.index].duration
            if duration and position >= duration:
                await self.next()

    # ------------------------------------------------- controls from screen
    async def play(self, index: int | None = None) -> None:
        if not self.tracks:
            return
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
        await (self.pause() if self.playing else self.play())

    async def next(self) -> None:
        await self.play(self.index + 1)

    async def previous(self) -> None:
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
        await self.player.set_volume(volume)
        self.store.update("music", volume=volume)
