"""Background loop: sends due reminders and the morning summary."""

from __future__ import annotations

import asyncio
import logging
from html import escape

from aiogram import Bot
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramForbiddenError

from . import render, timeutil
from .db import Database

log = logging.getLogger(__name__)

TICK_SECONDS = 20


async def send_due_reminders(bot: Bot, db: Database) -> int:
    sent = 0
    for r in await db.due_reminders(timeutil.utcnow()):
        if r["status"] != "open":
            await db.mark_reminder_sent(r["reminder_id"])
            continue
        try:
            await bot.send_message(
                r["chat_id"], f"⏰ <b>Reminder</b>\n<code>#{r['task_id']}</code> {escape(r['title'])}",
                parse_mode=ParseMode.HTML, reply_markup=render.reminder_buttons(r["task_id"]),
            )
            sent += 1
        except TelegramForbiddenError:
            log.warning("user %s blocked the bot, dropping reminder", r["user_id"])
        except Exception:
            log.exception("failed to send reminder %s, will retry", r["reminder_id"])
            continue
        await db.mark_reminder_sent(r["reminder_id"])
    return sent


async def send_digests(bot: Bot, db: Database) -> int:
    sent = 0
    for user in await db.all_users():
        if not user.digest_time:
            continue
        now = timeutil.local_now(user.timezone)
        today = now.date()
        if user.last_digest_date == today.isoformat():
            continue
        if now.strftime("%H:%M") < user.digest_time:
            continue
        # mark first so a send error can't cause a burst of repeats
        await db.update_user(user.id, last_digest_date=today.isoformat())
        tasks = await db.list_tasks(user.id, date_from=today, date_to=today, include_overdue_before=today)
        if not tasks:
            continue
        text = render.task_list(f"Good morning! Today, {now:%a %d %b}", tasks, today, user.timezone, "")
        try:
            await bot.send_message(user.chat_id, text, parse_mode=ParseMode.HTML,
                                   reply_markup=render.done_buttons(tasks))
            sent += 1
        except Exception:
            log.exception("failed to send digest to %s", user.id)
    return sent


async def run_scheduler(bot: Bot, db: Database, stop: asyncio.Event) -> None:
    log.info("scheduler started")
    while not stop.is_set():
        try:
            await send_due_reminders(bot, db)
            await send_digests(bot, db)
            await db.prune_chat_log()
        except Exception:
            log.exception("scheduler tick failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=TICK_SECONDS)
        except asyncio.TimeoutError:
            pass
