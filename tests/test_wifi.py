"""Wi-Fi setup from the screen (hamish/wifi/service.py): reading nmcli's
answers, the commands it's given, and the scan / join / forget flow."""

import asyncio

import pytest

from hamish.state import StateStore
from hamish.wifi import service as wifi
from hamish.wifi.service import NmcliWifi, SimWifi, WifiError, WifiService


# ------------------------------------------------------------------ parsing
def test_terse_lines_keep_escaped_colons():
    assert wifi.split_terse(r"*:Cafe\:Free:70:WPA2") == ["*", "Cafe:Free", "70", "WPA2"]
    assert wifi.split_terse(r" :Back\\slash:5:") == [" ", "Back\\slash", "5", ""]


def test_scan_list_one_entry_per_network_joined_first():
    text = "\n".join([
        " :Neighbours 5G:52:WPA2",
        "*:Home:71:WPA2",
        " :Home:80:WPA1 WPA2",      # same network, second access point: strongest wins
        " ::60:WPA2",               # hidden network: left out
        " :Coffee Shop Guest:35:",  # open
        " :Coffee Shop Guest:20:--",
    ])
    nets = wifi.parse_scan(text)
    assert [n["ssid"] for n in nets] == ["Home", "Neighbours 5G", "Coffee Shop Guest"]
    assert nets[0] == {"ssid": "Home", "signal": 80, "secure": True, "active": True}
    assert nets[2]["secure"] is False


def test_device_status():
    text = "eth0:ethernet:unavailable:\nwlan0:wifi:connected:preconfigured\nlo:loopback:connected (externally):lo"
    assert wifi.parse_device_status(text) == {"device": "wlan0", "state": "connected", "connection": "preconfigured"}
    assert wifi.parse_device_status("wlan0:wifi:disconnected:")["state"] == "disconnected"
    assert wifi.parse_device_status("wlan0:wifi:unavailable:")["state"] == "off"
    assert wifi.parse_device_status("eth0:ethernet:connected:Wired")["device"] is None   # no Wi-Fi chip


def test_errors_in_plain_words():
    assert "Wrong password" in wifi.explain("Error: Connection activation failed: Secrets were required, but not provided.")
    assert "install.sh" in wifi.explain("Error: Failed to add/activate new connection: Not authorized to control networking.")
    assert "scan again" in wifi.explain("Error: No network with SSID 'Home' found.")
    with pytest.raises(WifiError):
        wifi.check_password("short")
    wifi.check_password("")                 # no password = open or saved network: fine


# ------------------------------------------------------- the nmcli commands
class FakeNmcli:
    """Stands in for the nmcli program: records each call, answers from a table."""

    def __init__(self, answers=None):
        self.calls = []
        self.answers = answers or {}

    async def __call__(self, program, *args, stdout=None, stderr=None):
        assert program == "nmcli"
        self.calls.append(list(args))
        out, err, code = self.answers.get(" ".join(args), ("", "", 0))
        return FakeProc(out, err, code)


class FakeProc:
    def __init__(self, out, err, code):
        self.returncode, self._out, self._err = code, out.encode(), err.encode()

    async def communicate(self):
        return self._out, self._err

    def kill(self):
        pass

    async def wait(self):
        return self.returncode


async def test_join_commands(monkeypatch):
    fake = FakeNmcli()
    monkeypatch.setattr(wifi.asyncio, "create_subprocess_exec", fake)
    nm = NmcliWifi()
    await nm.join("Phone hotspot", "secret123", [])                 # new network
    assert fake.calls[-1] == ["--wait", "40", "device", "wifi", "connect", "Phone hotspot", "password", "secret123"]
    await nm.join("Home", "", ["preconfigured"])                     # saved: use what's saved
    assert fake.calls[-1] == ["--wait", "40", "connection", "up", "id", "preconfigured"]
    fake.calls.clear()
    await nm.join("Home", "newpass99", ["preconfigured"])            # password changed: replace the entry
    assert fake.calls == [["connection", "delete", "id", "preconfigured"],
                          ["--wait", "40", "device", "wifi", "connect", "Home", "password", "newpass99"]]


async def test_saved_networks_are_found_by_their_network_name(monkeypatch):
    fake = FakeNmcli({
        "-t -f NAME,TYPE connection show": ("preconfigured:802-11-wireless\nWired connection 1:802-3-ethernet\n", "", 0),
        "-g 802-11-wireless.ssid connection show id preconfigured": ("Home\n", "", 0),
    })
    monkeypatch.setattr(wifi.asyncio, "create_subprocess_exec", fake)
    assert await NmcliWifi().saved() == {"Home": ["preconfigured"]}


async def test_failures_and_missing_nmcli(monkeypatch):
    fake = FakeNmcli({"--wait 40 device wifi connect Home password wrongpass1":
                      ("", "Error: Connection activation failed: Secrets were required, but not provided.", 4)})
    monkeypatch.setattr(wifi.asyncio, "create_subprocess_exec", fake)
    with pytest.raises(WifiError, match="Wrong password"):
        await NmcliWifi().join("Home", "wrongpass1", [])

    async def no_nmcli(*args, **kwargs):
        raise FileNotFoundError("nmcli")
    monkeypatch.setattr(wifi.asyncio, "create_subprocess_exec", no_nmcli)
    store = StateStore()
    service = WifiService(store, NmcliWifi())
    await service.refresh()
    assert store.value("wifi", "available") is False
    assert "NetworkManager" in store.value("wifi", "message")


# ----------------------------------------------------- scan / join / forget
async def test_scan_join_and_forget_in_the_simulator():
    store = StateStore()
    service = WifiService(store, SimWifi())
    await service.refresh()
    assert store.value("wifi", "connected") == "Home"
    await service.scan()
    nets = store.value("wifi", "networks")
    assert nets[0]["ssid"] == "Home" and nets[0]["active"] and nets[0]["saved"]
    assert len(nets) == 4 and "Found 4 networks" in store.value("wifi", "message")

    assert not await service.connect("Phone hotspot", "short")       # too short: never tried
    assert "8 to 63" in store.value("wifi", "message")
    assert not await service.connect("Phone hotspot", "wrongpassword")
    assert "Wrong password" in store.value("wifi", "message")
    assert store.value("wifi", "connected") == "Home"                 # still on the old one

    assert await service.connect("Phone hotspot", "goodpassword")
    assert store.value("wifi", "connected") == "Phone hotspot"
    assert store.value("wifi", "message") == "Connected to Phone hotspot."
    assert store.value("wifi", "busy") is False

    await service.forget("Phone hotspot")
    assert store.value("wifi", "connected") is None
    assert not any(n["saved"] for n in store.value("wifi", "networks") if n["ssid"] == "Phone hotspot")
    assert "goodpassword" not in str(store.get("wifi"))              # the password never reaches the screen
