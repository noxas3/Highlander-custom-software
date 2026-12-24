#!/usr/bin/env python3
"""
Starts the current version of the head unit, with automatic rollback.

systemd runs THIS file (see deploy/hamish.service), not the program
directly. It is installed once and never replaced by updates, so it still
works even if a new version is completely broken.

Every start:
  1. If the current version is new and not yet proven, count this start.
  2. If a new version has already been started 3 times without proving
     itself (it keeps crashing), switch back to the previous version.
  3. Start the program from the `current` folder.

A version "proves itself" by running for 30 seconds with the screen server
up (hamish/update/service.py then calls layout.confirm()).

Only Python's standard library is used here, on purpose.
"""

import os
import sys
from pathlib import Path

BASE = Path(os.environ.get("HAMISH_HOME", "/opt/hamish"))


def main() -> None:
    # Use the same rules as the program itself, from the CURRENT release.
    # If even that file is broken, fall back to a tiny built-in copy.
    current = BASE / "current"
    sys.path.insert(0, str(current))
    try:
        from hamish.update import layout
    except Exception:
        layout = None

    if layout is not None:
        message = layout.record_start(BASE)
    else:
        message = emergency_rollback()
    if message:
        print("hamish launcher:", message, flush=True)

    release = (BASE / "current").resolve()
    own_venv = release / "venv" / "bin" / "python"
    python = own_venv if own_venv.exists() else BASE / "venv" / "bin" / "python"

    env = dict(os.environ, HAMISH_HOME=str(BASE), HAMISH_VERSION=release.name)
    os.chdir(release)
    # Replace this process with the real program (systemd keeps watching it)
    os.execve(str(python), [str(python), "-m", "hamish", *sys.argv[1:]], env)


def emergency_rollback() -> str | None:
    """The current version can't even be imported: go straight back to the previous one."""
    import json

    state_path = BASE / "state.json"
    try:
        state = json.loads(state_path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(state, dict):
        return None   # damaged file
    previous = state.get("previous")
    if not previous or not (BASE / "releases" / previous).is_dir():
        return None
    tmp = BASE / "current.tmp"
    if tmp.is_symlink() or tmp.exists():
        tmp.unlink()
    tmp.symlink_to(Path("releases") / previous)
    os.replace(tmp, BASE / "current")
    failed = state.get("current")
    state.update(current=previous, previous=failed, pending=False, attempts=0,
                 last_error=f"{failed} was broken, so {previous} was restored")
    state_path.write_text(json.dumps(state, indent=2))
    return state["last_error"]


if __name__ == "__main__":
    main()
