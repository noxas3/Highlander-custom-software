"""
Backup camera.

Two parts:

1. WHEN to show the camera (CameraService):
   Reverse gear on -> show the camera full screen, straight away.
   Reverse off -> keep showing it a few more seconds, then go back to
   whatever was on screen. The driver can also open it by hand.
   The reverse signal comes from the harness reverse wire, read by the Pico.

2. WHERE the pictures come from (a "frame source"):
   * FfmpegCamera: the real USB video capture stick. ffmpeg reads the
     composite video and turns it into a stream of JPEG pictures.
   * TestPatternCamera: drawn pictures for the desk simulator.

The web page shows the pictures as an MJPEG stream (a never-ending series of
JPEGs), which every browser can display in a plain <img> tag. The guide lines
are drawn by the web page on top, so they can be adjusted without touching
the video.
"""

from __future__ import annotations

import asyncio
import io
import logging
import math
import time
from typing import AsyncIterator

from ..config import CameraConfig
from ..state import StateStore

log = logging.getLogger(__name__)

JPEG_START = b"\xff\xd8"  # every JPEG file starts with these two bytes...
JPEG_END = b"\xff\xd9"    # ...and ends with these two


class CameraService:
    """Decides when the camera view should be on screen."""

    def __init__(self, config: CameraConfig, store: StateStore) -> None:
        self.config = config
        self.store = store
        self._linger: asyncio.Task | None = None
        self._manual = False
        store.update("camera", active=False, reason="")
        store.subscribe(self._on_change)

    def _on_change(self, section: str, data: dict) -> None:
        if section != "io":
            return
        reverse = data.get("reverse", False)
        if reverse:
            # Cancel any "turn off soon" timer and show the camera now
            if self._linger:
                self._linger.cancel()
                self._linger = None
            self.store.update("camera", active=True, reason="reverse")
        elif self.store.value("camera", "reason") == "reverse" and self._linger is None:
            self._linger = asyncio.get_running_loop().create_task(self._turn_off_later())

    async def _turn_off_later(self) -> None:
        await asyncio.sleep(self.config.linger_seconds)
        self._linger = None
        if not self.store.value("io", "reverse"):
            self.store.update("camera", active=self._manual, reason="manual" if self._manual else "")

    def set_manual(self, on: bool) -> None:
        """The driver tapped the camera button."""
        self._manual = on
        if not self.store.value("io", "reverse"):
            self.store.update("camera", active=on, reason="manual" if on else "")


# =========================================================== frame sources
class FfmpegCamera:
    """Real camera: runs ffmpeg and cuts its output into separate JPEGs."""

    def __init__(self, config: CameraConfig) -> None:
        self.config = config

    async def frames(self) -> AsyncIterator[bytes]:
        c = self.config
        process = await asyncio.create_subprocess_exec(
            "ffmpeg", "-loglevel", "error",
            "-f", "v4l2", "-video_size", f"{c.width}x{c.height}", "-framerate", str(c.fps),
            "-i", c.device,
            "-vf", "yadif",          # composite video is interlaced; this smooths the comb lines
            "-f", "mjpeg", "-q:v", "6", "-",
            stdout=asyncio.subprocess.PIPE,
        )
        buffer = b""
        try:
            while True:
                chunk = await process.stdout.read(65536)
                if not chunk:
                    break
                buffer += chunk
                # Pull out every complete JPEG in the buffer
                while True:
                    start = buffer.find(JPEG_START)
                    end = buffer.find(JPEG_END, start + 2)
                    if start < 0 or end < 0:
                        break
                    yield buffer[start : end + 2]
                    buffer = buffer[end + 2 :]
        finally:
            if process.returncode is None:
                process.kill()


class TestPatternCamera:
    """Simulator camera: draws a simple 'driveway' picture that moves."""

    def __init__(self, config: CameraConfig) -> None:
        self.config = config

    def draw(self, t: float) -> bytes:
        from PIL import Image, ImageDraw

        w, h = self.config.width, self.config.height
        img = Image.new("RGB", (w, h), (70, 78, 86))
        d = ImageDraw.Draw(img)
        d.rectangle([0, 0, w, h * 0.38], fill=(120, 150, 180))      # sky
        d.rectangle([0, h * 0.38, w, h * 0.45], fill=(60, 95, 60))   # hedge
        # driveway stripes that slide toward the viewer, so it looks like we're moving
        offset = (t * 60) % 80
        for y in range(int(h * 0.45), h, 80):
            yy = y + offset
            d.rectangle([w * 0.1, yy, w * 0.9, yy + 6], fill=(95, 100, 108))
        # a parked "car" behind us
        cx = w / 2 + 40 * math.sin(t / 3)
        d.rounded_rectangle([cx - 120, h * 0.3, cx + 120, h * 0.5], radius=18, fill=(150, 30, 30))
        d.text((12, 10), time.strftime("SIM CAMERA %H:%M:%S"), fill=(255, 255, 255))
        out = io.BytesIO()
        img.save(out, format="JPEG", quality=70)
        return out.getvalue()

    async def frames(self) -> AsyncIterator[bytes]:
        start = time.monotonic()
        while True:
            yield self.draw(time.monotonic() - start)
            await asyncio.sleep(1 / self.config.fps)
