"""CarPlay: LIVI must stay at 8.3.0 (the last version for the stock dongle)."""

from hamish.carplay.livi import CarPlayManager
from hamish.config import CarPlayConfig
from hamish.state import StateStore


def manager(tmp_path, text):
    if text is not None:
        (tmp_path / "VERSION").write_text(text)
    config = CarPlayConfig(version_file=str(tmp_path / "VERSION"))
    store = StateStore()
    CarPlayManager(config, store)
    return store


def test_locked_version_is_fine(tmp_path):
    store = manager(tmp_path, "8.3.0\n")
    assert store.value("carplay", "version") == "8.3.0" and store.value("carplay", "version_ok")


def test_newer_livi_is_flagged(tmp_path):
    store = manager(tmp_path, "10.8.0")
    assert store.value("carplay", "version_ok") is False


def test_unknown_install_is_flagged(tmp_path):
    store = manager(tmp_path, None)
    assert store.value("carplay", "version") is None and not store.value("carplay", "version_ok")
