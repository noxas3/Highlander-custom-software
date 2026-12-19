"""
Record-and-replay: a drive recorded in the car plays back at a desk, with
the Pico's lines, the car's broadcasts and its OBD answers.
"""

import asyncio
import gzip

import can

from hamish.app import HeadUnit
from hamish.config import load_config
from hamish.obd import isotp
from hamish.obd.pids import encode_supported
from hamish.replay import Recorder, load_recording, worth_recording


def write_drive(folder):
    """Record a tiny pretend drive with the real Recorder."""
    now = [0.0]
    rec = Recorder(str(folder), clock=lambda: now[0])
    rec.open()
    rec.pico_line("STATUS acc=1 rev=0 lights=0 dim=100 bypass=1 lin=lost door=0 tc=30")
    # "Which data do you have?" (01 00) and the answer: coolant temperature (PID 05)
    rec.can_frame(can.Message(arbitration_id=0x7DF, data=isotp.make_single_frame(bytes([0x01, 0x00]))))
    rec.can_frame(can.Message(arbitration_id=0x7E8,
                              data=isotp.make_single_frame(bytes([0x41, 0x00]) + encode_supported(0, {0x05}))))
    # Coolant temperature question (01 05) and the car's answer: 90 C
    rec.can_frame(can.Message(arbitration_id=0x7DF, data=isotp.make_single_frame(bytes([0x01, 0x05]))))
    rec.can_frame(can.Message(arbitration_id=0x7E8, data=isotp.make_single_frame(bytes([0x41, 0x05, 130]))))
    rec.can_frame(can.Message(arbitration_id=0x123, data=b"\x01"))          # a message we don't use
    now[0] = 0.5
    rec.pico_line("STATUS acc=1 rev=1 lights=1 dim=100 bypass=1 lin=lost door=0 tc=30")  # reverse
    now[0] = 1.0
    rec.can_frame(can.Message(arbitration_id=0x7DF, data=isotp.make_single_frame(bytes([0x01, 0x05]))))
    rec.can_frame(can.Message(arbitration_id=0x7E8, data=isotp.make_single_frame(bytes([0x41, 0x05, 140]))))
    rec.close()
    return rec.path


def test_recording_keeps_what_we_use_and_reads_back(tmp_path):
    path = write_drive(tmp_path)
    rec = load_recording(path)
    assert [line.split()[2] for _, line in rec.pico] == ["rev=0", "rev=1"]
    assert rec.broadcasts == []                                  # 0x123 wasn't kept
    assert not worth_recording(0x123) and worth_recording(0x7E8) and worth_recording(0x025)
    # The nearest answer in time to each moment
    assert rec.answer(0x7DF, bytes([1, 5]), 0.2) == (0x7E8, bytes([0x41, 0x05, 130]))
    assert rec.answer(0x7DF, bytes([1, 5]), 5.0) == (0x7E8, bytes([0x41, 0x05, 140]))
    assert rec.answer(0x7DF, bytes([1, 0x0C]), 1.0) is None     # never asked: no answer


def test_recording_cut_short_by_a_power_cut_still_plays(tmp_path):
    path = write_drive(tmp_path)
    data = path.read_bytes()
    (tmp_path / "cut.rec.gz").write_bytes(data[: len(data) - 12])    # lose the end
    rec = load_recording(tmp_path / "cut.rec.gz")
    assert len(rec.pico) >= 1


def test_only_the_newest_recordings_are_kept(tmp_path):
    for i in range(5):
        (tmp_path / f"drive-2026121{i}-000000.rec.gz").write_bytes(gzip.compress(b""))
    Recorder(str(tmp_path), keep=3).open()
    assert len(list(tmp_path.glob("drive-*.rec.gz"))) == 3


async def test_whole_program_replays_a_drive(tmp_path):
    path = write_drive(tmp_path)
    config = load_config(simulate=True)
    config.replay, config.replay_speed = str(path), 1.0
    config.settings.path = str(tmp_path / "settings.json")
    config.settings.resume_path = str(tmp_path / "resume.json")
    config.settings.media_root = str(tmp_path / "usb")
    config.obd.channel = "replay-test"
    unit = HeadUnit(config)
    await unit.start()
    try:
        await asyncio.sleep(1.5)
        assert unit.store.value("io", "reverse") is True           # the recorded reverse happened
        assert unit.sim_ecu.answered > 0                           # OBD questions got recorded answers
    finally:
        await unit.stop()
