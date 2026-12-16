"""
The driver's own picture for the startup screen (Settings > Theme >
Startup screen > "Your own image").

There is no keyboard or file browser in the car, so the way in is a USB
stick: put a file called startup.png (or .jpg / .webp) at the top of the
stick, plug it into the Pi, and tap "Load image from USB". The picture is
copied next to settings.json, so the stick can be taken out afterwards.

A black background works best (the startup screen is black). A transparent
PNG is fine too.
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

from .state import StateStore

log = logging.getLogger(__name__)

NAMES = ("startup.png", "startup.jpg", "startup.jpeg", "startup.webp")
MAX_BYTES = 5 * 1024 * 1024          # 5 MB is plenty for a 1280x800 picture
# The first bytes of each allowed file type, so a renamed text file can't sneak in
MAGIC = {b"\x89PNG": ".png", b"\xff\xd8\xff": ".jpg", b"RIFF": ".webp"}


def find_on_usb(media_root: str | Path) -> Path | None:
    """Look for startup.png/.jpg/.webp at the top of any plugged-in USB drive.

    Drives are mounted at /media/<label> or /media/<user>/<label>
    depending on the automounter, so look two levels down."""
    root = Path(media_root)
    if not root.is_dir():
        return None
    drives = [p for p in root.iterdir() if p.is_dir()]
    drives += [q for p in drives for q in p.iterdir() if q.is_dir()] if drives else []
    for drive in sorted(drives):
        for name in NAMES:
            for candidate in (drive / name, drive / name.upper()):
                if candidate.is_file():
                    return candidate
    return None


def image_type(path: Path) -> str | None:
    """Return the file extension the content really is, or None if not an image."""
    with open(path, "rb") as f:
        head = f.read(12)
    for magic, ext in MAGIC.items():
        if head.startswith(magic) and (ext != ".webp" or head[8:12] == b"WEBP"):
            return ext
    return None


class StartupImage:
    def __init__(self, store: StateStore, folder: str | Path, media_root: str | Path) -> None:
        self.store = store
        self.folder = Path(folder)
        self.media_root = media_root
        self._publish()

    def current(self) -> Path | None:
        """The saved picture, if there is one."""
        for ext in (".png", ".jpg", ".webp"):
            path = self.folder / f"startup-image{ext}"
            if path.is_file():
                return path
        return None

    def _publish(self, message: str = "") -> None:
        path = self.current()
        # "version" changes whenever the picture does, so the screen reloads it
        self.store.update("startup", has_image=path is not None,
                          version=int(path.stat().st_mtime) if path else 0, message=message)

    def load_from_usb(self) -> bool:
        """Copy startup.png (etc.) from a USB stick. Returns True if it worked."""
        source = find_on_usb(self.media_root)
        if source is None:
            self._publish("No startup.png, .jpg or .webp found on a USB drive")
            return False
        if source.stat().st_size > MAX_BYTES:
            self._publish("That picture is too big (5 MB at most)")
            return False
        ext = image_type(source)
        if ext is None:
            self._publish(f"{source.name} isn't a PNG, JPEG or WebP picture")
            return False
        self.folder.mkdir(parents=True, exist_ok=True)
        # Only ever keep one picture
        for old in self.folder.glob("startup-image.*"):
            old.unlink()
        tmp = self.folder / f"startup-image.tmp"
        shutil.copyfile(source, tmp)
        tmp.rename(self.folder / f"startup-image{ext}")
        log.info("Startup image loaded from %s", source)
        self._publish(f"Loaded {source.name}")
        return True
