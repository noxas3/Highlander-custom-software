"""
Where installed versions live on the Pi, and the small "state file" that
remembers which one is current.

    /opt/hamish/
        launcher.py          starts the current version (never replaced by updates)
        state.json           which version is current/previous, and is the new one proven yet
        current -> releases/v0.2.0     a "symlink" (shortcut) to the version in use
        releases/
            v0.1.0/          a complete copy of the program
            v0.2.0/
        venv/                the Python packages, shared by versions with the same requirements

Switching versions only changes the `current` shortcut, and that change is
"atomic": a power cut leaves either the old or the new shortcut, never a
broken one. Nothing in an old version is touched, so going back is instant.

This file only uses Python's standard library, because deploy/launcher.py
(which must work even if a new version is broken) uses the same rules.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

STATE_FILE = "state.json"
RELEASES = "releases"
CURRENT = "current"

# A new version gets this many starts to prove itself before we go back
MAX_START_ATTEMPTS = 3


def load_state(base: Path) -> dict:
    """Read state.json. Missing or damaged file -> empty state (never crash)."""
    try:
        state = json.loads((base / STATE_FILE).read_text())
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(base: Path, state: dict) -> None:
    """Write state.json safely: write a temp file, flush it to disk, then rename over the old one."""
    tmp = base / (STATE_FILE + ".tmp")
    with open(tmp, "w") as fh:
        json.dump(state, fh, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, base / STATE_FILE)


def point_current_at(base: Path, version: str) -> None:
    """Make `current` point at releases/<version>, atomically."""
    tmp = base / (CURRENT + ".tmp")
    if tmp.is_symlink() or tmp.exists():
        tmp.unlink()
    tmp.symlink_to(Path(RELEASES) / version)  # relative link, so the folder can be moved
    os.replace(tmp, base / CURRENT)            # rename = atomic swap


def current_version(base: Path) -> str | None:
    link = base / CURRENT
    return os.path.basename(os.readlink(link)) if link.is_symlink() else None


def switch_to(base: Path, version: str) -> None:
    """
    Start using a newly installed version. It's marked "pending" until it
    has run long enough to be trusted (see confirm()).
    """
    state = load_state(base)
    state.update(previous=current_version(base), current=version, pending=True, attempts=0, last_error=None)
    save_state(base, state)
    point_current_at(base, version)


def confirm(base: Path) -> bool:
    """The running version works: stop counting start attempts. Returns True if it was pending."""
    state = load_state(base)
    if not state.get("pending"):
        return False
    state.update(pending=False, attempts=0)
    save_state(base, state)
    return True


def roll_back(base: Path, reason: str) -> str | None:
    """Go back to the previous version. Returns its name, or None if there isn't one."""
    state = load_state(base)
    previous = state.get("previous")
    if not previous or not (base / RELEASES / previous).is_dir():
        return None
    failed = current_version(base)
    point_current_at(base, previous)
    state.update(current=previous, previous=failed, pending=False, attempts=0, last_error=reason)
    save_state(base, state)
    return previous


def record_start(base: Path) -> str | None:
    """
    Called by the launcher every time the program starts.
    If a new version keeps failing to start, roll back. Returns a message if it rolled back.
    """
    state = load_state(base)
    if not state.get("pending"):
        return None
    state["attempts"] = state.get("attempts", 0) + 1
    save_state(base, state)
    if state["attempts"] > MAX_START_ATTEMPTS:
        bad = current_version(base)
        reason = f"{bad} didn't start properly after {MAX_START_ATTEMPTS} tries, so the previous version was restored"
        if roll_back(base, reason):
            return reason
    return None


def installed_versions(base: Path) -> list[str]:
    folder = base / RELEASES
    if not folder.is_dir():
        return []
    return sorted((p.name for p in folder.iterdir() if p.is_dir() and not p.name.endswith(".partial")),
                  key=version_key)


def version_key(tag: str) -> tuple:
    """Sort key for tags like "v1.10.2" (so v1.10 comes after v1.9). Odd names sort first."""
    parts = tag.lstrip("v").split(".")
    try:
        return (1, *(int(p) for p in parts))
    except ValueError:
        return (0, tag)
