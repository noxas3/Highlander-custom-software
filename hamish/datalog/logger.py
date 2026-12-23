"""
Drive log: every drive saved as a text file, for looking at later on a PC.

While the key is on, the car's readings are written down once a second.
At key-off the drive is finished off as one text file:

    drive-2026-12-15_0742.txt
    -----------------------------------------------------------------
    HAMISH DRIVE REPORT                     (the same as the screen)
    distance, time, MPG, fuel used, range, health checks, fault codes
    -----------------------------------------------------------------
    time      speed_mph  rpm  coolant_f  battery_v ...   (one line per second)
    07:42:03  0          712  64         14.1      ...

The data part is tab-separated, so Excel, Google Sheets, Python or any
spreadsheet opens it straight into columns (paste it, or rename to .tsv).

Files are saved in the "outbox" folder; the NAS uploader (nas.py) sends
them home and moves them to "sent". Only the newest files are kept on the
Pi, so the SD card never fills up.

Power cuts: rows are added to an unfinished file every 10 s, so at most
10 s are lost. A drive left unfinished (no key-off) is finished off at the
next start and marked "(cut short)".
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from pathlib import Path

from ..state import StateStore

log = logging.getLogger(__name__)

# The columns written once a second: (heading, section, key, decimals)
COLUMNS = [
    ("speed_mph", "car", "speed_mph", 0),
    ("rpm", "car", "rpm", 0),
    ("coolant_f", "car", "coolant_f", 0),
    ("battery_v", "car", "battery_v", 2),
    ("intake_f", "car", "intake_f", 0),
    ("outside_f", "car", "ambient_f", 0),
    ("throttle_pct", "car", "throttle_pct", 0),
    ("load_pct", "car", "load_pct", 0),
    ("maf_gps", "car", "maf_gps", 2),
    ("fuel_pct", "fuel", "level_pct", 1),
    ("mpg_now", "fuel", "instant_mpg", 1),
    ("range_mi", "fuel", "range_miles", 0),
    # The route, from the USB GPS (blank without one, or without a fix)
    ("lat", "gps", "lat", 5),
    ("lon", "gps", "lon", 5),
]
FLUSH_EVERY = 10          # seconds between writes to the unfinished file
UNFINISHED = "current-drive.part"
MAX_WAITING_ROWS = 600    # if the card can't be written, keep at most 10 min of rows in memory


class DriveLogger:
    def __init__(self, store: StateStore, folder: str | Path, keep: int = 50) -> None:
        self.store = store
        self.folder = Path(folder)
        self.outbox = self.folder / "outbox"     # waiting to go to the NAS
        self.sent = self.folder / "sent"         # already on the NAS (newest few kept)
        self.keep = keep
        try:
            for d in (self.outbox, self.sent):
                d.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            log.warning("Can't make the drive folders: %s", exc)
        self._rescue_unfinished()
        self.part = self.folder / UNFINISHED
        self.begin()

    def begin(self) -> None:
        """Start a new drive file (at start-up, or when the key comes back on)."""
        self.started = dt.datetime.now()
        self._rows: list[str] = []               # rows not yet written to the .part file
        self._finished = False
        # The drive's start time, then the column headings
        try:
            self.part.write_text(f"#start {self.started.isoformat(timespec='seconds')}\n"
                                 + "time\t" + "\t".join(c[0] for c in COLUMNS) + "\n")
        except OSError as exc:       # SD card full or failing: drive on without a log
            log.warning("Can't log this drive: %s", exc)
            self._finished = True

    # ------------------------------------------------------------ recording
    def sample(self) -> None:
        """Write down this second's readings (only while the car is answering)."""
        if not self.store.value("car", "online"):
            return
        values = []
        for _heading, section, key, decimals in COLUMNS:
            v = self.store.value(section, key)
            values.append("" if v is None else f"{v:.{decimals}f}")
        self._rows.append(dt.datetime.now().strftime("%H:%M:%S") + "\t" + "\t".join(values))

    def flush(self) -> None:
        if self._finished:
            self._rows.clear()                   # not logging: don't pile rows up in memory
        elif self._rows:
            with open(self.part, "a") as fh:
                fh.write("\n".join(self._rows) + "\n")
            self._rows.clear()

    def retime(self, jump_s: float) -> None:
        """The clock was just corrected by this many seconds (GPS, at start-up).
        Move this drive's start time and the times already written by the same
        amount, so the file's name and every row show the real time."""
        if self._finished or abs(jump_s) < 1:
            return
        shift = dt.timedelta(seconds=jump_s)
        self.started += shift

        def fix_row(row: str) -> str:
            stamp, tab, rest = row.partition("\t")
            try:
                moved = (dt.datetime.strptime(stamp, "%H:%M:%S") + shift).strftime("%H:%M:%S")
            except ValueError:
                return row                       # the headings line, or not a row
            return moved + tab + rest

        self._rows = [fix_row(r) for r in self._rows]
        try:
            lines = self.part.read_text().splitlines()
        except OSError:
            return
        fixed = [f"#start {self.started.isoformat(timespec='seconds')}" if ln.startswith("#start ") else fix_row(ln)
                 for ln in lines]
        try:
            self.part.write_text("\n".join(fixed) + "\n")
        except OSError as exc:
            log.warning("Couldn't correct the times in the drive file: %s", exc)

    # ------------------------------------------------------------ finishing
    def finish(self, report: dict) -> Path | None:
        """Key-off: turn the drive into its text file in the outbox."""
        if self._finished:
            return None
        self.flush()
        self._finished = True
        path = self._write(self.part, report, cut_short=False)
        self._tidy()
        return path

    def _write(self, part: Path, report: dict | None, cut_short: bool) -> Path | None:
        # errors="replace": a power cut can leave garbage bytes in the file
        lines = part.read_text(errors="replace").splitlines()
        start = getattr(self, "started", None) or dt.datetime.now()
        if lines and lines[0].startswith("#start "):
            try:
                start = dt.datetime.fromisoformat(lines[0][7:])
            except ValueError:
                pass
            lines = lines[1:]
        if len(lines) <= 1 and not report:
            part.unlink(missing_ok=True)        # nothing was recorded: no file
            return None
        name = f"drive-{start:%Y-%m-%d_%H%M}{'-cut-short' if cut_short else ''}.txt"
        out = self.outbox / name
        text = format_report(report, start, cut_short) + "\n".join(lines) + "\n"
        tmp = out.with_suffix(".tmp")
        tmp.write_text(text)
        tmp.replace(out)
        part.unlink(missing_ok=True)
        log.info("Drive saved as %s", out)
        return out

    def _rescue_unfinished(self) -> None:
        """A .part file left from last time = the power was cut mid-drive."""
        part = self.folder / UNFINISHED
        if part.exists():
            try:
                self._write(part, None, cut_short=True)
            except OSError as exc:
                log.warning("Could not rescue the last drive: %s", exc)

    def _tidy(self) -> None:
        """Keep only the newest `keep` files that are already on the NAS."""
        sent = sorted(self.sent.glob("drive-*.txt"))
        for old in sent[:-self.keep] if len(sent) > self.keep else []:
            old.unlink(missing_ok=True)

    async def run(self) -> None:
        tick = 0
        while True:
            await asyncio.sleep(1.0)
            if self.store.value("power", "state", "on") != "on":
                continue    # key off: the drive is over
            self.sample()
            tick += 1
            if tick % FLUSH_EVERY == 0:
                try:
                    await asyncio.to_thread(self.flush)
                except OSError as exc:           # SD card full: the rows wait for the next try
                    log.warning("Couldn't write the drive file: %s", exc)
                    del self._rows[:-MAX_WAITING_ROWS]


def format_report(report: dict | None, start: dt.datetime, cut_short: bool) -> str:
    """The summary at the top of the file: the same as the screen's drive report."""
    line = "-" * 72
    out = [line, "HAMISH DRIVE REPORT", f"Started: {start:%A %d %B %Y, %I:%M %p}"]
    if cut_short or not report:
        out += ["", "This drive was cut short (power lost before key-off), so there is",
                "no summary. The readings below were saved up to the power cut.", line, ""]
        return "\n".join(out) + "\n"

    def val(key, unit=""):
        v = report.get(key)
        return "--" if v is None else f"{v}{unit}"

    def where(label, pos):
        """A GPS position with a map link (nothing without a GPS)."""
        if not pos:
            return []
        lat, lon = pos
        return [f"{label + ':':<16}{lat:.5f}, {lon:.5f}  "
                f"https://www.openstreetmap.org/?mlat={lat:.5f}&mlon={lon:.5f}#map=16/{lat:.5f}/{lon:.5f}"]

    out += [
        "",
        f"Distance:       {val('distance_miles', ' mi')}",
        f"Driving time:   {val('moving_minutes', ' min')}",
        f"Average:        {val('average_mpg', ' mpg')}",
        f"Fuel used:      {val('fuel_used_gallons', ' gal')}",
        f"Range left:     {val('range_miles', ' mi')}",
        f"Towing:         {'yes' if report.get('towing') else 'no'}",
        *where("Started at", report.get("start_position")),
        *where("Ended at", report.get("end_position")),
        "",
        "Health check:" + ("  all good" if report.get("all_ok") else ""),
    ]
    for c in report.get("checks", []):
        mark = "-" if c.get("missing") else ("OK" if c["ok"] else "!!")
        out.append(f"  [{mark:>2}] {c['name']:<20} {c['detail']}")
    out += ["", "Fault codes:"]
    codes = report.get("codes") or []
    if not codes:
        out.append("  none")
    for c in codes:
        new = "  NEW this drive" if c.get("new") else ""
        out.append(f"  {c['code']}  {c.get('text', '')}  ({'confirmed' if c['kind'] == 'stored' else 'pending'}){new}")
    out += [line, "", "Readings, one line per second (tab-separated):", ""]
    return "\n".join(out) + "\n"
