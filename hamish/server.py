"""
The small web server inside the head unit.

The touchscreen is a web page shown full screen by the browser (Chromium in
kiosk mode on the Pi). This server:
  * serves that page (the files in ui/)
  * keeps a WebSocket open to it: pushes the latest state whenever it
    changes, and receives the driver's taps as commands
  * streams the backup camera as MJPEG at /camera.mjpg

It only listens on 127.0.0.1 (the Pi itself), so nobody on a network can
reach it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from aiohttp import WSMsgType, web

from .app import HeadUnit

log = logging.getLogger(__name__)

UI_DIR = Path(__file__).resolve().parent.parent / "ui"
MAX_UPDATES_PER_SECOND = 10  # plenty for a smooth screen, light on the Pi


def build_app(unit: HeadUnit) -> web.Application:
    app = web.Application()

    async def index(_request):
        return web.FileResponse(UI_DIR / "index.html")

    async def websocket(request):
        ws = web.WebSocketResponse(heartbeat=10)
        await ws.prepare(request)
        log.info("Screen connected")

        async def push_updates():
            # Send everything once, then again whenever something changes
            while True:
                await ws.send_str(json.dumps(unit.store.snapshot()))
                await unit.store.wait_for_change()
                await asyncio.sleep(1 / MAX_UPDATES_PER_SECOND)

        pusher = asyncio.create_task(push_updates())
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        await unit.handle_command(json.loads(msg.data))
                    except json.JSONDecodeError:
                        log.warning("Screen sent something that isn't JSON")
        finally:
            pusher.cancel()
            log.info("Screen disconnected")
        return ws

    async def camera_stream(request):
        """MJPEG: one HTTP response that keeps sending JPEGs, separated by a boundary line."""
        response = web.StreamResponse(
            headers={"Content-Type": "multipart/x-mixed-replace; boundary=frame", "Cache-Control": "no-cache"}
        )
        await response.prepare(request)
        try:
            async for jpeg in unit.camera_source.frames():
                await response.write(
                    b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                    + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n"
                )
        except (ConnectionResetError, asyncio.CancelledError):
            pass  # the screen closed the camera view
        return response

    async def state(_request):
        """Plain JSON of the current state. Handy for debugging from a laptop."""
        return web.json_response(unit.store.snapshot())

    app.router.add_get("/", index)
    app.router.add_get("/ws", websocket)
    app.router.add_get("/camera.mjpg", camera_stream)
    async def startup_image(_request):
        """The driver's own startup picture (Settings > Theme), if loaded."""
        path = unit.startup_image.current()
        if path is None:
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Cache-Control": "no-cache"})

    app.router.add_get("/api/state", state)
    app.router.add_get("/startup-image", startup_image)
    app.router.add_static("/ui/", UI_DIR)
    return app
