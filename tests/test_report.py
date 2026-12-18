"""Drive report: the health checklist, codes and drive numbers."""

from hamish.report import DriveReport
from hamish.state import StateStore


def make(car=None, codes=None):
    store = StateStore()
    store.update("car", **{"online": True, "speed_mph": 30, "rpm": 1800, "coolant_f": 195, "battery_v": 14.2,
                           "intake_f": 95, "load_pct": 40, **(car or {})})
    store.update("codes", **{"stored": [], "pending": [], "message": "Checked just now", "status": "ok", **(codes or {})})
    store.update("fuel", drive_miles=12.4, drive_mpg=21.3, drive_gallons=0.58, range_miles=240, reserve_miles=20)
    return DriveReport(store), store


def by_name(report):
    return {c["name"]: c for c in report["checks"]}


def test_healthy_drive_is_all_green():
    rep, store = make()
    for v in (13.9, 14.4):
        store.update("car", battery_v=v)
        rep.sample(1.0)
    r = rep.build()
    assert r["all_ok"] and r["codes"] == []
    assert r["distance_miles"] == 12.4 and r["average_mpg"] == 21.3 and r["fuel_used_gallons"] == 0.58
    assert by_name(r)["Charging voltage"]["detail"] == "13.9–14.4 V"
    assert store.value("report", "ready") is True


def test_out_of_range_readings_are_flagged_with_what_was_seen():
    rep, store = make()
    rep.sample(1.0)
    store.update("car", coolant_f=238, battery_v=12.1)
    rep.sample(1.0)
    checks = by_name(rep.build())
    assert not checks["Engine temperature"]["ok"] and "238" in checks["Engine temperature"]["detail"]
    assert not checks["Charging voltage"]["ok"] and "12.1" in checks["Charging voltage"]["detail"]
    assert checks["Intake air"]["ok"]


def test_engine_off_readings_dont_count():
    rep, store = make({"rpm": 0, "battery_v": 12.3})   # key on, engine off: battery 12.3 V is normal
    rep.sample(1.0)
    assert by_name(rep.build())["Charging voltage"]["ok"]


def test_codes_are_listed_and_new_ones_marked():
    rep, store = make(codes={"stored": [{"code": "P0455", "text": "EVAP leak"}]})
    rep.sample(1.0)                                     # codes at the start of the drive
    store.update("codes", pending=[{"code": "P0171", "text": "System too lean"}])
    r = rep.build()
    assert not r["all_ok"]
    assert [(c["code"], c["new"]) for c in r["codes"]] == [("P0455", False), ("P0171", True)]


def test_obd_dropouts_and_low_fuel_are_flagged():
    rep, store = make()
    rep.sample(1.0)
    store.update("car", online=False)
    rep.sample(1.0)
    store.update("fuel", range_miles=0)
    checks = by_name(rep.build())
    assert not checks["Car data (OBD)"]["ok"]
    assert not checks["Fuel"]["ok"] and "fill up now" in checks["Fuel"]["detail"]
    assert "20" not in checks["Fuel"]["detail"]            # the hidden reserve is never mentioned


def test_cold_engine_after_a_long_drive_is_flagged():
    rep, store = make({"coolant_f": 140})
    for _ in range(700):
        rep.sample(1.0)
    assert not by_name(rep.build())["Engine warm-up"]["ok"]


def test_towing_drive_is_marked():
    rep, store = make()
    rep.sample(1.0)
    assert rep.build()["towing"] is False
    rep.reset()
    store.update("settings", towing=True)            # trailer on for part of the drive
    rep.sample(1.0)
    store.update("settings", towing=False)
    rep.sample(1.0)
    assert rep.build()["towing"] is True
