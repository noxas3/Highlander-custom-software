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
    """Raised when the car doesn't answer, or answers with an error.
    The three kinds below say WHY, so callers can treat them differently."""


class ObdTimeout(ObdError):
    """Nobody answered in time. Could be a one-off miss on a busy bus, the
    car being off, or (for live data) a PID this car doesn't have: OBD2 says
    a computer should stay silent when asked for a PID it doesn't know."""


class ObdRefused(ObdError):
    """A computer answered "no" (negative response 0x7F). `code` is its
    reason byte, e.g. 0x12/0x31 = "I don't have that", 0x22 = "not now"."""

    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


class ObdProtocolError(ObdError):
    """An answer came back but was garbled: too short, wrong PID, or a
    multi-frame answer with parts missing / out of order."""


# Negative response reason codes that mean "this computer doesn't have it"
# (as opposed to "busy, ask again later")
NRC_NOT_SUPPORTED = {0x11, 0x12, 0x31}


def _refusal(payload: bytes, what: str) -> ObdRefused:
    """Build an ObdRefused from a 7F <service> <reason> answer."""
    code = payload[2] if len(payload) >= 3 else None
    reason = f" (reason {code:02X})" if code is not None else ""
    return ObdRefused(f"Car refused {what}{reason}", code)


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
        # Garbled answers seen during the last query: {ecu_response_id: what was wrong}.
        # read_codes uses this to say "partly read" instead of "all clear".
        self.last_errors: dict[int, str] = {}

    def close(self) -> None:
        self._notifier.stop()

    # ------------------------------------------------------------ low level
    def _drain(self) -> None:
        """Throw away any old messages so we only read answers to THIS question."""
        while not self._reader.buffer.empty():
            old = self._reader.buffer.get_nowait()
            if isinstance(old, Exception):
                # python-can's reader thread puts the error here when it stops
                # for good. Throwing it away would leave us deaf: raise it, so
                # the bus is closed and opened again
                raise old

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
            self.last_errors = {}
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
                try:
                    result = assemblers.setdefault(ecu, isotp.Reassembler()).feed(bytes(msg.data))
                except isotp.IsoTpError as exc:
                    # A broken or out-of-order frame. Note it and keep
                    # listening: the reassembler has reset itself, and other
                    # computers' answers (or a re-sent one) can still arrive.
                    self.last_errors[ecu] = str(exc)
                    log.debug("OBD: garbled frame from %03X: %s", ecu, exc)
                    continue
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
                if self.last_errors:
                    # Something answered, but only with garbage
                    raise ObdProtocolError(f"Garbled answer to service {service:02X} {data.hex()}: "
                                           + "; ".join(self.last_errors.values()))
                raise ObdTimeout(f"No answer to service {service:02X} {data.hex()}")
            return answers

    # ----------------------------------------------------------- high level
    async def read_pid(self, pid: int, length: int | None = None) -> bytes:
        """Ask for one live-data value. Returns just the value bytes (A, B, ...).

        length = how many value bytes the PID should have. If the answer is
        shorter, it's garbled (ObdProtocolError) rather than decoded from
        whatever bytes happen to be there."""
        answers = await self.query(SERVICE_LIVE_DATA, bytes([pid]))
        payload = answers.get(ENGINE_RESPONSE_ID) or next(iter(answers.values()))
        if not payload:
            raise ObdProtocolError(f"Empty answer for PID {pid:02X}")
        if payload[0] == NEGATIVE_RESPONSE:
            raise _refusal(payload, f"PID {pid:02X}")
        if len(payload) < 2 or payload[0] != SERVICE_LIVE_DATA + 0x40 or payload[1] != pid:
            raise ObdProtocolError(f"Unexpected answer {payload.hex()} for PID {pid:02X}")
        value = payload[2:]
        if length is not None:
            if len(value) < length:
                raise ObdProtocolError(f"PID {pid:02X} answer too short: {payload.hex()} "
                                       f"(wanted {length} data bytes)")
            value = value[:length]
        return value

    async def read_supported(self) -> set[int]:
        """Ask the engine computer which standard live-data PIDs it has."""
        supported: set[int] = set()
        for base in SUPPORT_PIDS:
            if base and base not in supported:
                break   # the previous block said "no more blocks after me"
            supported |= decode_supported(base, await self.read_pid(base, 4))
        return supported

    async def read_enhanced(self, pid: EnhancedPid, target: int) -> float:
        """Ask one computer for a maker-specific value (e.g. Toyota's
        transmission temperature) with service 0x22 and a 2-byte data ID
        (or Toyota's older service 0x21 and a 1-byte ID)."""
        data_id = pid.data_id.to_bytes(pid.id_bytes, "big")
        answers = await self.query(pid.service, data_id, target=target)
        payload = next(iter(answers.values()))
        if payload[:1] == bytes([NEGATIVE_RESPONSE]):
            raise _refusal(payload, f"data ID {pid.data_id:04X} at {target:03X}")
        start = 1 + pid.id_bytes   # where the value starts, after the reply byte and the ID
        if len(payload) < start or payload[0] != pid.service + 0x40 or payload[1:start] != data_id:
            raise ObdProtocolError(f"{target:03X} sent {payload.hex()} for data ID {pid.data_id:04X}")
        if len(payload) < start + pid.length:
            raise ObdProtocolError(f"{target:03X} answer too short for data ID {pid.data_id:04X}")
        return pid.decode(payload[start : start + pid.length])

    async def read_vin(self) -> str:
        """The car's 17-character VIN (service 09, item 02)."""
        answers = await self.query(0x09, bytes([0x02]))
        payload = answers.get(ENGINE_RESPONSE_ID) or next(iter(answers.values()))
        if payload[:2] != bytes([0x49, 0x02]):
            raise ObdProtocolError(f"VIN answer looks wrong: {payload.hex()}")
        # CAN cars put a "number of items" byte (01) before the 17 letters
        text = payload[3:] if len(payload) >= 20 else payload[2:]
        vin = text.decode("ascii", "replace").strip("\x00 ")
        if len(vin) != 17:
            raise ObdProtocolError(f"VIN should be 17 characters, got {vin!r}")
        return vin

    async def read_monitor_status(self) -> tuple[bool, int]:
        """Returns (check_engine_light_on, number_of_stored_codes)."""
        return decode_monitor_status(await self.read_pid(PID_MONITOR_STATUS, 1))

    async def read_codes(self) -> dict:
        """
        Read fault codes from every computer that answers.

        "Stored" codes turn on the check engine light. "Pending" codes are
        problems seen once that haven't been confirmed yet.

        Returns {"stored": [...], "pending": [...], "status": {...}, "problems": [...]}.
        status["stored"] / status["pending"] says how that read went:
          "ok"        every computer that answered gave a proper list
                      (an empty list here really means "no codes")
          "partial"   some computers answered properly, others refused or
                      sent garbage, so codes may be missing
          "no answer" nobody answered: we know NOTHING, not "no codes"
          "refused"   every answer was a "no"
          "garbled"   every answer was broken
        problems = short notes for the screen saying what went wrong.
        """
        result: dict = {"stored": [], "pending": [], "status": {}, "problems": []}
        for name, service in (("stored", SERVICE_STORED_CODES), ("pending", SERVICE_PENDING_CODES)):
            try:
                answers = await self.query(service, all_ecus=True)
            except ObdTimeout:
                result["status"][name] = "no answer"
                result["problems"].append(f"{name} codes: no answer")
                continue
            except ObdProtocolError as exc:
                result["status"][name] = "garbled"
                result["problems"].append(f"{name} codes: garbled answer")
                log.warning("OBD: %s", exc)
                continue

            good = bad = 0
            refused = 0
            # Computers whose answer got mangled on the way count as "bad" too
            bad += len([ecu for ecu in self.last_errors if ecu not in answers])
            for ecu, payload in answers.items():
                if payload[:1] == bytes([NEGATIVE_RESPONSE]):
                    refused += 1
                    continue
                if len(payload) < 2 or payload[0] != service + 0x40:
                    bad += 1
                    continue
                # payload = [service+0x40, how many codes, 2 bytes per code...]
                count = payload[1]
                if len(payload) - 2 < count * 2:
                    # Says "3 codes" but only has room for 2: some are missing
                    bad += 1
                    result["problems"].append(f"{name} codes: answer from {ecu:03X} cut short")
                good += 1   # still use the codes it did send
                for code in decode_dtc_list(payload[1:]):
                    if code not in result[name]:
                        result[name].append(code)
            if good and not (bad or refused):
                result["status"][name] = "ok"
            elif good:
                result["status"][name] = "partial"
                if refused:
                    result["problems"].append(f"{name} codes: {refused} computer(s) refused")
                if bad and not any(p.startswith(f"{name} codes: answer from") for p in result["problems"]):
                    result["problems"].append(f"{name} codes: {bad} garbled answer(s)")
            else:
                result["status"][name] = "refused" if refused else "garbled"
                result["problems"].append(f"{name} codes: {result['status'][name]}")
        return result

    async def clear_codes(self) -> bool:
        """
        Clear fault codes and turn off the check engine light.
        Cars only allow this with the engine off (key on), and it also resets
        the emissions readiness monitors, so the UI asks the driver first.
        """
        answers = await self.query(SERVICE_CLEAR_CODES, all_ecus=True)
        return any(p and p[0] == SERVICE_CLEAR_CODES + 0x40 for p in answers.values())
