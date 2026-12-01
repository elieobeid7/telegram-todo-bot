"""Picking an emoji for a task when the AI didn't (or isn't configured)."""

from __future__ import annotations

import re

DEFAULT = "📌"

# first match wins; keywords are matched as word prefixes, case-insensitive
_RULES: list[tuple[str, str]] = [
    ("🍔", "burger|fast food|mcdonald"),
    ("🍕", "pizza"),
    ("🍣", "sushi"),
    ("🍽️", "dinner|lunch|breakfast|restaurant|eat|cook|meal|recipe"),
    ("☕", r"coffee|cafe|tea\b"),
    ("🛒", "buy|shop|grocer|supermarket|milk|bread|eggs|order"),
    ("🦷", "dentist|teeth|tooth"),
    ("🩺", "doctor|clinic|hospital|checkup|check-up|appointment"),
    ("💊", "pill|medicine|pharmacy|meds|prescription|vitamin"),
    ("💪", "gym|workout|exercise|train|lift"),
    ("🏃", "run|jog|walk"),
    ("🧘", "yoga|meditat|stretch"),
    ("⚽", "football|soccer|match"),
    ("👥", "meeting|meet|sync|standup|stand-up|catch up|catch-up|interview"),
    ("📞", "call|phone|ring"),
    ("💬", "message|text|whatsapp|reply|chat"),
    ("📧", "email|e-mail|mail|inbox|send"),
    ("💻", "code|deploy|bug|fix|website|server|app|develop|program|review pr"),
    ("📊", "report|presentation|slides|spreadsheet|excel|analysis"),
    ("📝", "write|draft|note|document|essay|blog"),
    ("📚", "read|book|study|learn|course|homework|exam"),
    ("💰", "pay|rent|bill|invoice|bank|tax|salary|transfer|money|budget"),
    ("✈️", "flight|airport|trip|travel|visa|passport|hotel|book a"),
    ("🚗", "car|garage|mechanic|drive|fuel|gas station|parking"),
    ("🧹", "clean|tidy|vacuum|laundry|dishes|wash"),
    ("🗑️", "trash|garbage|bin|recycl"),
    ("🔧", "repair|fix|plumb|install|maintenance"),
    ("🎂", "birthday|bday|anniversary"),
    ("🎁", "gift|present"),
    ("✂️", "haircut|barber|salon|hair"),
    ("🐶", "dog|vet|pet|cat"),
    ("🌱", "plant|garden|water the"),
    ("👶", "kid|baby|school pickup|pick up the kids"),
    ("💐", "flowers|mom|mother|dad|father|family|grandma|grandpa"),
    ("🎮", "game|play"),
    ("🎬", "movie|cinema|film|netflix|watch"),
    ("🎵", "music|concert|guitar|piano|song"),
    ("📦", "package|parcel|delivery|post office|ship"),
    ("🏠", "home|house|apartment|landlord|move out|moving"),
    ("📅", "plan|schedule|calendar|deadline|event"),
]
_COMPILED = [(e, re.compile(r"\b(?:" + kw + r")", re.I)) for e, kw in _RULES]


def guess(title: str) -> str:
    for emoji, rx in _COMPILED:
        if rx.search(title):
            return emoji
    return DEFAULT


def clean(value: str | None) -> str | None:
    """Accept a short emoji from the AI; reject words or long strings."""
    if not value:
        return None
    value = value.strip()
    if not value or len(value) > 8 or any(ch.isalnum() for ch in value):
        return None
    return value
