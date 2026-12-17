"""Tests for hands-free calling: the vCard reader and calls through the simulator."""

import asyncio

from hamish.phone import vcard
from hamish.phone.service import PhoneService, SimPhone, clean_number
from hamish.state import StateStore


def test_vcard_contacts_and_call_history():
    people = vcard.parse(SimPhone.CONTACTS)
    assert [p["name"] for p in people] == ["Mom", "Auto Shop", "Sam Rivera"]   # N: used when there's no FN
    assert people[2]["numbers"] == ["+13125550123", "3125550777"]
    calls = vcard.parse(SimPhone.HISTORY)
    assert calls[0]["kind"] == "missed" and calls[0]["when"] == "2026-12-16T17:30:00"


def test_numbers_are_cleaned():
    assert clean_number("+1 (312) 555-0142") == "+13125550142"


async def test_incoming_call_answer_and_hang_up():
    store = StateStore()
    store.update("bluetooth", device="Test phone")
    phone = PhoneService(store, SimPhone(store))
    task = asyncio.create_task(phone.run())
    await asyncio.sleep(0.8)                       # connects, then syncs contacts
    assert store.value("phone", "connected") is True
    assert len(store.value("phone", "contacts")) == 3
    phone.backend.ring()                           # Mom calls
    await asyncio.sleep(0.6)
    call = store.value("phone", "calls")[0]
    assert call["state"] == "incoming" and call["name"] == "Mom"   # name looked up from contacts
    await phone.answer()
    await asyncio.sleep(0.6)
    assert store.value("phone", "calls")[0]["since"] is not None   # call timer running
    await phone.keypad("1")
    assert phone.backend.tones_sent == "1"
    await phone.hangup()
    await asyncio.sleep(0.6)
    assert store.value("phone", "calls") == []
    assert store.value("phone", "recents")[0]["kind"] == "received"
    task.cancel()


async def test_dial_and_missed_call():
    store = StateStore()
    store.update("bluetooth", device="Test phone")
    phone = PhoneService(store, SimPhone(store))
    task = asyncio.create_task(phone.run())
    await asyncio.sleep(0.6)
    await phone.dial("abc")                         # not a number
    assert "can't be dialled" in store.value("phone", "message")
    await phone.dial("312-555-0199")
    await asyncio.sleep(3.8)                        # dialing -> ringing -> answered
    assert store.value("phone", "calls")[0]["state"] == "active"
    await phone.hangup()
    phone.backend.ring("+15550001111")              # a stranger rings, nobody answers
    await asyncio.sleep(0.6)
    await phone.hangup()                            # declined
    await asyncio.sleep(0.6)
    kinds = [r["kind"] for r in store.value("phone", "recents")[:2]]
    assert kinds == ["missed", "dialed"]
    task.cancel()
