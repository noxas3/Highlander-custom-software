"""
Screen brightness (Trae: "a brightness setting, and it should react to the
brightness setting from the vehicle").

How bright the screen is:
  * headlights OFF  -> the Day brightness (Settings > Theme)
  * headlights ON   -> the Night brightness, and if "Follow the dash dimmer"
    is on, scaled by the car's dash dimmer wheel. The Pico measures the dash
    lamp dimming signal (ILL-) and reports it as io.dash_dim (0-100 %).
    Dimmer all the way down still leaves 20 % of the Night level, so the
    screen never goes black.

Two kinds of screen are handled:
  * The Waveshare 10.1DP-CAPLCD (the car's screen) takes its brightness over
    the HDMI cable (DDC/CI): `ddcutil setvcp 10 <0-100>` (from Waveshare's
    wiki). ddcutil is slow (about half a second a call), so changes are sent
    at most twice a second and small wobbles are ignored.
  * The official Raspberry Pi 7 inch touchscreen (Trae's test screen) is on
    the DSI ribbon, and Linux shows its backlight as a file:
    /sys/class/backlight/<name>/brightness (0 up to max_brightness).
`pick_backend()` uses the file if the Pi has one, otherwise ddcutil.

In the simulator there is no screen to dim, so the page darkens itself
instead (see ui/app.js) and nothing is run.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from ..state import StateStore

log = logging.getLogger(__name__)

MIN_BRIGHTNESS = 5
DIMMER_FLOOR = 0.2      # dimmer at its lowest = 20 % of the Night level
UPDATE_EVERY = 0.5      # seconds between ddcutil calls at most
SMALL_CHANGE = 2        # ignore changes smaller than this (dimmer signal wobble)


def target_brightness(settings: dict, lights: bool, dash_dim: int | None) -> tuple[int, str]:
    """What the screen brightness should be, and a short reason for the settings page."""
    if not lights:
        return settings["brightness_day"], "day"
    level = settings["brightness_night"]
    if settings.get("brightness_follow_dash") and dash_dim is not None:
        scale = DIMMER_FLOOR + (1 - DIMMER_FLOOR) * max(0, min(100, dash_dim)) / 100
        return max(MIN_BRIGHTNESS, round(level * scale)), "dash"
    return level, "night"


class DdcBrightness:
    """Sets the real screen's backlight through ddcutil."""

    async def set(self, percent: int) -> None:
        proc = await asyncio.create_subprocess_exec(
            "ddcutil", "--noverify", "setvcp", "10", str(percent),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        try:
            await asyncio.wait_for(proc.wait(), 5)
        except asyncio.TimeoutError:
            proc.kill()


class SysfsBrightness:
    """Sets a DSI screen's backlight (e.g. the Pi 7 inch touchscreen) by
    writing to its /sys/class/backlight file. deploy/install.sh adds a udev
    rule so the "pi" user is allowed to write it."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.max = int((folder / "max_brightness").read_text().strip() or 255)

    async def set(self, percent: int) -> None:
        value = max(1, round(self.max * percent / 100))   # 0 would switch it fully off
        await asyncio.to_thread((self.folder / "brightness").write_text, str(value))


def pick_backend(choice: str = "auto", root: str = "/sys/class/backlight"):
    """"auto": a backlight file if there is one (DSI screen), else ddcutil (HDMI)."""
    folders = sorted(Path(root).glob("*")) if Path(root).is_dir() else []
    if choice == "sysfs" or (choice == "auto" and folders):
        if folders:
            log.info("Screen brightness: %s", folders[0])
            return SysfsBrightness(folders[0])
        log.warning("No backlight found in %s; using ddcutil", root)
    log.info("Screen brightness: ddcutil (HDMI DDC/CI)")
    return DdcBrightness()


class SimBrightness:
    async def set(self, percent: int) -> None:
        pass   # the simulator page dims itself


class BrightnessService:
    def __init__(self, store: StateStore, backend) -> None:
        self.store = store
        self.backend = backend
        self.applied: int | None = None
        store.update("display", brightness=100, reason="day")

    def _target(self) -> tuple[int, str]:
        settings = self.store.get("settings")
        io = self.store.get("io")
        return target_brightness(settings, bool(io.get("lights")), io.get("dash_dim"))

    async def run(self) -> None:
        while True:
            level, reason = self._target()
            self.store.update("display", brightness=level, reason=reason)
            if self.applied is None or abs(level - self.applied) >= SMALL_CHANGE or \
                    (level != self.applied and level in (MIN_BRIGHTNESS, 100)):
                try:
                    await self.backend.set(level)
                    self.applied = level
                except OSError as exc:   # ddcutil missing
                    log.warning("Can't set screen brightness: %s", exc)
                    await asyncio.sleep(30)
            await asyncio.sleep(UPDATE_EVERY)
