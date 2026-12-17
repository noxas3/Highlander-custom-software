"""
The updater: checks for new versions and installs them when you tap Install.

Install steps (each one can fail safely; the running version is untouched
until step 5):
  1. Only while parked: OBD speed is 0 (or the car isn't reporting).
  2. Download the version into releases/<version>.partial
  3. Check it: every Python file compiles and the program can be imported.
  4. If its Python packages (requirements.txt) changed, give it its own
     package folder (venv) and install them there.
  5. If it includes new Pico firmware, flash the Pico (needs the key ON,
     because the Pico's own power is held by the key while it reboots).
  6. Rename .partial -> releases/<version>, point `current` at it, and
     restart the program. The launcher then gives it 3 starts to prove
     itself, otherwise it goes back to the previous version by itself.
  7. 30 seconds after a new version starts with no trouble, it's marked
     as good ("confirmed").

The driver can also tap "Go back" to return to the previous version.
"""

from __future__ import annotations

import asyncio
import filecmp
import hashlib
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

from ..config import UpdateConfig
from ..state import StateStore
from . import layout
from .sources import GitHubSource, UpdateError, UsbSource

log = logging.getLogger(__name__)

CONFIRM_AFTER_SECONDS = 30
KEEP_RELEASES = 3  # older versions are deleted to save space
FIRMWARE_FILE = Path("firmware/pico_interceptor/release/hamish_interceptor.uf2")


def running_version() -> str:
    """The launcher tells us which version this is. On a desk it's "dev"."""
    return os.environ.get("HAMISH_VERSION", "dev")


class UpdateService:
    def __init__(self, config: UpdateConfig, store: StateStore, simulate: bool = False) -> None:
        self.config = config
        self.store = store
        self.simulate = simulate
        self.base = Path(config.base_dir)
        self.sources = [GitHubSource(config.repo_url, config.key_path), UsbSource(config.usb_patterns)]
        self._busy = asyncio.Lock()
        self._chosen = None  # the source offering the version shown as "available"
        state = layout.load_state(self.base)
        store.update(
            "update",
            current=running_version(),
            previous=state.get("previous"),
            available=None,
            source=None,
            status="idle",
            # If the launcher had to roll back, say so on screen
            message=state.get("last_error") or "",
        )

    # ------------------------------------------------------------ background
    async def run(self) -> None:
        """Confirm this version once it has proven itself, then check now and then."""
        await asyncio.sleep(CONFIRM_AFTER_SECONDS)
        if layout.confirm(self.base):
            log.info("Version %s confirmed working", running_version())
        while True:
            await self.check(quiet=True)
            await asyncio.sleep(self.config.check_interval)

    # ----------------------------------------------------------------- check
    async def check(self, quiet: bool = False) -> None:
        """Look for a newer version on GitHub and on any USB stick."""
        if self._busy.locked():
            return
        async with self._busy:
            self._status("checking", "Checking for updates...", quiet)
            best, best_source, errors = None, None, []
            for source in self.sources:
                try:
                    found = await asyncio.to_thread(source.latest)
                except UpdateError as exc:
                    errors.append(str(exc))
                    continue
                if found and (best is None or layout.version_key(found) > layout.version_key(best)):
                    best, best_source = found, source

            current = running_version()
            newer = best and (current == "dev" or layout.version_key(best) > layout.version_key(current))
            if newer:
                self.store.update("update", available=best, source=best_source.name, status="idle",
                                  message=f"{best} is ready to install (from {best_source.name})")
            elif errors and not best:
                self.store.update("update", available=None, status="idle",
                                  message="" if quiet else errors[0])
            else:
                self.store.update("update", available=None, status="idle",
                                  message="" if quiet else "You have the latest version")
            self._chosen = best_source if newer else None

    # --------------------------------------------------------------- install
    async def install(self) -> None:
        version = self.store.value("update", "available")
        source = getattr(self, "_chosen", None)
        if not version or source is None:
            self._status("idle", "Nothing to install. Tap Check first.")
            return
        if self._moving():
            self._status("idle", "Park the car to install updates")
            return
        async with self._busy:
            try:
                await self._install(version, source)
            except UpdateError as exc:
                self._status("error", str(exc))
            except Exception as exc:  # never let an update crash the head unit
                log.exception("Update failed")
                self._status("error", f"Update failed: {exc}")

    async def _install(self, version: str, source) -> None:
        releases = self.base / layout.RELEASES
        releases.mkdir(parents=True, exist_ok=True)
        partial = releases / f"{version}.partial"
        final = releases / version
        shutil.rmtree(partial, ignore_errors=True)

        self._status("downloading", f"Downloading {version} from {source.name}...")
        await asyncio.to_thread(source.fetch, version, partial)

        self._status("checking", f"Checking {version}...")
        await asyncio.to_thread(self._verify, partial)

        if self._requirements_changed(partial):
            self._status("installing", "Installing new Python packages (this can take a few minutes)...")
            await asyncio.to_thread(self._make_venv, partial)

        await self._flash_firmware_if_new(partial)

        shutil.rmtree(final, ignore_errors=True)
        partial.rename(final)
        layout.switch_to(self.base, version)
        self._cleanup_old()
        self._status("restarting", f"Installed {version}. Restarting...")
        await asyncio.sleep(1.5)  # let the screen show the message
        self._restart()

    def _verify(self, folder: Path) -> None:
        """The new version must at least compile and import, or we don't switch to it."""
        python = self._python_for(self.base / layout.CURRENT)
        steps = [
            [python, "-m", "compileall", "-q", "hamish"],
            [python, "-c", "import hamish.app, hamish.server"],
        ]
        for cmd in steps:
            done = subprocess.run(cmd, cwd=folder, capture_output=True, text=True, timeout=300)
            if done.returncode != 0:
                shutil.rmtree(folder, ignore_errors=True)
                last = (done.stderr or done.stdout).strip().splitlines()
                raise UpdateError(f"The new version failed its check: {last[-1] if last else 'error'}")

    def _python_for(self, release: Path) -> str:
        own = release / "venv" / "bin" / "python"
        if own.exists():
            return str(own)
        shared = self.base / "venv" / "bin" / "python"
        return str(shared) if shared.exists() else sys.executable

    def _requirements_changed(self, folder: Path) -> bool:
        old = self.base / layout.CURRENT / "requirements.txt"
        new = folder / "requirements.txt"
        return old.exists() and new.exists() and not filecmp.cmp(old, new, shallow=False)

    def _make_venv(self, folder: Path) -> None:
        for cmd in (
            [sys.executable, "-m", "venv", str(folder / "venv")],
            [str(folder / "venv" / "bin" / "pip"), "install", "-q", "-r", str(folder / "requirements.txt")],
        ):
            if subprocess.run(cmd, capture_output=True, timeout=1800).returncode != 0:
                raise UpdateError("Couldn't install the new Python packages (needs Wi-Fi)")

    # ------------------------------------------------------- Pico firmware
    async def _flash_firmware_if_new(self, folder: Path) -> None:
        uf2 = folder / FIRMWARE_FILE
        if not uf2.exists():
            return
        sha = hashlib.sha256(uf2.read_bytes()).hexdigest()
        state = layout.load_state(self.base)
        if state.get("firmware_sha") == sha:
            return  # the Pico already has this firmware
        if not self.store.value("io", "acc", False):
            # With the key off, the Pico holds its own power; rebooting it would cut everything
            raise UpdateError("Turn the key to ACC/ON to update the Pico, then try again")
        self._status("installing", "Updating the Pico board firmware...")
        if self.simulate:
            log.warning("SIMULATION: would run picotool load -x %s -f", uf2)
        else:
            # -f reboots the Pico into its loader over USB, -x starts the new firmware after
            done = await asyncio.to_thread(
                subprocess.run, [self.config.picotool, "load", "-x", str(uf2), "-f"],
                capture_output=True, text=True, timeout=120,
            )
            if done.returncode != 0:
                raise UpdateError(f"Pico update failed: {done.stderr.strip()[-120:]}")
        state = layout.load_state(self.base)
        state["firmware_sha"] = sha
        layout.save_state(self.base, state)

    # -------------------------------------------------------------- go back
    async def roll_back(self) -> None:
        if self._moving():
            self._status("idle", "Park the car first")
            return
        previous = layout.roll_back(self.base, "Went back to the previous version by request")
        if not previous:
            self._status("idle", "There's no previous version to go back to")
            return
        self._status("restarting", f"Going back to {previous}. Restarting...")
        await asyncio.sleep(1.5)
        self._restart()

    # ---------------------------------------------------------------- helpers
    def _moving(self) -> bool:
        car = self.store.get("car")
        if not car.get("online"):
            return False
        speed = car.get("speed_mph")
        # Car answering but no fresh speed reading: we can't tell, so play
        # safe and treat it as moving (the OBD service sends None, not an
        # old number, when a speed read fails)
        return speed is None or speed > 0

    def _status(self, status: str, message: str, quiet: bool = False) -> None:
        if quiet:
            self.store.update("update", status=status)
        else:
            self.store.update("update", status=status, message=message)
        log.info("Update: %s", message)

    def _cleanup_old(self) -> None:
        state = layout.load_state(self.base)
        keep = {state.get("current"), state.get("previous")}
        versions = layout.installed_versions(self.base)
        for old in versions[:-KEEP_RELEASES]:
            if old not in keep:
                shutil.rmtree(self.base / layout.RELEASES / old, ignore_errors=True)

    def _restart(self) -> None:
        if self.simulate:
            log.warning("SIMULATION: would restart the head unit now")
            self.store.update("update", status="idle")
            return
        # systemd starts us again through the launcher, which runs the new version
        subprocess.Popen(self.config.restart_command)
