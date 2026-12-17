"""
Listen-only reader for the car's own CAN broadcasts.

Runs next to the OBD2 service on the same CAN adapter (can0). It never
sends anything: it only hears what the car's computers already say to each
other, decodes the messages listed in signals.py, and writes the results
into the state store's "bus" section, for example:

    {"seen": True, "gear": "D", "speed_mph": 41.3, "rpm": 1650,
     "doors_open": [], "low_beam": True, "blinker": "left", ...}

The car repeats most of these messages 10-100 times a second. The screen
doesn't need that, so values are collected and handed to the store at most
5 times a second (PUBLISH_EVERY).

If nothing decodable arrives for SIGNAL_TIMEOUT seconds (car off, adapter
unplugged, or this OBD port only carries diagnostic traffic), "seen" goes
False and the screen falls back to the OBD values and the Pico's wires.
"""

from __future__ import annotations

import asyncio
import logging
import time

import can

from ..state import StateStore
from .signals import MESSAGES, to_state

log = logging.getLogger(__name__)

PUBLISH_EVERY = 0.2      # seconds between updates to the screen
SIGNAL_TIMEOUT = 2.0     # seconds of silence before "seen" goes False


class BroadcastListener:
    def __init__(self, store: StateStore, interface: str, channel: str) -> None:
        self.store = store
        self.interface = interface
        self.channel = channel
        # Newest values heard since the last publish (merged into the store together)
        self._pending: dict = {}
        self._last_seen = 0.0
        store.update("bus", seen=False)

    def _open(self) -> can.BusABC:
        kwargs = {"interface": self.interface, "channel": self.channel,
                  # Only the IDs we decode: the kernel drops the rest, so a busy
                  # car bus doesn't keep the Pi's CPU awake
                  "can_filters": [{"can_id": i, "can_mask": 0x7FF, "extended": False} for i in MESSAGES]}
        return can.Bus(**kwargs)

    def handle(self, msg: can.Message, now: float) -> None:
        """Decode one received message and remember its values."""
        if msg.is_extended_id or msg.arbitration_id not in MESSAGES:
            return
        values = to_state(msg.arbitration_id, bytes(msg.data))
        if values:
            self._pending.update(values)
            self._last_seen = now

    def flush(self, now: float) -> None:
        """Hand what we've heard to the store, or say the signal is gone."""
        if self._pending:
            self.store.update("bus", seen=True, **self._pending)
            self._pending = {}
        elif now - self._last_seen > SIGNAL_TIMEOUT and self.store.value("bus", "seen"):
            self.store.update("bus", seen=False)

    async def run(self) -> None:
        bus = None
        next_flush = 0.0
        while True:
            try:
                if bus is None:
                    bus = await asyncio.to_thread(self._open)
                # Read in a worker thread so the screen never waits on the
                # bus: one trip to the thread collects ~0.1 s of messages
                messages = await asyncio.to_thread(_read_batch, bus, 0.1)
                now = time.monotonic()
                for msg in messages:
                    self.handle(msg, now)
                if now >= next_flush:
                    next_flush = now + PUBLISH_EVERY
                    self.flush(now)
            except asyncio.CancelledError:
                if bus:
                    bus.shutdown()
                raise
            except (can.CanError, OSError) as exc:
                log.debug("Broadcast listener: CAN not available (%s)", exc)
                if bus:
                    bus.shutdown()
                bus = None
                self.flush(time.monotonic())
                await asyncio.sleep(5.0)


def _read_batch(bus: can.BusABC, seconds: float) -> list[can.Message]:
    """Collect every message that arrives in the next `seconds` seconds."""
    end = time.monotonic() + seconds
    out = []
    while (left := end - time.monotonic()) > 0:
        msg = bus.recv(left)
        if msg is not None:
            out.append(msg)
    return out
