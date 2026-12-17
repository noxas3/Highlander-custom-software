"""
A tiny ISO-TP (ISO 15765-2) helper.

A CAN message carries at most 8 bytes. When an answer is longer (for
example a list of 5 fault codes = 11 bytes), the car splits it up:

  First Frame (FF)       "this is 11 bytes long, here are the first 6"
     -> we reply with a Flow Control (FC) frame: "OK, send the rest"
  Consecutive Frame (CF) "part 1: next 7 bytes"
  Consecutive Frame (CF) "part 2: next 7 bytes" ... until done

Short answers (7 bytes or less) fit in one Single Frame (SF).

The first nibble (half-byte) of every frame says which type it is:
  0 = single, 1 = first, 2 = consecutive, 3 = flow control.

This file only builds and reads these frames. It doesn't send anything,
which keeps it easy to test.
"""

from __future__ import annotations

SINGLE, FIRST, CONSECUTIVE, FLOW_CONTROL = 0, 1, 2, 3

# "Continue to send, no limit on block size, no delay between frames"
FLOW_CONTROL_CTS = bytes([0x30, 0x00, 0x00, 0, 0, 0, 0, 0])


class IsoTpError(ValueError):
    """A frame that breaks the ISO-TP rules: too short, a bad length, or a
    multi-frame answer arriving out of order. The caller treats this as
    "that answer was garbage", never as a crash.

    It is a ValueError so older code that caught ValueError still works."""


def frame_type(data: bytes) -> int:
    if not data:
        raise IsoTpError("empty CAN frame")
    return data[0] >> 4


def pad(data: bytes) -> bytes:
    """OBD2 frames are always 8 bytes; unused bytes are filled with 0x00/0x55/0xAA."""
    return data + bytes(8 - len(data))


def make_single_frame(payload: bytes) -> bytes:
    """Wrap a payload of up to 7 bytes in a single frame."""
    if len(payload) > 7:
        raise ValueError("single frame payload must be 7 bytes or less")
    return pad(bytes([len(payload)]) + payload)


def split_into_frames(payload: bytes) -> list[bytes]:
    """
    Split a payload into ISO-TP frames (used by the simulated car).
    Returns a single frame, or a first frame followed by consecutive frames.
    """
    if len(payload) <= 7:
        return [make_single_frame(payload)]

    length = len(payload)
    frames = [bytes([0x10 | (length >> 8), length & 0xFF]) + payload[:6]]
    rest = payload[6:]
    sequence = 1
    while rest:
        chunk, rest = rest[:7], rest[7:]
        frames.append(pad(bytes([0x20 | (sequence & 0x0F)]) + chunk))
        sequence += 1
    return frames


class Reassembler:
    """
    Puts a multi-frame answer back together.

    Feed it frames one at a time with `feed()`. It returns:
      * "flow_control" when the caller must send a Flow Control frame now
      * the full payload (bytes) when the message is complete
      * None while still waiting for more frames
    """

    def __init__(self) -> None:
        self._buffer = bytearray()
        self._expected = 0
        self._next_seq = 1
        self._in_progress = False   # True between a First Frame and the last part

    def reset(self) -> None:
        """Forget a half-received answer (after an error)."""
        self.__init__()

    def feed(self, data: bytes):
        """Take one CAN frame. Raises IsoTpError for a broken frame; the
        reassembler is reset first, so the next good answer still works."""
        try:
            return self._feed(bytes(data))
        except IsoTpError:
            self.reset()
            raise

    def _feed(self, data: bytes):
        kind = frame_type(data)

        if kind == SINGLE:
            # Byte 0 low nibble = how many payload bytes follow (1..7).
            length = data[0] & 0x0F
            if length == 0 or length > 7 or len(data) < 1 + length:
                raise IsoTpError(f"bad single frame {data.hex()}")
            if self._in_progress:
                # A new answer started before the old one finished: drop the old one
                self.reset()
            return data[1 : 1 + length]

        if kind == FIRST:
            # Bytes 0-1 = 12-bit total length; a First Frame is always a full
            # 8-byte frame, and only used for answers longer than 7 bytes.
            if len(data) < 8:
                raise IsoTpError(f"first frame too short {data.hex()}")
            expected = ((data[0] & 0x0F) << 8) | data[1]
            if expected <= 7:
                raise IsoTpError(f"first frame with length {expected} (should be a single frame)")
            self._expected = expected
            self._buffer = bytearray(data[2:8])
            self._next_seq = 1
            self._in_progress = True
            return "flow_control"

        if kind == CONSECUTIVE:
            if not self._in_progress:
                # A "part 2" with no "part 1" before it: nothing to add it to
                raise IsoTpError("consecutive frame without a first frame")
            seq = data[0] & 0x0F
            if seq != (self._next_seq & 0x0F):
                raise IsoTpError(f"ISO-TP frame out of order: got {seq}, wanted {self._next_seq & 0x0F}")
            if len(data) < 2:
                raise IsoTpError("empty consecutive frame")
            self._next_seq += 1
            self._buffer.extend(data[1:8])
            if len(self._buffer) >= self._expected:
                payload = bytes(self._buffer[: self._expected])
                self.reset()   # ready for the next answer
                return payload
            return None

        if kind == FLOW_CONTROL:
            return None  # flow control frames from the other side are ignored here
        raise IsoTpError(f"unknown frame type {kind} in {data.hex()}")
