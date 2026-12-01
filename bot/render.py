"""Turning tasks into Telegram messages and buttons."""

from __future__ import annotations

from datetime import date
from html import escape
from zoneinfo import ZoneInfo

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from . import timeutil
from .db import Task
from .views import Group, day_heading

MAX_MSG = 4000
MAX_BUTTONS = 30


def _short(title: str, n: int) -> str:
    return title if len(title) <= n else title[: n - 1] + "…"


def task_line(t: Task, number: int | None, today: date, tz: str, show_date: bool = False) -> str:
    """One task: '1. 🍔 Buy burgers  🕒 13:00  🔔 12:30'."""
    head = f"<b>{number}.</b> " if number else ""
    title = escape(t.title)
    if t.status == "done":
        return f"{head}✅ <s>{title}</s>"
    bits = []
    if t.due_date:
        d = date.fromisoformat(t.due_date)
        if d < today:
            bits.append(f"⚠️ <i>since {d:%a %d %b}</i>")
        elif show_date:
            bits.append(f"<i>{d:%a %d %b}</i>")
    if t.due_time:
        bits.append(f"🕒 {t.due_time}")
    if t.reminders:
        when = timeutil.from_iso_utc(t.reminders[0]).astimezone(ZoneInfo(tz))
        same_day = t.due_date == when.date().isoformat() or (not t.due_date and when.date() == today)
        bits.append(f"🔔 {when:%H:%M}" if same_day else f"🔔 {when:%a %H:%M}")
    fire = " 🔥" if t.priority == 1 else ""
    tail = ("  " + "  ".join(bits)) if bits else ""
    return f"{head}{t.emoji} {title}{fire}{tail}"


def grouped(groups: list[Group], today: date, tz: str, empty: str, title: str | None = None) -> str:
    """Tasks under day headings, numbered from 1 within each day."""
    total = sum(len(g.tasks) for g in groups)
    if not total:
        return f"<b>{escape(title)}</b>\n\n{empty}" if title else empty
    lines: list[str] = []
    if title:
        lines += [f"<b>{escape(title)}</b>", ""]
    for g in groups:
        if not g.tasks:
            continue
        icon, label = day_heading(g.key, today)
        lines.append(f"{icon} <b>{escape(label)}</b>")
        for n, t in enumerate(g.tasks, 1):
            line = task_line(t, n, today, tz)
            if sum(len(x) + 1 for x in lines) + len(line) > MAX_MSG - 60:
                lines.append("… and more. Use /today, /tomorrow or /week for shorter lists.")
                return "\n".join(lines)
            lines.append(line)
        lines.append("")
    count = f"{total} task" + ("" if total == 1 else "s")
    lines.append(f"<i>{count} · tap a button when it's done</i>")
    return "\n".join(lines)


def plain_list(tasks: list[Task], today: date, tz: str) -> str:
    """Unnumbered lines, e.g. in confirmations."""
    return "\n".join("• " + task_line(t, None, today, tz, show_date=True) for t in tasks)


def done_buttons(groups_or_tasks) -> InlineKeyboardMarkup | None:
    tasks = [t for g in groups_or_tasks for t in g.tasks] if groups_or_tasks and isinstance(groups_or_tasks[0], Group) \
        else list(groups_or_tasks or [])
    open_tasks = [t for t in tasks if t.status == "open"][:MAX_BUTTONS]
    if not open_tasks:
        return None
    rows, row = [], []
    for t in open_tasks:
        row.append(InlineKeyboardButton(text=f"✅ {t.emoji} {_short(t.title, 16)}", callback_data=f"done:{t.id}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def reminder_text(emoji: str, title: str, due_date: str | None, due_time: str | None, today: date) -> str:
    when = ""
    if due_date:
        d = date.fromisoformat(due_date)
        day = "today" if d == today else ("overdue" if d < today else f"{d:%a %d %b}")
        when = f"\n📅 {day}" + (f" · 🕒 {due_time}" if due_time else "")
    elif due_time:
        when = f"\n🕒 {due_time}"
    return f"⏰ <b>Reminder</b>\n\n{emoji} <b>{escape(title)}</b>{when}"


def reminder_buttons(task_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Done", callback_data=f"done:{task_id}"),
        InlineKeyboardButton(text="⏰ +1h", callback_data=f"snz:{task_id}"),
        InlineKeyboardButton(text="➡️ Tomorrow", callback_data=f"tmr:{task_id}"),
    ]])


def undo_button(task_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="↩️ Undo", callback_data=f"undo:{task_id}"),
    ]])


def split_message(text: str, limit: int = MAX_MSG) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if len(cur) + len(line) + 1 > limit:
            chunks.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        chunks.append(cur)
    return chunks
