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


def frame_type(data: bytes) -> int:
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

    def feed(self, data: bytes):
        kind = frame_type(data)

        if kind == SINGLE:
            length = data[0] & 0x0F
            return bytes(data[1 : 1 + length])

        if kind == FIRST:
            self._expected = ((data[0] & 0x0F) << 8) | data[1]
            self._buffer = bytearray(data[2:8])
            self._next_seq = 1
            return "flow_control"

        if kind == CONSECUTIVE:
            seq = data[0] & 0x0F
            if seq != (self._next_seq & 0x0F):
                raise ValueError(f"ISO-TP frame out of order: got {seq}, wanted {self._next_seq & 0x0F}")
            self._next_seq += 1
            self._buffer.extend(data[1:8])
            if len(self._buffer) >= self._expected:
                return bytes(self._buffer[: self._expected])
            return None

        return None  # flow control frames from the other side are ignored here
