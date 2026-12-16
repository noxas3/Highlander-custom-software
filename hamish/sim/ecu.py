"""
A simulated engine computer (ECU) on a virtual CAN bus.

It listens for OBD2 requests exactly like Hamish's real engine computer
would, and answers with values from the pretend car (world.py). That lets
the real OBD client code be tested without a car.

It runs in its own thread because python-can's virtual bus is a normal
blocking API, and so it behaves like a separate device on the bus.
"""

from __future__ import annotations

import logging
import threading
import time

import can

from ..obd import isotp
from ..obd.pids import encode_dtc
from .world import World, f_to_c

log = logging.getLogger(__name__)

REQUEST_IDS = (0x7DF, 0x7E0)  # broadcast and "engine computer only"
RESPONSE_ID = 0x7E8


class SimulatedEcu:
    def __init__(self, world: World, channel: str = "hamish-sim") -> None:
        self.world = world
        self.bus = can.Bus(interface="virtual", channel=channel)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="sim-ecu", daemon=True)
        # When we've sent a First Frame we must wait for the tester's Flow Control
        self._pending_frames: list[bytes] = []

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=1)
        self.bus.shutdown()

    # ------------------------------------------------------------ main loop
    def _run(self) -> None:
        while not self._stop.is_set():
            msg = self.bus.recv(timeout=0.1)
            if msg is None or msg.arbitration_id not in REQUEST_IDS:
                continue
            data = bytes(msg.data)

            if isotp.frame_type(data) == isotp.FLOW_CONTROL:
                # The tester said "go ahead": send the rest of a long answer
                for frame in self._pending_frames:
                    self._send(frame)
                    time.sleep(0.001)  # real ECUs leave a small gap between frames
                self._pending_frames = []
                continue

            if isotp.frame_type(data) != isotp.SINGLE:
                continue
            length = data[0] & 0x0F
            payload = self._answer(data[1 : 1 + length])
            if payload is None:
                continue  # real ECUs stay silent for things they don't support
            frames = isotp.split_into_frames(payload)
            self._send(frames[0])
            self._pending_frames = frames[1:]

    def _send(self, data: bytes) -> None:
        self.bus.send(can.Message(arbitration_id=RESPONSE_ID, data=data, is_extended_id=False))

    # ---------------------------------------------------- building answers
    def _answer(self, request: bytes) -> bytes | None:
        if not request or not self.world.acc_on:
            return None  # key off: the engine computer is asleep
        service = request[0]
        w = self.world

        if service == 0x01 and len(request) >= 2:
            pid = request[1]
            value = self._pid_value(pid)
            if value is None:
                return None
            return bytes([0x41, pid]) + value

        if service in (0x03, 0x07):
            codes = w.stored_codes if service == 0x03 else w.pending_codes
            body = b"".join(encode_dtc(c) for c in codes)
            return bytes([service + 0x40, len(codes)]) + body

        if service == 0x04:
            if w.speed_mph > 0:
                # 0x22 = "conditions not correct" (car is moving)
                return bytes([0x7F, 0x04, 0x22])
            w.stored_codes.clear()
            w.pending_codes.clear()
            return bytes([0x44])

        return None

    def _pid_value(self, pid: int) -> bytes | None:
        w = self.world
        if pid == 0x01:  # check engine light + number of codes
            mil = 0x80 if w.stored_codes else 0
            return bytes([mil | len(w.stored_codes), 0x07, 0xE5, 0x00])
        if pid == 0x0D:  # speed in km/h
            return bytes([min(255, round(w.speed_mph / 0.621371))])
        if pid == 0x0C:  # rpm * 4, two bytes
            raw = round(w.rpm * 4)
            return bytes([raw >> 8 & 0xFF, raw & 0xFF])
        if pid in (0x05, 0x46, 0x0F):  # temperatures: C + 40
            f = {0x05: w.coolant_f, 0x46: w.ambient_f, 0x0F: w.ambient_f + 10}[pid]
            return bytes([max(0, min(255, round(f_to_c(f) + 40)))])
        if pid == 0x42:  # module voltage in mV
            mv = round(w.battery_v * 1000)
            return bytes([mv >> 8, mv & 0xFF])
        if pid == 0x10:  # mass air flow, g/s * 100, two bytes
            raw = round(w.maf_gps * 100)
            return bytes([raw >> 8 & 0xFF, raw & 0xFF])
        if pid in (0x11, 0x2F, 0x04):  # percentages scaled to 0..255
            pct = {0x11: w.throttle_pct, 0x2F: w.fuel_pct, 0x04: min(100, w.throttle_pct * 1.2 + 15)}[pid]
            return bytes([round(pct * 255 / 100)])
        return None
