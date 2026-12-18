"""
A pretend Pico climate board.

It has the same methods as the real serial connection (readline / write /
close), so the climate service can't tell it apart from the real thing.

Instead of a real car's A/C computer, it changes the simulated World:
"SET FAN 5" makes the pretend fan blow harder, which cools the pretend
cabin, which the pretend cabin sensor then reports back in STATUS lines.
"""

from __future__ import annotations

import asyncio

from ..climate import protocol
from .world import World

STATUS_INTERVAL = 0.2  # the real Pico also sends STATUS 5 times a second


class SimulatedPico:
    def __init__(self, world: World) -> None:
        self.world = world
        self._lines: asyncio.Queue[str] = asyncio.Queue()
        self._task = asyncio.get_running_loop().create_task(self._status_loop())
        self.shutdown_requested = False   # tests check this after "SHUTDOWN"
        self.holds = 0                    # how many HOLDs the Pi sent ("Keep showing")
        self.last_heartbeat = 0.0
        self.received: list[str] = []      # every line we were sent (handy in tests)
        # Like the real Pico at start-up: both wheel-button wires settle at "no button"
        for wire in (1, 2):
            self.wheel(wire, 3990)

    # ---------------------------------------------- the "transport" methods
    async def readline(self) -> str:
        return await self._lines.get()

    def write(self, line: str) -> None:
        self.received.append(line)
        words = line.split()
        if not words:
            return
        if words[0] == "HB":
            self.last_heartbeat = self.world.t
            return
        if words[0] == "HOLD":
            self.holds += 1
            self._lines.put_nowait("OK")
            return
        if words[0] == "SHUTDOWN":
            self.shutdown_requested = True
            self._lines.put_nowait("OK")
            return
        if words[0] == "SET" and len(words) == 3:
            self._lines.put_nowait(self._apply(words[1], words[2]))
            return
        self._lines.put_nowait("ERR unknown command")

    def close(self) -> None:
        self._task.cancel()

    # ------------------------------------------------------- test helpers
    def press_backup_defrost(self) -> None:
        """Pretend someone pressed the hidden backup defrost button."""
        c = self.world.climate
        c.mode, c.ac, c.fan = "defrost", True, max(c.fan, 7)
        self._lines.put_nowait("EVENT DEFROST_BUTTON")

    def wheel(self, wire: int, reading: int) -> None:
        """Pretend a steering-wheel button wire settled at a reading (firmware swc.c)."""
        self._lines.put_nowait(f"SWC {wire} {reading}")

    # ------------------------------------------------------------ internals
    def _apply(self, word: str, raw: str) -> str:
        """Carry out a SET command on the pretend car."""
        names = {v: k for k, v in protocol.SETTING_WORDS.items()}
        name = names.get(word)
        if name is None:
            return "ERR unknown setting"
        value: object = raw
        if name in ("fan", "blend"):
            value = int(raw)
        elif name != "mode":
            value = raw == "1"
        try:
            protocol.validate_setting(name, value)
        except ValueError as exc:
            return f"ERR {exc}"
        setattr(self.world.climate, name, value)
        return "OK"

    async def _status_loop(self) -> None:
        while True:
            w, c = self.world, self.world.climate
            line = protocol.format_status(
                {
                    "fan": c.fan,
                    "blend": c.blend,
                    "mode": c.mode,
                    "ac": c.ac,
                    "recirc": c.recirc,
                    "rear_defrost": c.rear_defrost,
                    "rear": c.rear,
                    "cabin_f": w.cabin_f,
                    "humidity_pct": w.humidity_pct,
                    "vent_f": w.vent_f,
                    "acc": w.acc_on,
                    "reverse": w.gear == "R",
                    "lights": w.headlights,
                    "dash_dim": w.dash_dim,
                    "bypass": False,
                    "lin": "ok",
                    "trailer": w.trailer_plug(),   # trl=: the pretend trailer plug
                }
            )
            self._lines.put_nowait(line)
            await asyncio.sleep(STATUS_INTERVAL)
