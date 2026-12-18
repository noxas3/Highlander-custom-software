"""Live warnings (hamish/alerts.py): when they go up, when they clear, and acknowledging them."""

from hamish.alerts import AlertWatcher
from hamish.state import StateStore


class Clock:
    """A pretend clock the tests move forward by hand."""
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def make():
    store, clock = StateStore(), Clock()
    store.update("car", online=True, rpm=800, coolant_f=195.0, battery_v=14.1)
    store.update("fuel", range_miles=250)
    store.update("codes", stored=[], pending=[], message="")
    return store, clock, AlertWatcher(store, clock=clock)


def run_for(watcher, clock, seconds):
    """Check once a second for this many seconds, like the real loop."""
    for _ in range(seconds):
        clock.now += 1
        watcher.check()


def active_ids(store):
    return [a["id"] for a in store.value("alerts", "active")]


def test_quiet_when_all_is_well():
    store, clock, watcher = make()
    run_for(watcher, clock, 30)
    assert active_ids(store) == []


def test_overheating_waits_a_moment_then_goes_red_and_clears_with_a_margin():
    store, clock, watcher = make()
    store.update("car", coolant_f=245.0)
    run_for(watcher, clock, 2)
    assert active_ids(store) == []                 # one odd reading isn't enough
    run_for(watcher, clock, 2)
    assert active_ids(store) == ["overheat"]
    assert store.value("alerts", "active")[0]["level"] == "danger"
    assert watcher.danger_showing()
    # The driver taps OK: it stops shouting but stays listed
    watcher.acknowledge("overheat")
    assert not watcher.danger_showing()
    assert store.value("alerts", "active")[0]["acked"] is True
    # Cooling down: just under 240 isn't enough to clear (margin), 234 is.
    # In between it drops to the amber "running hot".
    store.update("car", coolant_f=237.0)
    run_for(watcher, clock, 1)
    assert active_ids(store) == ["overheat"]
    store.update("car", coolant_f=234.0)
    run_for(watcher, clock, 1)
    assert "overheat" not in active_ids(store)
    assert store.value("alerts", "history")[0]["id"] == "overheat"


def test_running_hot_is_amber():
    store, clock, watcher = make()
    store.update("car", coolant_f=233.0)
    run_for(watcher, clock, 6)
    alert = store.value("alerts", "active")[0]
    assert alert["id"] == "hot" and alert["level"] == "warn" and "233" in alert["detail"]


def test_charging_voltage_only_judged_with_the_engine_running():
    store, clock, watcher = make()
    store.update("car", battery_v=12.3)
    run_for(watcher, clock, 11)
    assert active_ids(store) == ["not_charging"]
    store.update("car", rpm=0)                      # engine off: 12.3 V is normal
    run_for(watcher, clock, 1)
    assert active_ids(store) == []


def test_only_new_fault_codes_are_flagged():
    store, clock, watcher = make()
    old = {"code": "P0455", "text": "EVAP leak (large)"}
    # A failed read doesn't set the starting list (its lists may just be empty)
    store.update("codes", status="error", message="Couldn't read codes")
    run_for(watcher, clock, 2)
    assert watcher.codes_at_start is None
    store.update("codes", stored=[old], status="ok", message="Checked just now")
    run_for(watcher, clock, 2)
    assert active_ids(store) == []                 # was there when the drive started
    store.update("codes", stored=[old, {"code": "P0171", "text": "System too lean (bank 1)"}])
    run_for(watcher, clock, 1)
    assert active_ids(store) == ["code-P0171"]
    assert "lean" in store.value("alerts", "active")[0]["detail"]


def test_low_fuel_and_empty_never_mention_the_reserve():
    store, clock, watcher = make()
    store.update("fuel", range_miles=25)
    run_for(watcher, clock, 1)
    assert active_ids(store) == ["fuel-low"]
    store.update("fuel", range_miles=0)
    run_for(watcher, clock, 1)
    assert active_ids(store) == ["fuel-empty"]
    store.update("fuel", range_miles=1)            # wobble: stays "fill up now"
    run_for(watcher, clock, 1)
    assert active_ids(store) == ["fuel-empty"]
    store.update("fuel", range_miles=300)          # filled up
    run_for(watcher, clock, 1)
    assert active_ids(store) == []
    for alert in store.value("alerts", "active") + store.value("alerts", "history"):
        assert "reserve" not in (alert["title"] + alert["detail"]).lower()


def test_no_car_data_holds_what_is_up_and_key_off_clears():
    store, clock, watcher = make()
    # Car not answering: a scary old number isn't judged
    store.update("car", online=False, coolant_f=250.0)
    run_for(watcher, clock, 10)
    assert active_ids(store) == []
    store.update("car", online=True, coolant_f=233.0)
    run_for(watcher, clock, 6)
    assert active_ids(store) == ["hot"]
    # A dropout doesn't make the warning vanish (and chime again when it's back)
    store.update("car", online=False)
    run_for(watcher, clock, 5)
    assert active_ids(store) == ["hot"]
    store.update("car", online=True)
    run_for(watcher, clock, 1)
    assert active_ids(store) == ["hot"]
    assert store.value("alerts", "history") == []   # it never went away
    watcher.clear()                                 # key off
    assert active_ids(store) == []


def test_red_easing_off_turns_amber_straight_away():
    store, clock, watcher = make()
    store.update("car", coolant_f=245.0)
    run_for(watcher, clock, 4)
    assert active_ids(store) == ["overheat"]
    store.update("car", coolant_f=232.0)            # cooling, but still hot
    run_for(watcher, clock, 1)
    assert active_ids(store) == ["hot"]


def test_hot_transmission_only_once_its_reading_is_confirmed():
    store, clock, watcher = make()
    store.update("car", trans_f=245.0)
    store.update("obd", unverified=["trans_f"])      # Tacoma data, not checked on Hamish yet
    run_for(watcher, clock, 10)
    assert active_ids(store) == []
    store.update("obd", unverified=[])               # confirmed in the car (verified=True)
    run_for(watcher, clock, 6)
    assert active_ids(store) == ["trans_hot"]
    assert "245" in store.value("alerts", "active")[0]["detail"]


def test_trailer_light_faults_warn_only_while_towing():
    store, clock, watcher = make()
    left = {"id": "left-turn", "title": "Trailer left signal not working", "detail": "Check the trailer fuse."}
    store.update("trailer", faults=[left])
    run_for(watcher, clock, 3)
    assert active_ids(store) == []                   # Towing mode off: the trailer page shows it, no chime
    store.update("settings", towing=True)
    run_for(watcher, clock, 1)                       # the trailer monitor already waited, so no delay here
    assert active_ids(store) == ["trailer-left-turn"]
    alert = store.value("alerts", "active")[0]
    assert alert["level"] == "warn" and alert["title"] == left["title"]
    store.update("trailer", faults=[])               # fixed
    run_for(watcher, clock, 1)
    assert active_ids(store) == []
    assert store.value("alerts", "history")[0]["id"] == "trailer-left-turn"


def test_trailer_warnings_carry_on_while_the_car_isnt_answering():
    # They come from the Pico and the car's broadcasts, not OBD
    store, clock, watcher = make()
    store.update("settings", towing=True)
    store.update("car", coolant_f=233.0)
    run_for(watcher, clock, 6)
    assert active_ids(store) == ["hot"]
    store.update("car", online=False)                # OBD drops out: "hot" is held as it is
    store.update("trailer", faults=[{"id": "tail", "title": "Trailer running lights not working", "detail": "..."}])
    run_for(watcher, clock, 1)
    assert sorted(active_ids(store)) == ["hot", "trailer-tail"]
    store.update("trailer", faults=[])
    run_for(watcher, clock, 1)
    assert active_ids(store) == ["hot"]
