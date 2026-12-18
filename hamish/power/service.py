"""
Safe shutdown when the key is turned off.

Why this matters: pulling the power from a Raspberry Pi while it's writing
to the SD card can corrupt it, and then the screen doesn't boot next time.

How it works:
  1. The Pico watches the car's ACC (accessory) wire and reports it in its
     STATUS line, which the climate service copies into store["io"]["acc"].
  2. Key off -> the screen shows the drive report with a 30 s countdown.
       * "Keep showing": the countdown stops and the report stays up. We
         send the Pico "HOLD" every 20 s so it doesn't shut us down, for at
         most 15 minutes (the Pico enforces that limit too, to protect the
         car battery). Then it shuts down as normal.
       * "Shut down now": skip the rest of the wait.
  3. Key back on before the countdown ends -> cancel, nothing happens.
  4. Countdown ends -> tell the Pico "SHUTDOWN", then ask Linux to power off.
     When Linux has finished, the Pico switches the Pi's 5 V regulators
     off, so the Pi draws nothing while parked.

Woken by the driver's door (Pico "pwr=door_wait"): the key is off but that
is expected, so no countdown. If the Pico gives up waiting for the key it
moves to key_off and we shut down as usual, without a drive report, since
nobody drove.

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
        on_key_off: Callable[[], None] = lambda: None,
        on_key_on: Callable[[], None] = lambda: None,
        keep_alive: Callable[[], None] = lambda: None,
    ) -> None:
        self.config = config
        self.store = store
        self.before_poweroff = before_poweroff  # e.g. stop music, tell the Pico
        self.on_key_off = on_key_off            # e.g. build the drive report
        self.on_key_on = on_key_on              # key back on in time: undo on_key_off
        self.keep_alive = keep_alive            # sends HOLD to the Pico while "Keep showing"
        self.simulate = simulate
        self._countdown: asyncio.Task | None = None
        self._drove = False      # the key has been on since this boot (so there is a drive to report)
        store.update("power", state="on", seconds_left=None)
        store.subscribe(self._on_change)

    def _on_change(self, section: str, data: dict) -> None:
        """Called by the store whenever anything changes; we only care about the key."""
        if section != "io":
            return
        acc = data.get("acc", True)
        if acc:
            self._drove = True
        if data.get("pico_power") == "door_wait":
            return   # booted early by the driver's door: key off is expected, wait for it
        if not acc and self._countdown is None and self.store.value("power", "state") == "on":
            log.info("Key off: shutting down in %.0f s unless it comes back on", self.config.shutdown_delay)
            if self._drove:   # no report after a door wake where nobody drove
                try:
                    self.on_key_off()
                except Exception:
                    log.exception("on_key_off hook failed")   # never let it stop a shutdown
            self._countdown = asyncio.get_running_loop().create_task(self._count_down())
        elif acc and self._countdown is not None:
            log.info("Key back on: shutdown cancelled")
            self._countdown.cancel()
            self._countdown = None
            self.store.update("power", state="on", seconds_left=None)
            try:
                self.on_key_on()
            except Exception:
                log.exception("on_key_on hook failed")

    async def _count_down(self) -> None:
        remaining = self.config.shutdown_delay
        while remaining > 0:
            self.store.update("power", state="shutting_down", seconds_left=round(remaining),
                              countdown_from=round(self.config.shutdown_delay))   # for the screen's countdown bar
            step = min(1.0, remaining)
            await asyncio.sleep(step)
            remaining -= step
        await self.power_off()

    # ------------------------------------------------ buttons on the report
    def keep_showing(self) -> None:
        """'Keep showing': stop the countdown, keep the screen on (max 15 min)."""
        if self.store.value("power", "state") != "shutting_down":
            return
        if self._countdown:
            self._countdown.cancel()
        self._countdown = asyncio.get_running_loop().create_task(self._hold())

    def shut_down_now(self) -> None:
        """'Shut down now' on the report (only once the key is off)."""
        if self.store.value("power", "state") not in ("shutting_down", "holding"):
            return
        if self._countdown:
            self._countdown.cancel()
        self._countdown = asyncio.get_running_loop().create_task(self.power_off())

    async def _hold(self) -> None:
        limit = self.config.max_hold
        held = 0.0
        while held < limit:
            # The screen counts down the time left; every 20 s tell the Pico
            # we still want power
            self.store.update("power", state="holding", seconds_left=round(limit - held),
                              hold_limit_min=round(limit / 60))
            if held % 20 < 1:
                self.keep_alive()
            step = min(1.0, limit - held)
            await asyncio.sleep(step)
            held += step
        log.info("Kept on for the maximum %.0f min: shutting down", limit / 60)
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
