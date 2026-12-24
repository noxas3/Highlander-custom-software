"""
Reading NMEA sentences, the plain-text lines every GPS receiver sends.

A USB GPS dongle sends a few lines a second like:

    $GNRMC,061523.00,A,3949.69800,N,09834.77000,W,0.03,,181226,,,A*44
    $GNGGA,061523.00,3949.69800,N,09834.77000,W,1,08,1.02,450.1,M,-24.0,M,,*75

Only two kinds are needed:
  RMC  "recommended minimum": fix valid or not, position, speed, heading, date and time (UTC)
  GGA  "fix data": how many satellites, height above sea level

The two letters after "$" say which satellite systems were used (GP = GPS,
GN = several, GL = GLONASS...); they don't matter here.
Every line ends in "*" and a checksum, so a garbled line is thrown away.
"""

from __future__ import annotations

import datetime as dt
import math

KNOTS_TO_MPH = 1.150779
METRES_TO_FEET = 3.28084


def checksum_ok(line: str) -> bool:
    """The two hex digits after "*" = all the characters between "$" and "*" XORed together."""
    if not line.startswith("$") or "*" not in line:
        return False
    body, _, given = line[1:].partition("*")
    calc = 0
    for ch in body:
        calc ^= ord(ch)
    try:
        return calc == int(given[:2], 16)
    except ValueError:
        return False


def to_degrees(value: str, hemisphere: str) -> float | None:
    """NMEA writes 39 degrees 49.698 minutes as "3949.698"; turn that into 39.82830.
    South and west come out negative."""
    if not value or hemisphere not in ("N", "S", "E", "W"):
        return None
    try:
        raw = float(value)
    except ValueError:
        return None
    degrees = int(raw // 100)
    minutes = raw - degrees * 100
    result = degrees + minutes / 60.0
    if not abs(result) <= 180:      # (also catches "nan" and "inf")
        return None
    return -result if hemisphere in ("S", "W") else result


def _number(text: str) -> float:
    """float(), but "nan" and "inf" (which float() accepts) are errors too."""
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"not a usable number: {text}")
    return value


def _utc(time_text: str, date_text: str) -> dt.datetime | None:
    """hhmmss(.ss) + ddmmyy -> a UTC date and time."""
    try:
        return dt.datetime.strptime(date_text + time_text[:6], "%d%m%y%H%M%S").replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def parse(line: str) -> dict | None:
    """One NMEA line -> a dict of what it says, or None (other kinds, or garbled)."""
    line = line.strip()
    if not checksum_ok(line):
        return None
    try:
        return _read_fields(line)
    except ValueError:
        # The checksum is only one byte, so about 1 garbled line in 256 passes
        # it by luck and has letters where a number should be
        return None


def _read_fields(line: str) -> dict | None:
    """The values in a line whose checksum was right. Raises ValueError if
    something that should be a number isn't one."""
    fields = line[1:line.index("*")].split(",")
    kind = fields[0][2:]          # "GNRMC" -> "RMC"
    if kind == "RMC" and len(fields) >= 10:
        lat, lon = to_degrees(fields[3], fields[4]), to_degrees(fields[5], fields[6])
        # "A" = the GPS has a fix. Without a readable position it's no use to us.
        valid = fields[2] == "A" and lat is not None and lon is not None
        speed = _number(fields[7]) * KNOTS_TO_MPH if fields[7] else None
        heading = _number(fields[8]) if fields[8] else None
        return {"type": "RMC", "valid": valid,
                "lat": lat if valid else None,
                "lon": lon if valid else None,
                "speed_mph": speed if valid else None,
                "heading": heading if valid else None,
                "utc": _utc(fields[1], fields[9]) if valid else None}
    if kind == "GGA" and len(fields) >= 10:
        quality = int(fields[6]) if fields[6].isdecimal() else 0
        sats = int(fields[7]) if fields[7].isdecimal() else 0
        altitude = _number(fields[9]) * METRES_TO_FEET if fields[9] and quality > 0 else None
        return {"type": "GGA", "fix": quality > 0, "sats": sats, "altitude_ft": altitude}
    return None


def make_sentence(body: str) -> str:
    """Add "$", the checksum and "*" around a sentence body (used by the pretend GPS and tests)."""
    calc = 0
    for ch in body:
        calc ^= ord(ch)
    return f"${body}*{calc:02X}"


def format_position(lat: float, lon: float) -> tuple[str, str, str, str]:
    """Decimal degrees -> NMEA's ddmm.mmmm text and N/S, dddmm.mmmm and E/W."""
    def part(value: float, width: int) -> str:
        value = abs(value)
        degrees = int(value)
        return f"{degrees:0{width}d}{(value - degrees) * 60:08.5f}"
    return part(lat, 2), "N" if lat >= 0 else "S", part(lon, 3), "E" if lon >= 0 else "W"
