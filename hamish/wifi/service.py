"""
Wi-Fi setup from the screen (Settings > Data), after TrailCurrent's Fireside
scan-and-pick screen.

Home Wi-Fi is what the NAS uploads and the software updater use. Until now,
joining a network meant plugging in a keyboard and running raspi-config.
Now: Scan, tap the network, type the password on the on-screen keyboard.

How it works on the Pi
----------------------
Raspberry Pi OS (Bookworm and later) runs Wi-Fi through NetworkManager, so
everything here is a call to its command-line tool, nmcli:

    scan     nmcli -t -f IN-USE,SSID,SIGNAL,SECURITY device wifi list --rescan yes
    saved    nmcli -t -f NAME,TYPE connection show   (+ the network name of each)
    status   nmcli -t -f DEVICE,TYPE,STATE,CONNECTION device status
    join     nmcli device wifi connect <name> [password <password>]
             (or "nmcli connection up id <saved>" for a network it already knows)
    forget   nmcli connection delete id <saved>

The head unit runs as the "pi" user; deploy/polkit/50-hamish-wifi.rules
(installed by deploy/install.sh) lets that user join and forget networks
without a password prompt.

The password goes straight to NetworkManager, which keeps it in a file only
root can read. Hamish never saves it and never puts it in the state the screen
sees. (It is on nmcli's command line for the second or two the join takes,
which only matters on a computer other people log in to; this one has no
other users.)

Joining and forgetting are refused while driving (typing a password on the
move is not safe); scanning is fine.

In the desk simulator a pretend backend (SimWifi) lists made-up networks.

The state the screen sees ("wifi"):
    available  False if this computer has no NetworkManager (Wi-Fi can't be set here)
    state      "connected", "disconnected", "connecting", "off" (radio off) or "unknown"
    connected  name of the network joined, or None
    signal     its signal strength, 0-100 %, or None
    networks   [{ssid, signal, secure, saved, active}], strongest first, joined one at the top
    scanned    True once a scan has run (before that, "not in range" can't be known)
    scanning / busy (joining or forgetting) / message (what just happened, in plain words)
"""

from __future__ import annotations

import asyncio
import logging
from asyncio.subprocess import PIPE

from ..state import StateStore

log = logging.getLogger(__name__)

SCAN_TIMEOUT_S = 25        # a full rescan takes a few seconds
JOIN_WAIT_S = 40           # nmcli waits this long for the join (password check + getting an address)
STATUS_EVERY_S = 20        # how often the "Connected to ..." line is refreshed
MIN_PASSWORD, MAX_PASSWORD = 8, 63   # WPA password length rules


class WifiError(Exception):
    """Something went wrong; the message is already in plain words for the screen."""


# ------------------------------------------------------------------ parsing
def split_terse(line: str) -> list[str]:
    """Split one line of nmcli's terse (-t) output into its fields.

    Fields are separated by ":". A ":" or "\\" inside a value (a network can
    be called "Cafe:Free") is written with a backslash in front of it.
    """
    fields: list[str] = []
    current: list[str] = []
    i = 0
    while i < len(line):
        ch = line[i]
        if ch == "\\" and i + 1 < len(line):
            current.append(line[i + 1])      # escaped character: keep it as text
            i += 2
            continue
        if ch == ":":
            fields.append("".join(current))  # end of one field
            current = []
        else:
            current.append(ch)
        i += 1
    fields.append("".join(current))
    return fields


def parse_scan(text: str) -> list[dict]:
    """Networks from "nmcli -t -f IN-USE,SSID,SIGNAL,SECURITY device wifi list".

    A network with several access points (a mesh, or 2.4 and 5 GHz under one
    name) shows once, with its strongest signal. Hidden networks (no name)
    are left out. The joined network comes first, then strongest first.
    """
    best: dict[str, dict] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = split_terse(line)
        if len(parts) < 4:
            continue
        in_use, ssid, signal_text, security = parts[0], parts[1], parts[2], parts[3]
        if not ssid:
            continue                                   # hidden network
        try:
            signal = max(0, min(100, int(signal_text)))
        except ValueError:
            signal = 0
        secure = security.strip() not in ("", "--")    # "WPA2", "WPA1 WPA2", "WPA3"... = needs a password
        active = in_use.strip() == "*"
        seen = best.get(ssid)
        if seen is None:
            best[ssid] = {"ssid": ssid, "signal": signal, "secure": secure, "active": active}
        else:
            seen["signal"] = max(seen["signal"], signal)
            seen["secure"] = seen["secure"] or secure
            seen["active"] = seen["active"] or active
    return sorted(best.values(), key=lambda n: (not n["active"], -n["signal"], n["ssid"].lower()))


def parse_device_status(text: str) -> dict:
    """The Wi-Fi device's line from "nmcli -t -f DEVICE,TYPE,STATE,CONNECTION device status"."""
    for line in text.splitlines():
        parts = split_terse(line)
        if len(parts) >= 4 and parts[1] == "wifi":
            raw = parts[2]
            if raw.startswith("connected"):
                state = "connected"
            elif raw.startswith("connecting"):
                state = "connecting"
            elif raw in ("unavailable", "unmanaged"):
                state = "off"                          # radio off, or not NetworkManager's to run
            else:
                state = "disconnected"
            return {"device": parts[0], "state": state, "connection": parts[3] or None}
    return {"device": None, "state": "off", "connection": None}   # no Wi-Fi hardware found


def explain(stderr: str) -> str:
    """Turn an nmcli error into something a driver can act on."""
    text = stderr.lower()
    if "secrets were required" in text or "psk" in text or "password" in text:
        return "Wrong password, or the network turned it down. Check it and try again."
    if "no network with ssid" in text:
        return "Can't see that network any more. Move closer and scan again."
    if "not authorized" in text or "insufficient privileges" in text or "permission" in text:
        return "Hamish isn't allowed to change Wi-Fi yet. Run deploy/install.sh again (it adds the permission)."
    if "ip configuration could not be reserved" in text or "dhcp" in text:
        return "Joined, but the network didn't give Hamish an address. Try again, or restart the router."
    if "unknown connection" in text:
        return "That network isn't saved any more."
    first = stderr.strip().splitlines()[0] if stderr.strip() else "unknown error"
    return f"Wi-Fi problem: {first.removeprefix('Error: ')}"


def check_password(password: str) -> None:
    """WPA passwords are 8 to 63 characters; say so before NetworkManager does."""
    if password and not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise WifiError(f"Wi-Fi passwords are {MIN_PASSWORD} to {MAX_PASSWORD} characters long.")


# ----------------------------------------------------------------- backends
class NmcliWifi:
    """The real thing: NetworkManager, through its nmcli tool."""

    async def _run(self, *args: str, timeout: float) -> str:
        """Run nmcli, return what it printed. Raises WifiError with a plain message."""
        try:
            proc = await asyncio.create_subprocess_exec("nmcli", *args, stdout=PIPE, stderr=PIPE)
        except FileNotFoundError:
            raise WifiError("Wi-Fi can't be set up here: NetworkManager (nmcli) isn't installed.") from None
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise WifiError("The network didn't answer in time. Try again.") from None
        if proc.returncode != 0:
            message = err.decode(errors="replace")
            log.info("nmcli %s failed: %s", args[:3], message.strip())
            raise WifiError(explain(message))
        return out.decode(errors="replace")

    async def scan(self) -> list[dict]:
        text = await self._run("-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "device", "wifi", "list",
                               "--rescan", "yes", timeout=SCAN_TIMEOUT_S)
        return parse_scan(text)

    async def saved(self) -> dict[str, list[str]]:
        """Networks NetworkManager knows: network name -> its saved connection names.
        (A connection's own name can differ from the network's, e.g. the
        "preconfigured" one Raspberry Pi Imager makes.)"""
        text = await self._run("-t", "-f", "NAME,TYPE", "connection", "show", timeout=10)
        found: dict[str, list[str]] = {}
        for line in text.splitlines():
            parts = split_terse(line)
            if len(parts) >= 2 and parts[1] == "802-11-wireless":
                ssid = (await self._run("-g", "802-11-wireless.ssid", "connection", "show", "id", parts[0],
                                        timeout=10)).strip()
                if ssid:
                    found.setdefault(ssid, []).append(parts[0])
        return found

    async def status(self) -> dict:
        text = await self._run("-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status", timeout=10)
        return parse_device_status(text)

    async def join(self, ssid: str, password: str, saved_as: list[str]) -> None:
        wait = ["--wait", str(JOIN_WAIT_S)]
        if saved_as and not password:
            # Known network: use what's saved
            await self._run(*wait, "connection", "up", "id", saved_as[0], timeout=JOIN_WAIT_S + 10)
            return
        for name in saved_as:
            # Known, but a new password was typed (it changed): replace the old entry
            await self._run("connection", "delete", "id", name, timeout=10)
        args = [*wait, "device", "wifi", "connect", ssid]
        if password:
            args += ["password", password]
        await self._run(*args, timeout=JOIN_WAIT_S + 10)

    async def forget(self, names: list[str]) -> None:
        for name in names:
            await self._run("connection", "delete", "id", name, timeout=10)


class SimWifi:
    """Pretend Wi-Fi for the desk simulator: a few made-up networks.
    Any password of 8+ characters works, except "wrongpassword"."""

    def __init__(self) -> None:
        # name -> (signal %, needs a password)
        self.nearby = {"Home": (78, True), "Phone hotspot": (64, True),
                       "Neighbours 5G": (52, True), "Coffee Shop Guest": (35, False)}
        self.known = {"Home": ["Home"]}
        self.joined: str | None = "Home"

    async def scan(self) -> list[dict]:
        await asyncio.sleep(1.0)                       # a real scan takes a moment
        return sorted(({"ssid": s, "signal": sig, "secure": sec, "active": s == self.joined}
                       for s, (sig, sec) in self.nearby.items()),
                      key=lambda n: (not n["active"], -n["signal"]))

    async def saved(self) -> dict[str, list[str]]:
        return {k: list(v) for k, v in self.known.items()}

    async def status(self) -> dict:
        return {"device": "wlan0", "state": "connected" if self.joined else "disconnected",
                "connection": self.joined}

    async def join(self, ssid: str, password: str, saved_as: list[str]) -> None:
        await asyncio.sleep(1.0)
        if ssid not in self.nearby:
            raise WifiError("Can't see that network any more. Move closer and scan again.")
        if self.nearby[ssid][1] and not (saved_as and not password):
            if password == "wrongpassword" or not password:
                raise WifiError("Wrong password, or the network turned it down. Check it and try again.")
        self.known[ssid] = [ssid]
        self.joined = ssid

    async def forget(self, names: list[str]) -> None:
        for ssid in [s for s, n in self.known.items() if set(n) & set(names)]:
            del self.known[ssid]
            if self.joined == ssid:
                self.joined = None


# ------------------------------------------------------------------ service
class WifiService:
    def __init__(self, store: StateStore, backend) -> None:
        self.store = store
        self.backend = backend
        self.networks: list[dict] = []           # last scan
        self.scanned = False                     # has a scan run yet?
        self.known: dict[str, list[str]] = {}    # saved networks: name -> connection names
        self._lock = asyncio.Lock()              # one nmcli job at a time
        store.update("wifi", available=True, state="unknown", connected=None, signal=None,
                     networks=[], scanning=False, busy=False, message="")

    def _publish(self, **extra) -> None:
        """Send the network list (with saved / joined marks) to the screen."""
        joined = self.store.value("wifi", "connected")
        nets = [{**n, "saved": n["ssid"] in self.known, "active": n["ssid"] == joined}
                for n in self.networks]
        # Saved networks that weren't in the scan still show, so they can be forgotten
        nets += [{"ssid": s, "signal": None, "secure": True, "saved": True, "active": s == joined}
                 for s in sorted(self.known) if s not in {n["ssid"] for n in self.networks}]
        nets.sort(key=lambda n: (not n["active"], n["signal"] is None, -(n["signal"] or 0)))
        signal = next((n["signal"] for n in nets if n["active"]), None)
        self.store.update("wifi", networks=nets, signal=signal, scanned=self.scanned, **extra)

    async def refresh(self) -> None:
        """Re-read which network Hamish is on (cheap; no scan)."""
        try:
            st = await self.backend.status()
            self.known = await self.backend.saved()
        except WifiError as exc:
            self.store.update("wifi", available=False, state="unknown", message=str(exc))
            return
        # The device reports its saved connection's name; show the network's name
        connected = None
        if st["state"] == "connected" and st["connection"]:
            connected = next((ssid for ssid, names in self.known.items() if st["connection"] in names),
                             st["connection"])
        self.store.update("wifi", available=True, state=st["state"], connected=connected)
        self._publish()

    async def scan(self) -> None:
        if self._lock.locked():
            return
        async with self._lock:
            self.store.update("wifi", scanning=True, message="")
            try:
                self.networks = await self.backend.scan()
                self.scanned = True
                found = len(self.networks)
                message = f"Found {found} network{'s' if found != 1 else ''}." if found else \
                    "No networks found. Is Hamish near the house?"
            except WifiError as exc:
                message = str(exc)
            finally:
                self.store.update("wifi", scanning=False)
            await self.refresh()
            self.store.update("wifi", message=message)

    async def connect(self, ssid: str, password: str = "") -> bool:
        """Join a network. password = "" uses the saved one (or an open network)."""
        try:
            check_password(password)
        except WifiError as exc:
            self.store.update("wifi", message=str(exc))
            return False
        async with self._lock:
            self.store.update("wifi", busy=True, message=f"Joining {ssid}...")
            try:
                await self.backend.join(ssid, password, self.known.get(ssid, []))
                ok, message = True, f"Connected to {ssid}."
            except WifiError as exc:
                ok, message = False, str(exc)
            finally:
                self.store.update("wifi", busy=False)
            await self.refresh()
            self.store.update("wifi", message=message)
            return ok

    async def forget(self, ssid: str) -> None:
        """Remove a saved network (Hamish won't join it again by itself)."""
        names = self.known.get(ssid)
        if not names:
            self.store.update("wifi", message=f"{ssid} isn't saved.")
            return
        async with self._lock:
            self.store.update("wifi", busy=True, message="")
            try:
                await self.backend.forget(names)
                message = f"Forgot {ssid}."
            except WifiError as exc:
                message = str(exc)
            finally:
                self.store.update("wifi", busy=False)
            await self.refresh()
            self.store.update("wifi", message=message)

    async def run(self) -> None:
        """Keep the "Connected to ..." line fresh."""
        while True:
            if not self._lock.locked():
                await self.refresh()
            await asyncio.sleep(STATUS_EVERY_S)
