"""Drive files and the NAS upload (with a pretend NAS)."""

import asyncio
import json
import os
import stat

import pytest

from hamish.datalog.logger import UNFINISHED, DriveLogger
from hamish.datalog.nas import NasUploader, friendly
from hamish.state import StateStore

REPORT = {"distance_miles": 12.4, "moving_minutes": 21, "average_mpg": 21.3, "fuel_used_gallons": 0.58,
          "range_miles": 240, "all_ok": False,
          "checks": [{"name": "Engine temperature", "ok": True, "detail": "180–196 °F"},
                     {"name": "Charging voltage", "ok": False, "detail": "went down to 12.1 V (low)"}],
          "codes": [{"code": "P0171", "text": "System too lean", "kind": "pending", "new": True}]}


def car_store():
    store = StateStore()
    store.update("car", online=True, speed_mph=31.2, rpm=1850, coolant_f=190, battery_v=14.13)
    store.update("fuel", level_pct=60.2, instant_mpg=22.5, range_miles=240)
    return store


def test_drive_file_has_report_and_readings(tmp_path):
    store = car_store()
    log = DriveLogger(store, tmp_path)
    for _ in range(3):
        log.sample()
    path = log.finish(REPORT)
    text = path.read_text()
    assert path.parent.name == "outbox" and path.name.startswith("drive-")
    assert "Distance:       12.4 mi" in text
    assert "Towing:         no" in text
    assert "[!!] Charging voltage" in text and "P0171" in text and "NEW this drive" in text
    rows = text.split("tab-separated):\n\n")[1].splitlines()
    assert rows[0].split("\t")[:3] == ["time", "speed_mph", "rpm"]
    assert rows[1].split("\t")[1:3] == ["31", "1850"] and len(rows) == 4
    assert not (tmp_path / UNFINISHED).exists()


def test_power_cut_drive_is_rescued_next_start(tmp_path):
    store = car_store()
    log = DriveLogger(store, tmp_path)
    log.sample()
    log.flush()                                   # then the power goes...
    DriveLogger(store, tmp_path)                  # ...next start
    files = list((tmp_path / "outbox").glob("*cut-short.txt"))
    assert len(files) == 1 and "cut short" in files[0].read_text()


class FakeNas:
    """Stands in for the SMB share."""
    files: dict = {}
    reachable = True

    def __init__(self, server, share, folder, username, password):
        self.args = (server, share, folder, username, password)

    def connect(self):
        if not FakeNas.reachable:
            raise ValueError("Failed to connect to 'nas.local:445': timed out")

    def put(self, name, data):
        FakeNas.files[name] = data

    def check_write(self):
        pass

    def close(self):
        pass


@pytest.fixture
def nas(tmp_path):
    FakeNas.files, FakeNas.reachable = {}, True
    store = car_store()
    log = DriveLogger(store, tmp_path / "drives")
    up = NasUploader(store, tmp_path / "nas.json", log.outbox, log.sent, target_factory=FakeNas)
    return up, log, store, tmp_path


async def test_upload_when_home_and_wait_when_away(nas):
    up, log, store, tmp_path = nas
    log.sample()
    log.finish(REPORT)
    assert up.change({"enabled": True, "server": "nas.local", "share": "car", "username": "u", "password": "p"})
    FakeNas.reachable = False                      # away from home
    await up.upload_now()
    assert FakeNas.files == {} and store.value("nas", "waiting") == 1
    assert "server not found" in store.value("nas", "message")
    FakeNas.reachable = True                       # back in the driveway
    await up.upload_now()
    assert len(FakeNas.files) == 1 and store.value("nas", "waiting") == 0
    assert list(log.sent.glob("drive-*.txt")) and store.value("nas", "last_upload")


async def test_settings_saved_privately_and_password_kept(nas):
    up, _, store, tmp_path = nas
    assert up.change({"enabled": True, "server": "192.168.1.20", "share": "car", "username": "u", "password": "secret"})
    path = tmp_path / "nas.json"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600          # only the head unit can read it
    assert up.change({"folder": "Hamish/drives", "password": ""})  # blank password = keep the old one
    assert json.loads(path.read_text())["password"] == "secret"
    assert "password" not in store.get("nas") and store.value("nas", "has_password") is True
    assert not up.change({"server": "my nas!"})                   # not a valid server name
    assert not up.change({"share": "car/drives"})
    assert not NasUploader(store, tmp_path / "x.json", up.outbox, up.sent, FakeNas).change({"enabled": True})


def test_friendly_errors():
    assert friendly(Exception("LogonFailure: The attempted logon is invalid")) == "user name or password refused"
    assert friendly(ConnectionError("bad network name: no share called 'x'")) == "no share with that name"
    assert friendly(asyncio.TimeoutError()) == "the NAS stopped answering"
