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
from pathlib import Path

from ..state import StateStore
from . import equalizer

log = logging.getLogger(__name__)

THEMES = ("midnight", "graphite", "daylight", "highlander-red", "ocean")
PANEL_SIDES = ("left", "right")
PANEL_WIDTHS = ("narrow", "normal", "wide")
BAR_SIZES = ("compact", "normal", "large")
APPS = ("carplay", "music", "camera", "car", "system")
STARTUP_STYLES = ("animated", "simple", "off")
MAX_STARTUP_TEXT = 20

DEFAULTS = {
    "eq_preset": "Flat",
    "eq_gains": equalizer.PRESETS["Flat"],
    "theme": "midnight",
    "panel_side": "right",
    "panel_width": "normal",
    "bar_size": "normal",
    "app_order": list(APPS),
    # Startup screen (Settings > Theme). The words can be changed in settings.json.
    "startup_style": "animated",
    "startup_text": "HAMISH",
    "startup_subtext": "the Highlander",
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
        for key, value in saved.items():
            try:
                values[key] = self._check(key, value)
            except (ValueError, TypeError) as exc:
                log.warning("Ignoring saved setting %s: %s", key, exc)
        return values

    def _save(self) -> None:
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
    def _check(key: str, value):
        """Return a cleaned-up value, or raise ValueError if it isn't allowed."""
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
        choices = {"startup_style": STARTUP_STYLES, "theme": THEMES, "panel_side": PANEL_SIDES, "panel_width": PANEL_WIDTHS, "bar_size": BAR_SIZES}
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
        return bool(car.get("online") and (car.get("speed_mph") or 0) > 0)

    def _on_change(self, section: str, data: dict) -> None:
        # Keep the screen's lock icon in step with the car's speed
        if section == "car":
            self.store.update("settings", locked=self.moving())

    # -------------------------------------------------------------- changes
    def change(self, key: str, value) -> bool:
        """Change one setting from the screen. Returns False if refused."""
        if self.moving():
            self.store.update("settings", message="Settings are locked while driving")
            return False
        try:
            clean = self._check(key, value)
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
        self._save()
        self.store.update("settings", message="", **copy.deepcopy(self.values))
        if key.startswith("eq_"):
            self._apply_eq()
        return True

    def reset_layout(self) -> bool:
        """Put the screen layout back to how it came."""
        for key in ("panel_side", "panel_width", "bar_size", "app_order"):
            if not self.change(key, DEFAULTS[key]):
                return False
        return True

    def _apply_eq(self) -> None:
        error = self.eq.apply(self.values["eq_gains"])
        if error:
            log.warning(error)
            self.store.update("settings", message=error)
