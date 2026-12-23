"""
How lines of text get to and from the Pico.

Two versions with the same methods:
  * SerialTransport: the real USB serial port in the car.
  * (hamish/sim/pico.py) SimulatedPico: a pretend Pico for the desk.

The rest of the climate code only uses `readline()`, `write()` and
`close()`, so it doesn't care which one it's given.
"""

from __future__ import annotations

import asyncio
import logging
import threading

log = logging.getLogger(__name__)


class SerialTransport:
    """Reads and writes lines on a serial port using a background thread."""

    def __init__(self, port: str, baud: int = 115200, name: str = "pico") -> None:
        import serial  # imported here so the simulator doesn't need pyserial

        self.name = name   # "pico" or "gps": only used in log messages

        # timeout=0.2 lets the reader thread check regularly if it should stop
        # write_timeout: if the Pico stops reading, give up on that line (an
        # OSError) instead of freezing the whole program until it wakes up
        self._serial = serial.Serial(port, baud, timeout=0.2, write_timeout=0.05)
        self._loop = asyncio.get_running_loop()
        self._lines: asyncio.Queue[str] = asyncio.Queue()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._reader, name=f"{name}-serial", daemon=True)
        self._thread.start()

    def _reader(self) -> None:
        """Runs in a thread: read lines and hand them to the asyncio side."""
        while not self._stop.is_set():
            try:
                raw = self._serial.readline()
            except Exception as exc:  # USB unplugged
                log.warning("%s serial read failed: %s", self.name, exc)
                self._loop.call_soon_threadsafe(self._lines.put_nowait, "\x00DISCONNECTED")
                return
            if raw:
                text = raw.decode("ascii", errors="replace").strip()
                self._loop.call_soon_threadsafe(self._lines.put_nowait, text)

    async def readline(self) -> str:
        line = await self._lines.get()
        if line == "\x00DISCONNECTED":
            raise ConnectionError(f"{self.name} disconnected")
        return line

    def write(self, line: str) -> None:
        self._serial.write((line + "\n").encode("ascii"))

    def close(self) -> None:
        self._stop.set()
        self._serial.close()
