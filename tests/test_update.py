"""
Tests for software updates: version sorting, the install folder layout,
automatic rollback by the launcher, and full installs from a (local) git
repo and from a USB update file.
"""

import asyncio
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from hamish.config import UpdateConfig
from hamish.state import StateStore
from hamish.update import layout
from hamish.update.service import FIRMWARE_FILE, UpdateService
from hamish.update.sources import GitHubSource, UsbSource

PROJECT = Path(__file__).resolve().parent.parent


# ------------------------------------------------------------ helpers
def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                   capture_output=True)


def make_release_repo(tmp_path: Path, tags=("v0.1.0", "v0.2.0")) -> Path:
    """A git repo holding a copy of this program, with release tags (stands in for GitHub)."""
    repo = tmp_path / "remote"
    repo.mkdir()
    subprocess.run(["cp", "-r", str(PROJECT / "hamish"), str(repo / "hamish")], check=True)
    subprocess.run(["cp", str(PROJECT / "requirements.txt"), str(repo)], check=True)
    git(repo, "init", "-q")
    for tag in tags:
        (repo / "VERSION").write_text(tag)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", tag)
        git(repo, "tag", tag)
    return repo


def install_first_version(base: Path, version="v0.1.0") -> None:
    """Pretend install.sh already put v0.1.0 in place."""
    (base / "releases" / version / "hamish").mkdir(parents=True)
    (base / "releases" / version / "requirements.txt").write_text((PROJECT / "requirements.txt").read_text())
    layout.point_current_at(base, version)
    layout.save_state(base, {"current": version})


def make_service(base: Path, repo_url: str, usb=()) -> tuple[UpdateService, StateStore]:
    store = StateStore()
    store.update("car", online=True, speed_mph=0)
    store.update("io", acc=True)
    config = UpdateConfig(base_dir=str(base), repo_url=repo_url, key_path=str(base / "no-key"),
                          usb_patterns=list(usb))
    return UpdateService(config, store, simulate=True), store


# ------------------------------------------------------------ layout
def test_version_sorting():
    assert sorted(["v0.10.0", "v0.9.1", "v1.0", "v0.9.0"], key=layout.version_key) == \
        ["v0.9.0", "v0.9.1", "v0.10.0", "v1.0"]


def test_switch_confirm_and_rollback(tmp_path):
    for v in ("v1", "v2"):
        (tmp_path / "releases" / v).mkdir(parents=True)
    layout.point_current_at(tmp_path, "v1")
    layout.switch_to(tmp_path, "v2")
    assert layout.current_version(tmp_path) == "v2"
    assert layout.load_state(tmp_path)["pending"] is True
    assert layout.confirm(tmp_path) is True
    assert layout.roll_back(tmp_path, "test") == "v1"
    assert layout.current_version(tmp_path) == "v1"


def test_crashing_new_version_is_rolled_back_after_three_starts(tmp_path):
    for v in ("v1", "v2"):
        (tmp_path / "releases" / v).mkdir(parents=True)
    layout.point_current_at(tmp_path, "v1")
    layout.switch_to(tmp_path, "v2")
    for _ in range(layout.MAX_START_ATTEMPTS):
        assert layout.record_start(tmp_path) is None     # still giving it a chance
        assert layout.current_version(tmp_path) == "v2"
    message = layout.record_start(tmp_path)               # 4th start: give up on it
    assert "restored" in message
    assert layout.current_version(tmp_path) == "v1"
    assert layout.load_state(tmp_path)["last_error"] == message


def test_confirmed_version_is_never_rolled_back(tmp_path):
    for v in ("v1", "v2"):
        (tmp_path / "releases" / v).mkdir(parents=True)
    layout.point_current_at(tmp_path, "v1")
    layout.switch_to(tmp_path, "v2")
    layout.confirm(tmp_path)
    for _ in range(10):
        assert layout.record_start(tmp_path) is None
    assert layout.current_version(tmp_path) == "v2"


def test_launcher_rolls_back_a_version_that_cannot_even_import(tmp_path):
    """The launcher itself must recover when the new version's code is broken."""
    good = tmp_path / "releases" / "v1" / "hamish"
    good.mkdir(parents=True)
    (good / "__init__.py").write_text("")
    (good / "__main__.py").write_text("print('v1 running')")
    bad = tmp_path / "releases" / "v2" / "hamish"
    bad.mkdir(parents=True)
    (bad / "__init__.py").write_text("this is not python(")
    layout.point_current_at(tmp_path, "v1")
    layout.switch_to(tmp_path, "v2")
    (tmp_path / "venv" / "bin").mkdir(parents=True)
    (tmp_path / "venv" / "bin" / "python").symlink_to(sys.executable)

    env = dict(os.environ, HAMISH_HOME=str(tmp_path))
    out = subprocess.run([sys.executable, str(PROJECT / "deploy" / "launcher.py")], env=env,
                         capture_output=True, text=True, timeout=30)
    assert "v1 running" in out.stdout
    assert layout.current_version(tmp_path) == "v1"


# ------------------------------------------------------------ sources
def test_github_source_finds_newest_tag(tmp_path):
    repo = make_release_repo(tmp_path, tags=("v0.1.0", "v0.10.0", "v0.9.0"))
    source = GitHubSource(f"file://{repo}")
    assert source.latest() == "v0.10.0"
    source.fetch("v0.9.0", tmp_path / "out")
    assert (tmp_path / "out" / "VERSION").read_text() == "v0.9.0"
    assert not (tmp_path / "out" / ".git").exists()


def test_usb_source_rejects_unsafe_archives(tmp_path):
    evil = tmp_path / "hamish-update-v9.tar.gz"
    with tarfile.open(evil, "w:gz") as tar:
        payload = tmp_path / "x"
        payload.write_text("pwned")
        tar.add(payload, arcname="hamish-update-v9/../../escaped")
    source = UsbSource([str(tmp_path / "*.tar.gz")])
    assert source.latest() == "v9"
    with pytest.raises(Exception):
        source.fetch("v9", tmp_path / "out")
    assert not (tmp_path.parent / "escaped").exists()


# ------------------------------------------------------------ full installs
async def test_check_and_install_from_git(tmp_path, monkeypatch):
    repo = make_release_repo(tmp_path)
    base = tmp_path / "install"
    install_first_version(base)
    monkeypatch.setenv("HAMISH_VERSION", "v0.1.0")
    service, store = make_service(base, f"file://{repo}")

    await service.check()
    assert store.value("update", "available") == "v0.2.0"

    await service.install()
    assert store.value("update", "status") in ("idle", "restarting"), store.value("update", "message")
    assert layout.current_version(base) == "v0.2.0"
    assert (base / "releases" / "v0.2.0" / "VERSION").read_text() == "v0.2.0"
    assert layout.load_state(base)["previous"] == "v0.1.0"


async def test_install_refused_while_driving(tmp_path, monkeypatch):
    repo = make_release_repo(tmp_path)
    base = tmp_path / "install"
    install_first_version(base)
    monkeypatch.setenv("HAMISH_VERSION", "v0.1.0")
    service, store = make_service(base, f"file://{repo}")
    await service.check()
    store.update("car", speed_mph=35)
    await service.install()
    assert "Park" in store.value("update", "message")
    assert layout.current_version(base) == "v0.1.0"


async def test_broken_release_is_not_installed(tmp_path, monkeypatch):
    repo = make_release_repo(tmp_path, tags=("v0.1.0",))
    (repo / "hamish" / "app.py").write_text("def broken(:\n")   # syntax error in v0.2.0
    git(repo, "commit", "-qam", "broken")
    git(repo, "tag", "v0.2.0")
    base = tmp_path / "install"
    install_first_version(base)
    monkeypatch.setenv("HAMISH_VERSION", "v0.1.0")
    service, store = make_service(base, f"file://{repo}")
    await service.check()
    await service.install()
    assert store.value("update", "status") == "error"
    assert layout.current_version(base) == "v0.1.0"          # still on the working version
    assert not (base / "releases" / "v0.2.0").exists()


async def test_install_from_usb_with_new_pico_firmware(tmp_path, monkeypatch):
    repo = make_release_repo(tmp_path, tags=("v0.1.0",))
    (repo / FIRMWARE_FILE).parent.mkdir(parents=True)
    (repo / FIRMWARE_FILE).write_bytes(b"UF2 pretend firmware")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "fw")
    git(repo, "tag", "v0.3.0")
    usb = tmp_path / "usb"
    usb.mkdir()
    git(repo, "archive", "--format=tar.gz", "--prefix=hamish-update-v0.3.0/",
        "-o", str(usb / "hamish-update-v0.3.0.tar.gz"), "v0.3.0")

    base = tmp_path / "install"
    install_first_version(base)
    monkeypatch.setenv("HAMISH_VERSION", "v0.1.0")
    # GitHub unreachable (bad URL) -> the USB stick is used instead
    service, store = make_service(base, "file:///nonexistent", usb=[str(usb / "*.tar.gz")])
    await service.check()
    assert store.value("update", "available") == "v0.3.0"
    assert store.value("update", "source") == "USB stick"

    store.update("io", acc=False)            # key off: the Pico must not be flashed
    await service.install()
    assert store.value("update", "status") == "error"
    assert layout.current_version(base) == "v0.1.0"

    store.update("io", acc=True)
    await service.install()
    assert layout.current_version(base) == "v0.3.0"
    assert layout.load_state(base)["firmware_sha"]   # remembered, so it isn't flashed twice
