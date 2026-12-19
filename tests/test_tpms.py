"""Tire pressures: learn our four sensors while driving, ignore other cars, warn when low."""

import json

from hamish.alerts import AlertWatcher
from hamish.config import TpmsConfig
from hamish.state import StateStore
from hamish.tpms import TpmsService, parse_message


def msg(sensor, psi):
    return {"id": sensor, "psi": psi, "temp_c": 20}


def make(tmp_path):
    now = [0.0]
    store = StateStore()
    svc = TpmsService(TpmsConfig(enabled=True, path=str(tmp_path / "tpms.json")), store, clock=lambda: now[0])
    return store, svc, now


def test_reads_rtl_433_json():
    line = json.dumps({"model": "Toyota", "type": "TPMS", "id": "0c1a2b3d", "pressure_kPa": 240.0,
                       "temperature_C": 25})
    m = parse_message(line)
    assert m["id"] == "0c1a2b3d" and abs(m["psi"] - 34.8) < 0.1
    assert parse_message(json.dumps({"model": "Acurite", "type": "weather"})) is None
    assert parse_message("not json") is None


def test_learns_only_sensors_heard_for_minutes_while_driving(tmp_path):
    store, svc, now = make(tmp_path)
    svc.heard(msg("parked-car", 33))            # standing still: never learned
    store.update("car", speed_mph=40)
    for minute in range(3):
        now[0] = minute * 60 + 5
        for tire in ("a", "b", "c", "d"):
            svc.heard(msg(tire, 35))
        if minute == 0:
            svc.heard(msg("passing-car", 30))   # heard once on the highway
    assert svc.ours == ["a", "b", "c", "d"]
    assert store.value("tpms", "lowest_psi") == 35
    # Saved for next time
    assert TpmsService(TpmsConfig(path=str(tmp_path / "tpms.json")), StateStore()).ours == ["a", "b", "c", "d"]


def test_low_tire_warns(tmp_path):
    store, svc, now = make(tmp_path)
    svc.ours = ["a", "b", "c", "d"]
    svc.heard(msg("a", 24))
    assert store.value("tpms", "low") == [24]
    alerts = AlertWatcher(store, clock=lambda: now[0])
    assert "tire-low" in alerts._problems()
