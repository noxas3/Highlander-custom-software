"""
Safe shutdown when the key is turned off.

Why this matters: pulling the power from a Raspberry Pi while it's writing
to the SD card can corrupt it, and then the screen doesn't boot next time.

How it works:
  1. The Pico watches the car's ACC (accessory) wire and reports it in its
     STATUS line, which the climate service copies into store["io"]["acc"].
  2. Key off -> we start a countdown (30 s by default). The screen shows it.
  3. Key back on before the countdown ends -> cancel, nothing happens.
     (Handy for a quick stop at the shop.)
  4. Countdown ends -> tell the Pico "SHUTDOWN", then ask Linux to power off.
     The Pico waits ~20 s for Linux to finish, then switches the Pi's 5 V
     regulator off, so the Pi draws nothing while parked.

If the Pico isn't connected we never shut down on our own (we can't know
where the key is), and the Pico's own timer is the backstop.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
from typing import Callable

from ..config import PowerConfig
from ..state import StateStore

log = logging.getLogger(__name__)


class PowerService:
    def __init__(
        self,
        config: PowerConfig,
        store: StateStore,
        before_poweroff: Callable[[], None] = lambda: None,
        simulate: bool = False,
    ) -> None:
        self.config = config
        self.store = store
        self.before_poweroff = before_poweroff  # e.g. stop music, tell the Pico
        self.simulate = simulate
        self._countdown: asyncio.Task | None = None
        store.update("power", state="on", seconds_left=None)
        store.subscribe(self._on_change)

    def _on_change(self, section: str, data: dict) -> None:
        """Called by the store whenever anything changes; we only care about the key."""
        if section != "io":
            return
        acc = data.get("acc", True)
        if not acc and self._countdown is None:
            log.info("Key off: shutting down in %.0f s unless it comes back on", self.config.shutdown_delay)
            self._countdown = asyncio.get_running_loop().create_task(self._count_down())
        elif acc and self._countdown is not None:
            log.info("Key back on: shutdown cancelled")
            self._countdown.cancel()
            self._countdown = None
            self.store.update("power", state="on", seconds_left=None)

    async def _count_down(self) -> None:
        remaining = self.config.shutdown_delay
        while remaining > 0:
            self.store.update("power", state="shutting_down", seconds_left=round(remaining))
            step = min(1.0, remaining)
            await asyncio.sleep(step)
            remaining -= step
        await self.power_off()

    async def power_off(self) -> None:
        self.store.update("power", state="off", seconds_left=0)
        try:
            self.before_poweroff()
        except Exception:
            log.exception("before_poweroff hook failed")  # shut down anyway
        if self.simulate:
            log.warning("SIMULATION: would run %s now", " ".join(self.config.poweroff_command))
            return
        log.warning("Powering off")
        subprocess.run(self.config.poweroff_command, check=False)
