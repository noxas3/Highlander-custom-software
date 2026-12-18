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
        store.update("carplay", available=config.enabled and not simulate, running=False, visible=False)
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
                self.store.update("carplay", running=True)
                code = await self._process.wait()
                log.warning("LIVI exited with code %s; restarting in 3 s", code)
            except FileNotFoundError:
                log.error("LIVI is not installed (%s). CarPlay disabled.", self.config.command[0])
                self.store.update("carplay", available=False, running=False)
                return
            self.store.update("carplay", running=False)
            await asyncio.sleep(3)

    # ------------------------------------------------------ window position
    async def set_main_rect(self, x: int, y: int, width: int, height: int) -> None:
        """
        The screen tells us where its main area is (it moves when the driver
        changes the layout in Settings). Rewrite labwc's window rule to match,
        reload labwc, and restart LIVI so its window opens in the new place.
        """
        rect = (int(x), int(y), int(width), int(height))
        if rect == getattr(self, "_rect", None):
            return
        self._rect = rect
        self.store.update("carplay", rect=list(rect))
        if self.simulate or not self.config.enabled:
            return
        path = Path(os.path.expanduser(self.config.labwc_rc))
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(labwc_rules(*rect))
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
        self.store.update("carplay", visible=False)


def labwc_rules(x: int, y: int, width: int, height: int) -> str:
    """labwc's rc.xml: put LIVI's window exactly over the main area, with no title bar."""
    return f"""<?xml version="1.0"?>
<!-- Written by the head unit (hamish/carplay/livi.py) whenever the screen
     layout changes. Edits here are overwritten. -->
<labwc_config>
  <windowRules>
    <windowRule identifier="{LIVI_APP_ID}*" serverDecoration="no" skipTaskbar="yes">
      <action name="MoveTo" x="{x}" y="{y}" />
      <action name="ResizeTo" width="{width}" height="{height}" />
    </windowRule>
  </windowRules>
</labwc_config>
"""
