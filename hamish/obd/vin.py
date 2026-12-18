"""
The car's VIN: which car the head unit is in, and which engine it has.

Why the engine matters: the two ways of asking Toyota's transmission for
its temperature are known from different engines (0x22 0x1627 from V6
Tacomas, 0x21 0x82 from 4-cylinder ones). A 2019 Highlander came with a
2.7 L 4-cylinder or a 3.5 V6, so knowing which one Hamish has tells us
which question to ask first.

  * Offline, from the VIN itself: the maker (first 3 letters) and the
    model year (10th letter). Toyota doesn't publish what each other
    letter means, so the engine isn't guessed from it.
  * Online (Wi-Fi at home): the US government's free VIN decoder (NHTSA
    vPIC) gives the engine's cylinders and size. The answer is saved, so
    it is only looked up once per car.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

log = logging.getLogger(__name__)

NHTSA_URL = "https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValues/{vin}?format=json"

# 10th VIN letter -> model year (2010-2039; I, O, Q, U, Z and 0 are never used)
_YEAR_LETTERS = "ABCDEFGHJKLMNPRSTVWXY123456789"
MAKERS = {"5TD": "Toyota (USA, SUV)", "JTE": "Toyota (Japan, SUV)", "JTM": "Toyota (Japan, SUV)",
          "4T1": "Toyota (USA, car)", "5TF": "Toyota (USA, truck)", "JTD": "Toyota (Japan, car)"}


def model_year(vin: str) -> int | None:
    """2010-2039 from the 10th letter (the 30-year cycle repeats, so a car
    this new is assumed)."""
    if len(vin) != 17 or vin[9] not in _YEAR_LETTERS:
        return None
    return 2010 + _YEAR_LETTERS.index(vin[9])


def maker(vin: str) -> str:
    return MAKERS.get(vin[:3], "unknown maker")


def engine_from_nhtsa(answer: dict) -> str:
    """'v6' / '4cyl' / '' from an NHTSA DecodeVinValues answer."""
    try:
        cylinders = int(float(answer["Results"][0].get("EngineCylinders") or 0))
    except (KeyError, IndexError, ValueError, TypeError):
        return ""
    return {6: "v6", 4: "4cyl"}.get(cylinders, "")


class VinInfo:
    """Remembers what's known about each VIN in a small JSON file."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        try:
            self.known: dict = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.known = {}

    def engine(self, vin: str) -> str:
        return self.known.get(vin, {}).get("engine", "")

    async def look_up(self, vin: str, fetch=None) -> str:
        """Ask NHTSA for the engine once (needs internet). Returns '' if unknown.
        fetch(url) -> dict can be swapped out in tests."""
        if self.engine(vin):
            return self.engine(vin)
        try:
            answer = await (fetch or _fetch_json)(NHTSA_URL.format(vin=vin))
        except Exception as exc:   # no internet in the car most of the time: try again next drive
            log.info("VIN look-up not possible right now: %s", exc)
            return ""
        engine = engine_from_nhtsa(answer)
        if engine:
            self.known[vin] = {"engine": engine}
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(json.dumps(self.known, indent=1))
            except OSError as exc:
                log.warning("Couldn't save VIN info: %s", exc)
        return engine


async def _fetch_json(url: str) -> dict:
    import aiohttp

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
        async with session.get(url) as response:
            response.raise_for_status()
            return await response.json(content_type=None)
