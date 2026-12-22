"""
Tire pressures, from the car's own tire sensors, with a cheap USB radio.

Each tire's valve has a sensor that radios its pressure and temperature to
the car every minute or so (315 MHz in the US). An RTL-SDR USB stick and
the free program rtl_433 hear those messages too:

    rtl_433 -d 1 -f 315M -R 88 -R 110 -F json

(-R 88 and -R 110 are rtl_433's two Toyota tire-sensor decoders. The stick
number is [tpms] device; the optional FM radio uses stick 0.)

Which sensors are OURS? Every car nearby is heard too. A sensor is
counted as one of Hamish's tires once it has been heard in 3 different
minutes while driving over 15 mph: a car next to us at a light doesn't
pass that, and one passing on the highway is gone in seconds. The four
learned IDs are saved (tpms.json), so after the first drive they show up
as soon as they're heard. After new tires or sensors, the screen command
"tpms.relearn" forgets them and learns again.

Which tire is which (front left...) can't be told from the radio, so the
screen shows the four pressures and warns about the lowest. A low tire
(under [tpms] low_psi, 30 by default; Hamish's door sticker says 36)
raises an amber warning (hamish/alerts.py).

Off by default: needs a second RTL-SDR stick ([tpms] enabled = true).
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import shutil
import time
from pathlib import Path

from .state import StateStore

log = logging.getLogger(__name__)

TIRES = 4
LEARN_MINUTES = 3        # heard in this many different minutes while moving = ours
LEARN_SPEED_MPH = 15
STALE_SECONDS = 15 * 60  # no message from a tire for 15 min: its number is too old to show
KPA_TO_PSI = 0.145038


def parse_message(line: str) -> dict | None:
    """One line of rtl_433 JSON -> {id, psi, temp_c}, or None if it isn't a
    Toyota tire sensor message."""
    try:
        msg = json.loads(line)
    except ValueError:
        return None
    if not isinstance(msg, dict) or msg.get("type") != "TPMS" or "Toyota" not in str(msg.get("model", "")):
        return None
    try:
        if "pressure_PSI" in msg:
            psi = float(msg["pressure_PSI"])
        elif "pressure_kPa" in msg:
            psi = float(msg["pressure_kPa"]) * KPA_TO_PSI
        else:
            return None
    except (TypeError, ValueError):
        return None          # the pressure isn't a number: a garbled message
    if not math.isfinite(psi):
        return None
    return {"id": str(msg.get("id")), "psi": round(psi, 1), "temp_c": msg.get("temperature_C")}


class TpmsService:
    def __init__(self, config, store: StateStore, clock=time.monotonic) -> None:
        self.config = config
        self.store = store
        self.clock = clock      # a stopwatch, not the time of day: GPS or Wi-Fi can correct that by months
        self.path = Path(config.path)
        self.ours: list[str] = self._load()          # learned sensor IDs (up to 4)
        self.readings: dict[str, dict] = {}           # id -> {psi, temp_c, at}
        self._minutes_heard: dict[str, set[int]] = {} # candidate id -> minutes heard while moving
        store.update("tpms", enabled=config.enabled, tires=[], learned=len(self.ours), low=[],
                     low_psi=config.low_psi)

    # ------------------------------------------------------ one message
    def heard(self, msg: dict) -> None:
        now = self.clock()
        sensor = msg["id"]
        if sensor not in self.ours:
            self._maybe_learn(sensor, now)
        if sensor in self.ours:
            self.readings[sensor] = {"psi": msg["psi"], "temp_c": msg.get("temp_c"), "at": now}
            self._publish()

    def _maybe_learn(self, sensor: str, now: float) -> None:
        if len(self.ours) >= TIRES:
            return   # all four known: ignore other cars
        speed = self.store.value("car", "speed_mph") or 0
        if speed < LEARN_SPEED_MPH:
            return
        minutes = self._minutes_heard.setdefault(sensor, set())
        minutes.add(int(now // 60))
        if len(minutes) >= LEARN_MINUTES:
            self.ours.append(sensor)
            log.info("Tire sensor %s learned as one of ours (%d of %d)", sensor, len(self.ours), TIRES)
            self._save()

    def relearn(self) -> None:
        """New tires or sensors: forget the four and learn again while driving."""
        self.ours, self.readings, self._minutes_heard = [], {}, {}
        self._save()
        self._publish()

    def _publish(self) -> None:
        now = self.clock()
        tires = []
        for sensor in self.ours:
            r = self.readings.get(sensor)
            fresh = r is not None and now - r["at"] < STALE_SECONDS
            tires.append({"id": sensor, "psi": r["psi"] if fresh else None,
                          "temp_c": r["temp_c"] if fresh else None})
        low = [t["psi"] for t in tires if t["psi"] is not None and t["psi"] < self.config.low_psi]
        known = [t["psi"] for t in tires if t["psi"] is not None]
        self.store.update("tpms", tires=tires, learned=len(self.ours), low=low,
                          lowest_psi=min(known) if known else None)

    # --------------------------------------------------- rtl_433 process
    async def run(self) -> None:
        if not self.config.enabled:
            return
        if not shutil.which("rtl_433"):
            log.error("rtl_433 isn't installed: no tire pressures (sudo apt install rtl-433)")
            self.store.update("tpms", enabled=False)
            return
        cmd = ["rtl_433", "-d", str(self.config.device), "-f", self.config.frequency,
               "-R", "88", "-R", "110", "-F", "json", "-M", "level"]
        while True:
            proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE,
                                                        stderr=asyncio.subprocess.DEVNULL)
            try:
                assert proc.stdout
                async for raw in proc.stdout:
                    msg = parse_message(raw.decode(errors="replace"))
                    if msg:
                        self.heard(msg)
                    self._publish()   # also ages out old readings
            finally:
                if proc.returncode is None:
                    proc.kill()
            log.warning("rtl_433 stopped (stick unplugged?); trying again in 10 s")
            await asyncio.sleep(10)

    # --------------------------------------------------------- saving
    def _load(self) -> list[str]:
        try:
            return [str(s) for s in json.loads(self.path.read_text()).get("sensors", [])][:TIRES]
        except (OSError, ValueError, AttributeError, TypeError):   # missing or damaged
            return []

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"sensors": self.ours}))
        except OSError as exc:
            log.warning("Couldn't save tire sensors: %s", exc)
