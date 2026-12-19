"""Tests for USB drive detection and the FM radio tuning rules."""

from pathlib import Path

from hamish.music import library, usb
from hamish.music.sources import clamp_freq


def test_finds_usb_drives_one_or_two_folders_down(tmp_path):
    for drive in (tmp_path / "STICK", tmp_path / "pi" / "MUSIC"):
        drive.mkdir(parents=True)
        (drive / ".hamish-sim-drive").touch()        # stands in for a real mount
    (tmp_path / "pi" / "not-a-drive").mkdir()
    assert sorted(d.name for d in usb.list_drives(tmp_path)) == ["MUSIC", "STICK"]
    assert usb.list_drives(tmp_path / "missing") == []


def test_songs_know_which_drive_they_are_on(tmp_path):
    drive = tmp_path / "media" / "MUSIC"
    (drive / "Album").mkdir(parents=True)
    (drive / ".hamish-sim-drive").touch()
    (drive / "Album" / "song.mp3").write_bytes(b"")      # no tags: falls back to the file name
    (drive / "Album" / "._song.mp3").write_bytes(b"")    # macOS clutter, skipped
    sd = tmp_path / "Music"
    sd.mkdir()
    (sd / "local.flac").write_bytes(b"")
    tracks = library.scan([str(sd), str(tmp_path / "media")], usb.list_drives(tmp_path / "media"))
    assert [(t.title, t.drive) for t in tracks] == [("song", "MUSIC"), ("local", "")]   # USB first


def test_fm_frequencies_snap_to_us_stations():
    assert clamp_freq(101.0) == 101.1     # even tenths aren't US stations
    assert clamp_freq(99.9) == 99.9
    assert clamp_freq(80) == 87.9         # below the band
    assert clamp_freq(120) == 107.9       # above the band


def test_rds_station_name_and_text():
    from hamish.music.sources import parse_rds
    assert parse_rds('{"pi":"0x1234","ps":"WXRT    "}') == {"station": "WXRT"}
    assert parse_rds('{"radiotext":"Now playing: a song"}') == {"radiotext": "Now playing: a song"}
    assert parse_rds("garbage") == {} and parse_rds('{"ps":"   "}') == {}


def test_even_loudness_options():
    from hamish.music.player import loudness_args
    assert any("loudnorm" in a for a in loudness_args("live"))
    assert "--replaygain=track" in loudness_args("tags")
    assert loudness_args("off") == []
