"""
Record-and-replay testing: record real drives in the car, replay them at a desk.

Why: testing in the car takes a drive (and usage). A recording lets the
whole program run against a real drive again and again on a laptop:

    python -m hamish --replay drive-20261218-093000.rec.gz            # real speed
    python -m hamish --replay drive-20261218-093000.rec.gz --speed 4  # 4x faster

RECORDING (in the car, [record] enabled = true, the default)
  One file per drive (from program start until it stops) in
  /opt/hamish/recordings, gzip text, newest 20 kept. Each line is

      <seconds since start> CAN <id hex> <data hex>     a CAN frame
      <seconds since start> PICO <the line>             a line from the Pico

  Only the CAN messages the program understands are kept (the car's
  broadcasts we decode, the steering angle, and every OBD question and
  answer), which keeps a drive to a few MB. [record] all_can = true keeps
  everything, for working out new messages.

REPLAYING (at a desk)
  * The Pico's lines come back at the same moments, so the key, reverse,
    headlights, trailer plug and wheel buttons all happen as they did.
  * The car's broadcasts are sent again on the pretend CAN bus.
  * OBD questions are answered with the answer the real car gave to the
    same question closest to that moment in the drive (the program may not
    ask in exactly the same order as it did in the car).
  The rest (music, phone, GPS) runs in simulation as usual.
"""

from __future__ import annotations

import asyncio
import bisect
import gzip
import logging
import threading
import time
import zlib
from dataclasses import dataclass, field
from pathlib import Path

import can

from .camera.steering import STEERING_ID
from .canbus.signals import MESSAGES
from .obd import isotp

log = logging.getLogger(__name__)

FLUSH_SECONDS = 2.0   # a power cut loses at most this much of the recording


# --------------------------------------------------------------- CAN IDs
def is_request_id(can_id: int) -> bool:
    """OBD questions: 0x7DF (everyone), 0x7E0-0x7E7, and Toyota's 0x700-0x707 (e.g. 0x701)."""
    return can_id == 0x7DF or 0x7E0 <= can_id <= 0x7E7 or 0x700 <= can_id <= 0x707


def is_answer_id(can_id: int) -> bool:
    """OBD answers come back on the question's ID + 8 (0x7E8-0x7EF, 0x708-0x70F)."""
    return 0x7E8 <= can_id <= 0x7EF or 0x708 <= can_id <= 0x70F


def worth_recording(can_id: int) -> bool:
    """The CAN messages the program actually uses."""
    return can_id in MESSAGES or can_id == STEERING_ID or is_request_id(can_id) or is_answer_id(can_id)


# ------------------------------------------------------------- recording
class Recorder:
    """Writes one drive's CAN frames and Pico lines into a .rec.gz file."""

    def __init__(self, folder: str, keep: int = 20, all_can: bool = False, clock=time.monotonic) -> None:
        self.folder = Path(folder)
        self.keep = keep
        self.all_can = all_can
        self.clock = clock
        self.path: Path | None = None
        self._file = None
        self._start = 0.0
        self._last_flush = 0.0
        self._lock = threading.Lock()     # CAN frames arrive on python-can's thread
        self._notifier: can.Notifier | None = None
        self._bus: can.BusABC | None = None

    def open(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self._tidy()
        self.path = self.folder / time.strftime("drive-%Y%m%d-%H%M%S.rec.gz")
        self._file = gzip.open(self.path, "wt", encoding="utf-8")
        self._start = self._last_flush = self.clock()
        log.info("Recording this drive to %s", self.path)

    def listen_to_can(self, interface: str, channel: str) -> None:
        """Open our own read-only view of the CAN bus (SocketCAN lets several
        programs listen at once, and shows us the OBD questions we send too)."""
        try:
            self._bus = can.Bus(interface=interface, channel=channel)
            self._notifier = can.Notifier(self._bus, [self.can_frame])
        except Exception as exc:   # no CAN HAT: record the Pico lines only
            log.warning("Recording without CAN: %s", exc)

    def can_frame(self, msg: can.Message) -> None:
        if self.all_can or worth_recording(msg.arbitration_id):
            self._write(f"CAN {msg.arbitration_id:03X} {bytes(msg.data).hex()}")

    def pico_line(self, line: str) -> None:
        line = line.strip()
        if line:
            self._write(f"PICO {line}")

    def _write(self, text: str) -> None:
        with self._lock:
            if self._file is None:
                return
            now = self.clock()
            try:
                self._file.write(f"{now - self._start:.3f} {text}\n")
                if now - self._last_flush >= FLUSH_SECONDS:
                    # gzip's flush is a "sync flush": everything so far stays
                    # readable even if the power is cut before the file is closed
                    self._file.flush()
                    self._last_flush = now
            except OSError as exc:
                # SD card full: stop recording. This must not raise, or the
                # Pico link (key, reverse gear) would take it for its own error
                log.warning("Stopped recording this drive: %s", exc)
                self._close_file()

    def close(self) -> None:
        if self._notifier:
            self._notifier.stop()
        if self._bus:
            self._bus.shutdown()
        with self._lock:
            self._close_file()

    def _close_file(self) -> None:
        """Close the file if it's open (the caller holds the lock)."""
        file, self._file = self._file, None
        if file:
            try:
                file.close()
            except OSError as exc:       # the last bit didn't fit on the card
                log.warning("Recording cut short: %s", exc)

    def _tidy(self) -> None:
        """Keep only the newest recordings (one more is about to be added)."""
        old = sorted(self.folder.glob("drive-*.rec.gz"))
        for path in old[: max(0, len(old) - (self.keep - 1))]:
            path.unlink(missing_ok=True)


# ----------------------------------------------------- reading a recording
@dataclass
class Recording:
    pico: list[tuple[float, str]] = field(default_factory=list)              # (time, line)
    broadcasts: list[tuple[float, int, bytes]] = field(default_factory=list)  # (time, id, data)
    # (question ID, question bytes) -> [(time, answer ID, answer bytes), ...] in time order
    answers: dict[tuple[int, bytes], list[tuple[float, int, bytes]]] = field(default_factory=dict)

    @property
    def length(self) -> float:
        times = [t for t, _ in self.pico[-1:]] + [t for t, _, _ in self.broadcasts[-1:]]
        return max(times, default=0.0)

    def answer(self, can_id: int, question: bytes, at: float) -> tuple[int, bytes] | None:
        """The car's answer to this question nearest to time `at` (None = it never answered)."""
        found = self.answers.get((can_id, question))
        if not found:
            return None
        times = [t for t, _, _ in found]
        i = bisect.bisect_right(times, at)
        # The latest answer at or before `at`; before the first answer, use the first
        _, answer_id, payload = found[max(0, i - 1)]
        return answer_id, payload


def load_recording(path: str | Path) -> Recording:
    """Read a .rec.gz (or plain .rec) file. A file cut short by a power cut
    is read up to where it stops."""
    rec = Recording()
    opener = gzip.open if str(path).endswith(".gz") else open
    last_question: dict[int, tuple[int, bytes]] = {}   # answer ID -> the question it answers
    reassembler: dict[int, isotp.Reassembler] = {}
    try:
        with opener(path, "rt", encoding="utf-8") as fh:
            for raw in fh:
                parts = raw.rstrip("\n").split(" ", 2)
                if len(parts) < 3:
                    continue
                try:
                    t = float(parts[0])
                except ValueError:
                    continue
                if parts[1] == "PICO":
                    rec.pico.append((t, parts[2]))
                elif parts[1] == "CAN":
                    _read_can(rec, t, parts[2], last_question, reassembler)
    except (EOFError, gzip.BadGzipFile, zlib.error):
        log.warning("Recording %s ends early (power cut?); replaying what's there", path)
    return rec


def _read_can(rec, t, text, last_question, reassembler) -> None:
    id_text, _, data_text = text.partition(" ")
    try:
        can_id, data = int(id_text, 16), bytes.fromhex(data_text)
    except ValueError:
        return
    if is_request_id(can_id):
        if data and isotp.frame_type(data) == isotp.SINGLE:
            question = data[1 : 1 + (data[0] & 0x0F)]
            if can_id == 0x7DF:   # asked everyone: any engine-range computer may answer
                for answer_id in range(0x7E8, 0x7F0):
                    last_question[answer_id] = (can_id, question)
            else:
                last_question[can_id + 8] = (can_id, question)
        return   # flow-control frames from the tester are not needed
    if is_answer_id(can_id):
        r = reassembler.setdefault(can_id, isotp.Reassembler())
        try:
            payload = r.feed(data)
        except isotp.IsoTpError:
            return
        if isinstance(payload, bytes) and can_id in last_question:
            rec.answers.setdefault(last_question[can_id], []).append((t, can_id, payload))
        return
    rec.broadcasts.append((t, can_id, data))


# -------------------------------------------------- replaying: the "car"
class ReplayClock:
    """Replay time: seconds into the recording, at the chosen speed."""

    def __init__(self, speed: float = 1.0) -> None:
        self.speed = speed
        self._start = time.monotonic()

    def now(self) -> float:
        return (time.monotonic() - self._start) * self.speed


class ReplayEcu:
    """Plays the car's side of the CAN bus back on the pretend (virtual) bus:
    the broadcasts at their times, and recorded answers to OBD questions.
    Runs in its own thread, like the simulator's pretend engine computer."""

    def __init__(self, recording: Recording, clock: ReplayClock, channel: str = "hamish-sim") -> None:
        self.rec = recording
        self.clock = clock
        self.bus = can.Bus(interface="virtual", channel=channel)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="replay-ecu", daemon=True)
        self._pending: list[bytes] = []     # rest of a long answer, sent after flow control
        self._pending_id = 0x7E8
        self.answered = 0                   # tests check this

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=1)
        self.bus.shutdown()

    def _run(self) -> None:
        next_index = 0
        while not self._stop.is_set():
            # 1. Broadcasts whose time has come
            now = self.clock.now()
            while next_index < len(self.rec.broadcasts) and self.rec.broadcasts[next_index][0] <= now:
                _, can_id, data = self.rec.broadcasts[next_index]
                self.bus.send(can.Message(arbitration_id=can_id, data=data, is_extended_id=False))
                next_index += 1
            # 2. OBD questions from the program
            msg = self.bus.recv(timeout=0.005)
            if msg is None or not is_request_id(msg.arbitration_id):
                continue
            data = bytes(msg.data)
            kind = isotp.frame_type(data)
            if kind == isotp.FLOW_CONTROL:
                for frame in self._pending:
                    self._send(self._pending_id, frame)
                self._pending = []
                continue
            if kind != isotp.SINGLE:
                continue
            found = self.rec.answer(msg.arbitration_id, data[1 : 1 + (data[0] & 0x0F)], self.clock.now())
            if found is None:
                continue   # the car never answered this: stay silent, like the car
            answer_id, payload = found
            frames = isotp.split_into_frames(payload)
            self._pending_id = answer_id
            self._send(answer_id, frames[0])
            self._pending = frames[1:]
            self.answered += 1

    def _send(self, can_id: int, data: bytes) -> None:
        self.bus.send(can.Message(arbitration_id=can_id, data=data, is_extended_id=False))


class ReplayPico:
    """Stands in for the Pico's USB serial link (readline / write / close),
    giving back the recorded lines at the moments they arrived."""

    def __init__(self, recording: Recording, clock: ReplayClock) -> None:
        self.lines = recording.pico
        self.clock = clock
        self._index = 0
        self.received: list[str] = []      # what the program sent the Pico

    async def readline(self) -> str:
        if self._index >= len(self.lines):
            await asyncio.Event().wait()   # the recording is over: go quiet
        t, line = self.lines[self._index]
        wait = (t - self.clock.now()) / self.clock.speed
        if wait > 0:
            await asyncio.sleep(wait)
        self._index += 1
        return line

    def write(self, line: str) -> None:
        self.received.append(line)          # HB, HOLD, SHUTDOWN: nothing to do in a replay

    def close(self) -> None:
        pass
