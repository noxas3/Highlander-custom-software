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
    assert store.value("settings", "theme") == "daylight"
    assert store.value("settings", "app_order") == DEFAULTS["app_order"]
    assert eq.gains == [0] * 10


def test_changes_are_saved_and_reloaded(settings):
    service, store, eq, path = settings
    assert service.change("theme", "ocean")
    assert service.change("status_panel", "left")
    again = SettingsService(StateStore(), path, SimEqualizer())
    assert again.values["theme"] == "ocean" and again.values["status_panel"] == "left"


def test_trailcurrent_style_themes(settings):
    # Sage (light) and Trail (dark) use TrailCurrent's colours; both can be picked
    service, store, eq, _ = settings
    assert service.change("theme", "sage")
    assert service.change("night_theme", "trail")
    assert store.value("settings", "theme") == "sage"
    assert store.value("settings", "night_theme") == "trail"


def test_locked_while_driving(settings):
    service, store, eq, _ = settings
    store.update("car", speed_mph=35)
    assert store.value("settings", "locked") is True
    assert service.change("theme", "ocean") is False
    assert store.value("settings", "theme") == "daylight"
    assert "locked" in store.value("settings", "message")
    store.update("car", speed_mph=0)
    assert store.value("settings", "locked") is False
    assert service.change("theme", "ocean") is True


def test_car_offline_counts_as_parked(settings):
    # On the bench (no OBD) settings must still be changeable
    service, store, _, _ = settings
    store.update("car", online=False, speed_mph=50)
    assert service.change("bar_size", "large")


@pytest.mark.parametrize("key,value", [
    ("theme", "neon"), ("status_panel", "middle"), ("app_order", ["music", "car"]),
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
    path.write_text(json.dumps({"theme": "ocean", "status_panel": "upside-down"}))
    service = SettingsService(StateStore(), path, SimEqualizer())
    assert service.values["theme"] == "ocean"          # good value kept
    assert service.values["status_panel"] == "left"    # bad value ignored (default: driver side)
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
    assert service.change("startup_style", "glow") and service.change("startup_style", "image")
    assert store.value("settings", "startup_seconds") == 3
    assert service.change("startup_seconds", 8)
    assert service.change("startup_seconds", 60) is False              # only 2, 3, 5 or 8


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


def test_status_panel_can_be_hidden_and_reset(settings):
    service, store, _, _ = settings
    assert service.change("status_panel", "hide")
    assert store.value("settings", "status_panel") == "hide"
    assert service.change("status_panel", "sideways") is False
    assert service.reset_layout()
    assert store.value("settings", "status_panel") == "left"


COLORS = {"bg": "#101010", "panel": "#202020", "accent": "#FF8800", "text": "#ffffff"}


def test_custom_theme_save_overwrite_and_reload(settings):
    service, store, _, path = settings
    # Save as new: becomes "Custom 1" and is switched on
    assert service.save_theme(COLORS)
    assert store.value("settings", "theme") == "custom-1"
    saved = store.value("settings", "custom_themes")
    assert saved == [{"id": "custom-1", "name": "Custom 1", "colors": {**COLORS, "accent": "#ff8800"}}]
    # Save again with the same id overwrites it rather than adding another
    assert service.save_theme({**COLORS, "accent": "#00ff00"}, "custom-1")
    assert len(store.value("settings", "custom_themes")) == 1
    assert store.value("settings", "custom_themes")[0]["colors"]["accent"] == "#00ff00"
    # A second new one gets the next number, and both survive a restart
    assert service.save_theme(COLORS)
    again = SettingsService(StateStore(), path, SimEqualizer())
    assert again.values["theme"] == "custom-2"
    assert [t["name"] for t in again.values["custom_themes"]] == ["Custom 1", "Custom 2"]


def test_custom_theme_delete_and_bad_colours(settings):
    service, store, _, _ = settings
    assert service.save_theme(COLORS)
    assert service.save_theme({**COLORS, "bg": "red"}) is False          # not a #rrggbb colour
    assert service.save_theme({"bg": "#000000"}) is False               # missing colours
    assert service.change("theme", "custom-9") is False                 # no such theme
    assert service.delete_theme("custom-1")
    assert store.value("settings", "theme") == "daylight"               # was in use, so back to default
    assert store.value("settings", "custom_themes") == []


def test_custom_themes_locked_while_driving(settings):
    service, store, _, _ = settings
    store.update("car", online=True, speed_mph=30)
    assert service.save_theme(COLORS) is False
    assert store.value("settings", "custom_themes") == []


def test_startup_volume_settings(settings):
    service, store, _, _ = settings
    assert service.volume_at_start(80) == 40                  # default: fixed at 40
    assert service.change("startup_volume", 25)
    assert service.volume_at_start(80) == 25
    assert service.change("volume_mode", "last")
    assert service.volume_at_start(60) == 60
    assert service.volume_at_start(100) == 75                 # never starts deafening
    assert service.volume_at_start(None) == 25                # nothing saved yet
    assert service.change("startup_volume", 150) is False
    assert service.change("startup_volume", True) is False
    assert service.change("volume_mode", "loud") is False


def test_new_app_buttons_are_added_to_an_old_saved_order(tmp_path):
    # A settings file from before the Phone and Fuel pages existed:
    # the new buttons are added on the end, in their default order
    path = tmp_path / "settings.json"
    path.write_text('{"app_order": ["music", "carplay", "camera", "car", "system"]}')
    service = SettingsService(StateStore(), path, SimEqualizer())
    assert service.values["app_order"] == ["music", "carplay", "camera", "car", "system",
                                           "phone", "fuel"]


def test_old_status_panel_settings_are_folded_into_one(tmp_path):
    # Before: "status_panel": show/hide and a separate "panel_side"
    path = tmp_path / "settings.json"
    path.write_text('{"status_panel": "show", "panel_side": "left"}')
    assert SettingsService(StateStore(), path, SimEqualizer()).values["status_panel"] == "left"
    path.write_text('{"status_panel": "hide", "panel_side": "left"}')
    assert SettingsService(StateStore(), path, SimEqualizer()).values["status_panel"] == "hide"


def test_night_theme_for_headlights(settings):
    service, store, _, path = settings
    # Default: dark Midnight at night (the day default is the bright Daylight)
    assert store.value("settings", "night_theme") == "midnight"
    assert service.change("night_theme", "same")
    assert service.change("night_theme", "graphite")
    assert service.change("night_theme", "no-such-theme") is False
    # Saving a custom theme from the Night slot sets the night theme, not the day one
    assert service.save_theme(COLORS, slot="night")
    assert store.value("settings", "night_theme") == "custom-1"
    assert store.value("settings", "theme") == "daylight"
    # Survives a restart
    assert SettingsService(StateStore(), path, SimEqualizer()).values["night_theme"] == "custom-1"
    # Deleting it puts night back to the default
    assert service.delete_theme("custom-1")
    assert store.value("settings", "night_theme") == "midnight"


def test_choose_tiles_and_status_panel_rows(settings):
    service, store, _, path = settings
    assert service.change("car_tiles", ["trans_f", "speed_mph", "stft_pct"])
    assert service.change("panel_items", ["speed", "trans_f", "range_miles"])   # clock + rpm bar hidden
    assert service.change("car_tiles", ["nope"]) is False                    # unknown item
    assert service.change("car_tiles", ["rpm", "rpm"]) is False              # twice
    assert service.change("panel_items", ["clock"] + DEFAULTS["car_tiles"])                 # 8 numbers fit
    assert service.change("panel_items", DEFAULTS["car_tiles"] + ["trans_f"]) is False      # 9 don't
    assert SettingsService(StateStore(), path, SimEqualizer()).values["car_tiles"] == ["trans_f", "speed_mph", "stft_pct"]


def test_camera_guide_settings(settings):
    service, store, _, _ = settings
    g = store.value("settings", "camera_guides")
    assert g["show"] and g["follow"] and g["width"] == 100
    assert service.change("camera_guides", {**g, "up": 99, "flip": True})
    assert store.value("settings", "camera_guides")["up"] == 30           # kept inside its range
    assert service.change("camera_guides", {"show": False}) is False      # incomplete
    assert service.change("camera_guides", {**g, "width": "wide"}) is False


def test_brightness_can_change_while_driving(settings):
    service, store, _, _ = settings
    store.update("car", online=True, speed_mph=45)
    assert service.change("brightness_night", 30)                     # allowed on the move
    assert service.change("theme", "ocean") is False                  # other settings still locked
    assert service.change("brightness_day", 2) is False               # below 5 %


def test_towing_mode_can_be_switched_while_driving(settings):
    service, store, _, _ = settings
    assert store.value("settings", "towing") is False                  # off unless switched on
    store.update("car", online=True, speed_mph=45)
    assert service.change("towing", True)                             # forgot to switch it on: fine
    assert store.value("settings", "towing") is True
    assert service.change("towing", "yes") is False                   # on/off only


def test_brightness_follows_headlights_and_dash_dimmer():
    from hamish.display.brightness import target_brightness
    s = {"brightness_day": 100, "brightness_night": 60, "brightness_follow_dash": True}
    assert target_brightness(s, lights=False, dash_dim=10) == (100, "day")       # dimmer ignored in daylight
    assert target_brightness(s, lights=True, dash_dim=100) == (60, "dash")
    assert target_brightness(s, lights=True, dash_dim=0) == (12, "dash")         # 20 % floor, never black
    assert target_brightness(s, lights=True, dash_dim=None) == (60, "night")     # no dimmer signal
    assert target_brightness({**s, "brightness_follow_dash": False}, True, 0) == (60, "night")


async def test_dsi_backlight_file_is_used_when_present(tmp_path):
    # Pi 7 inch touchscreen: brightness is a file, 0..max_brightness
    from hamish.display.brightness import DdcBrightness, SysfsBrightness, pick_backend
    assert isinstance(pick_backend("auto", str(tmp_path / "none")), DdcBrightness)   # HDMI screen
    screen = tmp_path / "10-0045"
    screen.mkdir()
    (screen / "max_brightness").write_text("255\n")
    (screen / "brightness").write_text("255\n")
    backend = pick_backend("auto", str(tmp_path))
    assert isinstance(backend, SysfsBrightness)
    await backend.set(40)
    assert (screen / "brightness").read_text() == "102"


def test_sleek_look_is_the_default_and_classic_can_be_picked(settings):
    service, store, _, _ = settings
    assert store.value("settings", "look") == "sleek"
    assert service.change("look", "classic") and store.value("settings", "look") == "classic"
    assert service.change("look", "shiny") is False
