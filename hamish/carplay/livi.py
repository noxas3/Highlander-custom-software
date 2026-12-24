"""
Wireless CarPlay, through the Carlinkit CPC200-CCPA dongle and LIVI.

What does what:
  * The Carlinkit dongle plugs into the Pi's USB. The iPhone connects to it
    over Bluetooth + Wi-Fi, and the dongle turns CarPlay into a video and
    audio stream over USB.
  * LIVI (https://github.com/f-io/LIVI, the successor of react-carplay) is
    the open-source program that talks to the dongle, shows the CarPlay
    video and sends your touches back to the phone.

Our own screen (the Tesla-style UI) is a full-screen web page. LIVI runs as
a separate window, and the window manager (labwc, see deploy/labwc-rc.xml)
is told to place LIVI's window exactly over the big main area of our
screen, with no border. So it looks like CarPlay is part of our screen,
while the status panel and climate bar stay ours.

This class:
  * starts LIVI and restarts it if it ever crashes
  * raises LIVI's window when the CarPlay tab is chosen, and hides it
    (minimises it) when you switch to Music, Camera or Car.

The show/hide commands use `wlrctl`, a small tool that controls windows on
labwc/wlroots desktops.

Full screen (Trae, 23 Dec 2026): when the phone is connected CarPlay fills
the whole screen apart from a slim strip at the bottom (our page draws the
"exit full screen" button, speed and volume there). It drops back to the
normal box when something needs the driver's attention. Restarting LIVI to
resize it would drop the phone for several seconds, so instead labwc is
given two shortcut keys that move/resize the focused window (Super+F11 =
full, Super+F12 = normal box), and we "press" them with `wtype`.

In simulation mode nothing is started; the web page shows a placeholder.
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from ..config import CarPlayConfig
from ..state import StateStore

log = logging.getLogger(__name__)

# How LIVI's window is found by wlrctl (its Wayland "app id")
LIVI_APP_ID = "livi"


class CarPlayManager:
    def __init__(self, config: CarPlayConfig, store: StateStore, simulate: bool = False) -> None:
        self.config = config
        self.store = store
        self.simulate = simulate
        self._process: asyncio.subprocess.Process | None = None
        # connected: is an iPhone's CarPlay on? LIVI 8.3.0 doesn't tell us, so on
        # the car "LIVI is running" counts as connected; the simulator has a button.
        # full: is the window in full-screen size right now?
        store.update("carplay", available=config.enabled and not simulate, running=False, visible=False,
                     connected=False, full=False)
        self._full_rect: tuple[int, int, int, int] | None = None
        if config.enabled and not simulate:
            self.check_version()

    def check_version(self) -> bool:
        """LIVI must stay at 8.3.0 (newer versions need a re-flashed dongle).
        Puts the installed version in the store and warns if it's different."""
        try:
            version = Path(self.config.version_file).read_text().strip()
        except OSError:
            version = None   # installed some other way: can't tell
        ok = version == self.config.required_version
        self.store.update("carplay", version=version, version_ok=ok)
        if not ok:
            log.warning("LIVI version is %s but CarPlay needs %s with the stock dongle. "
                        "Run deploy/install-livi.sh to put it back.", version or "unknown",
                        self.config.required_version)
        return ok

    async def run(self) -> None:
        """Keep LIVI running. If it exits, wait a moment and start it again."""
        if self.simulate or not self.config.enabled:
            return
        while True:
            try:
                log.info("Starting LIVI: %s", " ".join(self.config.command))
                self._process = await asyncio.create_subprocess_exec(*self.config.command)
                self.store.update("carplay", running=True, connected=True, user_small=False)
                code = await self._process.wait()
                log.warning("LIVI exited with code %s; restarting in 3 s", code)
            except FileNotFoundError:
                log.error("LIVI is not installed (%s). CarPlay disabled.", self.config.command[0])
                self.store.update("carplay", available=False, running=False)
                return
            self.store.update("carplay", running=False, connected=False, full=False)
            await asyncio.sleep(3)

    # ------------------------------------------------------ window position
    async def set_main_rect(self, x: int, y: int, width: int, height: int,
                            full: tuple[int, int, int, int] | None = None) -> None:
        """
        The screen tells us where its main area is (it moves when the driver
        changes the layout in Settings), and where the window goes in full
        screen. Rewrite labwc's window rule to match, reload labwc, and
        restart LIVI so its window opens in the new place.
        """
        rect = (int(x), int(y), int(width), int(height))
        full_rect = tuple(int(v) for v in full) if full else None
        if rect == getattr(self, "_rect", None) and full_rect == self._full_rect:
            return
        self._rect = rect
        self._full_rect = full_rect
        self.store.update("carplay", rect=list(rect), full_rect=list(full_rect) if full_rect else None)
        if self.simulate or not self.config.enabled:
            return
        path = Path(os.path.expanduser(self.config.labwc_rc))
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(labwc_rules(*rect, full=full_rect))
            await (await asyncio.create_subprocess_exec("labwc", "--reconfigure")).wait()
        except OSError as exc:
            log.warning("Couldn't update the CarPlay window position: %s", exc)
            return
        if self._process and self._process.returncode is None:
            self._process.terminate()  # run() starts it again in the new place

    async def _window(self, action: str) -> None:
        """Ask the window manager to focus (show) or minimize (hide) LIVI."""
        if self.simulate:
            return
        try:
            proc = await asyncio.create_subprocess_exec(
                "wlrctl", "toplevel", action, f"app_id:{LIVI_APP_ID}",
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            await proc.wait()
        except FileNotFoundError:
            log.warning("wlrctl not installed; can't move the CarPlay window")

    async def show(self) -> None:
        await self._window("focus")
        self.store.update("carplay", visible=True)

    async def hide(self) -> None:
        await self._window("minimize")
        self.store.update("carplay", visible=False, full=False)   # minimising also leaves full screen

    async def set_full(self, on: bool) -> None:
        """Full-screen size (on) or back into the main area (off). Presses the
        labwc shortcut that labwc_rules() set up, with LIVI focused."""
        if not self.simulate and self.config.enabled:
            await self._window("focus")   # the shortcut acts on the focused window
            key = "F11" if on else "F12"
            try:
                proc = await asyncio.create_subprocess_exec(
                    "wtype", "-M", "logo", "-k", key, "-m", "logo",
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                await proc.wait()
            except FileNotFoundError:
                log.warning("wtype not installed; CarPlay can't go full screen")
                on = False
        self.store.update("carplay", full=on)


def labwc_rules(x: int, y: int, width: int, height: int,
                full: tuple[int, int, int, int] | None = None) -> str:
    """labwc's rc.xml: put LIVI's window exactly over the main area, with no
    title bar, plus the two shortcut keys that switch it between full screen
    and the main area (only when the screen has said where full screen is)."""
    keys = ""
    if full:
        fx, fy, fw, fh = full
        keys = f"""
  <keyboard>
    <!-- Super+F11: CarPlay full screen. Super+F12: back into the main area. -->
    <keybind key="W-F11">
      <action name="MoveTo" x="{fx}" y="{fy}" />
      <action name="ResizeTo" width="{fw}" height="{fh}" />
    </keybind>
    <keybind key="W-F12">
      <action name="MoveTo" x="{x}" y="{y}" />
      <action name="ResizeTo" width="{width}" height="{height}" />
    </keybind>
  </keyboard>"""
    return f"""<?xml version="1.0"?>
<!-- Written by the head unit (hamish/carplay/livi.py) whenever the screen
     layout changes. Edits here are overwritten. -->
<labwc_config>
  <windowRules>
    <windowRule identifier="{LIVI_APP_ID}*" serverDecoration="no" skipTaskbar="yes">
      <action name="MoveTo" x="{x}" y="{y}" />
      <action name="ResizeTo" width="{width}" height="{height}" />
    </windowRule>
  </windowRules>{keys}
</labwc_config>
"""
