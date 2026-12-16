"""
OBD2 client: asks the car questions over the CAN bus and returns answers.

On the Pi the CAN bus comes from the Waveshare CAN HAT (MCP2515 chip),
which Linux shows as the network interface "can0". We use the python-can
library to send and receive messages on it.

In simulation mode the same code talks to a "virtual" CAN bus, and the
simulated car (hamish/sim/ecu.py) answers instead of the real engine
computer. The client can't tell the difference, which is the point.
"""

from __future__ import annotations

import asyncio
import logging
import time

import can

from . import isotp
from .pids import (PID_MONITOR_STATUS, SUPPORT_PIDS, EnhancedPid, decode_dtc_list,
                   decode_monitor_status, decode_supported)

log = logging.getLogger(__name__)

# CAN IDs used by OBD2 (11-bit addressing)
BROADCAST_ID = 0x7DF            # "functional" request: every ECU may answer
RESPONSE_IDS = range(0x7E8, 0x7F0)  # ECUs answer on 0x7E8..0x7EF
ENGINE_RESPONSE_ID = 0x7E8      # the engine computer (ECM)

# OBD2 services (often called "modes")
SERVICE_LIVE_DATA = 0x01
SERVICE_STORED_CODES = 0x03
SERVICE_CLEAR_CODES = 0x04
SERVICE_PENDING_CODES = 0x07
NEGATIVE_RESPONSE = 0x7F        # ECU says "no" (e.g. can't clear codes while driving)


class ObdError(Exception):
    """Raised when the car doesn't answer, or answers with an error."""


class ObdClient:
    def __init__(self, bus: can.BusABC, timeout: float = 0.5) -> None:
        self.bus = bus
        self.timeout = timeout
        # Only one question at a time. OBD2 isn't designed for overlapping
        # requests and answers would get mixed up.
        self._lock = asyncio.Lock()
        # A Notifier runs a background thread that reads the bus and puts
        # each message into our async queue.
        self._reader = can.AsyncBufferedReader()
        self._notifier = can.Notifier(bus, [self._reader], loop=asyncio.get_running_loop())

    def close(self) -> None:
        self._notifier.stop()

    # ------------------------------------------------------------ low level
    def _drain(self) -> None:
        """Throw away any old messages so we only read answers to THIS question."""
        while not self._reader.buffer.empty():
            self._reader.buffer.get_nowait()

    async def query(self, service: int, data: bytes = b"", all_ecus: bool = False,
                    target: int | None = None) -> dict[int, bytes]:
        """
        Send one OBD2 request and collect the answer(s).

        Returns {ecu_response_id: payload}. The payload starts with
        service+0x40 (the "positive response" byte).

        If all_ecus is False we stop at the first answer from the engine
        computer, which is what we want for fast live data. For fault codes
        we wait the full timeout so every computer in the car can answer.

        target = the request ID of ONE computer (e.g. 0x7E1, transmission)
        to ask it directly instead of broadcasting. It answers on target + 8.
        """
        request_id = target if target is not None else BROADCAST_ID
        # Who may answer: one computer when asking directly, otherwise any OBD computer
        allowed = (target + 8,) if target is not None else RESPONSE_IDS
        async with self._lock:
            self._drain()
            request = isotp.make_single_frame(bytes([service]) + data)
            self.bus.send(can.Message(arbitration_id=request_id, data=request, is_extended_id=False))

            answers: dict[int, bytes] = {}
            assemblers: dict[int, isotp.Reassembler] = {}
            deadline = time.monotonic() + self.timeout

            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    msg = await asyncio.wait_for(self._reader.get_message(), remaining)
                except asyncio.TimeoutError:
                    break
                if msg.arbitration_id not in allowed:
                    continue  # some other chatter on the bus, not for us

                ecu = msg.arbitration_id
                result = assemblers.setdefault(ecu, isotp.Reassembler()).feed(bytes(msg.data))
                if result == "flow_control":
                    # A long answer is coming. Tell that ECU "go ahead".
                    # Its request ID is always its response ID minus 8.
                    self.bus.send(
                        can.Message(arbitration_id=ecu - 8, data=isotp.FLOW_CONTROL_CTS, is_extended_id=False)
                    )
                elif isinstance(result, bytes):
                    answers[ecu] = result
                    if not all_ecus and (ecu == ENGINE_RESPONSE_ID or target is not None):
                        break

            if not answers:
                raise ObdError(f"No answer to service {service:02X} {data.hex()}")
            return answers

    # ----------------------------------------------------------- high level
    async def read_pid(self, pid: int) -> bytes:
        """Ask for one live-data value. Returns just the value bytes (A, B, ...)."""
        answers = await self.query(SERVICE_LIVE_DATA, bytes([pid]))
        payload = answers.get(ENGINE_RESPONSE_ID) or next(iter(answers.values()))
        if payload[0] == NEGATIVE_RESPONSE:
            raise ObdError(f"Car refused PID {pid:02X}")
        if payload[0] != SERVICE_LIVE_DATA + 0x40 or payload[1] != pid:
            raise ObdError(f"Unexpected answer {payload.hex()} for PID {pid:02X}")
        return payload[2:]

    async def read_supported(self) -> set[int]:
        """Ask the engine computer which standard live-data PIDs it has."""
        supported: set[int] = set()
        for base in SUPPORT_PIDS:
            if base and base not in supported:
                break   # the previous block said "no more blocks after me"
            supported |= decode_supported(base, await self.read_pid(base))
        return supported

    async def read_enhanced(self, pid: EnhancedPid, target: int) -> float:
        """Ask one computer for a maker-specific value (e.g. Toyota's
        transmission temperature) with service 0x22 and a 2-byte data ID."""
        data_id = pid.data_id.to_bytes(2, "big")
        answers = await self.query(pid.service, data_id, target=target)
        payload = next(iter(answers.values()))
        if payload[0] != pid.service + 0x40 or payload[1:3] != data_id:
            raise ObdError(f"{target:03X} refused data ID {pid.data_id:04X}")
        return pid.decode(payload[3:])

    async def read_monitor_status(self) -> tuple[bool, int]:
        """Returns (check_engine_light_on, number_of_stored_codes)."""
        return decode_monitor_status(await self.read_pid(PID_MONITOR_STATUS))

    async def read_codes(self) -> dict[str, list[str]]:
        """
        Read fault codes from every computer that answers.
        Returns {"stored": [...], "pending": [...]}.
        "Stored" codes turn on the check engine light. "Pending" codes are
        problems seen once that haven't been confirmed yet.
        """
        result: dict[str, list[str]] = {"stored": [], "pending": []}
        for name, service in (("stored", SERVICE_STORED_CODES), ("pending", SERVICE_PENDING_CODES)):
            try:
                answers = await self.query(service, all_ecus=True)
            except ObdError:
                continue  # no computer had anything to say
            for payload in answers.values():
                if payload and payload[0] == service + 0x40:
                    for code in decode_dtc_list(payload[1:]):
                        if code not in result[name]:
                            result[name].append(code)
        return result

    async def clear_codes(self) -> bool:
        """
        Clear fault codes and turn off the check engine light.
        Cars only allow this with the engine off (key on), and it also resets
        the emissions readiness monitors, so the UI asks the driver first.
        """
        answers = await self.query(SERVICE_CLEAR_CODES, all_ecus=True)
        return any(p and p[0] == SERVICE_CLEAR_CODES + 0x40 for p in answers.values())
