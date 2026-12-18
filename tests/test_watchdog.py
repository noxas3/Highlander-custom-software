"""Crash watchdog: systemd "still alive" messages and the frozen-page check."""

import socket

from hamish import watchdog
from hamish.watchdog import Watchdog, sd_notify


def test_tells_systemd_it_is_alive(tmp_path, monkeypatch):
    path = str(tmp_path / "notify")
    server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    server.bind(path)
    monkeypatch.setenv("NOTIFY_SOCKET", path)
    assert sd_notify("WATCHDOG=1")
    assert server.recv(64) == b"WATCHDOG=1"
    server.close()


def test_no_systemd_no_problem(monkeypatch):
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    assert sd_notify("READY=1") is False


def test_frozen_page_restarts_the_browser_once():
    now = [100.0]
    dog = Watchdog(simulate=True, clock=lambda: now[0])
    assert not dog.screen_frozen()            # no page yet: never judged
    dog.screen_ping()
    now[0] += watchdog.SCREEN_TIMEOUT - 1
    assert not dog.screen_frozen()
    now[0] += 1
    assert dog.screen_frozen()
    dog.restart_browser()
    assert dog.browser_restarts == 1 and not dog.screen_frozen()   # waits for the new page
