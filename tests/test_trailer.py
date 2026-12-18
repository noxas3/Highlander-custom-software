"""
Trailer light check (hamish/trailer): reading the Pico's "trl=" letters,
working out what the car is sending to each trailer wire, the light check
ticks, and when a dead wire becomes a fault (and when it clears).
"""

from hamish.climate.protocol import format_status, parse_line
from hamish.state import StateStore
from hamish.trailer.service import (
    CLEAR_AFTER_S,
    MISSING_AFTER_S,
    SIGNAL_HOLD_S,
    STEP_S,
    TrailerMonitor,
    car_sends,
    decode_plug,
    fault_id,
    works,
)


class Clock:
    """A pretend clock the tests move forward by hand."""
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def make(fitted=True):
    """A monitor with the Pico linked, Hamish's lights off, nothing signalling,
    no brake, and the trailer plug all dark."""
    store, clock = StateStore(), Clock()
    store.update("climate", link=True)
    store.update("io", lights=False, trailer="000")
    store.update("bus", seen=True, blinker="none", hazard=False, brake=False)
    return store, clock, TrailerMonitor(store, fitted=fitted, clock=clock)


def run_for(monitor, clock, seconds, each_step=None):
    """Look every STEP_S for this many seconds, like the real loop.
    each_step(t) runs before each look, t = seconds since the start."""
    for i in range(round(seconds / STEP_S)):
        clock.now += STEP_S
        if each_step:
            each_step((i + 1) * STEP_S)
        monitor.step()


def fault_ids(store):
    return [f["id"] for f in store.value("trailer", "faults")]


# ------------------------------------------------------------ small helpers

def test_plug_letters_decode_and_junk_is_ignored():
    assert decode_plug("1F0") == {"tail": "on", "left": "flashing", "right": "off"}
    assert decode_plug("000") == {"tail": "off", "left": "off", "right": "off"}
    for junk in (None, "", "1F", "1F00", "1X0", 100, "f10"):
        assert decode_plug(junk) is None


def test_status_line_keeps_the_letters_as_text():
    # "100" must stay the text "100" (running lights on), not the number 100
    msg = parse_line("STATUS acc=1 rev=0 lights=1 trl=100")
    assert msg.values["trailer"] == "100"
    assert "trl=1F0" in format_status({"acc": True, "trailer": "1F0"})


def test_what_the_car_sends_to_each_wire():
    # Nothing heard at all: can't say anything
    assert car_sends(None, None, None) == {"tail": None, "left": None, "right": None}
    # Lights on, not signalling, not braking
    assert car_sends(True, set(), False) == {"tail": "on", "left": "off", "right": "off"}
    # Signalling left: left flashes
    assert car_sends(False, {"left"}, False) == {"tail": "off", "left": "flashing", "right": "off"}
    # Braking too: the right side is the brake, and the left may flash or go
    # steady (cars and converter boxes differ), so any power will do
    assert car_sends(False, {"left"}, True) == {"tail": "off", "left": "power", "right": "on"}
    # Same when the brake isn't heard: it might be on
    assert car_sends(False, {"left"}, None)["left"] == "power"
    # Hazards: both flash
    assert car_sends(True, {"left", "right"}, False)["left"] == "flashing"
    # Braking with the turn signals not heard: both sides should have power
    # (steady, or flashing if a signal is on too, and both count as working)
    assert car_sends(None, None, True) == {"tail": None, "left": "on", "right": "on"}
    # Not braking but the turn signals aren't heard: a side might be flashing
    assert car_sends(None, None, False)["left"] is None
    # Not signalling but the brake isn't heard: might be braking
    assert car_sends(None, set(), None)["left"] is None


def test_fault_names_and_what_counts_as_working():
    assert fault_id("tail", "on") == "tail"
    assert fault_id("left", "flashing") == "left-turn"
    assert fault_id("right", "on") == "right-brake"
    assert fault_id("left", "power") == "left-turn"
    assert works("flashing", "flashing")
    assert not works("flashing", "on")          # a turn signal must flash, not just be on
    assert works("on", "on") and works("on", "flashing")
    assert not works("on", "off") and not works("on", None)
    assert works("power", "on") and works("power", "flashing") and not works("power", "off")


# ------------------------------------------------------------ the monitor

def test_not_fitted_says_so_and_never_looks():
    store, clock, monitor = make(fitted=False)
    store.update("io", lights=True)              # lights on, plug dark: would be a fault
    run_for(monitor, clock, 10)
    trailer = store.get("trailer")
    assert trailer["fitted"] is False and trailer["link"] is False
    assert trailer["faults"] == [] and trailer["plug"] is None


def test_everything_working_ticks_the_light_check():
    store, clock, monitor = make()
    run_for(monitor, clock, 1)
    assert store.value("trailer", "link") is True
    assert store.value("trailer", "checks") == {"tail": False, "left": False, "right": False, "brake": False}

    store.update("io", lights=True, trailer="100")                  # running lights
    run_for(monitor, clock, 1)
    store.update("bus", blinker="left")
    store.update("io", trailer="1F0")                               # left signal
    run_for(monitor, clock, 2)
    store.update("bus", blinker="right")
    store.update("io", trailer="10F")                               # right signal
    run_for(monitor, clock, 2)
    store.update("bus", blinker="none", brake=True)
    store.update("io", trailer="111")                               # brake
    run_for(monitor, clock, 2)                                      # (the right signal counts for 1.5 s more)

    trailer = store.get("trailer")
    assert trailer["checks"] == {"tail": True, "left": True, "right": True, "brake": True}
    assert trailer["brake"] is True
    assert trailer["car"] == {"tail": "on", "left": "on", "right": "on"}
    assert trailer["car_data"] is True
    assert fault_ids(store) == []

    monitor.reset_check()                                           # "Start again"
    assert not any(store.value("trailer", "checks").values())


def test_dead_left_signal_waits_then_stays_until_it_works_again():
    store, clock, monitor = make()
    store.update("bus", blinker="left")                             # signalling left...
    run_for(monitor, clock, MISSING_AFTER_S - 0.5)                  # ...but the plug's left pin is dead
    assert fault_ids(store) == []                                   # not yet: the Pico needs a moment
    run_for(monitor, clock, 1)
    assert fault_ids(store) == ["left-turn"]
    fault = store.value("trailer", "faults")[0]
    assert fault["title"] == "Trailer left signal not working"
    assert "converter box" in fault["detail"]

    # Signal cancelled: the fault stays (it would otherwise come and go)
    store.update("bus", blinker="none")
    run_for(monitor, clock, 10)
    assert fault_ids(store) == ["left-turn"]

    # Fixed: it has to work for a moment before the fault clears
    store.update("bus", blinker="left")
    store.update("io", trailer="0F0")
    run_for(monitor, clock, CLEAR_AFTER_S - 0.5)
    assert fault_ids(store) == ["left-turn"]
    run_for(monitor, clock, 1)
    assert fault_ids(store) == []


def test_signal_report_that_follows_each_flash_still_counts_as_signalling():
    # The car's turn-signal broadcast may go left, none, left, none... with
    # each flash. The gaps mustn't look like "stopped signalling", or a dead
    # wire would never be held long enough to count.
    store, clock, monitor = make()

    def flash(t):
        store.update("bus", blinker="left" if int(t / 0.5) % 2 == 0 else "none")

    store.update("io", trailer="0F0")                               # working
    run_for(monitor, clock, 6, each_step=flash)
    assert fault_ids(store) == []
    assert store.value("trailer", "car")["left"] == "flashing"

    store.update("io", trailer="000")                               # now dead
    run_for(monitor, clock, MISSING_AFTER_S + 0.5, each_step=flash)
    assert fault_ids(store) == ["left-turn"]

    # Once the reports stop for good, the car is no longer signalling
    store.update("bus", blinker="none")
    run_for(monitor, clock, SIGNAL_HOLD_S + 0.5)
    assert store.value("trailer", "car")["left"] == "off"


def test_a_short_dead_spell_is_forgotten():
    # The wire has to be dead for MISSING_AFTER_S in a row while the car sends
    store, clock, monitor = make()
    store.update("io", lights=True)
    run_for(monitor, clock, MISSING_AFTER_S - 1)                    # lights on, plug dark
    store.update("io", lights=False)
    run_for(monitor, clock, 1)                                      # lights off again
    store.update("io", lights=True)
    run_for(monitor, clock, MISSING_AFTER_S - 1)
    assert fault_ids(store) == []
    run_for(monitor, clock, 1.5)
    assert fault_ids(store) == ["tail"]


def test_left_and_right_crossed_says_swapped():
    store, clock, monitor = make()
    store.update("bus", blinker="left")
    store.update("io", trailer="00F")                               # the RIGHT pin flashes instead
    run_for(monitor, clock, MISSING_AFTER_S + 0.5)
    fault = store.value("trailer", "faults")[0]
    assert fault["id"] == "left-turn"
    assert "swapped" in fault["title"]
    assert "signalling left" in fault["detail"] and "right pin" in fault["detail"]


def test_one_brake_side_dead():
    store, clock, monitor = make()
    store.update("bus", brake=True)
    store.update("io", trailer="010")
    run_for(monitor, clock, MISSING_AFTER_S + 0.5)
    assert fault_ids(store) == ["right-brake"]
    assert store.value("trailer", "brake") is False


def test_braking_while_signalling_is_fine_flashing_or_steady():
    # Left flashes for the signal, right is steady for the brake (4-way plug)
    store, clock, monitor = make()
    store.update("bus", blinker="left", brake=True)
    store.update("io", trailer="0F1")
    run_for(monitor, clock, 6)
    assert fault_ids(store) == []
    assert store.value("trailer", "car") == {"tail": "off", "left": "power", "right": "on"}
    # Some cars and converter boxes let the brake win: both sides steady
    store.update("io", trailer="011")
    run_for(monitor, clock, 6)
    assert fault_ids(store) == []
    # Brake not heard at all: a steady signalling side is still fine...
    store.update("bus", brake=None)
    run_for(monitor, clock, 6)
    assert fault_ids(store) == []
    # ...but a dead one is still a dead signal
    store.update("io", trailer="001")
    run_for(monitor, clock, MISSING_AFTER_S + 0.5)
    assert fault_ids(store) == ["left-turn"]


def test_hazards_flash_both_sides():
    store, clock, monitor = make()
    store.update("bus", hazard=True)
    store.update("io", trailer="0FF")
    run_for(monitor, clock, 6)
    assert fault_ids(store) == []
    store.update("io", trailer="0F0")                               # right side died
    run_for(monitor, clock, MISSING_AFTER_S + 0.5)
    assert fault_ids(store) == ["right-turn"]


def test_pumping_the_brake_doesnt_tick_the_turn_signals():
    # Brake on, off, on... makes both plug pins "flash". With the car's turn
    # signals heard, that isn't a turn signal working.
    store, clock, monitor = make()
    store.update("io", trailer="0FF")
    run_for(monitor, clock, 3, each_step=lambda t: store.update("bus", brake=int(t / 0.5) % 2 == 0))
    checks = store.value("trailer", "checks")
    assert checks["left"] is False and checks["right"] is False
    assert fault_ids(store) == []


def test_without_the_cars_broadcasts_only_the_running_lights_are_judged():
    store, clock, monitor = make()
    store.update("bus", seen=False)
    store.update("io", lights=True, trailer="0F0")
    run_for(monitor, clock, MISSING_AFTER_S + 0.5)
    trailer = store.get("trailer")
    assert trailer["car_data"] is False
    assert trailer["car"] == {"tail": "on", "left": None, "right": None}
    assert fault_ids(store) == ["tail"]                             # running lights still judged
    assert trailer["checks"]["left"] is True                        # a flashing side still ticks


def test_no_pico_link_holds_faults_and_judges_nothing():
    store, clock, monitor = make()
    store.update("io", lights=True)
    run_for(monitor, clock, MISSING_AFTER_S + 0.5)
    assert fault_ids(store) == ["tail"]
    # Link lost: the plug can't be seen. Keep what's up, raise nothing new.
    store.update("climate", link=False)
    store.update("bus", blinker="left")
    run_for(monitor, clock, 10)
    trailer = store.get("trailer")
    assert trailer["link"] is False and trailer["plug"] is None
    assert fault_ids(store) == ["tail"]
    # Back, and the running lights work again: cleared
    store.update("climate", link=True)
    store.update("bus", blinker="none")
    store.update("io", trailer="100")
    run_for(monitor, clock, CLEAR_AFTER_S + 0.5)
    assert fault_ids(store) == []


def test_new_drive_starts_fresh():
    store, clock, monitor = make()
    store.update("io", lights=True, trailer="000")
    run_for(monitor, clock, MISSING_AFTER_S + 0.5)
    store.update("io", trailer="100")
    run_for(monitor, clock, 0.5)                                    # tail ticked, fault not cleared yet
    assert fault_ids(store) == ["tail"] and store.value("trailer", "checks")["tail"] is True
    monitor.new_drive()                                             # key on
    assert fault_ids(store) == []
    assert not any(store.value("trailer", "checks").values())


def test_start_again_forgets_faults_but_a_dead_wire_comes_back():
    store, clock, monitor = make()
    store.update("bus", blinker="left")                             # left pin dead
    run_for(monitor, clock, MISSING_AFTER_S + 0.5)
    assert fault_ids(store) == ["left-turn"]
    monitor.reset_check()                                           # "Start again" (maybe after a fix)
    assert fault_ids(store) == []
    run_for(monitor, clock, MISSING_AFTER_S - 0.5)                  # still dead: a fresh wait...
    assert fault_ids(store) == []
    run_for(monitor, clock, 1)                                      # ...then it's back
    assert fault_ids(store) == ["left-turn"]
