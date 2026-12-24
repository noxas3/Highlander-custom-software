"""
Steering-wheel buttons: learn them on screen, then use them.

Hamish's wheel buttons are a resistor ladder on two wires (radio plug
pins 21/22 with 23 as ground, per the community pin-out; check with a
meter). Each button gives a different reading. Which reading is which
button isn't published, so the driver teaches the screen:

  Settings > Wheel > "Learn buttons"
    1. Hands off the wheel: the readings right now are "no button".
    2. Press and hold a wheel button: its reading shows on screen.
    3. Tap what it should do (Volume +, Next, Answer/Hang up...).
    Repeat for each button, then "Done".

The Pico does the electrical part (firmware swc.c): it waits for a
reading to settle and sends "SWC <wire> <reading>". This file matches each
reading to the nearest learned button.

Volume buttons repeat while held; the others act once per press.
Saved in wheel.json next to the settings file.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Awaitable, Callable

from .state import StateStore

log = logging.getLogger(__name__)

# What a button can do, with the words shown on screen
ACTIONS = {
    "volume_up": "Volume +",
    "volume_down": "Volume −",
    "next": "Next song",
    "prev": "Previous song",
    "play_pause": "Play / pause",
    "mute": "Mute",
    "answer_hangup": "Answer / hang up",
    "source": "Change input",
}
REPEATING = {"volume_up", "volume_down"}   # keep going while the button is held

IDLE_GAP = 250        # a reading this far (out of 4095) from "no button" is a press
MATCH_GAP = 150       # a press within this of a learned button is that button
REPEAT_AFTER = 0.5    # seconds held before volume starts repeating
REPEAT_EVERY = 0.25


class WheelButtons:
    def __init__(self, store: StateStore, path: str | Path,
                 do_action: Callable[[str], Awaitable[None]], moving: Callable[[], bool] = lambda: False) -> None:
        self.store = store
        self.path = Path(path)
        self.do_action = do_action       # carries out an action name (HeadUnit._wheel_action)
        self.moving = moving             # learning is locked while driving, like other settings
        self.idle: dict[int, int] = {}   # wire -> "no button" reading
        self.buttons: list[dict] = []    # [{"wire": 1, "reading": 1205, "action": "volume_up"}]
        self.readings: dict[int, int] = {}   # latest reading on each wire
        self.learning = False
        self.captured: dict | None = None    # the press waiting to be given an action
        self._repeat: asyncio.Task | None = None
        self._load()
        self._publish()

    # ------------------------------------------------------- from the Pico
    def reading(self, wire: int, value: int) -> None:
        """A wire settled at a new reading (called for every "SWC" line)."""
        self.readings[wire] = value
        self._stop_repeat()
        if self.learning:
            if self._is_press(wire, value):
                self.captured = {"wire": wire, "reading": value}
            self._publish()
            return
        if not self._is_press(wire, value):
            return   # let go
        button = self.match(wire, value)
        if button is None:
            log.info("Wheel button not learned yet (wire %d, reading %d)", wire, value)
            return
        self._fire(button["action"])
        if button["action"] in REPEATING:
            self._repeat = asyncio.get_running_loop().create_task(self._keep_repeating(button["action"]))

    def link_lost(self) -> None:
        """The Pico went quiet, so we'd never hear a button being let go.
        Stop repeating, or a held Volume + would climb to full volume."""
        self._stop_repeat()

    def match(self, wire: int, value: int) -> dict | None:
        """The learned button nearest this reading, if it's close enough."""
        near = [b for b in self.buttons if b["wire"] == wire and abs(b["reading"] - value) <= MATCH_GAP]
        return min(near, key=lambda b: abs(b["reading"] - value)) if near else None

    def _is_press(self, wire: int, value: int) -> bool:
        idle = self.idle.get(wire)
        return idle is not None and abs(value - idle) > IDLE_GAP

    # --------------------------------------------------- from the screen
    def start_learning(self) -> None:
        if self.moving():
            self.store.update("wheel", message="Wheel setup is locked while driving")
            return
        # Hands off the wheel right now: these readings mean "no button"
        if not self.readings:
            self.store.update("wheel", message="No readings from the wheel yet. Is the Pico connected?")
            return
        self.idle = dict(self.readings)
        self.learning, self.captured = True, None
        self._save()
        self._publish(message="Press and hold a wheel button")

    def assign(self, action: str) -> None:
        """Give the captured press an action (replacing any button at that reading)."""
        if not self.learning or self.captured is None or (action not in ACTIONS and action != "none"):
            return
        wire, value = self.captured["wire"], self.captured["reading"]
        self.buttons = [b for b in self.buttons if not (b["wire"] == wire and abs(b["reading"] - value) <= MATCH_GAP)]
        if action != "none":
            self.buttons.append({"wire": wire, "reading": value, "action": action})
        self.captured = None
        self._save()
        self._publish(message=f"Saved: {ACTIONS.get(action, 'nothing')}. Press the next button, or tap Done.")

    def forget(self, index: int) -> None:
        if 0 <= index < len(self.buttons) and not self.moving():
            del self.buttons[index]
            self._save()
            self._publish()

    def stop_learning(self) -> None:
        self.learning, self.captured = False, None
        self._publish(message="")

    # ------------------------------------------------------------ internals
    def _fire(self, action: str) -> None:
        asyncio.get_running_loop().create_task(self._run_action(action))

    async def _run_action(self, action: str) -> None:
        try:
            await self.do_action(action)
        except Exception:
            log.exception("Wheel button action %s failed", action)

    async def _keep_repeating(self, action: str) -> None:
        await asyncio.sleep(REPEAT_AFTER)
        while True:
            await self._run_action(action)
            await asyncio.sleep(REPEAT_EVERY)

    def _stop_repeat(self) -> None:
        if self._repeat:
            self._repeat.cancel()
            self._repeat = None

    def _publish(self, **extra) -> None:
        self.store.update(
            "wheel", learning=self.learning, captured=self.captured, readings=dict(self.readings),
            buttons=[dict(b, label=ACTIONS.get(b["action"], b["action"])) for b in self.buttons],
            actions=[[k, v] for k, v in ACTIONS.items()], **extra)

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text())
            self.idle = {int(k): int(v) for k, v in data.get("idle", {}).items()}
            self.buttons = [{"wire": int(b["wire"]), "reading": int(b["reading"]), "action": b["action"]}
                            for b in data.get("buttons", []) if b["action"] in ACTIONS]
        except (OSError, ValueError, AttributeError, KeyError, TypeError):
            pass   # nothing learned yet

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"idle": self.idle, "buttons": self.buttons}, indent=1))
            tmp.replace(self.path)   # all-or-nothing, so a power cut can't leave half a file
        except OSError as exc:
            log.warning("Couldn't save wheel buttons: %s", exc)
