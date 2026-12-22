"""
Sends finished drive files to the home NAS over SMB (Windows file sharing),
automatically, whenever the NAS can be reached.

How it works:
  * Drive files wait in the Pi's outbox (see logger.py).
  * Every 2 minutes, at start-up and right after key-off, this tries to
    reach the NAS. Away from home it simply can't, and tries again later;
    nothing is lost. In the driveway (home Wi-Fi) it sends everything waiting.
  * Each file is written to the NAS as "name.txt.part" first and renamed
    when complete, so the NAS never shows a half-sent file.
  * Sent files move from "outbox" to "sent" on the Pi.

Where it goes is picked in Settings > Data:
    server   e.g. 192.168.1.20 or mynas.local
    share    the shared folder's name on the NAS, e.g. "car"
    folder   optional sub-folder inside the share, e.g. "Hamish/drives"
    user / password   a NAS account allowed to write there

The settings are kept in nas.json on the Pi, readable only by the head unit
(the password is never sent back to the screen).

The SMB part uses the "smbprotocol" Python package (SMB 2/3, works with
Synology, QNAP, TrueNAS, Windows and Samba shares).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import datetime as dt
import json
import logging
import os
import re
import threading
from pathlib import Path

from ..state import StateStore

log = logging.getLogger(__name__)

RETRY_EVERY = 120.0      # seconds between tries
STEP_TIMEOUT = 120.0     # give up on one upload attempt after this long (a stuck network)
FIELDS = ("enabled", "server", "share", "folder", "username", "password")
DEFAULTS = {"enabled": False, "server": "", "share": "", "folder": "Hamish", "username": "", "password": ""}


class SmbTarget:
    """Writes files to an SMB share. Blocking: called from a worker thread."""

    def __init__(self, server: str, share: str, folder: str, username: str, password: str) -> None:
        # "server" may end in ":port" for a NAS on a non-standard port (normal SMB is 445)
        host, _, port = server.partition(":")
        self.server, self.port, self.share = host, int(port) if port else 445, share
        self.folder = folder.strip("/\\").replace("/", "\\")
        self.username, self.password = username, password

    def _path(self, name: str = "") -> str:
        parts = [rf"\\{self.server}\{self.share}"] + ([self.folder] if self.folder else []) + ([name] if name else [])
        return "\\".join(parts)

    def connect(self) -> None:
        import smbclient   # imported here so the rest of the program runs without it

        smbclient.register_session(self.server, username=self.username or None, port=self.port,
                                   password=self.password or None, connection_timeout=5)
        # Check the share exists first: creating folders in a missing share
        # can hang instead of failing
        share_root = rf"\\{self.server}\{self.share}"
        try:
            smbclient.stat(share_root, port=self.port)
        except OSError as exc:
            raise ConnectionError(f"bad network name: no share called '{self.share}'") from exc
        if self.folder:
            smbclient.makedirs(self._path(), exist_ok=True, port=self.port)

    def put(self, name: str, data: bytes) -> None:
        import smbclient

        part = self._path(name + ".part")
        with smbclient.open_file(part, mode="wb", port=self.port) as fh:
            fh.write(data)
        smbclient.replace(part, self._path(name), port=self.port)   # appear only when complete

    def check_write(self) -> None:
        """For 'Test connection': write and remove a tiny file."""
        import smbclient

        self.put("hamish-test.txt", b"Hamish can write here.\n")
        smbclient.remove(self._path("hamish-test.txt"), port=self.port)

    def close(self) -> None:
        import smbclient

        try:
            smbclient.delete_session(self.server, port=self.port)
        except Exception:   # already gone: nothing to tidy
            pass


class NasUploader:
    def __init__(self, store: StateStore, settings_path: str | Path, outbox: Path, sent: Path,
                 target_factory=SmbTarget) -> None:
        self.store = store
        self.path = Path(settings_path)
        self.outbox, self.sent = Path(outbox), Path(sent)
        self.target_factory = target_factory     # tests swap in a pretend NAS
        self.values = self._load()
        self._wake = asyncio.Event()
        self._lock = asyncio.Lock()               # one upload at a time
        self._thread: threading.Thread | None = None   # the one network thread (see _in_thread)
        self._publish(busy=False, message="", last_upload=None)

    # ------------------------------------------------------------ settings
    def _load(self) -> dict:
        values = dict(DEFAULTS)
        try:
            saved = json.loads(self.path.read_text())
            for key in FIELDS:
                # A damaged file can hold anything: only take values of the right kind
                if isinstance(saved, dict) and isinstance(saved.get(key), type(DEFAULTS[key])):
                    values[key] = saved[key]
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            log.warning("NAS settings unreadable (%s); upload off", exc)
        return values

    def _save(self) -> bool:
        """Save to the SD card. False if it can't be written (card full or failing)."""
        try:
            self._write_file()
            return True
        except OSError as exc:
            log.warning("Could not save the NAS settings: %s", exc)
            return False

    def _write_file(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        # Created readable by this user only: it holds the NAS password
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(self.values, fh, indent=2)
        os.replace(tmp, self.path)

    def change(self, values: dict) -> bool:
        """Save new NAS settings from the screen. Leaving the password empty keeps the old one."""
        clean = {}
        for key in FIELDS:
            if key not in values:
                continue
            v = values[key]
            if key == "enabled":
                clean[key] = bool(v)
                continue
            v = str(v).strip()
            if key == "password" and v == "":
                continue                    # blank = keep the saved password
            if len(v) > 128 or not v.isprintable():
                self._publish(message=f"{key} is not valid")
                return False
            if key == "server" and v and not re.fullmatch(r"[A-Za-z0-9.\-]+(:\d{1,5})?", v):
                self._publish(message="Server: use an IP address like 192.168.1.20 or a name like nas.local")
                return False
            if key == "share" and ("/" in v or "\\" in v):
                self._publish(message="Share: just the share's name, without slashes")
                return False
            clean[key] = v
        self.values.update(clean)
        if self.values["enabled"] and not (self.values["server"] and self.values["share"]):
            self.values["enabled"] = False
            self._save()
            self._publish(message="Fill in the server and share first")
            return False
        saved = self._save()
        self._publish(message="Saved" if saved else "Couldn't save: is the SD card full?")
        self._wake.set()                    # try straight away
        return True

    def _publish(self, **extra) -> None:
        v = self.values
        self.store.update("nas", enabled=v["enabled"], server=v["server"], share=v["share"],
                          folder=v["folder"], username=v["username"], has_password=bool(v["password"]),
                          waiting=len(list(self.outbox.glob("drive-*.txt"))), **extra)

    # ------------------------------------------------------------ uploading
    def _target(self):
        v = self.values
        return self.target_factory(v["server"], v["share"], v["folder"], v["username"], v["password"])

    def _upload_all(self) -> int:
        """Send every waiting file. Blocking (worker thread). Returns how many were sent."""
        files = sorted(self.outbox.glob("drive-*.txt"))
        if not files:
            return 0
        target = self._target()
        target.connect()
        try:
            for f in files:
                target.put(f.name, f.read_bytes())
                f.replace(self.sent / f.name)
                log.info("Sent %s to the NAS", f.name)
        finally:
            target.close()
        return len(files)

    async def _in_thread(self, job):
        """Run a slow network job in its own thread, for at most STEP_TIMEOUT.

        A thread can't be stopped from outside, so a NAS that hangs keeps its
        thread. Only one is ever allowed: a new one every try would use up the
        threads that the rest of the program shares."""
        if self._thread and self._thread.is_alive():
            raise TimeoutError("still waiting for the NAS from last time")
        result: concurrent.futures.Future = concurrent.futures.Future()

        def work():
            try:
                answer, error = job(), None
            except Exception as exc:
                answer, error = None, exc
            # (cancelled = we gave up waiting, so nobody wants the answer)
            if result.set_running_or_notify_cancel():
                result.set_exception(error) if error else result.set_result(answer)

        # daemon: a stuck thread must not hold up switching off either
        self._thread = threading.Thread(target=work, name="nas", daemon=True)
        self._thread.start()
        return await asyncio.wait_for(asyncio.wrap_future(result), STEP_TIMEOUT)

    async def upload_now(self) -> None:
        if not self.values["enabled"]:
            self._publish()
            return
        async with self._lock:
            self._publish(busy=True)
            try:
                sent = await self._in_thread(self._upload_all)
                if sent:
                    self._publish(busy=False, message=f"Sent {sent} drive file{'s' if sent > 1 else ''}",
                                  last_upload=dt.datetime.now().isoformat(timespec="minutes"))
                else:
                    self._publish(busy=False)
            except Exception as exc:          # NAS out of reach (away from home) or refused
                log.info("NAS upload not possible now: %s", exc)
                self._publish(busy=False, message=f"NAS not reachable yet ({friendly(exc)}). Will keep trying.")

    async def test(self) -> None:
        """'Test connection' button: connect and write a tiny file."""
        async with self._lock:
            self._publish(busy=True, message="Testing...")
            try:
                def run():
                    t = self._target()
                    t.connect()
                    try:
                        t.check_write()
                    finally:
                        t.close()
                await self._in_thread(run)
                self._publish(busy=False, message="Connected and able to save files.")
            except Exception as exc:
                self._publish(busy=False, message=f"Couldn't save to the NAS: {friendly(exc)}")

    def kick(self) -> None:
        """A drive was just saved: try sending it now."""
        self._publish()
        self._wake.set()

    async def run(self) -> None:
        while True:
            await self.upload_now()
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=RETRY_EVERY)
            except asyncio.TimeoutError:
                pass


def friendly(exc: Exception) -> str:
    """Turn a network/SMB error into a short phrase for the screen."""
    text = f"{type(exc).__name__}: {exc}".lower()
    if "logon" in text or "access" in text or "denied" in text or "password" in text:
        return "user name or password refused"
    if "bad_network_name" in text or "network name" in text or "no share" in text:
        return "no share with that name"
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "the NAS stopped answering"
    if "timed out" in text or "timeout" in text or "unreachable" in text or "refused" in text \
            or "name or service" in text or "no route" in text:
        return "server not found on this network"
    return str(exc)[:80] or type(exc).__name__
