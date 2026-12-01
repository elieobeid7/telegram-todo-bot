"""Turning tasks into Telegram messages and buttons."""

from __future__ import annotations

from datetime import date, timedelta
from html import escape

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from . import timeutil
from .db import Task

MAX_MSG = 4000
MAX_BUTTONS = 30


def _day_label(d: str | None, today: date) -> str:
    if not d:
        return ""
    day = date.fromisoformat(d)
    if day == today:
        return "today"
    if day == today + timedelta(days=1):
        return "tomorrow"
    if day < today:
        return f"overdue, {day:%a %d %b}"
    if day < today + timedelta(days=7):
        return day.strftime("%a")
    return day.strftime("%a %d %b")


def task_line(t: Task, today: date, tz: str, show_day: bool = True) -> str:
    parts = []
    if show_day and t.due_date:
        parts.append(_day_label(t.due_date, today))
    if t.due_time:
        parts.append(t.due_time)
    meta = f" <i>({escape(', '.join(parts))})</i>" if parts else ""
    prio = "❗ " if t.priority == 1 else ""
    bell = " 🔔" + ",".join(
        timeutil.from_iso_utc(r).astimezone(timeutil.ZoneInfo(tz)).strftime("%H:%M") for r in t.reminders[:2]
    ) if t.reminders else ""
    mark = "✔️ <s>" if t.status == "done" else "• "
    end = "</s>" if t.status == "done" else ""
    return f"{mark}{prio}<code>#{t.id}</code> {escape(t.title)}{end}{meta}{bell}"


def task_list(title: str, tasks: list[Task], today: date, tz: str, empty: str, show_day: bool = True) -> str:
    if not tasks:
        return f"<b>{escape(title)}</b>\n{escape(empty)}"
    lines = [f"<b>{escape(title)}</b> ({len(tasks)})"]
    for t in tasks:
        line = task_line(t, today, tz, show_day)
        if sum(len(x) + 1 for x in lines) + len(line) > MAX_MSG - 40:
            lines.append(f"… and {len(tasks) - len(lines) + 1} more")
            break
        lines.append(line)
    return "\n".join(lines)


def done_buttons(tasks: list[Task]) -> InlineKeyboardMarkup | None:
    open_tasks = [t for t in tasks if t.status == "open"][:MAX_BUTTONS]
    if not open_tasks:
        return None
    rows, row = [], []
    for t in open_tasks:
        label = t.title if len(t.title) <= 18 else t.title[:17] + "…"
        row.append(InlineKeyboardButton(text=f"✅ {label}", callback_data=f"done:{t.id}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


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
