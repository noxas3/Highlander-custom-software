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
from ..camera.steering import STEERING_ID, encode_angle
from ..canbus.signals import encode as encode_signals
from ..obd.pids import encode_dtc, encode_supported
from .world import World, f_to_c

log = logging.getLogger(__name__)

# broadcast, "engine computer only", and the transmission computer (0x7E1)
REQUEST_IDS = (0x7DF, 0x7E0, 0x7E1)
RESPONSE_ID = 0x7E8           # engine computer
TRANS_REQUEST_ID = 0x7E1      # transmission computer: answers on 0x7E9

# The standard PIDs this pretend car has. Oil temp (0x5C) and odometer (0xA6)
# are left out on purpose, so the screen can show "not on this car".
SUPPORTED = {0x01, 0x04, 0x05, 0x06, 0x07, 0x0B, 0x0C, 0x0D, 0x0E, 0x0F, 0x10, 0x11,
             0x1F, 0x20, 0x21, 0x2F, 0x31, 0x33, 0x3C, 0x40, 0x42, 0x44, 0x46, 0x49, 0x5E}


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
        next_steer = 0.0
        next_body = 0.0
        while not self._stop.is_set():
            # Like the real car's other computers: broadcast gear, speed,
            # doors, lights... (10 times a second here; hamish/canbus decodes them)
            if time.monotonic() >= next_body and self.world.acc_on:
                next_body = time.monotonic() + 0.1
                for can_id, data in self._body_messages():
                    self.bus.send(can.Message(arbitration_id=can_id, data=data, is_extended_id=False))
            # Like the real car's steering sensor: broadcast the angle on 0x025
            # (20 times a second here, the real one is faster)
            if time.monotonic() >= next_steer and self.world.acc_on:
                next_steer = time.monotonic() + 0.05
                self.bus.send(can.Message(arbitration_id=STEERING_ID, data=encode_angle(self.world.steer_deg),
                                          is_extended_id=False))
            msg = self.bus.recv(timeout=0.02)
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
            request = data[1 : 1 + length]
            if msg.arbitration_id == TRANS_REQUEST_ID:
                payload, reply_id = self._trans_answer(request), TRANS_REQUEST_ID + 8
            else:
                payload, reply_id = self._answer(request), RESPONSE_ID
            if payload is None:
                continue  # real ECUs stay silent for things they don't support
            frames = isotp.split_into_frames(payload)
            self._reply_id = reply_id
            self._send(frames[0])
            self._pending_frames = frames[1:]

    def _body_messages(self) -> list[tuple[int, bytes]]:
        """The pretend car's broadcasts, packed with the same bit map we decode."""
        w = self.world
        gear_raw = {"P": 32, "R": 16, "N": 8, "D": 0, "S": 1}.get(w.gear, 32)
        return [
            (0x0B4, encode_signals(0x0B4, SPEED=w.speed_mph / 0.621371)),
            (0x1C4, encode_signals(0x1C4, RPM=w.rpm, ENGINE_RUNNING=int(w.rpm > 0))),
            (0x3BC, encode_signals(0x3BC, GEAR=gear_raw)),
            (0x611, encode_signals(0x611, UNITS=2, ODOMETER=int(w.odometer_mi))),
            (0x226, encode_signals(0x226, BRAKE_PRESSED=int(w.brake))),
            (0x614, encode_signals(0x614, TURN_SIGNALS={"left": 1, "right": 2}.get(w.blinker, 3),
                                   HAZARD_LIGHT=int(w.hazard))),
            (0x620, encode_signals(0x620, SEATBELT_DRIVER_UNLATCHED=int(not w.seatbelt_on),
                                   PARKING_BRAKE=int(w.gear == "P"),
                                   **{f"DOOR_OPEN_{d.upper()}": 1 for d in w.doors_open})),
            (0x622, encode_signals(0x622, HEADLIGHT_MODE=4 if w.headlights else 0, TAIL_LIGHT=int(w.headlights),
                                   LOW_BEAM=int(w.headlights))),
            (0x638, encode_signals(0x638, LOCK_STATUS=int(not w.locked))),
        ]

    def _send(self, data: bytes) -> None:
        reply_id = getattr(self, "_reply_id", RESPONSE_ID)
        self.bus.send(can.Message(arbitration_id=reply_id, data=data, is_extended_id=False))

    def _trans_answer(self, request: bytes) -> bytes | None:
        """The transmission computer: Toyota's 0x22 0x1627 (fluid temp), or, if
        world.trans_old_style, only the older 0x21 0x82 (pan + converter)."""
        if not self.world.acc_on:
            return None
        if getattr(self.world, "trans_old_style", False):
            if request[:2] != bytes([0x21, 0x82]):
                return None
            raw = int(((self.world.trans_f - 32) * 5 / 9 + 40) * 256)   # (256A+B)/256 - 40 = C
            return bytes([0x61, 0x82, raw >> 8, raw & 0xFF, raw >> 8, raw & 0xFF])
        if request[:3] != bytes([0x22, 0x16, 0x27]):
            return None
        # Undo (A*459/255)+(B*1.6/255)-40: A = whole degrees C + 40, B = fraction * 256
        c = (self.world.trans_f - 32) * 5 / 9 + 40
        a = max(0, min(255, int(c)))
        return bytes([0x62, 0x16, 0x27, a, int((c - a) * 256) & 0xFF])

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

        if service == 0x09 and request[1:2] == b"\x02":
            # VIN (made up, but shaped like a 2019 Toyota SUV's: "K" = 2019)
            return bytes([0x49, 0x02, 0x01]) + w.vin.encode("ascii")

        if service in (0x03, 0x07):
            codes = w.stored_codes if service == 0x03 else w.pending_codes
            body = b"".join(encode_dtc(c) for c in codes)
            return bytes([service + 0x40, len(codes)]) + body

        if service == 0x04:
            # The pretend car clears codes even while driving. (A real engine
            # computer may answer 7F 04 22 = "conditions not correct" instead.)
            if w.refuse_clear:
                return bytes([0x7F, 0x04, 0x22])
            w.stored_codes.clear()
            w.pending_codes.clear()
            return bytes([0x44])

        return None

    def _pid_value(self, pid: int) -> bytes | None:
        w = self.world
        if pid in (0x00, 0x20, 0x40, 0x60, 0x80, 0xA0):  # "which PIDs do you have?"
            if pid and pid not in SUPPORTED:
                return None
            return encode_supported(pid, SUPPORTED)
        if pid not in SUPPORTED:
            return None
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
        # ---- extras (rough but believable numbers)
        if pid in (0x06, 0x07):  # fuel trims: 128 = 0 %
            return bytes([128 + (2 if pid == 0x06 else -3)])
        if pid == 0x0B:  # manifold pressure kPa: high vacuum at idle, near 100 at full throttle
            return bytes([round(30 + w.throttle_pct * 0.7)])
        if pid == 0x0E:  # timing advance: (deg + 64) * 2
            return bytes([round((12 + w.speed_mph / 10 + 64) * 2)])
        if pid == 0x1F:  # seconds since engine start
            sec = min(65535, round(w.t))
            return bytes([sec >> 8, sec & 0xFF])
        if pid in (0x21, 0x31):  # km with check engine light on / since codes cleared
            km = 0 if pid == 0x21 and not w.stored_codes else (42 if pid == 0x21 else 1320)
            return bytes([km >> 8, km & 0xFF])
        if pid == 0x33:  # barometric pressure kPa
            return bytes([99])
        if pid == 0x3C:  # catalyst temp: (C + 40) * 10
            raw = round((f_to_c(w.coolant_f * 3.6) + 40) * 10)
            return bytes([raw >> 8 & 0xFF, raw & 0xFF])
        if pid == 0x44:  # commanded lambda 1.00
            return bytes([0x80, 0x00])
        if pid == 0x49:  # gas pedal
            return bytes([round(w.throttle_pct * 255 / 100)])
        if pid == 0x5E:  # fuel rate, L/h * 20
            lph = w.maf_gps / 14.7 / 745 * 3600   # g air -> g fuel -> L (745 g/L) per hour
            raw = round(lph * 20)
            return bytes([raw >> 8 & 0xFF, raw & 0xFF])
        return None
