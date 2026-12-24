"""Steering-wheel buttons: learn on screen, then each press does its job."""

import asyncio

from hamish.state import StateStore
from hamish.wheel import MATCH_GAP, REPEAT_AFTER, REPEAT_EVERY, WheelButtons


def make(tmp_path, moving=False):
    done = []

    async def act(action):
        done.append(action)

    store = StateStore()
    wheel = WheelButtons(store, tmp_path / "wheel.json", act, moving=lambda: moving)
    return store, wheel, done


async def test_learn_two_buttons_then_use_them(tmp_path):
    store, wheel, done = make(tmp_path)
    wheel.reading(1, 4000)                 # hands off: the Pico reports the idle reading
    wheel.start_learning()
    wheel.reading(1, 1200)                 # press and hold a button
    assert store.value("wheel", "captured") == {"wire": 1, "reading": 1200}
    wheel.assign("next")
    wheel.reading(1, 4000)                 # let go
    wheel.reading(1, 2600)
    wheel.assign("play_pause")
    wheel.stop_learning()

    wheel.reading(1, 4000)
    wheel.reading(1, 1200 + MATCH_GAP - 10)   # a little off is still that button
    wheel.reading(1, 4000)
    wheel.reading(1, 2600)
    wheel.reading(1, 4000)
    wheel.reading(1, 3300)                 # never learned: ignored
    await asyncio.sleep(0.01)
    assert done == ["next", "play_pause"]

    # Saved, and back after a restart
    _, again, _ = make(tmp_path)
    assert [b["action"] for b in again.buttons] == ["next", "play_pause"]


async def test_volume_repeats_while_held(tmp_path):
    store, wheel, done = make(tmp_path)
    wheel.reading(2, 3900)
    wheel.start_learning()
    wheel.reading(2, 800)
    wheel.assign("volume_up")
    wheel.stop_learning()
    wheel.reading(2, 800)                  # press and hold
    await asyncio.sleep(REPEAT_AFTER + REPEAT_EVERY * 1.5)
    wheel.reading(2, 3900)                 # let go: repeating stops
    count = len(done)
    await asyncio.sleep(REPEAT_EVERY * 2)
    assert count >= 3 and len(done) == count


def test_learning_is_locked_while_driving(tmp_path):
    store, wheel, _ = make(tmp_path, moving=True)
    wheel.reading(1, 4000)
    wheel.start_learning()
    assert not wheel.learning and "locked" in store.value("wheel", "message")


async def test_pretend_pico_wheel_reaches_the_music(tmp_path):
    from hamish.app import HeadUnit
    from hamish.config import load_config

    config = load_config(simulate=True)
    config.settings.path = str(tmp_path / "settings.json")
    config.settings.resume_path = str(tmp_path / "resume.json")
    config.settings.media_root = str(tmp_path / "usb")
    config.obd.channel = "wheel-test"
    unit = HeadUnit(config)
    await unit.start()
    try:
        await asyncio.sleep(0.5)
        await unit.handle_command({"cmd": "wheel.learn"})
        await unit.handle_command({"cmd": "sim.wheel", "wire": 1, "reading": 1500})
        await asyncio.sleep(0.3)
        await unit.handle_command({"cmd": "wheel.assign", "action": "volume_down"})
        await unit.handle_command({"cmd": "wheel.done"})
        before = unit.store.value("music", "volume")
        await unit.handle_command({"cmd": "sim.wheel", "wire": 1, "reading": 3990})
        await unit.handle_command({"cmd": "sim.wheel", "wire": 1, "reading": 1500})
        await asyncio.sleep(0.3)
        assert unit.store.value("music", "volume") == before - 4
    finally:
        await unit.stop()


async def test_sim_bar_wheel_and_flat_tire_buttons(tmp_path):
    from hamish.app import HeadUnit
    from hamish.config import load_config

    config = load_config(simulate=True)
    config.settings.path = str(tmp_path / "settings.json")
    config.settings.resume_path = str(tmp_path / "resume.json")
    config.settings.media_root = str(tmp_path / "usb")
    config.obd.channel = "simbar-test"
    unit = HeadUnit(config)
    await unit.start()
    try:
        await asyncio.sleep(0.5)
        await unit.handle_command({"cmd": "wheel.learn"})
        await unit.handle_command({"cmd": "sim.wheel"})      # no reading: the sim bar's button
        await asyncio.sleep(0.3)
        assert unit.store.value("wheel", "captured") == {"wire": 1, "reading": 600}
        await unit.handle_command({"cmd": "sim.tire"})
        assert unit.store.value("tpms", "low") == [26.5]
    finally:
        await unit.stop()
