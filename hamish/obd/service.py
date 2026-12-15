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
from .pids import LIVE_PIDS, describe_dtc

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
        store.update("car", online=False)
        store.update("codes", stored=[], pending=[], mil=False, busy=False, message="")

    # ------------------------------------------------------------ lifecycle
    def _open(self) -> None:
        """Open the CAN bus. Raises if the hardware isn't there."""
        kwargs = {"interface": self.config.interface, "channel": self.config.channel}
        if self.config.interface == "socketcan":
            # Only accept OBD answers (0x7E8-0x7EF) so a busy car bus doesn't
            # flood the Pi. The Pi sets the bitrate itself via /etc/network
            # (see deploy/can0.network); python-can doesn't need it here.
            kwargs["can_filters"] = [{"can_id": 0x7E8, "can_mask": 0x7F8, "extended": False}]
        self._bus = can.Bus(**kwargs)
        self.client = ObdClient(self._bus, timeout=self.config.timeout)

    def _close(self) -> None:
        if self.client:
            self.client.close()
        if self._bus:
            self._bus.shutdown()
        self.client, self._bus = None, None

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
        values: dict[str, float] = {}
        failed: list[int] = []
        for pid in LIVE_PIDS:
            if pid.pid in self._unsupported or round_number % pid.every:
                continue
            try:
                raw = await self.client.read_pid(pid.pid)
                values[pid.key] = pid.decode(raw)
            except ObdError:
                failed.append(pid.pid)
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
        self.store.update("car", online=True, **values)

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
