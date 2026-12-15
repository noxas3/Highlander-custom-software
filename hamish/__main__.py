"""
Start the head unit.

    python -m hamish --sim                     # on a desk, everything simulated
    python -m hamish --config /etc/hamish.toml # in the car

Then open http://127.0.0.1:8080 (the Pi's kiosk browser does this at boot).
"""

from __future__ import annotations

import argparse
import asyncio
import logging

from aiohttp import web

from .app import HeadUnit
from .config import load_config
from .server import build_app


async def main_async(args) -> None:
    config = load_config(args.config, simulate=True if args.sim else None)
    if args.port:
        config.server.port = args.port

    unit = HeadUnit(config)
    await unit.start()

    runner = web.AppRunner(build_app(unit))
    await runner.setup()
    site = web.TCPSite(runner, config.server.host, config.server.port)
    await site.start()
    logging.info("Head unit ready on http://%s:%d %s", config.server.host, config.server.port,
                 "(SIMULATION)" if config.simulate else "")
    try:
        await asyncio.Event().wait()  # run until Ctrl+C / systemd stops us
    finally:
        await runner.cleanup()
        await unit.stop()


def main() -> None:
    parser = argparse.ArgumentParser(description="Hamish head unit")
    parser.add_argument("--sim", action="store_true", help="simulate the car (no hardware needed)")
    parser.add_argument("--config", help="path to a TOML settings file")
    parser.add_argument("--port", type=int, help="web server port (default 8080)")
    parser.add_argument("--debug", action="store_true", help="more detailed logging")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        asyncio.run(main_async(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
