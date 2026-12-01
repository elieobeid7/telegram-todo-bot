"""Per-day task numbering.

Users see tasks numbered 1, 2, 3 within each day ("today 2", "tomorrow 1").
The number is simply the position in that day's list of open tasks, in display
order, so it is never stored: lists, commands and the AI all compute it here
the same way. Buttons and reminders keep using the permanent internal id.

Today's list also contains overdue open tasks (listed first)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

from . import timeutil
from .db import Database, Task

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
SOMEDAY = "someday"


@dataclass
class Group:
    key: date | None  # None = no date ("someday")
    tasks: list[Task]


def day_name(key: date | None, today: date) -> str:
    """Short name users can type back: today, tomorrow, friday, 2026-12-24, someday."""
    if key is None:
        return SOMEDAY
    if key == today:
        return "today"
    if key == today + timedelta(days=1):
        return "tomorrow"
    if today < key < today + timedelta(days=7):
        return WEEKDAYS[key.weekday()]
    return key.isoformat()


def day_heading(key: date | None, today: date) -> tuple[str, str]:
    """(emoji, label) for a day heading."""
    if key is None:
        return "💭", "Someday"
    if key == today:
        return "📅", f"Today · {key:%a %d %b}"
    if key == today + timedelta(days=1):
        return "🌅", f"Tomorrow · {key:%a %d %b}"
    return "🗓", f"{key:%A} · {key:%d %b}"


def task_day(t: Task, today: date) -> date | None:
    if not t.due_date:
        return None
    d = date.fromisoformat(t.due_date)
    return today if (d < today and t.status == "open") else d


async def group_for(db: Database, user_id: int, key: date | None, today: date) -> Group:
    """Open tasks of one day, in display order."""
    if key is None:
        tasks = await db.list_tasks(user_id, include_undated=True)
    elif key == today:
        tasks = await db.list_tasks(user_id, date_from=today, date_to=today, include_overdue_before=today)
    else:
        tasks = await db.list_tasks(user_id, date_from=key, date_to=key)
    return Group(key, tasks)


async def groups_for_range(db: Database, user_id: int, start: date, end: date | None,
                           today: date, include_someday: bool = False) -> list[Group]:
    """Non-empty day groups from start to end (end None = no limit)."""
    kw = {"date_from": start}
    if end:
        kw["date_to"] = end
    if start <= today:
        kw["include_overdue_before"] = today
    tasks = await db.list_tasks(user_id, **kw)
    by_day: dict[date, list[Task]] = {}
    for t in tasks:
        by_day.setdefault(task_day(t, today), []).append(t)  # type: ignore[arg-type]
    groups = [Group(k, by_day[k]) for k in sorted(by_day)]
    if include_someday:
        g = await group_for(db, user_id, None, today)
        if g.tasks:
            groups.append(g)
    return groups


async def numbers_for(db: Database, user_id: int, tasks: list[Task], today: date) -> dict[int, tuple[str, int]]:
    """Map task id -> (day name, number) for open tasks; done tasks get no number."""
    out: dict[int, tuple[str, int]] = {}
    keys = {task_day(t, today) for t in tasks if t.status == "open"}
    for key in keys:
        g = await group_for(db, user_id, key, today)
        for n, t in enumerate(g.tasks, 1):
            out[t.id] = (day_name(key, today), n)
    return out


def parse_day(word: str, today: date) -> date | None | str:
    """'today', 'tomorrow', a weekday, 'someday' or YYYY-MM-DD -> date / None (someday).
    Returns the string 'invalid' if not understood."""
    w = word.strip().lower()
    if w in ("today", "tod"):
        return today
    if w in ("tomorrow", "tmrw", "tom"):
        return today + timedelta(days=1)
    if w in (SOMEDAY, "undated", "nodate", "later"):
        return None
    for i, name in enumerate(WEEKDAYS):
        if w == name or (len(w) == 3 and name.startswith(w)):
            return today + timedelta(days=(i - today.weekday()) % 7)
    try:
        return timeutil.parse_date(w)
    except ValueError:
        return "invalid"


_REF = re.compile(r"^(?:([a-z]+|\d{4}-\d{2}-\d{2})\s*[:#]?\s+)?#?(\d+(?:\s*[, ]\s*#?\d+)*)$")


async def resolve_refs(db: Database, user_id: int, text: str, today: date) -> tuple[str, list[Task]] | None:
    """Parse '2', '2 3', 'tomorrow 2', 'friday 1,3' into tasks. None if the text
    isn't a number reference. Unknown numbers are ignored."""
    m = _REF.match(text.strip().lower())
    if not m:
        return None
    key = today
    if m.group(1):
        parsed = parse_day(m.group(1), today)
        if parsed == "invalid":
            return None
        key = parsed  # type: ignore[assignment]
    nums = [int(x) for x in re.findall(r"\d+", m.group(2))]
    g = await group_for(db, user_id, key, today)
    picked = [g.tasks[n - 1] for n in dict.fromkeys(nums) if 1 <= n <= len(g.tasks)]
    label = f"{day_name(key, today)} {', '.join(str(n) for n in nums)}"
    return label, picked
