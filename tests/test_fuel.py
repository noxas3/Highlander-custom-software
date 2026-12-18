"""Fuel economy and range: the maths, the 20-mile reserve, fill-ups, saving."""

import pytest

from hamish.config import FuelConfig
from hamish.fuel.service import FuelService, gallons_per_hour, shown_range
from hamish.state import StateStore


@pytest.fixture
def fuel(tmp_path):
    store = StateStore()
    store.update("car", online=True, speed_mph=0, maf_gps=0, fuel_pct=50)
    return FuelService(FuelConfig(path=str(tmp_path / "fuel.json")), store), store


def drive(service, store, mph, maf, seconds):
    """Pretend to drive at a steady speed for a while."""
    store.update("car", speed_mph=mph, maf_gps=maf)
    for _ in range(seconds):
        service.step(1.0)


def test_maf_to_mpg():
    # 20.4 g/s of air at 40 mph is about 22 MPG
    assert 40 / gallons_per_hour(20.4) == pytest.approx(22.0, abs=0.2)


def test_range_keeps_a_hidden_20_mile_reserve():
    # 10% of 19.2 gal at 20 MPG = 38.4 real miles -> 18 shown
    assert shown_range(10, 19.2, 20, 20) == 18
    # 5% = 19.2 real miles: under the reserve, so it shows 0 (with ~19 mi really left)
    assert shown_range(5, 19.2, 20, 20) == 0
    assert shown_range(0, 19.2, 20, 20) == 0      # never negative
    assert shown_range(100, 19.2, 20, 20) == 364


def test_drive_trip_and_instant_numbers(fuel):
    service, store = fuel
    drive(service, store, 40, 20.4, 600)          # 10 minutes at 40 mph
    f = store.get("fuel")
    assert f["instant_mpg"] == pytest.approx(22.0, abs=0.3)
    assert f["drive_mpg"] == pytest.approx(22.0, abs=0.3)
    assert f["drive_miles"] == pytest.approx(6.7, abs=0.1)
    assert f["trip_mpg"] == f["drive_mpg"]
    assert len(f["chart"]) == 1                   # one bar per 10 minutes
    assert f["chart"][0] == pytest.approx(22.0, abs=0.3)
    drive(service, store, 0, 2.5, 5)              # stopped at a light
    assert store.value("fuel", "instant_mpg") == 0.0
    service.reset_trip()
    assert store.value("fuel", "trip_miles") == 0.0
    assert store.value("fuel", "drive_miles") > 6  # "this drive" isn't touched by the trip reset


def test_average_learns_slowly(fuel):
    service, store = fuel
    assert service.average_mpg == pytest.approx(22.0)   # starts at the default
    drive(service, store, 60, 60 / 15 * 14.7 * 2748 / 3600, 600)   # 10 miles at 15 MPG
    # 10 miles of 15 MPG pulls the average down, but not all the way
    assert 17 < service.average_mpg < 21


def test_fuel_level_is_smoothed_but_fill_up_is_instant(fuel):
    service, store = fuel
    service.step(1.0)
    assert store.value("fuel", "level_pct") == 50
    store.update("car", fuel_pct=60, speed_mph=30)   # slosh on a hill while moving
    service.step(1.0)
    assert store.value("fuel", "level_pct") < 51
    store.update("car", fuel_pct=95, speed_mph=0)    # filled up while parked
    service.step(1.0)
    assert store.value("fuel", "level_pct") == 95
    assert store.value("fuel", "gallons_left") == pytest.approx(18.2, abs=0.1)


def test_trip_and_average_survive_a_restart(fuel, tmp_path):
    service, store = fuel
    drive(service, store, 40, 20.4, 300)
    service.save()
    again = FuelService(FuelConfig(path=str(tmp_path / "fuel.json")), store)
    assert again.trip_miles == pytest.approx(service.trip_miles)
    assert again.average_mpg == pytest.approx(service.average_mpg)
    assert again.drive_miles == 0.0               # new drive starts at zero


def test_offline_car_shows_nothing_new(fuel):
    service, store = fuel
    store.update("car", online=False)
    service.step(1.0)
    assert store.value("fuel", "range_miles") is None


def test_towing_uses_its_own_average_for_the_range(fuel, tmp_path):
    service, store = fuel
    normal = service.average_mpg
    store.update("settings", towing=True)            # Towing mode switched on
    service.step(1.0)
    f = store.get("fuel")
    assert f["towing"] is True
    assert f["average_mpg"] == pytest.approx(15.0)    # the towing guess until it learns
    assert f["range_miles"] == shown_range(50, 19.2, service.towing_average_mpg, 20.0)
    assert f["range_miles"] < shown_range(50, 19.2, normal, 20.0)   # a trailer means less range
    drive(service, store, 60, 60 / 12 * 14.7 * 2748 / 3600, 600)    # 10 miles towing at 12 MPG
    assert 12 < service.towing_average_mpg < 15        # learns Hamish's towing MPG...
    assert service.average_mpg == pytest.approx(normal)   # ...without touching the normal one
    # Trailer off: the range goes back to the normal average straight away
    store.update("settings", towing=False)
    service.step(1.0)
    assert store.value("fuel", "average_mpg") == pytest.approx(normal, abs=0.05)
    # Both averages are kept over a restart
    service.save()
    again = FuelService(FuelConfig(path=str(tmp_path / "fuel.json")), store)
    assert again.towing_average_mpg == pytest.approx(service.towing_average_mpg)
    assert again.average_mpg == pytest.approx(service.average_mpg)
