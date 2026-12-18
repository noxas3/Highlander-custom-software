"""
Key-off shutdown rules that the Pico's door wake changed (18 Dec 2026):
a Pi booted early by the driver's door must not count down while it waits
for the key, and must not show a drive report if nobody drove.
"""

import asyncio

from hamish.config import PowerConfig
from hamish.power.service import PowerService
from hamish.state import StateStore


def make(reports: list):
    store = StateStore()
    config = PowerConfig(shutdown_delay=0.2)
    svc = PowerService(config, store, simulate=True, on_key_off=lambda: reports.append("report"))
    return store, svc


async def test_door_wake_waits_for_the_key_then_shuts_down_without_a_report():
    reports: list = []
    store, _ = make(reports)
    store.update("io", acc=False, pico_power="door_wait")   # woken by the door, key still off
    await asyncio.sleep(0.4)
    assert store.value("power", "state") == "on"            # no countdown while waiting
    store.update("io", acc=False, pico_power="key_off")     # nobody turned the key in time
    await asyncio.sleep(0.5)
    assert store.value("power", "state") == "off"
    assert reports == []                                    # no drive happened, so no report


async def test_door_wake_then_drive_gives_a_normal_report():
    reports: list = []
    store, _ = make(reports)
    store.update("io", acc=False, pico_power="door_wait")
    store.update("io", acc=True, pico_power="running")      # key turned: a drive
    store.update("io", acc=False, pico_power="key_off")
    await asyncio.sleep(0.5)
    assert reports == ["report"] and store.value("power", "state") == "off"
