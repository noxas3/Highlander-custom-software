"""
USB GPS (from the TrailCurrent review; their GPS is the "Bearing" module).
Three jobs:

  1. The right time. The Pi 4 has no clock battery: away from Wi-Fi it
     starts up with the time it was last switched off, so drive files could
     carry the wrong date. GPS time is exact, so once per start-up the Pi's
     clock is set from it if it's more than 2 minutes out (this needs the
     sudoers rule from deploy/install.sh). The drive being recorded is then
     re-timed to match (DriveLogger.retime).
  2. Where: position, speed and heading, for the screen and the drive files.
  3. The route: latitude and longitude go into each drive file's readings
     once a second, and the drive report says where the drive started and
     ended, with a map link.

Any USB GPS that sends standard NMEA works, for example the common u-blox 7
or 8 dongles. With [gps] device = "auto" it is found in /dev/serial/by-id by
a name containing GPS, GNSS or u-blox (the Pico's name has none of those);
otherwise give the port. Unplugging and plugging back in is fine: it's
looked for again every 10 seconds.

No position is ever kept when there is no fix: the numbers go blank rather
than show an old place as if it were current.

In the simulator a pretend GPS (SimGps) drives a pretend route from the
middle of the USA at the pretend car's speed. It never touches the clock.

The state the screen sees ("gps"):
    present  a GPS is plugged in      fix  it knows where it is
    lat, lon, speed_mph, heading, altitude_ft   (None without a fix)
    sats     satellites in use        clock_set_at  when the clock was corrected, or None
    message  plain words for Settings > Data
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import math
import re
import shlex
import time
from pathlib import Path

from ..config import GpsConfig
from ..state import StateStore
from . import nmea

log = logging.getLogger(__name__)

SEARCH_EVERY_S = 10        # how often to look for a GPS that isn't plugged in
SILENT_LIMIT_S = 5         # a GPS talks every second; 5 s of silence = it's gone
BY_ID = Path("/dev/serial/by-id")
GPS_NAME = re.compile(r"gps|gnss|u-?blox", re.IGNORECASE)
NO_POSITION = {"fix": False, "lat": None, "lon": None, "speed_mph": None, "heading": None, "altitude_ft": None}


def find_device(setting: str, folder: Path = BY_ID) -> str:
    """The GPS's serial port: the one given, or ("auto") the first USB serial
    device whose name says GPS, GNSS or u-blox. Raises LookupError if none."""
    if setting != "auto":
        return setting
    try:
        names = sorted(p.name for p in folder.iterdir())
    except OSError:
        names = []
    for name in names:
        if GPS_NAME.search(name):
            return str(folder / name)
    raise LookupError("No GPS plugged in")


class SimGps:
    """Pretend GPS for the desk simulator: sends the same NMEA lines a real
    one does, from a position that moves at the pretend car's speed and turns
    with its steering wheel. Starts in Lebanon, Kansas (the middle of the
    lower 48 states)."""

    def __init__(self, world) -> None:
        self.world = world
        self.lat, self.lon, self.heading = 39.8283, -98.5795, 90.0
        self._waiting: list[str] = []

    async def readline(self) -> str:
        if not self._waiting:
            await asyncio.sleep(1.0)              # a real GPS reports once a second
            self._move(1.0)
            self._waiting = self._sentences()
        return self._waiting.pop(0)

    def _move(self, seconds: float) -> None:
        speed = self.world.speed_mph
        if speed > 1:
            self.heading = (self.heading - self.world.steer_deg * 0.02 * seconds) % 360
        miles = speed * seconds / 3600
        self.lat += miles * math.cos(math.radians(self.heading)) / 69.0      # 69 miles per degree of latitude
        self.lon += miles * math.sin(math.radians(self.heading)) / (69.0 * math.cos(math.radians(self.lat)))

    def _sentences(self) -> list[str]:
        utc = dt.datetime.now(dt.timezone.utc)
        lat, ns, lon, ew = nmea.format_position(self.lat, self.lon)
        knots = self.world.speed_mph / nmea.KNOTS_TO_MPH
        when = f"{utc:%H%M%S}.00"
        return [nmea.make_sentence(f"GNGGA,{when},{lat},{ns},{lon},{ew},1,09,0.9,450.0,M,-24.0,M,,"),
                nmea.make_sentence(f"GNRMC,{when},A,{lat},{ns},{lon},{ew},{knots:.2f},{self.heading:.1f},"
                                   f"{utc:%d%m%y},,,A")]

    def close(self) -> None:
        pass


class GpsService:
    def __init__(self, config: GpsConfig, store: StateStore, *, open_source=None,
                 manage_clock: bool = True, on_clock_set=None, now=time.time) -> None:
        """open_source() -> (line source, its name): how to reach the GPS
        (default: the USB serial port). on_clock_set(seconds) is told when the
        clock was corrected, and by how much."""
        self.config = config
        self.store = store
        self.open_source = open_source or self._open_serial
        self.manage_clock = manage_clock
        self.on_clock_set = on_clock_set
        self.now = now
        self.clock_checked = False               # once per start-up
        store.update("gps", present=False, sats=0, clock_set_at=None, device=None,
                     message="Looking for a GPS...", **NO_POSITION)

    # ---------------------------------------------------------- the lines
    def feed(self, line: str) -> float | None:
        """Take one line from the GPS. Returns GPS time (epoch seconds) when the
        clock should be checked against it, else None."""
        msg = nmea.parse(line)
        if msg is None:
            return None
        if msg["type"] == "GGA":
            alt = msg["altitude_ft"]
            self.store.update("gps", sats=msg["sats"], altitude_ft=None if alt is None else round(alt))
            return None
        if not msg["valid"]:
            # No fix (indoors, garage, just switched on): blank, never an old position
            if self.store.value("gps", "fix") or self.store.value("gps", "lat") is not None:
                self.store.update("gps", **NO_POSITION)
            self.store.update("gps", message="Looking for satellites...")
            return None
        self.store.update("gps", fix=True, lat=round(msg["lat"], 6), lon=round(msg["lon"], 6),
                          speed_mph=None if msg["speed_mph"] is None else round(msg["speed_mph"], 1),
                          heading=None if msg["heading"] is None else round(msg["heading"]),
                          message="")
        if self.manage_clock and not self.clock_checked and msg["utc"] is not None:
            self.clock_checked = True
            return msg["utc"].timestamp()
        return None

    # ---------------------------------------------------------- the clock
    async def fix_clock(self, gps_epoch: float) -> None:
        """Set the Pi's clock from GPS time if it's more than a little out."""
        jump = gps_epoch - self.now()
        if abs(jump) <= self.config.clock_tolerance_s:
            return                                # already right (Wi-Fi time, or a short stop)
        command = shlex.split(self.config.clock_command.format(epoch=int(gps_epoch)))
        try:
            proc = await asyncio.create_subprocess_exec(*command, stdout=asyncio.subprocess.DEVNULL,
                                                        stderr=asyncio.subprocess.PIPE)
            _out, err = await asyncio.wait_for(proc.communicate(), 10)
            ok = proc.returncode == 0
        except (OSError, asyncio.TimeoutError) as exc:
            ok, err = False, str(exc).encode()
        if not ok:
            log.warning("Couldn't set the clock from GPS: %s", err.decode(errors="replace").strip())
            self.store.update("gps", message="Couldn't set the clock from GPS (run deploy/install.sh again)")
            return
        log.info("Clock set from GPS (it was %.0f s out)", jump)
        self.store.update("gps", clock_set_at=dt.datetime.now().strftime("%H:%M"))
        if self.on_clock_set:
            self.on_clock_set(jump)

    # ---------------------------------------------------------- the device
    def _open_serial(self):
        from ..climate.transport import SerialTransport   # pyserial; same reader as the Pico link
        port = find_device(self.config.device)
        return SerialTransport(port, self.config.baud, name="gps"), Path(port).name

    async def run(self) -> None:
        if not self.config.device:
            self.store.update("gps", message="GPS switched off ([gps] device is empty)")
            return
        while True:
            try:
                source, name = self.open_source()
            except (OSError, LookupError, ImportError) as exc:
                self.store.update("gps", present=False, device=None,
                                  message="No GPS plugged in" if isinstance(exc, LookupError) else f"GPS: {exc}",
                                  **NO_POSITION)
                await asyncio.sleep(SEARCH_EVERY_S)
                continue
            self.store.update("gps", present=True, device=name, message="Looking for satellites...")
            try:
                while True:
                    line = await asyncio.wait_for(source.readline(), SILENT_LIMIT_S)
                    gps_epoch = self.feed(line)
                    if gps_epoch is not None:
                        await self.fix_clock(gps_epoch)
            except (ConnectionError, OSError, asyncio.TimeoutError) as exc:
                log.info("GPS stopped talking: %s", exc or "no data")
            finally:
                source.close()
            self.store.update("gps", present=False, device=None, message="GPS unplugged", **NO_POSITION)
            await asyncio.sleep(2)
