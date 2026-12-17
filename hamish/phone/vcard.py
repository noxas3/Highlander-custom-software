"""
Reading the phone's contacts and call history.

Phones hand these over through Bluetooth "PBAP" (phone book access) as
vCard text: one BEGIN:VCARD ... END:VCARD block per person or call. We only
need the name, the phone numbers, and for call history the date and whether
the call was missed, received or dialled.
"""

from __future__ import annotations

import re
from datetime import datetime


def _unfold(text: str) -> list[str]:
    """vCard lines can be split onto the next line starting with a space; join them back."""
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        elif raw:
            lines.append(raw)
    return lines


def _name_from_n(value: str) -> str:
    """N:Last;First;Middle;... -> "First Last"."""
    parts = value.split(";")
    return " ".join(p for p in (parts[1] if len(parts) > 1 else "", parts[0]) if p).strip()


def parse(text: str) -> list[dict]:
    """Turn vCard text into a list of {"name", "numbers", "kind", "when"}.

    kind / when are only filled for call history entries (missed / received /
    dialed, and an ISO date-time); contacts have kind "" and when ""."""
    cards: list[dict] = []
    card: dict | None = None
    for line in _unfold(text):
        key, _, value = line.partition(":")
        name, *params = key.split(";")
        name = name.upper()
        if name == "BEGIN" and value.upper() == "VCARD":
            card = {"name": "", "numbers": [], "kind": "", "when": ""}
        elif name == "END" and card is not None:
            if card["numbers"] or card["name"]:
                if not card["name"]:
                    card["name"] = card["numbers"][0] if card["numbers"] else "Unknown"
                cards.append(card)
            card = None
        elif card is None:
            continue
        elif name == "FN" and value.strip():
            card["name"] = value.strip()
        elif name == "N" and not card["name"]:
            card["name"] = _name_from_n(value)
        elif name == "TEL" and value.strip():
            number = re.sub(r"[^0-9+*#]", "", value)
            if number and number not in card["numbers"]:
                card["numbers"].append(number)
        elif name == "X-IRMC-CALL-DATETIME":
            # e.g. X-IRMC-CALL-DATETIME;MISSED:20261216T183000
            kinds = [p.upper() for p in params]
            card["kind"] = next((k.lower() for k in kinds if k in ("MISSED", "RECEIVED", "DIALED")), "")
            try:
                card["when"] = datetime.strptime(value.strip()[:15], "%Y%m%dT%H%M%S").isoformat()
            except ValueError:
                card["when"] = ""
    return cards
