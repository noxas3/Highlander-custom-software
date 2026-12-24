"""
Hands-free phone calls over Bluetooth, without CarPlay (Trae: "it should be
able to do calls without carplay, just in case someone is using it without
carplay").

How it works on the Pi:
  * The phone pairs with the Pi ("Hamish") once, like any car. The Pi is a
    Bluetooth hands-free unit (HFP "hands-free" role).
  * PipeWire (the Pi's sound system) does the hands-free part itself: the
    call audio goes to the car speakers and the microphone goes to the
    phone. Since PipeWire 1.4 it also offers a small D-Bus "Telephony"
    service to dial, answer and hang up (org.pipewire.Telephony, see
    PipeWire's spa/plugins/bluez5/README-Telephony.md). TelephonyBackend
    below talks to it.
  * Echo cancelling (deploy/pipewire/hamish-echo-cancel.conf): PipeWire's
    WebRTC echo canceller cleans the microphone (removes the caller's own
    voice coming back from the speakers, and road noise) and is the default
    input, so calls use it with nothing to do here.
  * Contacts and recent calls come from the phone through BlueZ's "obexd"
    phone book service (PBAP). iPhones ask "Allow Hamish to sync contacts?"
    the first time; Android has a "Contacts" switch in the device settings.

For the desk simulator, SimPhone pretends: a "Ring" button on the sim bar
makes a call come in, and dialling a number "connects" after a few seconds.

What the screen sees (state section "phone"):
    connected, device         - a phone is linked for calls
    calls: [{id, number, name, state, since}]
           state = incoming / dialing / alerting / active / held / waiting
           since = when it was answered (seconds since 1970), for the timer
    muted                     - microphone muted
    contacts: [{name, numbers}]   recents: [{name, number, kind, when}]
    syncing, message
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime
from pathlib import Path

from ..state import StateStore
from . import vcard

log = logging.getLogger(__name__)

POLL_SECONDS = 0.5           # how often the Pi checks the call list
MAX_RECENTS = 50
DIAL_OK = re.compile(r"^[0-9+*#]{1,40}$")   # what can be dialled (PipeWire allows a bit more)


def clean_number(text: str) -> str:
    """'(312) 555-0100' -> '3125550100'. Keeps + * #."""
    return re.sub(r"[^0-9+*#]", "", str(text))


# =================================================================== service
class PhoneService:
    def __init__(self, store: StateStore, backend) -> None:
        self.store = store
        self.backend = backend
        self._seen: dict[str, dict] = {}        # call id -> last known call (to log finished calls)
        self._answered: dict[str, float] = {}   # call id -> when it went active
        store.update("phone", connected=False, device="", calls=[], muted=False,
                     contacts=[], recents=[], syncing=False, message="")

    # ------------------------------------------------------------ background
    async def run(self) -> None:
        await self.backend.start()
        was_connected = False
        while True:
            try:
                device, calls = await self.backend.poll()
            except Exception as exc:   # the D-Bus service went away etc.: show "no phone", keep trying
                log.debug("Phone: %s", exc)
                device, calls = "", []
            self._update(device, calls)
            # A phone just linked: fetch its contacts and recent calls
            if device and not was_connected:
                asyncio.create_task(self.sync())
            was_connected = bool(device)
            await asyncio.sleep(POLL_SECONDS)

    def _update(self, device: str, calls: list[dict]) -> None:
        now = time.time()
        current = {c["id"]: c for c in calls}
        # Note when each call was answered, so the screen can show 0:42
        for cid, call in current.items():
            # Remember a call was outgoing even after it's answered (for Recents)
            call["outgoing"] = bool(call.get("outgoing") or self._seen.get(cid, {}).get("outgoing"))
            if call["state"] == "active" and cid not in self._answered:
                self._answered[cid] = now
            call["since"] = self._answered.get(cid)
            if not call.get("name"):
                call["name"] = self.name_for(call["number"])
        # Calls that disappeared go into Recents straight away
        for cid, old in self._seen.items():
            if cid not in current:
                kind = ("dialed" if old.get("outgoing") else
                        "received" if cid in self._answered else "missed")
                self._add_recent(old["name"] or old["number"], old["number"], kind)
                self._answered.pop(cid, None)
        self._seen = {cid: dict(c) for cid, c in current.items()}
        changes = {"connected": bool(device), "device": device, "calls": calls}
        if not calls and self.store.value("phone", "muted"):
            changes["muted"] = False          # next call starts unmuted
        self.store.update("phone", **changes)

    def _add_recent(self, name: str, number: str, kind: str) -> None:
        recents = [{"name": name, "number": number, "kind": kind,
                    "when": datetime.now().isoformat(timespec="seconds")}]
        recents += self.store.value("phone", "recents") or []
        self.store.update("phone", recents=recents[:MAX_RECENTS])

    def name_for(self, number: str) -> str:
        """Look a number up in the contacts ("" if unknown). Matches on the
        last 10 digits, so +1 312... and 312... are the same person."""
        tail = clean_number(number)[-10:]
        if not tail:
            return ""
        for person in self.store.value("phone", "contacts") or []:
            if any(clean_number(n)[-10:] == tail for n in person["numbers"]):
                return person["name"]
        return ""

    # ------------------------------------------------------- screen buttons
    def _calls(self) -> list[dict]:
        return self.store.value("phone", "calls") or []

    async def dial(self, number: str) -> None:
        number = clean_number(number)
        if not DIAL_OK.match(number):
            self.store.update("phone", message="That number can't be dialled")
            return
        if not self.store.value("phone", "connected"):
            self.store.update("phone", message="No phone connected")
            return
        self.store.update("phone", message="")
        try:
            await self.backend.dial(number)
        except Exception as exc:
            self.store.update("phone", message=f"Couldn't call: {exc}")

    async def answer(self) -> None:
        ringing = [c for c in self._calls() if c["state"] in ("incoming", "waiting")]
        if ringing:
            await self.backend.answer(ringing[0]["id"])

    async def hangup(self) -> None:
        """Decline a ringing call, or end the current one."""
        calls = self._calls()
        target = next((c for c in calls if c["state"] in ("active", "dialing", "alerting")), None) \
            or next((c for c in calls if c["state"] in ("incoming", "waiting", "held")), None)
        if target:
            await self.backend.hangup(target["id"])

    async def toggle_mute(self) -> None:
        muted = not self.store.value("phone", "muted")
        await self.backend.set_mute(muted)
        self.store.update("phone", muted=muted)

    async def keypad(self, key: str) -> None:
        """Keypad presses during a call ("press 1 for..."), sent as tones."""
        if key in "0123456789*#" and len(key) == 1 and self._calls():
            await self.backend.tones(key)

    async def sync(self) -> None:
        """Fetch contacts and recent calls from the phone."""
        if self.store.value("phone", "syncing"):
            return
        self.store.update("phone", syncing=True, message="")
        try:
            contacts, recents = await self.backend.phonebook()
            contacts.sort(key=lambda c: c["name"].lower())
            self.store.update("phone", contacts=contacts,
                              recents=[{"name": r["name"], "number": (r["numbers"] or [""])[0],
                                        "kind": r["kind"] or "received", "when": r["when"]}
                                       for r in recents][:MAX_RECENTS])
        except Exception as exc:
            log.info("Phone book sync failed: %s", exc)
            self.store.update("phone", message="Couldn't get contacts. On the phone, allow contact sharing for Hamish.")
        finally:
            self.store.update("phone", syncing=False)


# =================================================================== backends
class SimPhone:
    """Pretend phone for the simulator and tests. Linked whenever the
    pretend Bluetooth phone is paired (state bluetooth.device)."""

    CONTACTS = """BEGIN:VCARD
VERSION:3.0
FN:Mom
TEL;TYPE=CELL:+1 (312) 555-0142
END:VCARD
BEGIN:VCARD
VERSION:3.0
FN:Auto Shop
TEL:312-555-0199
END:VCARD
BEGIN:VCARD
VERSION:3.0
N:Rivera;Sam;;;
TEL;TYPE=CELL:+13125550123
TEL;TYPE=WORK:3125550777
END:VCARD
"""
    HISTORY = """BEGIN:VCARD
VERSION:3.0
FN:Mom
TEL:+13125550142
X-IRMC-CALL-DATETIME;MISSED:20261216T173000
END:VCARD
BEGIN:VCARD
VERSION:3.0
FN:Auto Shop
TEL:3125550199
X-IRMC-CALL-DATETIME;DIALED:20261215T091500
END:VCARD
"""

    def __init__(self, store: StateStore) -> None:
        self.store = store
        self.calls: dict[str, dict] = {}
        self._n = 0
        self.tones_sent = ""

    async def start(self) -> None:
        pass

    def _new(self, number: str, state: str, outgoing: bool) -> str:
        self._n += 1
        cid = f"call{self._n}"
        self.calls[cid] = {"id": cid, "number": number, "name": "", "state": state,
                           "outgoing": outgoing, "t": time.monotonic()}
        return cid

    def ring(self, number: str = "+13125550142") -> None:
        """Sim bar "Ring": an incoming call (from Mom, by default)."""
        state = "waiting" if any(c["state"] == "active" for c in self.calls.values()) else "incoming"
        self._new(number, state, outgoing=False)

    async def poll(self) -> tuple[str, list[dict]]:
        device = self.store.value("bluetooth", "device") or ""
        if not device:
            self.calls.clear()
        now = time.monotonic()
        for c in self.calls.values():   # outgoing calls ring, then the other side picks up
            if c["state"] == "dialing" and now - c["t"] > 1:
                c["state"], c["t"] = "alerting", now
            elif c["state"] == "alerting" and now - c["t"] > 2:
                c["state"] = "active"
        return device, [{k: v for k, v in c.items() if k != "t"} for c in self.calls.values()]

    async def dial(self, number: str) -> None:
        for c in self.calls.values():
            if c["state"] == "active":
                c["state"] = "held"   # like a real phone: the current call goes on hold
        self._new(number, "dialing", outgoing=True)

    async def answer(self, cid: str) -> None:
        for c in self.calls.values():
            if c["state"] == "active":
                c["state"] = "held"
        if cid in self.calls:
            self.calls[cid]["state"] = "active"

    async def hangup(self, cid: str) -> None:
        self.calls.pop(cid, None)
        held = [c for c in self.calls.values() if c["state"] == "held"]
        if held and not any(c["state"] == "active" for c in self.calls.values()):
            held[0]["state"] = "active"

    async def set_mute(self, muted: bool) -> None:
        pass

    async def tones(self, keys: str) -> None:
        self.tones_sent += keys

    async def phonebook(self) -> tuple[list[dict], list[dict]]:
        await asyncio.sleep(0.2)
        return vcard.parse(self.CONTACTS), vcard.parse(self.HISTORY)


class TelephonyBackend:
    """The real thing: PipeWire's Telephony D-Bus service for calls, BlueZ
    obexd for the phone book. Uses the dbus-fast library."""

    SERVICE = "org.pipewire.Telephony"
    ROOT = "/org/pipewire/Telephony"
    AG = "org.pipewire.Telephony.AudioGateway1"
    CALL = "org.pipewire.Telephony.Call1"

    def __init__(self) -> None:
        self.bus = None
        self.ag_path: str | None = None

    async def start(self) -> None:
        from dbus_fast.aio import MessageBus   # only needed on the Pi
        self.bus = await MessageBus().connect()   # the "pi" user's session bus

    async def _call(self, dest, path, interface, member, signature="", body=None):
        from dbus_fast import Message, MessageType
        reply = await self.bus.call(Message(destination=dest, path=path, interface=interface,
                                            member=member, signature=signature, body=body or []))
        if reply.message_type == MessageType.ERROR:
            raise RuntimeError(reply.body[0] if reply.body else reply.error_name)
        return reply.body

    async def poll(self) -> tuple[str, list[dict]]:
        if self.bus is None or not self.bus.connected:
            await self.start()      # the session bus restarted: connect again
        (objects,) = await self._call(self.SERVICE, self.ROOT, "org.freedesktop.DBus.ObjectManager",
                                      "GetManagedObjects")
        ags = sorted(p for p, ifaces in objects.items() if self.AG in ifaces)
        self.ag_path = ags[0] if ags else None
        if not self.ag_path:
            return "", []
        calls = []
        for path, ifaces in sorted(objects.items()):
            if self.CALL in ifaces and path.startswith(self.ag_path + "/"):
                p = {k: v.value for k, v in ifaces[self.CALL].items()}
                calls.append({"id": path, "number": p.get("LineIdentification", ""),
                              "name": p.get("Name", ""), "state": p.get("State", ""),
                              "outgoing": p.get("State") in ("dialing", "alerting")})
        return await self._device_name(), calls

    async def _device_name(self) -> str:
        proc = await asyncio.create_subprocess_exec("bluetoothctl", "devices", "Connected",
                                                    stdout=asyncio.subprocess.PIPE)
        out, _ = await proc.communicate()
        first = out.decode(errors="replace").strip().splitlines()
        parts = first[0].split(" ", 2) if first else []
        self._mac = parts[1] if len(parts) > 1 else ""
        return parts[2] if len(parts) > 2 else "Phone"

    async def dial(self, number: str) -> None:
        await self._call(self.SERVICE, self.ag_path, self.AG, "Dial", "s", [number])

    async def answer(self, cid: str) -> None:
        await self._call(self.SERVICE, cid, self.CALL, "Answer")

    async def hangup(self, cid: str) -> None:
        await self._call(self.SERVICE, cid, self.CALL, "Hangup")

    async def tones(self, keys: str) -> None:
        await self._call(self.SERVICE, self.ag_path, self.AG, "SendTones", "s", [keys])

    async def set_mute(self, muted: bool) -> None:
        # Mute the car's microphone (the default PipeWire input)
        proc = await asyncio.create_subprocess_exec("wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@",
                                                    "1" if muted else "0")
        await proc.wait()

    async def phonebook(self) -> tuple[list[dict], list[dict]]:
        """Contacts ("pb") and combined call history ("cch") over PBAP."""
        from dbus_fast import Variant
        mac = getattr(self, "_mac", "")
        if not mac:
            raise RuntimeError("no phone")
        obex = "org.bluez.obex"
        (session,) = await self._call(obex, "/org/bluez/obex", "org.bluez.obex.Client1", "CreateSession",
                                      "sa{sv}", [mac, {"Target": Variant("s", "pbap")}])
        try:
            results = []
            for book in ("pb", "cch"):
                await self._call(obex, session, "org.bluez.obex.PhonebookAccess1", "Select", "ss", ["int", book])
                target = Path(f"/tmp/hamish-{book}.vcf")
                transfer, _props = await self._call(obex, session, "org.bluez.obex.PhonebookAccess1",
                                                    "PullAll", "sa{sv}", [str(target), {}])
                for _ in range(300):   # wait up to 30 s for the phone to send it
                    try:
                        (status,) = await self._call(obex, transfer, "org.freedesktop.DBus.Properties", "Get",
                                                     "ss", ["org.bluez.obex.Transfer1", "Status"])
                    except RuntimeError:
                        break          # obexd removes a finished transfer straight away
                    if status.value in ("complete", "error"):
                        break
                    await asyncio.sleep(0.1)
                results.append(vcard.parse(target.read_text(errors="replace")) if target.exists() else [])
            return results[0], results[1]
        finally:
            await self._call(obex, "/org/bluez/obex", "org.bluez.obex.Client1", "RemoveSession", "o", [session])
