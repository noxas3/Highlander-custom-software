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
