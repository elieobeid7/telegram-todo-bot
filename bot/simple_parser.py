"""Rule-based task parsing, used when no AI key is configured.

Understands English phrases such as:
    buy milk tomorrow at 5pm
    call mom friday 18:30, pay rent on 2026-12-05
    remind me to send the invoice today at 15:00
One task per line; also splits on ';' and ', and '."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_WD_SHORT = {d[:3]: i for i, d in enumerate(WEEKDAYS)}

_TIME = re.compile(
    r"\b(?:at\s+|@\s*)?(?P<h>[01]?\d|2[0-3])(?::(?P<m>[0-5]\d))?\s*(?P<ampm>am|pm)?\b",
    re.I,
)
_ISO_DATE = re.compile(r"\b(?:on\s+)?(\d{4}-\d{2}-\d{2})\b")
_DAY_WORD = re.compile(
    r"\b(?:on\s+|next\s+|this\s+)?(today|tonight|tomorrow|tmrw|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    re.I,
)
_IN_DELTA = re.compile(r"\bin\s+(\d+)\s*(min(?:ute)?s?|h(?:ours?|rs?)?|days?)\b", re.I)
_REMIND = re.compile(r"^\s*(?:please\s+)?remind\s+me\s+(?:to\s+|about\s+)?", re.I)
_SPLIT = re.compile(r"\n|;|,\s*and\s+|\s+and\s+then\s+")


@dataclass
class ParsedTask:
    title: str
    due_date: str | None = None
    due_time: str | None = None
    remind_at: datetime | None = None  # naive local datetime


def _weekday_date(word: str, today: date) -> date:
    idx = _WD_SHORT[word[:3].lower()]
    delta = (idx - today.weekday()) % 7
    return today + timedelta(days=delta or 7)


def _clean(title: str) -> str:
    title = re.sub(r"\s{2,}", " ", title)
    title = re.sub(r"^\s*(?:to|i need to|i have to|need to|todo:?)\s+", "", title, flags=re.I)
    title = title.strip(" ,.-:;")
    return title[:1].upper() + title[1:] if title else title


def parse_line(text: str, now: datetime) -> ParsedTask | None:
    """`now` is the user's local time (naive or aware - only the wall clock is used)."""
    today = now.date()
    s = text.strip()
    if not s:
        return None
    wants_reminder = bool(_REMIND.match(s))
    s = _REMIND.sub("", s)

    due_d: date | None = None
    due_t: time | None = None

    m = _IN_DELTA.search(s)
    if m:
        n, unit = int(m.group(1)), m.group(2).lower()
        delta = timedelta(days=n) if unit.startswith("d") else (
            timedelta(hours=n) if unit.startswith("h") else timedelta(minutes=n))
        target = now.replace(tzinfo=None) + delta
        due_d = target.date()
        if not unit.startswith("d"):
            due_t = target.time().replace(second=0, microsecond=0)
        s = s[: m.start()] + s[m.end():]

    m = _ISO_DATE.search(s)
    if m and due_d is None:
        try:
            due_d = date.fromisoformat(m.group(1))
            s = s[: m.start()] + s[m.end():]
        except ValueError:
            pass

    m = _DAY_WORD.search(s)
    if m and due_d is None:
        w = m.group(1).lower()
        if w in ("today", "tonight"):
            due_d = today
            if w == "tonight" and due_t is None:
                due_t = time(20, 0)
        elif w in ("tomorrow", "tmrw"):
            due_d = today + timedelta(days=1)
        else:
            due_d = _weekday_date(w, today)
        s = s[: m.start()] + s[m.end():]

    if due_t is None:
        for m in _TIME.finditer(s):
            has_marker = m.group("m") or m.group("ampm") or m.group(0).lower().lstrip().startswith(("at", "@"))
            if not has_marker:
                continue  # a bare number like "buy 2 apples" is not a time
            h = int(m.group("h"))
            mi = int(m.group("m") or 0)
            ampm = (m.group("ampm") or "").lower()
            if ampm == "pm" and h < 12:
                h += 12
            elif ampm == "am" and h == 12:
                h = 0
            due_t = time(h, mi)
            s = s[: m.start()] + s[m.end():]
            break

    if due_t is not None and due_d is None:
        due_d = today if due_t > now.time() else today + timedelta(days=1)

    title = _clean(s)
    if not title:
        return None

    remind_at = None
    if wants_reminder and due_d is not None:
        remind_at = datetime.combine(due_d, due_t or time(9, 0))

    return ParsedTask(
        title=title,
        due_date=due_d.isoformat() if due_d else None,
        due_time=due_t.strftime("%H:%M") if due_t else None,
        remind_at=remind_at,
    )


def parse_tasks(text: str, now: datetime) -> list[ParsedTask]:
    tasks = []
    for part in _SPLIT.split(text):
        part = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", part)  # list bullets
        t = parse_line(part, now)
        if t:
            tasks.append(t)
    return tasks
