"""
Steering wheel angle, so the backup camera's guide lines can bend the way
the car will go.

Toyotas broadcast the steering angle sensor on the car's CAN bus as message
ID 0x025 (about 100 times a second). This is NOT an OBD2 request: we just
listen. Decoding (from comma.ai's opendbc Toyota files): the angle is a
12-bit signed number in the low 4 bits of byte 0 and all of byte 1, in steps
of 1.5 degrees (positive = turned left).

UNVERIFIED on Hamish: on some Toyotas the OBD port only carries diagnostic
traffic, and 0x025 isn't visible there. If nothing arrives, the screen says
"No steering signal" and the guide lines simply stay straight. The camera
settings also have a "flip" switch in case the lines bend the wrong way.
"""

from __future__ import annotations

import asyncio
import logging
import time

import can

from ..state import StateStore

log = logging.getLogger(__name__)

STEERING_ID = 0x025
SIGNAL_TIMEOUT = 2.0     # seconds without a message = "no steering signal"


def decode_angle(data: bytes) -> float:
    """Raw 0x025 message -> steering wheel angle in degrees (+ = left)."""
    raw = ((data[0] & 0x0F) << 8) | data[1]
    if raw & 0x800:           # 12-bit two's complement: top bit set = negative
        raw -= 0x1000
    return raw * 1.5


def encode_angle(degrees: float) -> bytes:
    """The opposite (used by the simulated car)."""
    raw = round(degrees / 1.5) & 0xFFF
    return bytes([(raw >> 8) & 0x0F, raw & 0xFF, 0, 0, 0, 0, 0, 0])


class SteeringReader:
    def __init__(self, store: StateStore, interface: str, channel: str) -> None:
        self.store = store
        self.interface = interface
        self.channel = channel
        store.update("steering", angle_deg=0.0, seen=False)

    def _open(self) -> can.BusABC:
        kwargs = {"interface": self.interface, "channel": self.channel}
        if self.interface == "socketcan":
            # Only the steering message: the kernel drops everything else
            kwargs["can_filters"] = [{"can_id": STEERING_ID, "can_mask": 0x7FF, "extended": False}]
        return can.Bus(**kwargs)

    async def run(self) -> None:
        bus = None
        last_seen = 0.0
        while True:
            try:
                if bus is None:
                    bus = await asyncio.to_thread(self._open)
                msg = await asyncio.to_thread(bus.recv, 0.5)
                now = time.monotonic()
                if msg is not None and msg.arbitration_id == STEERING_ID and len(msg.data) >= 2:
                    last_seen = now
                    angle = decode_angle(bytes(msg.data))
                    # Only tell the screen about real changes (the sensor talks 100x a second)
                    if abs(angle - self.store.value("steering", "angle_deg", 0.0)) >= 1.5 \
                            or not self.store.value("steering", "seen"):
                        self.store.update("steering", angle_deg=angle, seen=True)
                elif now - last_seen > SIGNAL_TIMEOUT and self.store.value("steering", "seen"):
                    self.store.update("steering", seen=False, angle_deg=0.0)
            except asyncio.CancelledError:
                if bus:
                    bus.shutdown()
                raise
            except (can.CanError, OSError) as exc:
                log.debug("Steering: CAN not available (%s)", exc)
                if bus:
                    bus.shutdown()
                bus = None
                await asyncio.sleep(5.0)
