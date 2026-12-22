"""
Pick up where the last drive left off.

What is remembered (in resume.json, next to settings.json):
  * which screen was open: CarPlay, Music, Car health or Fuel
  * the local song, how far into it, and whether it was playing
  * which music input was on (local, Bluetooth, AUX or radio)
  * the volume

What happens at the next start:
  * If local music was playing, the same song carries on from the same spot
    (a couple of seconds early so you hear where you were).
  * If Bluetooth, AUX or the radio was on, that input comes back on.
  * If CarPlay was on screen, the screen opens on CarPlay again. The phone
    itself resumes its own audio when it reconnects.
  * The volume follows Settings > Sound: a fixed startup volume, or the last
    volume used (capped so it can never start deafeningly loud).

When it is saved:
  * a couple of seconds after anything that matters changes (screen, song,
    play/pause, volume),
  * every 15 s while a song is playing (so the spot is close even after a
    power cut),
  * and once more at key-off, just before the Pi shuts down.
The file is written to a temp file then renamed, so a power cut can never
leave half a file; a damaged file is simply ignored.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path

from .state import StateStore

log = logging.getLogger(__name__)

# Screens worth coming back to. Camera and Settings are never restored:
# the camera comes on by itself in reverse, and Settings is a one-off visit.
RESUMABLE_VIEWS = ("carplay", "music", "car", "fuel")
SAVE_DELAY = 2.0          # seconds to wait after a change before saving
PLAYING_SAVE_EVERY = 15.0  # seconds between saves while a song plays


def clean(data) -> dict:
    """Keep only the parts of the saved file that make sense, so a damaged
    file can't stop the volume and music from being set up."""
    if not isinstance(data, dict):
        return {}
    kinds = {"view": str, "track_path": str, "source": str, "playing": bool,
             "position": (int, float), "volume": (int, float)}
    return {key: data[key] for key, kind in kinds.items() if isinstance(data.get(key), kind)}


class ResumeService:
    def __init__(self, store: StateStore, path: str | Path, music, settings) -> None:
        self.store = store
        self.path = Path(path)
        self.music = music
        self.settings = settings
        self.saved = self._load()      # what the last drive left behind ({} if nothing)
        self._dirty = False
        self._last_key = None          # the parts we care about, to spot real changes
        self._final = False            # True after the key-off save: nothing more is saved

    # ------------------------------------------------------------- storage
    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text())
            return clean(data)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            log.warning("Resume file unreadable (%s); starting fresh", exc)
            return {}

    def snapshot(self) -> dict:
        """What to remember right now."""
        # value(), not get(): get() copies the whole song list, which is slow
        # with thousands of songs
        def music(key, default=None):
            return self.store.value("music", key, default)

        library = music("library") or []
        index = music("index", 0)
        view = self.store.value("ui", "view")
        if view not in RESUMABLE_VIEWS:
            view = self.saved.get("view")   # e.g. on Settings: keep the screen from before
        return {
            "view": view,
            "track_path": library[index]["path"] if 0 <= index < len(library) else None,
            "position": music("position", 0.0),
            "playing": bool(music("playing")),
            "volume": music("volume"),
            "source": music("source", "local"),
        }

    def final_save(self) -> None:
        """Key-off: save one last time BEFORE the music is paused for shutdown,
        so 'it was playing' is what gets remembered. Calling it again (just
        before power-off) changes nothing."""
        self.save_now()
        self._final = True

    def unfreeze(self) -> None:
        """Key came back on after all: start saving changes again."""
        self._final = False

    def save_now(self) -> None:
        if self._final:
            return
        data = self.snapshot()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            with open(tmp, "w") as fh:
                json.dump(data, fh)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
            self.saved = data
            self._dirty = False
        except OSError as exc:
            log.warning("Could not save resume file: %s", exc)

    # ------------------------------------------------------------- startup
    def start_view(self, default: str) -> str:
        """The screen to open on: the last one used, or `default` the first time."""
        view = self.saved.get("view")
        return view if view in RESUMABLE_VIEWS else default

    async def restore(self) -> None:
        """Once the player is running: set the volume and carry on the last song."""
        await self.music.ready.wait()
        await self.music.set_volume(self.settings.volume_at_start(self.saved.get("volume")))
        source = self.saved.get("source", "local")
        if source != "local":
            await self.music.set_source(source)   # ignored if that input isn't fitted any more
            return
        path = self.saved.get("track_path")
        if path:
            ok = await self.music.resume(path, self.saved.get("position") or 0.0,
                                         playing=bool(self.saved.get("playing")))
            if not ok:
                log.info("Last song %s is no longer in the library", path)

    # ------------------------------------------------------------ watching
    def _on_change(self, section: str, data: dict) -> None:
        # Position ticks every half second, so it is left out here; the
        # 15-second save while playing takes care of it.
        if section not in ("ui", "music"):
            return
        key = (self.store.value("ui", "view"),
               *(self.store.value("music", k) for k in ("index", "playing", "volume", "source")))
        if key != self._last_key:
            self._last_key = key
            self._dirty = True

    async def run(self) -> None:
        try:
            await self.restore()
        except Exception:      # e.g. the music player isn't working: still remember this drive
            log.exception("Couldn't carry on from the last drive")
        self._last_key = None
        self.store.subscribe(self._on_change)   # only after restoring, so it doesn't count as a change
        since_save = 0.0
        while True:
            await asyncio.sleep(SAVE_DELAY)
            since_save += SAVE_DELAY
            playing = self.store.value("music", "playing")
            if self._dirty or (playing and since_save >= PLAYING_SAVE_EVERY):
                self.save_now()
                since_save = 0.0
