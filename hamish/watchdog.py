"""
Crash watchdog: the screen fixes itself if something freezes.

There are four layers, each catching what the one before can't:

  1. The program crashes  -> systemd starts it again within 2 s
     (Restart=always in deploy/hamish.service; that was already there).
  2. The program FREEZES (still running, but stuck) -> this file tells
     systemd "still alive" every 5 s from the main loop. If the loop is
     stuck, the messages stop, and after 20 s systemd kills and restarts
     the program (WatchdogSec=20 in deploy/hamish.service).
  3. The touchscreen page freezes or the browser crashes -> the page sends
     a "ui.ping" every 5 s. No ping for 30 s -> this file closes the
     browser, and the loop in deploy/labwc/autostart opens it again.
  4. Linux itself locks up -> the Pi's hardware watchdog reboots it
     (RuntimeWatchdogSec in deploy/systemd/hamish-watchdog.conf). And if
     the whole Pi stops answering the Pico for 2 minutes while driving, the
     Pico power-cycles it (firmware power_logic.c).

Only the standard library is used to talk to systemd (no extra package).
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import subprocess
import time

log = logging.getLogger(__name__)

NOTIFY_EVERY = 5.0          # seconds between "still alive" messages (systemd allows 20)
SCREEN_TIMEOUT = 30.0       # no ping from the page for this long = frozen page
# Close only the touchscreen browser, not LIVI or anything else
BROWSER_KILL = ["pkill", "-f", "--", "--app=http://127.0.0.1:8080"]


def sd_notify(message: str) -> bool:
    """Send one message to systemd, if systemd started us with a notify socket."""
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return False   # run by hand or in tests: nothing to tell
    if address.startswith("@"):
        address = "\0" + address[1:]   # an "abstract" socket name
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.connect(address)
            sock.sendall(message.encode())
        return True
    except OSError as exc:
        log.warning("Couldn't reach systemd's watchdog: %s", exc)
        return False


class Watchdog:
    def __init__(self, simulate: bool = False, clock=time.monotonic) -> None:
        self.simulate = simulate
        self.clock = clock
        self.last_ping: float | None = None   # None = the page hasn't pinged yet this run
        self.browser_restarts = 0

    def screen_ping(self) -> None:
        """The touchscreen page says it's alive (cmd "ui.ping")."""
        self.last_ping = self.clock()

    def screen_frozen(self) -> bool:
        """True if the page pinged before but has gone quiet for too long."""
        return self.last_ping is not None and self.clock() - self.last_ping >= SCREEN_TIMEOUT

    def restart_browser(self) -> None:
        self.browser_restarts += 1
        self.last_ping = None   # give the new page time to load before judging it
        if self.simulate:
            log.warning("SIMULATION: would restart the touchscreen browser now")
            return
        log.warning("Touchscreen page stopped answering: restarting the browser")
        subprocess.run(BROWSER_KILL, check=False)

    async def run(self) -> None:
        sd_notify("READY=1")
        while True:
            # Reaching this line at all proves the main loop isn't stuck
            sd_notify("WATCHDOG=1")
            if self.screen_frozen():
                self.restart_browser()
            await asyncio.sleep(NOTIFY_EVERY)
