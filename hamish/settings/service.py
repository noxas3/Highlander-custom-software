"""
Driver settings: equalizer, colour theme and screen layout.

Rules:
  * Settings can only be CHANGED while parked. While moving, every change is
    refused here (and the screen greys the controls out), so nothing can
    be rearranged or broken by a tap on the move. Settings still APPLY
    while driving, of course.
  * Settings are saved to settings.json (on the Pi's writable data area),
    so they survive restarts and software updates.
  * Every value is checked; a damaged settings file just falls back to the
    defaults instead of stopping the screen from starting.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import re
from pathlib import Path

from .. import display_items
from ..state import StateStore
from . import equalizer

log = logging.getLogger(__name__)

THEMES = ("midnight", "graphite", "daylight", "highlander-red", "ocean",
          "sage", "trail")   # sage + trail: TrailCurrent colours (2026-12-18)
# Status panel: where it sits, or "hide" to give the main area the full width
STATUS_PANEL = ("hide", "left", "right")
# Custom themes: the driver mixes their own colours in Settings > Theme.
# Each one is {"id": "custom-1", "name": "Custom 1", "colors": {slot: "#rrggbb"}}.
THEME_SLOTS = ("bg", "panel", "accent", "text")   # background, cards/bars, "on" colour, writing
MAX_CUSTOM_THEMES = 8
HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
PANEL_WIDTHS = ("narrow", "normal", "wide")
BAR_SIZES = ("compact", "normal", "large")
APPS = ("carplay", "phone", "music", "camera", "car", "fuel", "system")
# animated = light beam + name, simple = name fades in, glow = name glows in the
# theme colour, image = the driver's own picture (hamish/startup_image.py)
STARTUP_STYLES = ("animated", "simple", "glow", "image", "off")
STARTUP_SECONDS = (2, 3, 5, 8)   # how long the startup screen shows
# Volume when the car starts (Settings > Sound):
#   "fixed" = always start at startup_volume
#   "last"  = start where you left it, but never louder than MAX_RESUME_VOLUME
VOLUME_MODES = ("fixed", "last")
MAX_RESUME_VOLUME = 75
MAX_STARTUP_TEXT = 20

TEXT_SIZES = ("auto", "normal", "large")
# Overall look (Settings > Theme), Trae 23 Dec 2026: "closer to what Tesla has,
# sleek, optimized for user experience". "sleek" = edge-to-edge, flat, big
# thin numbers, car picture in the status panel. "classic" = the boxed look before.
LOOKS = ("sleek", "classic")
DRIVING_OK = {"brightness_day", "brightness_night", "brightness_follow_dash",
              "towing"}   # one tap, and a forgotten switch shouldn't wait for a stop
CAMERA_GUIDES = {"show": True, "follow": True, "flip": False, "up": 0, "width": 100, "shift": 0}
# Allowed range for each guide-line nudge (in % of the screen; width in % of normal)
GUIDE_LIMITS = {"up": (-30, 30), "width": (60, 140), "shift": (-20, 20)}

DEFAULTS = {
    "eq_preset": "Flat",
    "eq_gains": equalizer.PRESETS["Flat"],
    "volume_mode": "fixed",
    "startup_volume": 40,
    "theme": "daylight",    # Trae, 16 Dec 2026: light theme by day
    # Theme used while the headlights are on (the Pico reads the radio plug's
    # ILL+ wire). "same" = keep the day theme at night too. Defaults to the
    # dark Midnight theme so the bright day theme doesn't glare at night.
    "night_theme": "midnight",
    "look": "sleek",
    # Sleek look: the car panel sits on the driver's side (left), like a Tesla
    "status_panel": "left",
    "panel_width": "normal",
    "bar_size": "normal",
    # Small print size: auto = bigger on small screens (the 7 inch test screen)
    "text_size": "auto",
    "app_order": list(APPS),
    # Startup screen (Settings > Theme). The words can be changed in settings.json.
    "startup_style": "animated",
    "startup_text": "HAMISH",
    "startup_subtext": "the Highlander",
    "startup_seconds": 3,
    "custom_themes": [],
    # What the Car health tiles and the status panel show (keys from
    # hamish/display_items.py, in the order picked)
    "car_tiles": list(display_items.DEFAULT_TILES),
    # Backup camera guide lines (camera screen > cog): shown or not, bend with
    # the steering wheel or not, and nudges to line them up with Hamish's camera
    "camera_guides": dict(CAMERA_GUIDES),
    # Screen brightness, % (Settings > Theme). Night = headlights on; with
    # "follow dash" the night level also goes up and down with the car's
    # dash dimmer wheel. See hamish/display/brightness.py.
    "brightness_day": 100,
    "brightness_night": 60,
    "brightness_follow_dash": True,
    "panel_items": list(display_items.DEFAULT_PANEL),
    # Towing mode (Fuel page): a trailer is hooked up. The range then uses
    # the towing MPG average, and the status panel shows the transmission
    # temperature. Stays on between drives until switched off.
    "towing": False,
}


class SettingsService:
    def __init__(self, store: StateStore, path: str | Path, eq_backend) -> None:
        self.store = store
        self.path = Path(path)
        self.eq = eq_backend
        self.values = self._load()
        store.update("settings", locked=False, message="",
                     # the screen builds its preset buttons and sliders from these
                     presets=list(equalizer.PRESETS), bands=[equalizer.band_label(b) for b in equalizer.BANDS],
                     # ...and the tile / status panel checklists from this
                     catalog=display_items.ITEMS, max_tiles=display_items.MAX_TILES,
                     max_panel=display_items.MAX_PANEL,
                     **copy.deepcopy(self.values))
        self._apply_eq()
        store.subscribe(self._on_change)

    # ------------------------------------------------------------- storage
    def _load(self) -> dict:
        values = copy.deepcopy(DEFAULTS)
        try:
            saved = json.loads(self.path.read_text())
        except FileNotFoundError:
            return values
        except (OSError, ValueError) as exc:
            log.warning("Settings file unreadable (%s); using defaults", exc)
            return values
        if not isinstance(saved, dict):
            log.warning("Settings file is damaged; using defaults")
            return values
        # Older settings had "status_panel": show/hide plus "panel_side": left/right.
        # Fold them into the one "status_panel": hide/left/right setting.
        side = saved.pop("panel_side", None)
        if saved.get("status_panel") == "show":
            saved["status_panel"] = side if side in ("left", "right") else "right"
        # A software update can add a new app button (e.g. Fuel). Add any new
        # ones to the end of a saved order instead of throwing the order away.
        order = saved.get("app_order")
        if isinstance(order, list) and all(a in APPS for a in order):
            saved["app_order"] = order + [a for a in APPS if a not in order]
        # Custom themes first, so that "theme": "custom-2" can be checked against them
        keys = sorted(saved, key=lambda k: k != "custom_themes")
        for key in keys:
            value = saved[key]
            try:
                values[key] = self._check(key, value, values["custom_themes"])
            except (ValueError, TypeError) as exc:
                log.warning("Ignoring saved setting %s: %s", key, exc)
        return values

    def _save(self) -> bool:
        """Save to the SD card. False if it can't be written (card full or
        failing): the setting still works until the next start."""
        try:
            self._write_file()
            return True
        except OSError as exc:
            log.warning("Could not save settings: %s", exc)
            return False

    def _write_file(self) -> None:
        """Write to a temp file then rename, so a power cut can't leave half a file."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        with open(tmp, "w") as fh:
            json.dump(self.values, fh, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)

    # ----------------------------------------------------------- validation
    @staticmethod
    def _check(key: str, value, custom_themes: list):
        """Return a cleaned-up value, or raise ValueError if it isn't allowed.

        custom_themes is the current list of saved custom themes, so a
        custom theme can be picked by its id like a built-in one."""
        if key == "eq_preset":
            if value not in equalizer.PRESETS and value != "Custom":
                raise ValueError("unknown preset")
            return value
        if key == "eq_gains":
            return equalizer.clamp_gains(value)
        if key in ("startup_text", "startup_subtext"):
            text = str(value).strip()
            if len(text) > MAX_STARTUP_TEXT or not text.isprintable():
                raise ValueError(f"startup text must be up to {MAX_STARTUP_TEXT} plain characters")
            return text
        if key == "startup_volume":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 100:
                raise ValueError("startup volume must be 0-100")
            return int(value)
        if key == "theme":
            if value not in THEMES and value not in [t["id"] for t in custom_themes]:
                raise ValueError("unknown theme")
            return value
        if key == "night_theme":
            # Night can also be "same" (= follow the day theme)
            if value != "same" and value not in THEMES and value not in [t["id"] for t in custom_themes]:
                raise ValueError("unknown theme")
            return value
        if key in ("brightness_day", "brightness_night"):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 5 <= value <= 100:
                raise ValueError("brightness must be 5-100")
            return int(value)
        if key in ("brightness_follow_dash", "towing"):
            if not isinstance(value, bool):
                raise ValueError("must be true or false")
            return value
        if key == "camera_guides":
            if not isinstance(value, dict) or set(value) != set(CAMERA_GUIDES):
                raise ValueError("camera guide settings incomplete")
            clean = {}
            for k, v in value.items():
                if k in GUIDE_LIMITS:
                    if isinstance(v, bool) or not isinstance(v, (int, float)):
                        raise ValueError(f"{k} must be a number")
                    lo, hi = GUIDE_LIMITS[k]
                    clean[k] = max(lo, min(hi, round(v)))
                else:
                    clean[k] = bool(v)
            return clean
        if key == "car_tiles":
            return display_items.check_list(value, display_items.ITEM_KEYS, display_items.MAX_TILES)
        if key == "panel_items":
            return display_items.check_list(value, display_items.ITEM_KEYS + display_items.PANEL_EXTRAS,
                                            display_items.MAX_PANEL)
        if key == "custom_themes":
            if not isinstance(value, list) or len(value) > MAX_CUSTOM_THEMES:
                raise ValueError(f"up to {MAX_CUSTOM_THEMES} custom themes")
            return [check_custom_theme(t) for t in value]
        if key == "startup_seconds":
            if value not in STARTUP_SECONDS:
                raise ValueError(f"startup length must be one of {STARTUP_SECONDS} seconds")
            return value
        choices = {"volume_mode": VOLUME_MODES, "startup_style": STARTUP_STYLES, "status_panel": STATUS_PANEL, "panel_width": PANEL_WIDTHS, "bar_size": BAR_SIZES,
                   "text_size": TEXT_SIZES, "look": LOOKS}
        if key in choices:
            if value not in choices[key]:
                raise ValueError(f"{key} must be one of {choices[key]}")
            return value
        if key == "app_order":
            if sorted(value) != sorted(APPS):
                raise ValueError("app order must list every app exactly once")
            return list(value)
        raise ValueError(f"unknown setting {key}")

    # ------------------------------------------------------------- driving lock
    def moving(self) -> bool:
        car = self.store.get("car")
        if not car.get("online"):
            return False
        speed = car.get("speed_mph")
        # Car answering but no fresh speed reading: we can't tell, so play
        # safe and treat it as moving (the OBD service sends None, not an
        # old number, when a speed read fails)
        return speed is None or speed > 0

    def _on_change(self, section: str, data: dict) -> None:
        # Keep the screen's lock icon in step with the car's speed
        if section == "car":
            self.store.update("settings", locked=self.moving())

    # -------------------------------------------------------------- changes
    def change(self, key: str, value) -> bool:
        """Change one setting from the screen. Returns False if refused."""
        # Brightness can be changed while driving (it's dark, the screen's too
        # bright: that can't wait), and so can Towing mode. Everything else
        # waits until parked.
        if self.moving() and key not in DRIVING_OK:
            self.store.update("settings", message="Settings are locked while driving")
            return False
        try:
            clean = self._check(key, value, self.values["custom_themes"])
        except (ValueError, TypeError) as exc:
            self.store.update("settings", message=str(exc))
            return False

        self.values[key] = clean
        if key == "eq_preset" and clean != "Custom":
            self.values["eq_gains"] = list(equalizer.PRESETS[clean])  # picking a preset sets the bands
        elif key == "eq_gains":
            # Moving a slider by hand makes it "Custom" unless it matches a preset exactly
            match = [n for n, g in equalizer.PRESETS.items() if g == clean]
            self.values["eq_preset"] = match[0] if match else "Custom"
        saved = self._save()
        self.store.update("settings", message="" if saved else "Changed, but couldn't save it (SD card full?)", **copy.deepcopy(self.values))
        if key.startswith("eq_"):
            self._apply_eq()
        return True

    def reset_layout(self) -> bool:
        """Put the screen layout back to how it came."""
        for key in ("look", "status_panel", "panel_width", "bar_size", "app_order", "panel_items", "text_size"):
            if not self.change(key, DEFAULTS[key]):
                return False
        return True

    # -------------------------------------------------------- custom themes
    def save_theme(self, colors: dict, theme_id: str | None = None, slot: str = "day") -> bool:
        """Save a custom theme and switch to it.

        slot says which theme it becomes: "day" (the normal theme) or
        "night" (used while the headlights are on).

        With theme_id of an existing custom theme, that one is overwritten
        ("Save"); without, a new one is added ("Save as new") and named
        Custom 1, Custom 2... (the car has no keyboard, so no typing)."""
        themes = copy.deepcopy(self.values["custom_themes"])
        existing = [t for t in themes if t["id"] == theme_id]
        if existing:
            existing[0]["colors"] = colors
            new_id = theme_id
        else:
            # Pick the lowest free number, so deleting Custom 2 frees "custom-2"
            used = {t["id"] for t in themes}
            n = next(i for i in range(1, MAX_CUSTOM_THEMES + 2) if f"custom-{i}" not in used)
            new_id = f"custom-{n}"
            themes.append({"id": new_id, "name": f"Custom {n}", "colors": colors})
        # change() does the driving lock and the colour checks
        key = "night_theme" if slot == "night" else "theme"
        return self.change("custom_themes", themes) and self.change(key, new_id)

    def delete_theme(self, theme_id: str) -> bool:
        """Remove a custom theme. If it was in use, go back to the
        default (Daylight by day, Midnight at night)."""
        themes = [t for t in self.values["custom_themes"] if t["id"] != theme_id]
        if self.values["theme"] == theme_id and not self.change("theme", DEFAULTS["theme"]):
            return False
        if self.values["night_theme"] == theme_id and not self.change("night_theme", DEFAULTS["night_theme"]):
            return False
        return self.change("custom_themes", themes)

    def volume_at_start(self, last_volume: int | None) -> int:
        """The volume to start a drive at, following the driver's choice."""
        if self.values["volume_mode"] == "last" and last_volume is not None:
            return max(0, min(MAX_RESUME_VOLUME, int(last_volume)))
        return self.values["startup_volume"]

    def _apply_eq(self) -> None:
        error = self.eq.apply(self.values["eq_gains"])
        if error:
            log.warning(error)
            self.store.update("settings", message=error)


def check_custom_theme(theme) -> dict:
    """Check one saved custom theme and return a clean copy (raises ValueError)."""
    if not isinstance(theme, dict):
        raise ValueError("bad custom theme")
    theme_id, name = str(theme.get("id", "")), str(theme.get("name", ""))
    if not re.fullmatch(r"custom-\d{1,2}", theme_id):
        raise ValueError("bad custom theme id")
    if not name or len(name) > MAX_STARTUP_TEXT or not name.isprintable():
        raise ValueError("bad custom theme name")
    colors = theme.get("colors")
    if not isinstance(colors, dict):
        raise ValueError("custom theme needs colours")
    clean = {}
    for slot in THEME_SLOTS:
        value = colors.get(slot)
        if not isinstance(value, str) or not HEX_COLOR.match(value):
            raise ValueError(f"custom theme colour {slot} must look like #1a2b3c")
        clean[slot] = value.lower()
    return {"id": theme_id, "name": name, "colors": clean}
