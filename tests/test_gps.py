"""USB GPS (hamish/gps): reading NMEA lines, finding the dongle, setting the
clock, and the route in the drive report and drive files."""

import asyncio
import datetime as dt

import pytest

from hamish.config import GpsConfig
from hamish.datalog.logger import DriveLogger, format_report
from hamish.gps import nmea
from hamish.gps.service import GpsService, find_device
from hamish.report import DriveReport
from hamish.state import StateStore

# A real line from u-blox's documentation (checks the checksum maths)
UBLOX_EXAMPLE = "$GPRMC,083559.00,A,4717.11437,N,00833.91522,E,0.004,77.52,091202,,,A*57"


def rmc(lat=39.8283, lon=-98.5795, valid=True, knots=26.07, when="061523.00", date="181226"):
    la, ns, lo, ew = nmea.format_position(lat, lon)
    return nmea.make_sentence(f"GNRMC,{when},{'A' if valid else 'V'},{la if valid else ''},{ns if valid else ''},"
                              f"{lo if valid else ''},{ew if valid else ''},{knots if valid else ''},90.0,{date},,,A")


# ------------------------------------------------------------------- NMEA
def test_reading_nmea_lines():
    assert nmea.checksum_ok(UBLOX_EXAMPLE)
    assert not nmea.checksum_ok(UBLOX_EXAMPLE.replace("4717", "4718"))   # garbled: thrown away
    fix = nmea.parse(UBLOX_EXAMPLE)
    assert fix["valid"] and fix["lat"] == pytest.approx(47.285240, abs=1e-6)
    assert fix["lon"] == pytest.approx(8.565254, abs=1e-6)
    assert fix["utc"] == dt.datetime(2002, 12, 9, 8, 35, 59, tzinfo=dt.timezone.utc)
    west = nmea.parse(rmc())
    assert west["lon"] == pytest.approx(-98.5795) and west["speed_mph"] == pytest.approx(30.0, abs=0.01)
    assert nmea.parse(rmc(valid=False))["valid"] is False
    gga = nmea.parse(nmea.make_sentence("GNGGA,061523.00,3949.69800,N,09834.77000,W,1,08,1.02,450.1,M,-24.0,M,,"))
    assert gga["fix"] and gga["sats"] == 8 and gga["altitude_ft"] == pytest.approx(1476.7, abs=0.1)
    assert nmea.parse(nmea.make_sentence("GPGSV,3,1,11,03,03,111,00")) is None   # other kinds are ignored


def test_finding_the_dongle(tmp_path):
    (tmp_path / "usb-Raspberry_Pi_Pico_hamish-climate-if00").touch()
    with pytest.raises(LookupError):
        find_device("auto", tmp_path)                                   # the Pico is not a GPS
    (tmp_path / "usb-u-blox_AG_-_www.u-blox.com_u-blox_7_-_GPS_GNSS_Receiver-if00").touch()
    assert find_device("auto", tmp_path).endswith("u-blox_7_-_GPS_GNSS_Receiver-if00")
    assert find_device("/dev/ttyACM1", tmp_path) == "/dev/ttyACM1"      # a port given in the config


# ---------------------------------------------------------- position, clock
def make_gps(**kwargs):
    store = StateStore()
    return GpsService(GpsConfig(**kwargs.pop("config", {})), store, **kwargs), store


def test_no_fix_means_no_position():
    gps, store = make_gps()
    assert gps.feed(rmc()) is not None                     # first fix: time to check the clock
    assert store.value("gps", "fix") and store.value("gps", "lat") == pytest.approx(39.8283)
    gps.feed(rmc(valid=False))                             # into a garage
    assert store.value("gps", "fix") is False and store.value("gps", "lat") is None
    assert gps.feed(rmc()) is None                         # clock is only checked once per start-up


async def test_clock_is_set_when_it_is_out():
    jumps = []
    gps_time = dt.datetime(2026, 12, 18, 6, 15, 23, tzinfo=dt.timezone.utc).timestamp()
    # Pi clock 3 days behind (it kept the time it was switched off)
    gps, store = make_gps(config={"clock_command": "true {epoch}"}, on_clock_set=jumps.append,
                          now=lambda: gps_time - 3 * 86400)
    await gps.fix_clock(gps.feed(rmc()))
    assert jumps == [pytest.approx(3 * 86400)]
    assert store.value("gps", "clock_set_at") is not None

    # Already right (Wi-Fi time): left alone
    gps2, store2 = make_gps(config={"clock_command": "false {epoch}"}, now=lambda: gps_time + 5)
    await gps2.fix_clock(gps2.feed(rmc()))
    assert store2.value("gps", "clock_set_at") is None and store2.value("gps", "message") == ""

    # The command fails (sudoers rule missing): said in plain words
    gps3, store3 = make_gps(config={"clock_command": "false {epoch}"}, now=lambda: gps_time - 600)
    await gps3.fix_clock(gps3.feed(rmc()))
    assert "install.sh" in store3.value("gps", "message")


def test_simulator_never_touches_the_clock():
    gps, _ = make_gps(manage_clock=False)
    assert gps.feed(rmc()) is None


# ------------------------------------------------------ report and drive file
def test_route_in_report_and_drive_file():
    store = StateStore()
    store.update("car", online=True, speed_mph=30, rpm=1500)
    store.update("codes", stored=[], pending=[], status="ok", message="Checked")
    store.update("fuel", drive_miles=3.0, drive_mpg=20.0, drive_gallons=0.15, range_miles=200)
    rep = DriveReport(store)
    store.update("gps", fix=True, lat=39.8283, lon=-98.5795)
    rep.sample(1.0)
    store.update("gps", fix=False, lat=None, lon=None)     # lost the fix for a moment: ignored
    rep.sample(1.0)
    store.update("gps", fix=True, lat=39.9001, lon=-98.4002)
    rep.sample(1.0)
    report = rep.build()
    assert report["start_position"] == [39.8283, -98.5795]
    assert report["end_position"] == [39.9001, -98.4002]
    text = format_report({**report, "checks": [], "codes": []}, dt.datetime(2026, 12, 18, 6, 0), cut_short=False)
    assert "Started at:     39.82830, -98.57950" in text
    assert "openstreetmap.org/?mlat=39.90010&mlon=-98.40020" in text


def test_drive_is_retimed_when_the_clock_is_corrected(tmp_path):
    store = StateStore()
    store.update("car", online=True, speed_mph=20, rpm=1200)
    log = DriveLogger(store, tmp_path)
    log.started = dt.datetime(2026, 12, 15, 17, 0, 0)        # the stale time the Pi woke up with
    log.part.write_text("#start 2026-12-15T17:00:00\ntime\tspeed_mph\n17:00:05\t20\n")
    log._rows = ["17:00:06\t21"]
    log.retime(3 * 86400 + 3600)                             # GPS: really 3 days and an hour later
    assert log.started == dt.datetime(2026, 12, 18, 18, 0, 0)
    assert log.part.read_text().splitlines() == ["#start 2026-12-18T18:00:00", "time\tspeed_mph", "18:00:05\t20"]
    assert log._rows == ["18:00:06\t21"]
