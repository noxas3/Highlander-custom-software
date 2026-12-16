"""
The OBD2 background service.

Runs forever while the head unit is on:
  * asks the car for live data (speed, rpm, coolant...) several times a second
  * writes the answers into the state store's "car" section
  * reads fault codes on start-up and every minute
  * handles "read codes" / "clear codes" button presses from the screen

If the CAN bus isn't working (unplugged, car off), it keeps retrying
quietly and the screen shows "OBD offline" instead of crashing.
"""

from __future__ import annotations

import asyncio
import logging
import time

import can

from ..config import ObdConfig
from ..state import StateStore
from .client import ObdClient, ObdError
from .pids import ENHANCED_PIDS, LIVE_PIDS, describe_dtc

log = logging.getLogger(__name__)

CODES_REFRESH_SECONDS = 60


class ObdService:
    def __init__(self, config: ObdConfig, store: StateStore) -> None:
        self.config = config
        self.store = store
        self.client: ObdClient | None = None
        self._bus: can.BusABC | None = None
        # PIDs the car said it doesn't support, so we stop asking for them.
        self._unsupported: set[int] = set()
        self._misses: dict[int, int] = {}  # PID -> how many times it went unanswered
        self._last_codes_read = 0.0
        # PIDs the car says it has (asked once per connection; None = not asked yet)
        self._supported: set[int] | None = None
        # Maker-specific values (Toyota transmission temp): which computer
        # answered (key -> request ID), and how often each went unanswered
        self._enhanced_target: dict[str, int] = {}
        self._enhanced_misses: dict[str, int] = {}
        store.update("car", online=False)
        # "supported": item keys this car has; "checked": False until we've asked
        store.update("obd", supported=[], unsupported=[], checked=False)
        store.update("codes", stored=[], pending=[], mil=False, busy=False, message="")

    # ------------------------------------------------------------ lifecycle
    def _open(self) -> None:
        """Open the CAN bus. Raises if the hardware isn't there."""
        kwargs = {"interface": self.config.interface, "channel": self.config.channel}
        if self.config.interface == "socketcan":
            # Only accept OBD answers (0x7E8-0x7EF) so a busy car bus doesn't
            # flood the Pi. The Pi sets the bitrate itself via /etc/network
            # (see deploy/can0.network); python-can doesn't need it here.
            # 0x708-0x70F too: Toyota's 0x701 module answers on 0x709.
            kwargs["can_filters"] = [{"can_id": 0x7E8, "can_mask": 0x7F8, "extended": False},
                                     {"can_id": 0x708, "can_mask": 0x7F8, "extended": False}]
        self._bus = can.Bus(**kwargs)
        self.client = ObdClient(self._bus, timeout=self.config.timeout)

    def _close(self) -> None:
        if self.client:
            self.client.close()
        if self._bus:
            self._bus.shutdown()
        self.client, self._bus = None, None
        self._supported = None   # ask again next time (could be a different car!)

    async def run(self) -> None:
        """Main loop. Started once by main.py and runs until the program stops."""
        round_number = 0
        while True:
            try:
                if self.client is None:
                    self._open()
                    log.info("OBD: CAN bus open on %s", self.config.channel)

                await self._poll_round(round_number)
                round_number += 1

                if time.monotonic() - self._last_codes_read > CODES_REFRESH_SECONDS:
                    await self.refresh_codes()

                await asyncio.sleep(self.config.poll_interval)

            except asyncio.CancelledError:
                self._close()
                raise
            except (ObdError, can.CanError, OSError) as exc:
                # Car off, cable unplugged, etc. Show offline and retry slowly.
                if self.store.update("car", online=False):
                    log.warning("OBD offline: %s", exc)
                if isinstance(exc, (can.CanError, OSError)):
                    self._close()
                await asyncio.sleep(2.0)

    async def _poll_round(self, round_number: int) -> None:
        """Ask for each live value that is due this round."""
        assert self.client
        if self._supported is None:
            await self._discover()
        values: dict[str, float] = {}
        failed: list[int] = []
        for pid in LIVE_PIDS:
            if pid.pid in self._unsupported or round_number % pid.every:
                continue
            # Extras are only asked for if the car said it has them
            if not pid.core and (not self._supported or pid.pid not in self._supported):
                continue
            try:
                raw = await self.client.read_pid(pid.pid)
                values[pid.key] = pid.decode(raw)
            except ObdError:
                failed.append(pid.pid)
        if values and self._supported is None:
            # The car answers but won't say what it has: just use the core PIDs
            self._supported = set()
        if not values:
            # Nothing answered at all: the car is off or unplugged. That says
            # nothing about which PIDs it supports, so don't count failures.
            raise ObdError("car not answering")
        # The car IS answering, so a PID that keeps failing is one this car
        # doesn't have. After 3 misses, stop asking for it.
        for number in failed:
            self._misses[number] = self._misses.get(number, 0) + 1
            if self._misses[number] >= 3:
                self._unsupported.add(number)
                log.info("OBD: car doesn't support PID %02X, skipping it", number)
        for pid in ENHANCED_PIDS:
            if round_number % pid.every == 0:
                value = await self._read_enhanced(pid)
                if value is not None:
                    values[pid.key] = value
        self.store.update("car", online=True, **values)
        self._publish_support()

    async def _discover(self) -> None:
        """Ask the car which standard PIDs it has (PID 0x00, 0x20, ...)."""
        assert self.client
        try:
            self._supported = await self.client.read_supported()
            log.info("OBD: car supports PIDs %s", " ".join(f"{p:02X}" for p in sorted(self._supported)))
        except ObdError:
            # No answer: car off (try again next round), or a car that won't
            # say. _poll_round tells those apart.
            self._supported = None

    async def _read_enhanced(self, pid) -> float | None:
        """Read a maker-specific value, trying each possible computer until
        one answers. Gives up for good after 3 rounds of nobody answering."""
        assert self.client
        if self._enhanced_misses.get(pid.key, 0) >= 3:
            return None
        targets = [self._enhanced_target[pid.key]] if pid.key in self._enhanced_target else pid.request_ids
        for target in targets:
            try:
                value = await self.client.read_enhanced(pid, target)
                self._enhanced_target[pid.key] = target
                self._enhanced_misses[pid.key] = 0
                return value
            except ObdError:
                continue
        self._enhanced_misses[pid.key] = self._enhanced_misses.get(pid.key, 0) + 1
        return None

    def _publish_support(self) -> None:
        """Tell the screen which items this car has, so the checklists can
        say "not on this car" next to the ones it doesn't."""
        if self._supported is None:
            return
        have, missing = [], []
        for pid in LIVE_PIDS:
            ok = pid.pid not in self._unsupported and (pid.core or pid.pid in self._supported)
            (have if ok else missing).append(pid.key)
        for pid in ENHANCED_PIDS:
            if pid.key in self._enhanced_target:
                have.append(pid.key)
            elif self._enhanced_misses.get(pid.key, 0) >= 3:
                missing.append(pid.key)
        self.store.update("obd", supported=have, unsupported=missing, checked=True)

    # ------------------------------------------------------- fault codes
    async def refresh_codes(self) -> None:
        if self.client is None:
            return
        self._last_codes_read = time.monotonic()
        self.store.update("codes", busy=True)
        try:
            mil, _count = await self.client.read_monitor_status()
            codes = await self.client.read_codes()
            self.store.update(
                "codes",
                mil=mil,
                stored=[{"code": c, "text": describe_dtc(c)} for c in codes["stored"]],
                pending=[{"code": c, "text": describe_dtc(c)} for c in codes["pending"]],
                message=f"Checked {time.strftime('%H:%M')}",
            )
        except ObdError as exc:
            self.store.update("codes", message=f"Couldn't read codes: {exc}")
        finally:
            self.store.update("codes", busy=False)

    async def clear_codes(self) -> None:
        """Called when the driver confirms "Clear codes" on the screen."""
        if self.client is None:
            self.store.update("codes", message="OBD offline, can't clear codes")
            return
        # Safety: the car will normally refuse while the engine is running,
        # but we also refuse while moving so it can't happen by a stray tap.
        if (self.store.value("car", "speed_mph") or 0) > 0:
            self.store.update("codes", message="Stop the car before clearing codes")
            return
        ok = False
        try:
            ok = await self.client.clear_codes()
        except ObdError as exc:
            log.warning("clear codes failed: %s", exc)
        # Re-read so the screen shows what the car now reports, then say
        # what happened (after the re-read, so the message isn't overwritten).
        await self.refresh_codes()
        self.store.update("codes", message="Codes cleared" if ok else "The car refused to clear codes")
