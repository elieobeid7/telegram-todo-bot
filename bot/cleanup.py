"""/clear support: remembering which messages are on screen, wiping them, and
working out which tasks a /clear argument refers to."""

from __future__ import annotations

import logging
import re
from datetime import date, timedelta

from aiogram import Bot
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.types import Message

from . import timeutil
from .db import Database, Task

log = logging.getLogger(__name__)

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


class TrackSentMessages(BaseRequestMiddleware):
    """Logs the id of every message the bot sends, so /clear can delete it later."""

    def __init__(self, db: Database):
        self.db = db

    async def __call__(self, make_request, bot, method):
        response = await make_request(bot, method)
        # aiogram passes the parsed result itself (e.g. a Message) up the chain
        result = response if isinstance(response, Message) else getattr(response, "result", None)
        if isinstance(result, Message) and result.chat.type == "private":
            try:
                await self.db.log_message(result.chat.id, result.message_id)
            except Exception:
                log.debug("could not log sent message", exc_info=True)
        return response


async def wipe_chat(bot: Bot, db: Database, chat_id: int) -> int:
    """Delete every logged message (from the bot and the user) in the chat."""
    ids = await db.pop_chat_messages(chat_id)
    deleted = 0
    for i in range(0, len(ids), 100):  # Telegram's batch limit
        batch = ids[i:i + 100]
        try:
            await bot.delete_messages(chat_id, batch)
            deleted += len(batch)
        except Exception:
            # e.g. some messages already gone or too old: fall back to one by one
            for mid in batch:
                try:
                    await bot.delete_message(chat_id, mid)
                    deleted += 1
                except Exception:
                    pass
    return deleted


class ScopeError(ValueError):
    pass


async def tasks_for_scope(db: Database, user_id: int, tz: str, arg: str) -> tuple[str, list[Task]]:
    """Turn a /clear argument into (label, tasks). Raises ScopeError if unclear."""
    arg = arg.strip().lower()
    today = timeutil.local_now(tz).date()

    ids = [int(x) for x in re.findall(r"#?(\d+)\b", arg)] if re.fullmatch(r"[#\d,\s]+", arg) else []
    if ids:
        tasks = [t for t in [await db.get_task(user_id, i) for i in dict.fromkeys(ids)] if t]
        return "those tasks", tasks

    def day(d: date, label: str):
        return label, db.list_tasks(user_id, date_from=d, date_to=d, status=None)

    if arg == "today":
        tasks = await db.list_tasks(user_id, date_from=today, date_to=today,
                                    include_overdue_before=today, status=None)
        return "today's and overdue tasks", tasks
    if arg == "tomorrow":
        label, q = day(today + timedelta(days=1), "tomorrow's tasks")
        return label, await q
    if arg in ("week", "this week"):
        a, b = timeutil.week_bounds(today)
        return "the next 7 days", await db.list_tasks(user_id, date_from=a, date_to=b,
                                                      include_overdue_before=today, status=None)
    if arg == "overdue":
        return "overdue tasks", await db.list_tasks(user_id, include_overdue_before=today)
    if arg in ("done", "completed", "finished"):
        return "completed tasks", await db.list_tasks(user_id, status="done")
    if arg in ("someday", "undated", "nodate"):
        return "tasks without a date", await db.list_tasks(user_id, include_undated=True, status=None)
    if arg == "all":
        return "all tasks", await db.list_tasks(user_id, status=None, limit=100000)
    if arg in WEEKDAYS or arg[:3] in [w[:3] for w in WEEKDAYS] and len(arg) == 3:
        idx = [w[:3] for w in WEEKDAYS].index(arg[:3])
        d = today + timedelta(days=(idx - today.weekday()) % 7)
        label, q = day(d, f"tasks on {d:%A %d %b}")
        return label, await q
    try:
        d = timeutil.parse_date(arg)
    except ValueError:
        raise ScopeError(arg) from None
    label, q = day(d, f"tasks on {d:%a %d %b %Y}")
    return label, await q
