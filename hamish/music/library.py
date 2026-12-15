"""
The offline music library: finds songs on the SD card and USB sticks.

Looks through the configured folders for audio files and reads each file's
title, artist and album (its "tags") with the mutagen library. Files with no
tags fall back to the file name, so nothing is ever left out.
"""

from __future__ import annotations

import logging
import os
from dataclasses import asdict, dataclass
from pathlib import Path

log = logging.getLogger(__name__)

AUDIO_EXTENSIONS = {".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wav"}


@dataclass
class Track:
    path: str
    title: str
    artist: str = "Unknown artist"
    album: str = ""
    duration: float = 0.0  # seconds

    def to_dict(self) -> dict:
        return asdict(self)


def read_tags(path: Path) -> Track:
    """Read one file's tags. Never raises: worst case we use the file name."""
    track = Track(path=str(path), title=path.stem.replace("_", " "))
    try:
        import mutagen

        info = mutagen.File(path, easy=True)
        if info is not None:
            track.title = (info.get("title") or [track.title])[0]
            track.artist = (info.get("artist") or [track.artist])[0]
            track.album = (info.get("album") or [""])[0]
            if info.info is not None:
                track.duration = round(float(info.info.length), 1)
    except Exception as exc:
        log.debug("Couldn't read tags from %s: %s", path, exc)
    return track


def scan(folders: list[str]) -> list[Track]:
    """Find every audio file under the given folders, sorted by artist, album, title."""
    tracks: list[Track] = []
    for folder in folders:
        if not os.path.isdir(folder):
            continue  # e.g. no USB stick plugged in
        for root, _dirs, files in os.walk(folder):
            for name in files:
                path = Path(root) / name
                if path.suffix.lower() in AUDIO_EXTENSIONS:
                    tracks.append(read_tags(path))
    tracks.sort(key=lambda t: (t.artist.lower(), t.album.lower(), t.title.lower()))
    log.info("Music library: %d tracks", len(tracks))
    return tracks


def demo_library() -> list[Track]:
    """Made-up tracks for the desk simulator, so the music screen has something in it."""
    names = [
        ("Open Road", "The Highlanders", 214), ("Night Drive", "Neon Coast", 251),
        ("Coastal Highway", "Neon Coast", 198), ("Mile Marker 42", "Gravel & Dust", 187),
        ("Rearview", "Gravel & Dust", 232), ("Hamish", "The Highlanders", 205),
        ("Sunset Exit", "Analog Weather", 263), ("Cruise Control", "Analog Weather", 221),
    ]
    return [Track(path=f"/sim/{i}.mp3", title=t, artist=a, album="Demo", duration=d)
            for i, (t, a, d) in enumerate(names)]
