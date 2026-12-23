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
# Long lists that rarely change. Each is sent when it changes, not in every
# update: 5,000 songs is about 1 MB, ten times a second. When one is left out,
# the page keeps the one it has (keepLists in ui/app.js; keep the two in step).
BIG_LISTS = (("music", "library"), ("phone", "contacts"))
CAMERA_RETRY_S = 0.5         # wait before starting the camera again after it drops out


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
            on_screen: dict = {}      # the big lists this page already has
            while True:
                # Taken before reading the state, so a change that lands while
                # this update is still being sent brings another one
                changed = unit.store.next_change()
                lists = {name: unit.store.value(*name) for name in BIG_LISTS}
                # ("is": the store swaps in a new list object whenever one changes)
                same = {name for name in BIG_LISTS if name in on_screen and lists[name] is on_screen[name]}
                await ws.send_str(json.dumps(unit.store.snapshot(without=same)))
                on_screen = lists
                await changed.wait()
                await asyncio.sleep(1 / MAX_UPDATES_PER_SECOND)

        pusher = asyncio.create_task(push_updates())
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        unit.take_command(json.loads(msg.data))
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
            # Until the page closes the picture. If the video stops (the USB
            # grabber dropped out, ffmpeg crashed), start it again: the page
            # doesn't ask twice, so otherwise it would stay frozen in reverse.
            while request.transport is not None and not request.transport.is_closing():
                try:
                    async for jpeg in unit.camera_source.frames():
                        await response.write(
                            b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                            + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n"
                        )
                except ConnectionResetError:
                    raise                      # the page has gone, not the camera
                except OSError as exc:
                    log.warning("Camera: %s", exc)
                await asyncio.sleep(CAMERA_RETRY_S)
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
