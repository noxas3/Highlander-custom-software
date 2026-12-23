"""
The OBD2 background service.

Runs forever while the head unit is on:
  * asks the car for live data (speed, rpm, coolant...) several times a second
  * writes the answers into the state store's "car" section
  * reads fault codes on start-up and every minute
  * handles "read codes" / "clear codes" button presses from the screen

If the CAN bus isn't working (unplugged, car off), it keeps retrying
quietly and the screen shows "OBD offline" instead of crashing.

Honesty rules (so the screen never shows an old number as if it were live):
  * a value whose last read failed is set to None ("--" on screen), never
    left at its old number and never replaced with a made-up 0
  * when the car stops answering altogether, every value is set to None
  * a PID that keeps missing is paused, not dropped forever: it is tried
    again later (waiting longer each time), and comes back as soon as it
    answers. Reconnecting forgets all pauses.
  * fault codes say "Checked" only when the car really gave a full answer
"""

from __future__ import annotations

import asyncio
import logging
import time

import can

from ..config import ObdConfig
from ..state import StateStore
from .client import NRC_NOT_SUPPORTED, ObdClient, ObdError, ObdRefused, ObdTimeout
from .pids import ENHANCED_PIDS, LIVE_PIDS, describe_dtc
from .vin import VinInfo, maker, model_year

log = logging.getLogger(__name__)

CODES_REFRESH_SECONDS = 60
# After this many silent rounds in a row, close and reopen the CAN bus, in case
# it's the bus that is stuck and not a car that is switched off.
SILENT_ROUNDS_BEFORE_REOPEN = 5

# A PID that misses this many rounds IN A ROW (with successes in between
# resetting the count) is paused. One-off misses on a busy bus don't count.
MISSES_BEFORE_PAUSE = 3
# A computer that clearly says "I don't have that PID" is paused sooner
REFUSALS_BEFORE_PAUSE = 2
# Paused PIDs are tried again after this many rounds, doubling each time
# it still fails, up to the maximum (240 rounds = about a minute at 0.25 s)
FIRST_RETRY_ROUNDS = 8
MAX_RETRY_ROUNDS = 240

# Every value this service writes into the "car" section
ALL_KEYS = [p.key for p in LIVE_PIDS] + [p.key for p in ENHANCED_PIDS]


class ObdService:
    def __init__(self, config: ObdConfig, store: StateStore) -> None:
        self.config = config
        self.store = store
        self.client: ObdClient | None = None
        self._bus: can.BusABC | None = None
        self._last_codes_read = 0.0
        # PIDs the car says it has (asked once per connection; None = not asked yet)
        self._supported: set[int] | None = None
        self.vin_info = VinInfo(config.vin_file)
        self._vin: str | None = None        # read once per connection
        self._engine = ""                   # "v6" / "4cyl" / "" (unknown), from the VIN
        self._reset_read_state()
        store.update("car", online=False)
        # "supported": item keys this car has; "checked": False until we've asked.
        # "unverified": items whose decoding hasn't been confirmed on Hamish yet,
        # so the screen labels their numbers "unverified".
        store.update("obd", supported=[], unsupported=[], checked=False,
                     unverified=[p.key for p in ENHANCED_PIDS if not p.verified])
        # "status": "ok" | "partial" | "error" | "" (not read yet)
        store.update("codes", stored=[], pending=[], mil=False, busy=False, message="",
                     status="", problems=[])

    def _reset_read_state(self) -> None:
        """Forget everything learned about which PIDs answer. Done at start
        and on every reconnect (it could be a different car, or the misses
        were caused by the bad connection)."""
        # PIDs that are paused because they kept missing: PID -> round to try again
        self._unsupported: set[int] = set()
        self._retry_round: dict[int, int] = {}
        self._backoff: dict[int, int] = {}       # PID -> current wait in rounds
        self._misses: dict[int, int] = {}        # PID -> misses IN A ROW
        self._refused: set[int] = set()          # PIDs the car clearly said it doesn't have
        # Maker-specific values (Toyota transmission temp): which computer
        # answered (key -> request ID), misses in a row, and retry timing
        self._enhanced_target: dict[str, int] = {}
        self._enhanced_misses: dict[str, int] = {}
        self._enhanced_retry: dict[str, int] = {}
        self._enhanced_backoff: dict[str, int] = {}

    # ------------------------------------------------------------ lifecycle
    def _open(self) -> None:
        """Open the CAN bus. Raises if the hardware isn't there."""
        kwargs = {"interface": self.config.interface, "channel": self.config.channel}
        if self.config.interface == "socketcan":
            # Only accept OBD answers (0x7E8-0x7EF) so a busy car bus doesn't
            # flood the Pi. The Pi sets the bitrate itself via systemd-networkd
            # (see deploy/80-can0.network); python-can doesn't need it here.
            # 0x708-0x70F too: Toyota's 0x701 module answers on 0x709.
            kwargs["can_filters"] = [{"can_id": 0x7E8, "can_mask": 0x7F8, "extended": False},
                                     {"can_id": 0x708, "can_mask": 0x7F8, "extended": False}]
        self._bus = can.Bus(**kwargs)
        self.client = ObdClient(self._bus, timeout=self.config.timeout)

    def _close(self) -> None:
        if self.client:
            self.client.close()
        if self._bus:
            self._bus.shutdown()
        self.client, self._bus = None, None
        self._supported = None   # ask again next time (could be a different car!)
        self._vin = None
        self._reset_read_state() # and give every paused PID a fresh chance

    def _mark_offline(self) -> bool:
        """The car stopped answering: say so, and blank every value so no
        old number stays on screen looking live. Returns True if that changed
        anything (i.e. we were online before)."""
        return self.store.update("car", online=False, **{key: None for key in ALL_KEYS})

    async def run(self) -> None:
        """Main loop. Started once by main.py and runs until the program stops."""
        round_number = 0
        silent_rounds = 0
        while True:
            try:
                if self.client is None:
                    self._open()
                    log.info("OBD: CAN bus open on %s", self.config.channel)

                await self._poll_round(round_number)
                round_number += 1
                silent_rounds = 0

                if time.monotonic() - self._last_codes_read > CODES_REFRESH_SECONDS:
                    await self.refresh_codes()

                await asyncio.sleep(self.config.poll_interval)

            except asyncio.CancelledError:
                self._close()
                raise
            except (ObdError, can.CanError, OSError) as exc:
                # Car off, cable unplugged, etc. Show offline and retry slowly.
                if self._mark_offline():
                    log.warning("OBD offline: %s", exc)
                silent_rounds += 1
                if isinstance(exc, (can.CanError, OSError)) or silent_rounds >= SILENT_ROUNDS_BEFORE_REOPEN:
                    self._close()
                    silent_rounds = 0
                await asyncio.sleep(2.0)
            except Exception:
                # Anything unexpected (a bug, or an answer so strange that it
                # slipped past every check). Never let it stop the OBD reader
                # for the rest of the drive: log it, start the bus afresh and
                # carry on.
                log.exception("OBD: unexpected error, reconnecting")
                self._mark_offline()
                self._close()
                await asyncio.sleep(2.0)

    async def _poll_round(self, round_number: int) -> None:
        """Ask for each live value that is due this round."""
        assert self.client
        if self._supported is None:
            await self._discover()
        if self._vin is None and self._supported is not None:
            await self._read_vin()
        values: dict[str, float | None] = {}
        failed: dict[int, ObdError] = {}
        for pid in LIVE_PIDS:
            if round_number % pid.every:
                continue
            # Extras are only asked for if the car said it has them
            if not pid.core and (not self._supported or pid.pid not in self._supported):
                continue
            if pid.pid in self._unsupported:
                values[pid.key] = None   # paused: show "--", not its last number
                if round_number < self._retry_round.get(pid.pid, 0):
                    continue
                # time for one more try (falls through to the read below)
            try:
                raw = await self.client.read_pid(pid.pid, pid.length)
                values[pid.key] = pid.decode(raw)
            except ObdError as exc:
                failed[pid.pid] = exc
                values[pid.key] = None   # failed: blank it rather than keep the old number
            except (IndexError, ValueError, ZeroDivisionError) as exc:
                # The formula choked on the bytes (shouldn't happen after the
                # length check, but a bad answer must never stop polling)
                failed[pid.pid] = ObdError(f"bad data for PID {pid.pid:02X}: {exc}")
                values[pid.key] = None
        answered = [k for k, v in values.items() if v is not None]
        if answered and self._supported is None:
            # The car answers but won't say what it has: just use the core PIDs
            self._supported = set()
        if not answered:
            # Nothing answered at all: the car is off or unplugged. That says
            # nothing about which PIDs it supports, so don't count failures.
            raise ObdTimeout("car not answering")
        # The car IS answering, so count each PID's misses.
        for pid in LIVE_PIDS:
            if pid.key in values and pid.pid not in failed and values[pid.key] is not None:
                self._pid_ok(pid.pid)
        for number, exc in failed.items():
            self._pid_missed(number, exc, round_number)
        for pid in ENHANCED_PIDS:
            if round_number % pid.every == 0:
                values[pid.key] = await self._read_enhanced(pid, round_number)
        self.store.update("car", online=True, **values)
        self._publish_support()

    def _pid_ok(self, number: int) -> None:
        """A PID answered: forget its misses and any pause."""
        if number in self._unsupported:
            log.info("OBD: PID %02X is answering again", number)
        self._misses.pop(number, None)
        self._unsupported.discard(number)
        self._retry_round.pop(number, None)
        self._backoff.pop(number, None)
        self._refused.discard(number)

    def _pid_missed(self, number: int, exc: ObdError, round_number: int) -> None:
        """A PID missed while the car was answering other PIDs.

        A clear "I don't have that" from the car pauses it after 2 tries in a
        row; a timeout or garbled answer (could just be a busy moment) after
        3 in a row. A paused PID is retried later, waiting twice as long
        after each failed retry, so it can come back if the miss was temporary."""
        definite = isinstance(exc, ObdRefused) and exc.code in NRC_NOT_SUPPORTED
        if definite:
            self._refused.add(number)
        self._misses[number] = self._misses.get(number, 0) + 1
        if number in self._unsupported:
            # A retry failed: wait twice as long before the next one
            self._backoff[number] = min(MAX_RETRY_ROUNDS, self._backoff.get(number, FIRST_RETRY_ROUNDS) * 2)
            self._retry_round[number] = round_number + self._backoff[number]
            return
        limit = REFUSALS_BEFORE_PAUSE if definite else MISSES_BEFORE_PAUSE
        if self._misses[number] >= limit:
            self._unsupported.add(number)
            self._backoff[number] = FIRST_RETRY_ROUNDS
            self._retry_round[number] = round_number + FIRST_RETRY_ROUNDS
            log.info("OBD: PID %02X not answering (%s), pausing it", number, exc)

    async def _discover(self) -> None:
        """Ask the car which standard PIDs it has (PID 0x00, 0x20, ...)."""
        assert self.client
        try:
            self._supported = await self.client.read_supported()
            log.info("OBD: car supports PIDs %s", " ".join(f"{p:02X}" for p in sorted(self._supported)))
        except ObdError:
            # No answer: car off (try again next round), or a car that won't
            # say. _poll_round tells those apart.
            self._supported = None

    async def _read_vin(self) -> None:
        """Read the VIN once per connection: which car (and engine) this is."""
        assert self.client
        try:
            vin = await self.client.read_vin()
        except Exception as exc:   # ObdError, or anything odd: never stop the live data for it
            log.info("OBD: no VIN from this car (%s)", exc)
            self._vin = ""        # this car won't say; don't keep asking
            return
        self._vin = vin
        self._engine = self.vin_info.engine(vin)
        self.store.update("car", vin=vin, vin_year=model_year(vin), vin_maker=maker(vin), engine=self._engine or None)
        log.info("OBD: VIN %s (%s %s), engine %s", vin, model_year(vin), maker(vin), self._engine or "not known yet")
        if not self._engine and self.config.vin_lookup:
            asyncio.get_running_loop().create_task(self._look_up_engine(vin))

    async def _look_up_engine(self, vin: str) -> None:
        engine = await self.vin_info.look_up(vin)
        if engine and vin == self._vin:
            self._engine = engine
            self._enhanced_target.clear()   # ask the right way first from now on
            self.store.update("car", engine=engine)

    def _routes(self, pid) -> list:
        """Every (way of asking, computer) pair for a value. The ways known
        from this car's engine (from the VIN) come first."""
        ways = [pid, *pid.backups]
        if self._engine:
            ways.sort(key=lambda way: way.for_engine != self._engine)
        return [(way, target) for way in ways for target in way.request_ids]

    async def _read_enhanced(self, pid, round_number: int = 0) -> float | None:
        """Read a maker-specific value, trying each possible computer until
        one answers. After 3 rounds of nobody answering it pauses, and is
        tried again later (waiting longer each time), like the standard PIDs.
        Returns None when there's no fresh value."""
        assert self.client
        if round_number < self._enhanced_retry.get(pid.key, 0):
            return None
        # The way that answered last time, otherwise every way (main, then backups)
        routes = [self._enhanced_target[pid.key]] if pid.key in self._enhanced_target else self._routes(pid)
        for way, target in routes:
            try:
                value = await self.client.read_enhanced(way, target)
            except ObdError:
                continue
            except (IndexError, ValueError, ZeroDivisionError):
                continue   # formula choked on a bad answer: treat as no answer
            if self._enhanced_target.get(pid.key) != (way, target):
                log.info("OBD: %s answers to service %02X ID %X at %03X", pid.label, way.service, way.data_id, target)
                self.store.update("obd", **{f"{pid.key}_route": f"{way.service:02X} {way.data_id:X} @ {target:03X}"})
            self._enhanced_target[pid.key] = (way, target)
            self._enhanced_misses[pid.key] = 0
            self._enhanced_retry.pop(pid.key, None)
            self._enhanced_backoff.pop(pid.key, None)
            return value
        misses = self._enhanced_misses[pid.key] = self._enhanced_misses.get(pid.key, 0) + 1
        if misses >= MISSES_BEFORE_PAUSE:
            # Forget which computer answered before, so the retry asks them all
            self._enhanced_target.pop(pid.key, None)
            backoff = self._enhanced_backoff.get(pid.key)
            backoff = FIRST_RETRY_ROUNDS * pid.every if backoff is None else min(MAX_RETRY_ROUNDS * pid.every, backoff * 2)
            self._enhanced_backoff[pid.key] = backoff
            self._enhanced_retry[pid.key] = round_number + backoff
        return None

    def _publish_support(self) -> None:
        """Tell the screen which items this car has, so the checklists can
        say "not on this car" next to the ones it doesn't."""
        if self._supported is None:
            return
        have, missing = [], []
        for pid in LIVE_PIDS:
            if pid.pid in self._unsupported:
                # Paused. Only call it "not on this car" if the car never
                # listed it, or clearly refused it. A PID the car DID list
                # that's just not answering right now still counts as "have".
                listed = pid.core or pid.pid in self._supported
                ok = listed and pid.pid not in self._refused
            else:
                ok = pid.core or pid.pid in self._supported
            (have if ok else missing).append(pid.key)
        for pid in ENHANCED_PIDS:
            if pid.key in self._enhanced_target:
                have.append(pid.key)
            elif self._enhanced_misses.get(pid.key, 0) >= MISSES_BEFORE_PAUSE:
                missing.append(pid.key)
        self.store.update("obd", supported=have, unsupported=missing, checked=True)

    # ------------------------------------------------------- fault codes
    async def refresh_codes(self) -> None:
        """Read the check-engine light and fault codes, and say honestly how
        it went: "Checked" only if every part of the read worked. If part of
        it failed, the codes we did get are shown with "Partly checked"; if
        it all failed, the last good list stays up with "Couldn't read codes"
        (better than wiping it and implying the car is clear)."""
        if self.client is None:
            return
        self._last_codes_read = time.monotonic()
        self.store.update("codes", busy=True)
        try:
            problems: list[str] = []
            mil = None
            try:
                mil, _count = await self.client.read_monitor_status()
            except ObdError as exc:
                problems.append("check engine light: no answer" if isinstance(exc, ObdTimeout)
                                else "check engine light: bad answer")
            result = await self.client.read_codes()
            problems += result["problems"]
            status = result["status"]
            fresh = {}   # only the lists that were really read this time
            for name in ("stored", "pending"):
                if status.get(name) in ("ok", "partial"):
                    fresh[name] = [{"code": c, "text": describe_dtc(c)} for c in result[name]]
            if mil is not None:
                fresh["mil"] = mil
            now = time.strftime('%H:%M')
            all_ok = mil is not None and all(status.get(n) == "ok" for n in ("stored", "pending"))
            if all_ok:
                overall, message = "ok", f"Checked {now}"
            elif any(n in fresh for n in ("stored", "pending")):
                overall, message = "partial", f"Partly checked {now}: {'; '.join(problems)}"
            else:
                overall, message = "error", f"Couldn't read codes: {'; '.join(problems)}"
            self.store.update("codes", status=overall, problems=problems, message=message, **fresh)
        except ObdError as exc:
            self.store.update("codes", status="error", problems=[str(exc)],
                              message=f"Couldn't read codes: {exc}")
        finally:
            self.store.update("codes", busy=False)

    async def clear_codes(self) -> None:
        """Called when the driver confirms "Clear codes" on the screen."""
        if self.client is None:
            self.store.update("codes", message="OBD offline, can't clear codes")
            return
        # Allowed while driving too (Trae). The screen asks "are you sure?"
        # first, so a stray tap can't do it. If the car itself says no (some
        # engine computers refuse while running), the message says so.
        ok = False
        try:
            ok = await self.client.clear_codes()
        except ObdError as exc:
            log.warning("clear codes failed: %s", exc)
        # Re-read so the screen shows what the car now reports, then say
        # what happened (after the re-read, so the message isn't overwritten).
        await self.refresh_codes()
        self.store.update("codes", message="Codes cleared" if ok else
                          "The car refused to clear codes (try again with the engine off, key on)")
