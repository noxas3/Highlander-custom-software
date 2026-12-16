"""
Tests for driver settings: saving, checking values, the driving lock,
the equalizer and the CarPlay window rule.
"""

import json

import pytest

from hamish.carplay.livi import labwc_rules
from hamish.settings import equalizer
from hamish.settings.equalizer import SimEqualizer
from hamish.settings.service import DEFAULTS, SettingsService
from hamish.state import StateStore


@pytest.fixture
def settings(tmp_path):
    store = StateStore()
    store.update("car", online=True, speed_mph=0)
    eq = SimEqualizer()
    return SettingsService(store, tmp_path / "settings.json", eq), store, eq, tmp_path / "settings.json"


def test_defaults_when_no_file(settings):
    service, store, eq, _ = settings
    assert store.value("settings", "theme") == "midnight"
    assert store.value("settings", "app_order") == DEFAULTS["app_order"]
    assert eq.gains == [0] * 10


def test_changes_are_saved_and_reloaded(settings):
    service, store, eq, path = settings
    assert service.change("theme", "ocean")
    assert service.change("panel_side", "left")
    again = SettingsService(StateStore(), path, SimEqualizer())
    assert again.values["theme"] == "ocean" and again.values["panel_side"] == "left"


def test_locked_while_driving(settings):
    service, store, eq, _ = settings
    store.update("car", speed_mph=35)
    assert store.value("settings", "locked") is True
    assert service.change("theme", "daylight") is False
    assert store.value("settings", "theme") == "midnight"
    assert "locked" in store.value("settings", "message")
    store.update("car", speed_mph=0)
    assert store.value("settings", "locked") is False
    assert service.change("theme", "daylight") is True


def test_car_offline_counts_as_parked(settings):
    # On the bench (no OBD) settings must still be changeable
    service, store, _, _ = settings
    store.update("car", online=False, speed_mph=50)
    assert service.change("bar_size", "large")


@pytest.mark.parametrize("key,value", [
    ("theme", "neon"), ("panel_side", "middle"), ("app_order", ["music", "car"]),
    ("app_order", ["music", "music", "car", "camera", "system"]), ("eq_gains", [0] * 3), ("nonsense", 1),
])
def test_bad_values_are_refused(settings, key, value):
    service, store, _, _ = settings
    assert service.change(key, value) is False


def test_eq_preset_sets_bands_and_slider_makes_custom(settings):
    service, store, eq, _ = settings
    service.change("eq_preset", "Bass boost")
    assert eq.gains == equalizer.PRESETS["Bass boost"]
    gains = list(eq.gains)
    gains[9] = 30                       # out of range -> clamped to +12
    service.change("eq_gains", gains)
    assert store.value("settings", "eq_preset") == "Custom"
    assert eq.gains[9] == 12


def test_damaged_settings_file_falls_back_to_defaults(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"theme": "ocean", "panel_side": "upside-down"}))
    service = SettingsService(StateStore(), path, SimEqualizer())
    assert service.values["theme"] == "ocean"          # good value kept
    assert service.values["panel_side"] == "right"     # bad value ignored
    path.write_text("{ not json")
    assert SettingsService(StateStore(), path, SimEqualizer()).values == DEFAULTS


def test_startup_screen_settings(settings):
    service, store, _, _ = settings
    assert store.value("settings", "startup_style") == "animated"
    assert service.change("startup_style", "simple")
    assert service.change("startup_text", "  HAMISH II  ")
    assert store.value("settings", "startup_text") == "HAMISH II"      # trimmed
    assert service.change("startup_text", "x" * 21) is False             # too long
    assert service.change("startup_text", "bad\ntext") is False          # no control characters
    assert service.change("startup_style", "fireworks") is False


def test_pipewire_config_and_command():
    conf = equalizer.pipewire_config()
    assert conf.count("bq_peaking") == 8 and "bq_lowshelf" in conf and "bq_highshelf" in conf
    assert '"eq_band_9:Out" input = "eq_band_10:In"' in conf
    cmd = equalizer.pw_cli_command(42, [1.5] + [0] * 9)
    assert cmd[:4] == ["pw-cli", "set-param", "42", "Props"]
    assert '"eq_band_1:Gain" 1.5' in cmd[4] and '"eq_band_10:Gain" 0.0' in cmd[4]


def test_labwc_rule_uses_the_reported_rect():
    xml = labwc_rules(320, 10, 950, 640)
    assert 'x="320" y="10"' in xml and 'width="950" height="640"' in xml
