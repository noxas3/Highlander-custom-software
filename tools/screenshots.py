"""
Take screenshots of every screen using the simulator.

    python -m hamish --sim &          # start the head unit first
    python tools/screenshots.py out/  # then run this

Needs: pip install playwright (uses the installed Chrome/Chromium).
"""

import asyncio
import json
import sys
from pathlib import Path

from playwright.async_api import async_playwright

URL = "http://127.0.0.1:8080/"


async def shoot(out: Path, width: int, height: int, browser) -> None:
    page = await browser.new_page(viewport={"width": width, "height": height})
    await page.goto(URL)
    await page.wait_for_timeout(1500)

    async def cmd(**command):
        # Send a command the same way a tap would
        await page.evaluate(f"send({json.dumps(command)})")
        await page.wait_for_timeout(700)

    async def snap(name):
        await page.screenshot(path=str(out / f"{width}x{height}-{name}.png"))

    await cmd(cmd="climate.auto", on=True)
    await cmd(cmd="music.play", index=1)
    await page.wait_for_timeout(2500)
    await snap("1-music")
    await cmd(cmd="view.set", view="carplay")
    await snap("2-carplay")
    await cmd(cmd="view.set", view="car")
    await snap("3-car-health")
    await cmd(cmd="sim.reverse")
    await page.wait_for_timeout(1200)
    await snap("4-reverse-camera")
    await cmd(cmd="sim.reverse")
    await page.wait_for_timeout(4000)
    await cmd(cmd="view.set", view="car")
    await page.click("#clear-codes")
    await page.wait_for_timeout(300)
    await snap("5-clear-codes-confirm")
    await page.click("#overlay-buttons button")  # Cancel
    await cmd(cmd="sim.key")
    await page.wait_for_timeout(1500)
    await snap("6-key-off")
    await cmd(cmd="sim.key")
    await page.wait_for_timeout(1500)
    await cmd(cmd="view.set", view="system")
    await snap("7-updates")
    await page.close()


async def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch(executable_path="/usr/bin/google-chrome")
        await shoot(out, 1280, 800, browser)
        await shoot(out, 1920, 720, browser)
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1] if len(sys.argv) > 1 else "screenshots")))
