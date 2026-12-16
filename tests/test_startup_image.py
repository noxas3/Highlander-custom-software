"""Tests for loading the driver's own startup picture from a USB stick."""

from hamish.startup_image import StartupImage
from hamish.state import StateStore

PNG = b"\x89PNG\r\n\x1a\n" + bytes(100)


def test_load_picture_from_usb(tmp_path):
    media, data = tmp_path / "media", tmp_path / "data"
    drive = media / "pi" / "MYSTICK"          # udisks-style /media/<user>/<label>
    drive.mkdir(parents=True)
    store = StateStore()
    pic = StartupImage(store, data, media)
    assert store.value("startup", "has_image") is False

    # Nothing on the stick yet
    assert pic.load_from_usb() is False
    assert "No startup.png" in store.value("startup", "message")

    # A text file pretending to be a picture is refused
    (drive / "startup.png").write_text("not really a picture")
    assert pic.load_from_usb() is False

    # A real PNG is copied off the stick, so the stick can be removed
    (drive / "startup.png").write_bytes(PNG)
    assert pic.load_from_usb() is True
    assert pic.current() == data / "startup-image.png"
    assert store.value("startup", "has_image") is True

    # A JPEG later replaces it (only one picture is kept)
    (drive / "startup.png").unlink()
    (drive / "startup.jpg").write_bytes(b"\xff\xd8\xff\xe0" + bytes(50))
    assert pic.load_from_usb() is True
    assert [p.name for p in data.iterdir()] == ["startup-image.jpg"]
