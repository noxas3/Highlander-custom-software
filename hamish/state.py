"""
The shared "state store" for the whole head unit.

Every part of the system (OBD reader, climate link, music player, power
monitor...) writes what it knows into ONE place: this store. The web UI is
then sent a copy of the store every time something changes.

Why do it this way?
  * Each service only has to know about the store, not about each other.
  * The screen always shows the same picture as the code is working with.
  * Tests can look in the store to check that a service did its job.

The state is a dictionary of "sections", for example:

    {
      "car":     {"speed_mph": 42, "rpm": 1800, ...},
      "climate": {"fan": 3, "ac": True, ...},
      "music":   {"playing": True, "title": "..."},
    }
"""

from __future__ import annotations

import asyncio
import copy
import time
from typing import Any, Callable


# A "listener" is any function that wants to be told when state changes.
# It receives the name of the section that changed and the new section dict.
Listener = Callable[[str, dict], None]


class StateStore:
    """Holds the current state of the car and the head unit."""

    def __init__(self) -> None:
        # The actual data, one dictionary per section.
        self._sections: dict[str, dict[str, Any]] = {}
        # Functions to call when anything changes.
        self._listeners: list[Listener] = []
        # An asyncio Event that is "set" whenever something changes.
        # The web server waits on this to know when to push an update.
        self._changed = asyncio.Event()

    # ------------------------------------------------------------------ read
    def get(self, section: str) -> dict[str, Any]:
        """Return a COPY of one section (copies stop callers editing it by accident)."""
        return copy.deepcopy(self._sections.get(section, {}))

    def value(self, section: str, key: str, default: Any = None) -> Any:
        """Return a single value, e.g. store.value("car", "speed_mph")."""
        return self._sections.get(section, {}).get(key, default)

    def snapshot(self, without: set[tuple[str, str]] = frozenset()) -> dict[str, dict[str, Any]]:
        """Return a copy of everything. This is what gets sent to the screen.

        without = (section, key) pairs to leave out, e.g. {("music", "library")}
        when the screen already has the song list."""
        if not without:
            return copy.deepcopy(self._sections)
        return copy.deepcopy({section: {k: v for k, v in data.items() if (section, k) not in without}
                              for section, data in self._sections.items()})

    # ----------------------------------------------------------------- write
    def update(self, section: str, **values: Any) -> bool:
        """
        Merge new values into a section.

        Only fires listeners if something actually changed, so services can
        call this many times a second without flooding the screen.
        Returns True if anything changed.
        """
        current = self._sections.setdefault(section, {})
        changed = False
        for key, new_value in values.items():
            if current.get(key, object()) != new_value:
                current[key] = new_value
                changed = True

        if changed:
            current["_updated"] = time.time()  # handy for "data is stale" checks
            self._notify(section)
        return changed

    def replace(self, section: str, values: dict[str, Any]) -> None:
        """Throw away a section and put a new one in its place."""
        self._sections[section] = dict(values, _updated=time.time())
        self._notify(section)

    # ------------------------------------------------------------- listening
    def subscribe(self, listener: Listener) -> None:
        """Ask to be called whenever any section changes."""
        self._listeners.append(listener)

    def next_change(self) -> asyncio.Event:
        """The Event that the NEXT change will set. Take it BEFORE reading
        the state, then wait on it after using what you read: a change that
        lands in between is then never missed."""
        return self._changed

    async def wait_for_change(self) -> None:
        """Pause until something changes (used by the web server).

        Each change "sets" the current Event and swaps in a fresh one, so
        every waiter (e.g. two screens) is woken, not just the first.
        """
        await self._changed.wait()

    def _notify(self, section: str) -> None:
        self._changed.set()
        self._changed = asyncio.Event()
        data = self._sections[section]
        for listener in list(self._listeners):
            try:
                listener(section, data)
            except Exception:  # a broken listener must never crash the car UI
                import logging

                logging.getLogger(__name__).exception("state listener failed")
