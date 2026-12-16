"""
USB drives: which ones are plugged in, and what each is called.

The Pi's automounter (udiskie, set up by deploy/install.sh) mounts a USB
stick at /media/<user>/<label> as soon as it's plugged in. The music
service checks this list every few seconds; when it changes, the library
is scanned again, so songs on a new stick show up by themselves.
"""

from __future__ import annotations

import os
from pathlib import Path


def list_drives(media_root: str | Path) -> list[Path]:
    """Every mounted drive under media_root (looks two folders deep:
    /media/<label> and /media/<user>/<label> are both common)."""
    root = Path(media_root)
    if not root.is_dir():
        return []
    found: list[Path] = []
    for first in sorted(root.iterdir()):
        if not first.is_dir():
            continue
        if _is_drive(first):
            found.append(first)
            continue
        try:
            found += [second for second in sorted(first.iterdir()) if second.is_dir() and _is_drive(second)]
        except PermissionError:
            continue
    return found


def _is_drive(path: Path) -> bool:
    # A real stick is a "mount point". In the simulator (and tests) there are
    # no real mounts, so a folder containing a .hamish-sim-drive file counts.
    return os.path.ismount(path) or (path / ".hamish-sim-drive").exists()


def drive_label(path: str | Path, drives: list[Path]) -> str:
    """Which drive a song is on (its name, e.g. "MUSIC"), or "" for the SD card."""
    p = Path(path)
    for drive in drives:
        if drive == p or drive in p.parents:
            return drive.name
    return ""
