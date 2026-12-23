"""
The climate service: the Pi side of the on-screen climate controls.

Jobs:
  * Keep a connection to the Pico climate board (USB serial).
  * Read its STATUS lines and put them in the state store:
      - "climate" section: fan, blend, mode, A/C... as the CAR reports them
      - "io" section: key position (acc) and reverse gear, which the Pico
        also reads from the harness. The power and camera code use these.
  * Turn screen taps (fan up, A/C on, defrost...) into SET commands.
  * Run the software AUTO mode once a second when it's switched on.
  * Send a heartbeat so the Pico knows the Pi is alive.

Safety notes:
  * If the Pi crashes, the Pico keeps the last settings and keeps the car's
    A/C computer happy. If the Pico dies, a relay joins the wires straight
    through so the factory panel works. The Pi is never in the critical path.
  * The screen shows what the car REPORTS, never what we asked for.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Callable

from ..config import ClimateConfig
from ..state import StateStore
from . import protocol
from .auto import AutoClimate, AutoInputs

log = logging.getLogger(__name__)

HEARTBEAT_SECONDS = 0.5
AUTO_STEP_SECONDS = 1.0

# STATUS values that describe the car and the box, not the climate: they go
# into the store's "io" section
IO_KEYS = ("acc", "reverse", "lights", "dash_dim", "trailer", "door", "board_c", "battery_v", "pico_power")
DEFROST_MIN_FAN = 4

# The settings AUTO is allowed to change (rear defrost and REAR stay manual)
AUTO_FIELDS = ("fan", "blend", "mode", "ac", "recirc")


class ClimateService:
    def __init__(
        self,
        config: ClimateConfig,
        store: StateStore,
        open_transport: Callable[[], object],
    ) -> None:
        """
        open_transport is a function that returns a connected transport
        (SerialTransport in the car, SimulatedPico on the desk).
        """
        self.config = config
        self.store = store
        self.open_transport = open_transport
        self.transport = None
        # Called with (wire, reading) when a wheel button settles (see hamish/wheel.py)
        self.on_wheel = None
        # Called when the Pico stops answering (a held wheel button must let go)
        self.on_link_lost = None
        # Called with every raw line from the Pico (drive recording, hamish/replay.py)
        self.on_raw_line = None
        self.auto = AutoClimate()
        self._last_status = 0.0
        # What mode/fan were before defrost, so turning defrost off restores them
        self._before_defrost: dict | None = None

        store.update(
            "climate",
            enabled=config.enabled,
            link=False,
            auto=False,
            setpoint_f=config.default_setpoint_f,
            overrides=[],
        )
        store.update("io", acc=True, reverse=False, lights=False, dash_dim=None, trailer=None)

    # =================================================== background tasks
    async def run(self) -> None:
        """Main loop: connect, then read lines forever. Reconnects if unplugged."""
        while True:
            try:
                if self.transport is None:
                    self.transport = self.open_transport()
                    log.info("Climate: connected to Pico")
                line = await asyncio.wait_for(self.transport.readline(), self.config.link_timeout)
                self._handle_line(line)
            except asyncio.TimeoutError:
                self._mark_link(False)  # Pico went quiet
            except asyncio.CancelledError:
                raise
            except (OSError, ConnectionError) as exc:
                self._mark_link(False)
                log.warning("Climate link problem: %s", exc)
                self._close_transport()
                await asyncio.sleep(2.0)

    async def heartbeat(self) -> None:
        """Tell the Pico 'still here' twice a second."""
        while True:
            self._send("HB")
            await asyncio.sleep(HEARTBEAT_SECONDS)

    async def auto_loop(self) -> None:
        """Run one step of software AUTO every second (when it's on)."""
        if not self.config.enabled:
            return  # climate controls are switched off in the settings
        while True:
            await asyncio.sleep(AUTO_STEP_SECONDS)
            try:
                self.auto_step(AUTO_STEP_SECONDS)
            except Exception:
                log.exception("AUTO climate step failed")  # never kill the loop

    # ================================================ handling Pico lines
    def _handle_line(self, line: str) -> None:
        if self.on_raw_line:
            try:
                self.on_raw_line(line)
            except Exception:   # recording is a nice-to-have: the key and reverse gear matter more
                log.exception("Couldn't record a line from the Pico")
        message = protocol.parse_line(line)
        if message is None:
            return
        if message.kind == "STATUS":
            self._last_status = time.monotonic()
            values = dict(message.values)
            # Key, reverse, headlights and the trailer plug belong to the "io" section, not "climate"
            io = {k: values.pop(k) for k in IO_KEYS if k in values}
            if io:
                self.store.update("io", **io)
            self.store.update("climate", link=True, defrost=values.get("mode") == "defrost", **values)
        elif message.kind == "SWC":
            # A steering-wheel button wire settled at a new reading: "SWC 1 1873"
            parts = message.text.split()
            if len(parts) == 2 and parts[0] in ("1", "2") and parts[1].isdigit() and self.on_wheel:
                try:
                    self.on_wheel(int(parts[0]), int(parts[1]))
                except Exception:
                    log.exception("Wheel button handler failed")
        elif message.kind == "EVENT" and message.text.startswith("PI_FROZEN"):
            log.warning("The Pico restarted the Pi after it froze: %s", message.text)
        elif message.kind == "EVENT" and message.text == "DEFROST_BUTTON":
            # The Pico already turned defrost on by itself; we just note it
            log.info("Backup defrost button pressed")
        elif message.kind == "ERR":
            log.warning("Pico error: %s", message.text)

    def _mark_link(self, ok: bool) -> None:
        if self.store.update("climate", link=ok) and not ok:
            log.warning("Climate link lost")
            if self.on_link_lost:
                self.on_link_lost()

    def _close_transport(self) -> None:
        if self.transport is not None:
            try:
                self.transport.close()
            except Exception:
                pass
        self.transport = None

    def _send(self, line: str) -> None:
        if self.transport is None:
            return
        try:
            self.transport.write(line)
        except OSError as exc:
            log.warning("Couldn't send '%s' to Pico: %s", line, exc)

    def send_shutdown(self) -> None:
        """Used by the power service just before the Pi turns itself off."""
        self._send("SHUTDOWN")

    def send_hold(self) -> None:
        """Key is off but the driver chose 'Keep showing': ask the Pico for more time."""
        self._send("HOLD")

    # ===================================================== screen controls
    def set(self, name: str, value, from_driver: bool = True) -> None:
        """
        Change one setting. Called when the driver taps a control.
        If AUTO is on, that one setting leaves AUTO (manual override).
        """
        if not self.config.enabled:
            raise ValueError("climate controls are disabled in the settings")
        if name == "fan":
            value = max(0, min(protocol.FAN_MAX, int(value)))
        if name == "blend":
            value = max(0, min(100, int(value)))
        protocol.validate_setting(name, value)
        self._send(protocol.format_set(name, value))

        if from_driver and self.store.value("climate", "auto") and name in AUTO_FIELDS:
            self.auto.overrides.add(name)
            self.store.update("climate", overrides=sorted(self.auto.overrides))

    def set_auto(self, on: bool) -> None:
        """Switch software AUTO on or off."""
        if not self.config.enabled:
            raise ValueError("climate controls are disabled in the settings")
        if on:
            self.auto.reset(current_blend=self.store.value("climate", "blend", 50))
        self.store.update("climate", auto=on, overrides=[])

    def set_setpoint(self, value_f: float) -> None:
        """Change the AUTO target temperature (60-85 F)."""
        if not self.config.enabled:
            raise ValueError("climate controls are disabled in the settings")
        self.store.update("climate", setpoint_f=round(max(60.0, min(85.0, float(value_f))), 1))

    def toggle_defrost(self) -> None:
        """Front defrost button. On: windshield air + A/C + enough fan. Off: back to before."""
        if not self.config.enabled:
            raise ValueError("climate controls are disabled in the settings")
        climate = self.store.get("climate")
        if climate.get("mode") == "defrost":
            previous = self._before_defrost or {"mode": "face"}
            self.set("mode", previous["mode"], from_driver=False)
            if "fan" in previous:
                self.set("fan", previous["fan"], from_driver=False)
            self._before_defrost = None
        else:
            self._before_defrost = {"mode": climate.get("mode", "face"), "fan": climate.get("fan", 0)}
            self.set("mode", "defrost", from_driver=False)
            self.set("ac", True, from_driver=False)  # A/C dries the air, clears fog faster
            if climate.get("fan", 0) < DEFROST_MIN_FAN:
                self.set("fan", DEFROST_MIN_FAN, from_driver=False)

    # ========================================================= AUTO mode
    def auto_step(self, dt: float) -> None:
        climate = self.store.get("climate")
        if not self.config.enabled or not climate.get("auto") or not climate.get("link"):
            return
        if "cabin_f" not in climate:
            return  # no cabin sensor reading yet, nothing to control to

        car = self.store.get("car")
        outputs = self.auto.step(
            AutoInputs(
                setpoint_f=climate["setpoint_f"],
                cabin_f=climate["cabin_f"],
                vent_f=climate.get("vent_f"),  # None if the probe isn't fitted
                humidity_pct=climate.get("humidity_pct", 45.0),
                ambient_f=car.get("ambient_f") if car.get("online") else None,
                coolant_f=car.get("coolant_f") if car.get("online") else None,
            ),
            dt,
        )

        defrosting = climate.get("mode") == "defrost"
        for name in AUTO_FIELDS:
            if name in self.auto.overrides:
                continue  # the driver set this one by hand
            if defrosting and name in ("mode", "fan", "ac"):
                continue  # defrost always wins
            wanted = getattr(outputs, name)
            if climate.get(name) != wanted:
                self.set(name, wanted, from_driver=False)
