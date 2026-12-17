"""
Regression tests for the OBD read path fixes (Dec 2026 review):

  1. intermittent PID misses don't drop a PID forever; reconnect resets
  2. a failed reading is blanked (None), never left at its old number;
     real zeros stay zeros; going offline blanks everything
  3. fault code reads say honestly whether they worked
  4. garbled / short / out-of-order answers are read failures, not crashes
  5. the Toyota transmission temp is marked unverified

Two kinds of test here:
  * client tests: a scripted "car" on a private virtual CAN bus sends
    exactly the frames we want (including broken ones)
  * service tests: a fake client that returns or raises whatever each
    test says, so the service's bookkeeping can be checked round by round
"""

import asyncio
import uuid

import can
import pytest

from hamish.config import ObdConfig
from hamish.obd import isotp
from hamish.obd.client import ObdClient, ObdProtocolError, ObdRefused, ObdTimeout
from hamish.obd.pids import ENHANCED_PIDS, LIVE_PIDS, PID_BY_NUMBER, TRANS_TEMP, encode_dtc
from hamish.obd.service import FIRST_RETRY_ROUNDS, ObdService
from hamish.report import DriveReport
from hamish.state import StateStore


# =====================================================================
# Scripted car for client tests
# =====================================================================
class ScriptedCar:
    """Listens on a virtual CAN bus. For each request it sees, it sends the
    next list of (can_id, frame bytes) from `replies`. An empty list = stay
    silent. Flow control frames from the client are ignored (the scripted
    car sends all parts straight away)."""

    def __init__(self, channel: str) -> None:
        self.bus = can.Bus(interface="virtual", channel=channel)
        self.replies: list[list[tuple[int, bytes]]] = []
        self._stop = False
        self._task = asyncio.get_running_loop().run_in_executor(None, self._run)

    def _run(self) -> None:
        while not self._stop:
            msg = self.bus.recv(0.05)
            if msg is None or msg.data[0] >> 4 == isotp.FLOW_CONTROL:
                continue
            frames = self.replies.pop(0) if self.replies else []
            for can_id, data in frames:
                self.bus.send(can.Message(arbitration_id=can_id, data=data, is_extended_id=False))

    async def stop(self) -> None:
        self._stop = True
        await self._task
        self.bus.shutdown()


@pytest.fixture
async def scripted():
    channel = f"script-{uuid.uuid4()}"
    car = ScriptedCar(channel)
    bus = can.Bus(interface="virtual", channel=channel)
    client = ObdClient(bus, timeout=0.15)
    yield car, client
    client.close()
    bus.shutdown()
    await car.stop()


def sf(payload: bytes) -> bytes:
    """A single frame carrying `payload`."""
    return isotp.make_single_frame(payload)


# ---------------------------------------------------------------- fix 4
async def test_short_pid_answer_is_a_protocol_error_then_next_read_works(scripted):
    car, client = scripted
    car.replies = [
        [(0x7E8, sf(bytes([0x41, 0x0C, 0x1A])))],          # RPM needs 2 bytes, got 1
        [(0x7E8, sf(bytes([0x41, 0x0C, 0x1A, 0xF8])))],    # then a good answer
    ]
    with pytest.raises(ObdProtocolError):
        await client.read_pid(0x0C, 2)
    assert PID_BY_NUMBER[0x0C].decode(await client.read_pid(0x0C, 2)) == 1726


async def test_answer_with_only_service_byte_is_a_protocol_error(scripted):
    car, client = scripted
    car.replies = [[(0x7E8, sf(bytes([0x41])))]]           # no PID byte at all
    with pytest.raises(ObdProtocolError):
        await client.read_pid(0x0D, 1)


async def test_out_of_order_multi_frame_is_a_read_failure_then_recovers(scripted):
    car, client = scripted
    codes = ["P0301", "P0302", "P0303", "P0304", "P0305", "P0420", "P0455"]
    payload = bytes([0x43, len(codes)]) + b"".join(encode_dtc(c) for c in codes)
    frames = isotp.split_into_frames(payload)
    assert len(frames) == 3
    # Parts arrive 1, 3, 2: the client must not crash, and must not pretend
    # that's a valid (empty) list
    car.replies = [[(0x7E8, frames[0]), (0x7E8, frames[2]), (0x7E8, frames[1])]]
    with pytest.raises(ObdProtocolError):
        await client.query(0x03, all_ecus=True)
    # The same client still works afterwards
    car.replies = [[(0x7E8, f) for f in frames]]
    answers = await client.query(0x03, all_ecus=True)
    assert answers[0x7E8] == payload


def test_reassembler_rejects_bad_frames_and_resets():
    r = isotp.Reassembler()
    with pytest.raises(isotp.IsoTpError):
        r.feed(bytes([0x21, 1, 2, 3, 4, 5, 6, 7]))         # part 1 with no start
    with pytest.raises(isotp.IsoTpError):
        r.feed(bytes([0x10, 0x14, 1, 2]))                   # first frame cut short
    with pytest.raises(isotp.IsoTpError):
        r.feed(bytes([0x00, 0, 0, 0, 0, 0, 0, 0]))          # single frame, length 0
    with pytest.raises(isotp.IsoTpError):
        r.feed(b"")                                         # empty frame
    # After all that it still puts a good answer together
    frames = isotp.split_into_frames(bytes(range(20)))
    assert r.feed(frames[0]) == "flow_control"
    assert r.feed(frames[1]) is None
    assert r.feed(frames[2]) == bytes(range(20))


async def test_no_answer_is_a_timeout(scripted):
    car, client = scripted
    car.replies = [[]]
    with pytest.raises(ObdTimeout):
        await client.read_pid(0x0D, 1)


async def test_negative_reply_is_a_refusal_with_its_reason(scripted):
    car, client = scripted
    car.replies = [[(0x7E8, sf(bytes([0x7F, 0x01, 0x12])))]]
    with pytest.raises(ObdRefused) as info:
        await client.read_pid(0x5C, 1)
    assert info.value.code == 0x12


# ---------------------------------------------------------------- fix 3
def codes_frame(service: int, codes: list[str], count: int | None = None) -> bytes:
    body = b"".join(encode_dtc(c) for c in codes)
    return sf(bytes([service + 0x40, len(codes) if count is None else count]) + body)


async def test_empty_positive_reply_means_really_no_codes(scripted):
    car, client = scripted
    car.replies = [[(0x7E8, codes_frame(0x03, []))], [(0x7E8, codes_frame(0x07, []))]]
    result = await client.read_codes()
    assert result["status"] == {"stored": "ok", "pending": "ok"}
    assert result["stored"] == [] and result["pending"] == [] and result["problems"] == []


async def test_timeout_is_not_reported_as_no_codes(scripted):
    car, client = scripted
    car.replies = [[], []]
    result = await client.read_codes()
    assert result["status"] == {"stored": "no answer", "pending": "no answer"}
    assert result["problems"]


async def test_negative_reply_is_reported_as_refused(scripted):
    car, client = scripted
    car.replies = [[(0x7E8, sf(bytes([0x7F, 0x03, 0x22])))], [(0x7E8, sf(bytes([0x7F, 0x07, 0x22])))]]
    result = await client.read_codes()
    assert result["status"] == {"stored": "refused", "pending": "refused"}


async def test_one_mode_fails_while_the_other_works(scripted):
    car, client = scripted
    car.replies = [[(0x7E8, codes_frame(0x03, ["P0420"]))], []]
    result = await client.read_codes()
    assert result["status"] == {"stored": "ok", "pending": "no answer"}
    assert result["stored"] == ["P0420"]


async def test_one_computer_refuses_while_another_answers_is_partial(scripted):
    car, client = scripted
    car.replies = [[(0x7E8, codes_frame(0x03, ["P0420"])), (0x7E9, sf(bytes([0x7F, 0x03, 0x22])))],
                   [(0x7E8, codes_frame(0x07, []))]]
    result = await client.read_codes()
    assert result["status"]["stored"] == "partial"
    assert result["stored"] == ["P0420"]


async def test_cut_short_code_list_is_partial(scripted):
    car, client = scripted
    # Says 3 codes but only carries 2
    car.replies = [[(0x7E8, codes_frame(0x03, ["P0420", "P0455"], count=3))], [(0x7E8, codes_frame(0x07, []))]]
    result = await client.read_codes()
    assert result["status"]["stored"] == "partial"
    assert result["stored"] == ["P0420", "P0455"]


# =====================================================================
# Fake client for service tests
# =====================================================================
class FakeClient:
    """Stands in for ObdClient. `pids` maps PID -> raw bytes, or an
    exception to raise. Missing PIDs time out."""

    def __init__(self) -> None:
        self.pids: dict[int, object] = {p.pid: bytes(p.length) for p in LIVE_PIDS if p.core}
        self.supported: set[int] = {p.pid for p in LIVE_PIDS if p.core}
        self.asked: list[int] = []
        self.enhanced: object = ObdTimeout("no")
        self.codes: object = {"stored": [], "pending": [], "status": {"stored": "ok", "pending": "ok"}, "problems": []}
        self.monitor: object = (False, 0)

    async def read_pid(self, pid, length=None):
        self.asked.append(pid)
        v = self.pids.get(pid, ObdTimeout("no answer"))
        if isinstance(v, Exception):
            raise v
        return v

    async def read_supported(self):
        return set(self.supported)

    async def read_enhanced(self, pid, target):
        if isinstance(self.enhanced, Exception):
            raise self.enhanced
        return self.enhanced

    async def read_monitor_status(self):
        if isinstance(self.monitor, Exception):
            raise self.monitor
        return self.monitor

    async def read_codes(self):
        if isinstance(self.codes, Exception):
            raise self.codes
        return self.codes

    def close(self):
        pass


def make_service():
    store = StateStore()
    service = ObdService(ObdConfig(interface="virtual", channel="unused"), store)
    service.client = FakeClient()
    return service, service.client, store


async def run_rounds(service, start, count):
    for n in range(start, start + count):
        await service._poll_round(n)


# ---------------------------------------------------------------- fix 1
async def test_intermittent_misses_separated_by_successes_never_pause_a_pid():
    service, fake, store = make_service()
    good = bytes([60])
    for n in range(12):
        # Speed misses every other round, answers in between
        fake.pids[0x0D] = ObdTimeout("busy") if n % 2 else good
        await service._poll_round(n)
    assert 0x0D not in service._unsupported
    assert 0x0D in fake.asked[-12:]          # still being asked for


async def test_paused_pid_is_retried_and_comes_back():
    service, fake, store = make_service()
    fake.pids[0x0D] = ObdTimeout("gone")
    await run_rounds(service, 0, 3)          # 3 misses in a row -> paused
    assert 0x0D in service._unsupported
    assert store.value("car", "speed_mph") is None
    fake.pids[0x0D] = bytes([100])
    await run_rounds(service, 3, FIRST_RETRY_ROUNDS + 1)   # retry is due within this
    assert 0x0D not in service._unsupported
    assert store.value("car", "speed_mph") == pytest.approx(62.1, abs=0.1)


async def test_core_pid_that_car_listed_is_not_called_missing_while_paused():
    service, fake, store = make_service()
    fake.pids[0x0D] = ObdTimeout("gone")
    await run_rounds(service, 0, 3)
    assert "speed_mph" not in store.value("obd", "unsupported")


async def test_clear_refusal_marks_pid_not_on_this_car():
    service, fake, store = make_service()
    fake.supported.add(0x5C)                 # car lists oil temp...
    fake.pids[0x5C] = ObdRefused("no", 0x12)  # ...but refuses it
    await run_rounds(service, 0, 16)
    assert "oil_f" in store.value("obd", "unsupported")


async def test_reconnect_resets_pauses_and_enhanced_state():
    service, fake, store = make_service()
    fake.pids[0x0D] = ObdTimeout("gone")
    await run_rounds(service, 0, 24)
    assert service._unsupported and service._enhanced_misses
    service._close()                         # disconnect...
    service.client = fake                    # ...and reconnect
    assert not service._unsupported and not service._misses
    assert not service._enhanced_misses and not service._enhanced_target
    fake.pids[0x0D] = bytes([50])
    await service._poll_round(0)
    assert store.value("car", "speed_mph") is not None


# ---------------------------------------------------------------- fix 2
async def test_failed_speed_is_blanked_not_kept_while_others_stay_online():
    service, fake, store = make_service()
    fake.pids[0x0D] = bytes([80])
    await service._poll_round(0)
    assert store.value("car", "speed_mph") > 0
    fake.pids[0x0D] = ObdTimeout("missed")
    await service._poll_round(1)
    assert store.value("car", "online") is True
    assert store.value("car", "speed_mph") is None       # not the old 49.7 mph
    fake.pids[0x0D] = bytes([40])
    await service._poll_round(2)                          # recovery
    assert store.value("car", "speed_mph") == pytest.approx(24.9, abs=0.1)


async def test_real_zero_speed_and_rpm_stay_zero():
    service, fake, store = make_service()
    fake.pids[0x0D] = bytes([0])
    fake.pids[0x0C] = bytes([0, 0])
    await service._poll_round(0)
    assert store.value("car", "speed_mph") == 0
    assert store.value("car", "rpm") == 0


async def test_going_offline_blanks_every_value():
    service, fake, store = make_service()
    fake.pids[0x0D] = bytes([80])
    await service._poll_round(0)
    assert service._mark_offline()
    car = store.get("car")
    assert car["online"] is False
    assert all(car.get(p.key) is None for p in LIVE_PIDS)


async def test_whole_round_failing_raises_so_the_loop_goes_offline():
    service, fake, store = make_service()
    fake.pids = {}
    with pytest.raises(ObdTimeout):
        await service._poll_round(0)


async def test_service_loop_survives_unexpected_errors(monkeypatch):
    service, fake, store = make_service()
    calls = []

    async def boom(n):
        calls.append(n)
        if len(calls) == 1:
            raise RuntimeError("something odd")
        raise asyncio.CancelledError

    service._poll_round = boom
    service._open = lambda: setattr(service, "client", fake)
    monkeypatch.setattr(asyncio, "sleep", lambda *_: _no_sleep())   # don't wait 2 s in a test
    with pytest.raises(asyncio.CancelledError):
        await service.run()
    assert len(calls) == 2                   # it carried on after the odd error
    assert store.value("car", "online") is False


async def _no_sleep():
    return None


def test_settings_lock_stays_on_when_speed_is_unknown():
    from hamish.settings.service import SettingsService
    store = StateStore()
    store.update("car", online=True, speed_mph=None)
    svc = SettingsService.__new__(SettingsService)
    svc.store = store
    assert svc.moving() is True
    store.update("car", speed_mph=0)
    assert svc.moving() is False


# ---------------------------------------------------------------- fix 3 (service)
async def test_service_says_checked_only_after_a_full_read():
    service, fake, store = make_service()
    await service.refresh_codes()
    assert store.value("codes", "status") == "ok"
    assert store.value("codes", "message").startswith("Checked")


async def test_service_timeout_keeps_old_codes_and_says_couldnt_read():
    service, fake, store = make_service()
    fake.codes = {"stored": ["P0420"], "pending": [], "status": {"stored": "ok", "pending": "ok"}, "problems": []}
    await service.refresh_codes()
    fake.codes = {"stored": [], "pending": [], "status": {"stored": "no answer", "pending": "no answer"},
                  "problems": ["stored codes: no answer", "pending codes: no answer"]}
    fake.monitor = ObdTimeout("no")
    await service.refresh_codes()
    codes = store.get("codes")
    assert codes["status"] == "error"
    assert codes["message"].startswith("Couldn't read codes")
    assert [c["code"] for c in codes["stored"]] == ["P0420"]   # not wiped to "all clear"


async def test_service_partial_read_says_partly_checked():
    service, fake, store = make_service()
    fake.codes = {"stored": ["P0171"], "pending": [], "status": {"stored": "ok", "pending": "no answer"},
                  "problems": ["pending codes: no answer"]}
    await service.refresh_codes()
    codes = store.get("codes")
    assert codes["status"] == "partial"
    assert codes["message"].startswith("Partly checked")
    assert [c["code"] for c in codes["stored"]] == ["P0171"]


def test_report_flags_an_incomplete_code_read():
    store = StateStore()
    store.update("car", online=True, speed_mph=30, rpm=1800)
    store.update("codes", stored=[], pending=[], status="error", message="Couldn't read codes")
    store.update("fuel", drive_miles=1.0, range_miles=200)
    report = DriveReport(store).build()
    assert not report["all_ok"]
    assert any(c["name"] == "Fault code read" and not c["ok"] for c in report["checks"])


# ---------------------------------------------------------------- fix 5
async def test_transmission_temp_is_published_as_unverified():
    assert TRANS_TEMP.verified is False
    service, fake, store = make_service()
    assert "trans_f" in store.value("obd", "unverified")


def test_unverified_trans_temp_never_passes_or_fails_the_report():
    store = StateStore()
    store.update("car", online=True, speed_mph=30, rpm=1800, trans_f=300.0)   # would be "too hot"
    store.update("codes", stored=[], pending=[], status="ok", message="Checked")
    store.update("fuel", drive_miles=1.0, range_miles=200)
    rep = DriveReport(store)
    rep.sample(1.0)
    names = [c["name"] for c in rep.build()["checks"]]
    assert "Transmission temp" not in names


async def test_enhanced_value_is_retried_after_pausing():
    service, fake, store = make_service()
    pid = ENHANCED_PIDS[0]
    for n in range(0, 3 * pid.every, pid.every):
        assert await service._read_enhanced(pid, n) is None
    paused_until = service._enhanced_retry[pid.key]
    fake.enhanced = 180.0
    assert await service._read_enhanced(pid, paused_until - 1) is None   # still paused
    assert await service._read_enhanced(pid, paused_until) == 180.0      # retried, back
