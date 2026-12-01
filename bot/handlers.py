"""Telegram message, command and button handlers."""

from __future__ import annotations

import hashlib
import hmac
import io
import logging
import re
import unicodedata
from datetime import timedelta
from html import escape
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.enums import ChatAction, ParseMode
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message,
                           TelegramObject)

from . import render, timeutil
from .agent import run_turn
from .cleanup import ScopeError, tasks_for_scope, wipe_chat
from .config import Config
from .db import Database, User
from .llm import LLMError, LLMProvider
from .simple_parser import parse_tasks
from . import views
from .transcribe import Transcriber

log = logging.getLogger(__name__)

MAX_VOICE_SECONDS = 10 * 60
MAX_VOICE_BYTES = 20 * 1024 * 1024  # Telegram Bot API download limit


MAX_PASSWORD_FAILURES = 5
LOCKOUT = timedelta(hours=1)


_DASHES = re.compile("[‐-―−﹘﹣－]")
_INVISIBLE = re.compile("[​-‏⁠﻿­]")


def normalize_password(text: str) -> str:
    """Undo what phone keyboards do to typed text: smart dashes, full-width
    characters, invisible joiners, surrounding spaces."""
    text = unicodedata.normalize("NFKC", text)
    text = _DASHES.sub("-", text)
    text = _INVISIBLE.sub("", text)
    return text.strip()


def password_tag(password: str) -> str:
    """Fingerprint stored per unlocked user. Changing ACCESS_PASSWORD changes
    the tag, which signs out everyone who unlocked with the old password."""
    return hashlib.sha256(("telegram-todo-access:" + password).encode()).hexdigest()[:32]


class AccessMiddleware(BaseMiddleware):
    """Who may use the bot:
    - users listed in ALLOWED_USER_IDS, always;
    - anyone who has sent ACCESS_PASSWORD once (asked on first contact).
    With neither configured, the bot only tells people their user id."""

    def __init__(self, cfg: Config, db: Database):
        self.cfg = cfg
        self.db = db
        self.tag = password_tag(cfg.access_password) if cfg.access_password else ""

    async def is_allowed(self, user_id: int) -> bool:
        if user_id in self.cfg.allowed_user_ids:
            return True
        if not self.tag:
            return False
        access = await self.db.get_access(user_id)
        return bool(access and access["auth_tag"] and hmac.compare_digest(access["auth_tag"], self.tag))

    async def __call__(self, handler: Callable[[TelegramObject, dict], Awaitable[Any]],
                       event: TelegramObject, data: dict) -> Any:
        user = getattr(event, "from_user", None)
        if user is None:
            return None
        if await self.is_allowed(user.id):
            if isinstance(event, Message) and event.chat.type == "private":
                await self.db.log_message(event.chat.id, event.message_id)
            return await handler(event, data)
        if isinstance(event, CallbackQuery):
            await event.answer("Send the password first.")
            return None
        if not isinstance(event, Message):
            return None
        if event.chat.type != "private":
            return None  # never take passwords in groups
        if self.tag:
            await self.check_password(event, user.id)
        elif not self.cfg.allowed_user_ids:
            await event.answer(
                "👋 This bot isn't set up yet.\n\n"
                f"Your Telegram user id is <code>{user.id}</code>.\n"
                "Add it to <code>ALLOWED_USER_IDS</code>, or set an <code>ACCESS_PASSWORD</code>, "
                "in the bot's settings and restart it.",
                parse_mode=ParseMode.HTML,
            )
        else:
            await event.answer("This is a private bot. You can host your own copy, it's open source.")
        return None

    async def check_password(self, msg: Message, user_id: int) -> None:
        access = await self.db.get_access(user_id)
        locked_until = access and access["locked_until"]
        if locked_until and timeutil.from_iso_utc(locked_until) > timeutil.utcnow():
            await msg.answer("Too many wrong attempts. Try again later.")
            return

        text = (msg.text or "").strip()
        attempt = normalize_password(text)
        password_ok = bool(attempt) and hmac.compare_digest(
            attempt.encode(), normalize_password(self.cfg.access_password).encode())
        if not password_ok and (access is None or not text or text.startswith("/")):
            # first contact, or a command/voice: ask, don't count it as a wrong try
            if access is None:
                await self.db.touch_access(user_id)
            await msg.answer("🔒 This bot is private. Please send the access password.")
            return

        # The password should not stay in the chat history.
        try:
            await msg.delete()
        except Exception:
            pass

        if password_ok:
            await self.db.grant_access(user_id, self.tag)
            log.info("user %s unlocked the bot with the password", user_id)
            await msg.answer("🔓 Access granted. Send /start to begin.")
            return

        locked = await self.db.record_failure(user_id, MAX_PASSWORD_FAILURES, timeutil.utcnow() + LOCKOUT)
        # never log the attempt itself, only its shape, to help diagnose typos
        log.warning("wrong password from user %s (length %d, expected %d, non-ascii: %s)%s",
                    user_id, len(attempt), len(normalize_password(self.cfg.access_password)),
                    any(ord(ch) > 127 for ch in attempt), " (locked for 1h)" if locked else "")
        await msg.answer("Too many wrong attempts. Try again in an hour." if locked
                         else "❌ Wrong password.")


def setup_router(cfg: Config, db: Database, llm: LLMProvider | None, transcriber: Transcriber | None) -> Router:
    router = Router()
    access = AccessMiddleware(cfg, db)
    router.message.outer_middleware(access)
    router.callback_query.outer_middleware(access)

    async def get_user(msg: Message) -> User:
        return await db.ensure_user(
            msg.from_user.id, msg.chat.id, cfg.default_timezone,  # type: ignore[union-attr]
            cfg.default_digest_time, cfg.default_remind_time,
        )

    # ---- lists ---------------------------------------------------------------

    async def send_view(msg: Message, user: User, scope: str) -> None:
        today = timeutil.local_now(user.timezone).date()
        if scope == "today":
            groups = [await views.group_for(db, user.id, today, today)]
            empty = "🎉 <b>Nothing left for today.</b> Enjoy!"
        elif scope == "tomorrow":
            groups = [await views.group_for(db, user.id, today + timedelta(days=1), today)]
            empty = "🌅 Nothing planned for tomorrow yet."
        elif scope == "week":
            a, b = timeutil.week_bounds(today)
            groups = await views.groups_for_range(db, user.id, a, b, today)
            empty = "🗓 Nothing planned for the next 7 days."
        elif scope == "someday":
            groups = [await views.group_for(db, user.id, None, today)]
            empty = "💭 No tasks without a date."
        else:
            groups = await views.groups_for_range(db, user.id, today, None, today, include_someday=True)
            empty = "✨ Your list is empty. Tell me what you need to do!"
        await msg.answer(
            render.grouped(groups, today, user.timezone, empty),
            parse_mode=ParseMode.HTML, reply_markup=render.done_buttons(groups),
        )

    help_text = (
        "📝 <b>Just tell me what you need to do</b>{voice}.\n"
        "{ai}\n\n"
        "<b>Lists</b>\n"
        "📅 /today · today and overdue\n"
        "🌅 /tomorrow · tomorrow\n"
        "🗓 /week · the next 7 days\n"
        "📋 /all · everything open\n"
        "💭 /someday · no date\n\n"
        "Tasks are numbered per day, so <i>today 2</i> or <i>tomorrow 1</i> points at one task.\n\n"
        "<b>Clean up</b>\n"
        "🗑 /delete today · tomorrow 2 · friday · done · all (also /remove)\n"
        "🧹 /clear … the same, and wipes the chat · /clear chat only wipes it\n\n"
        "<b>More</b>\n"
        "➕ /add · add without AI\n"
        "⚙️ /settings · timezone, morning summary, reminder time\n"
        "🧠 /forget · reset the conversation memory"
    ).format(
        voice=", by text or 🎙 voice" if (transcriber and llm) else "",
        ai=(
            "<i>“call the dentist tomorrow at 3, buy milk, finish the report by Friday”</i>\n"
            "<i>“remind me about those today at 5pm”</i>\n"
            "<i>“what's left for this week?”</i> · <i>“tomorrow's 2 is done”</i>"
            if llm else
            "<i>“buy milk tomorrow at 5pm”</i> · <i>“remind me to call mom friday 18:00”</i>\n"
            "One task per line. (No AI key is set, so only simple English phrases are understood.)"
        ),
    )

    @router.message(CommandStart())
    async def cmd_start(msg: Message) -> None:
        user = await get_user(msg)
        await msg.answer(
            f"👋 <b>Hi {escape(msg.from_user.first_name or 'there')}!</b> I'm your to-do buddy.\n"  # type: ignore[union-attr]
            f"🌍 Timezone: <code>{escape(user.timezone)}</code> (change it in /settings)\n\n" + help_text,
            parse_mode=ParseMode.HTML,
        )

    @router.message(Command("help"))
    async def cmd_help(msg: Message) -> None:
        await msg.answer(help_text, parse_mode=ParseMode.HTML)

    for scope in ("today", "tomorrow", "week", "all", "someday"):
        def make(s: str):
            async def h(msg: Message) -> None:
                await send_view(msg, await get_user(msg), s)
            return h
        router.message.register(make(scope), Command(scope))

    # ---- settings ----------------------------------------------------------

    @router.message(Command("settings"))
    async def cmd_settings(msg: Message) -> None:
        user = await get_user(msg)
        now = timeutil.local_now(user.timezone)
        await msg.answer(
            "<b>Settings</b>\n"
            f"Timezone: <code>{escape(user.timezone)}</code> (local time {now:%H:%M})\n"
            f"Morning summary: <code>{user.digest_time or 'off'}</code>\n"
            f"Default reminder time: <code>{user.remind_time}</code>\n"
            f"AI: {'on' if llm else 'off (no API key)'} · Voice: {'on' if (transcriber and llm) else 'off'}\n\n"
            "Change with:\n"
            "/tz Asia/Dubai\n"
            "/digest 08:00 (or /digest off)\n"
            "/remindtime 09:00",
            parse_mode=ParseMode.HTML,
        )

    @router.message(Command("tz"))
    async def cmd_tz(msg: Message, command: CommandObject) -> None:
        user = await get_user(msg)
        tz = (command.args or "").strip()
        if not tz or not timeutil.is_valid_tz(tz):
            await msg.answer("Send a timezone name, e.g. <code>/tz Europe/Berlin</code> "
                             "(list: en.wikipedia.org/wiki/List_of_tz_database_time_zones)",
                             parse_mode=ParseMode.HTML)
            return
        await db.update_user(user.id, timezone=tz,
                             last_digest_date=timeutil.local_now(tz).date().isoformat())
        await msg.answer(f"Timezone set to {tz}. Local time is {timeutil.local_now(tz):%H:%M}.")

    @router.message(Command("digest"))
    async def cmd_digest(msg: Message, command: CommandObject) -> None:
        user = await get_user(msg)
        arg = (command.args or "").strip().lower()
        if arg in ("off", "none", "no"):
            await db.update_user(user.id, digest_time=None)
            await msg.answer("Morning summary turned off.")
            return
        try:
            t = timeutil.parse_hhmm(arg).strftime("%H:%M")
        except ValueError:
            await msg.answer("Use <code>/digest 08:00</code> or <code>/digest off</code>", parse_mode=ParseMode.HTML)
            return
        await db.update_user(user.id, digest_time=t)
        await msg.answer(f"I'll send you the day's tasks every morning at {t}.")

    @router.message(Command("remindtime"))
    async def cmd_remindtime(msg: Message, command: CommandObject) -> None:
        user = await get_user(msg)
        try:
            t = timeutil.parse_hhmm((command.args or "").strip()).strftime("%H:%M")
        except ValueError:
            await msg.answer("Use <code>/remindtime 09:00</code>", parse_mode=ParseMode.HTML)
            return
        await db.update_user(user.id, remind_time=t)
        await msg.answer(f"Reminders without a time will default to {t}.")

    @router.message(Command("forget"))
    async def cmd_forget(msg: Message) -> None:
        user = await get_user(msg)
        await db.clear_history(user.id)
        await msg.answer("Conversation memory cleared. Your tasks are untouched.")

    # ---- deleting / clearing ------------------------------------------------
    # /delete and /remove delete tasks only. /clear deletes them and also wipes
    # the chat. Both ask for confirmation first.

    pending: dict[int, tuple[list[int], bool]] = {}  # user id -> (task ids, wipe chat)

    def scope_menu(wipe: bool) -> InlineKeyboardMarkup:
        m = "c" if wipe else "d"
        rows = [
            [InlineKeyboardButton(text="Today", callback_data=f"clr:s:{m}:today"),
             InlineKeyboardButton(text="Tomorrow", callback_data=f"clr:s:{m}:tomorrow"),
             InlineKeyboardButton(text="Week", callback_data=f"clr:s:{m}:week")],
            [InlineKeyboardButton(text="Done tasks", callback_data=f"clr:s:{m}:done"),
             InlineKeyboardButton(text="All tasks", callback_data=f"clr:s:{m}:all")],
        ]
        if wipe:
            rows.append([InlineKeyboardButton(text="🧹 Only the chat", callback_data="clr:chat")])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    def plural(n: int) -> str:
        return f"{n} task" + ("" if n == 1 else "s")

    async def ask_delete(msg: Message, user: User, label: str, ids: list[int], wipe: bool) -> None:
        pending[user.id] = (ids, wipe)
        extra = " and clear the chat" if wipe else ""
        tasks = [t for t in [await db.get_task(user.id, i) for i in ids[:15]] if t]
        today = timeutil.local_now(user.timezone).date()
        listing = render.plain_list(tasks, today, user.timezone)
        more = f"\n… and {len(ids) - 15} more" if len(ids) > 15 else ""
        await msg.answer(
            f"🗑 <b>Delete {plural(len(ids))}{extra}?</b>\n\n{listing}{more}\n\n<i>This can't be undone.</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text=f"🗑 Yes, delete {len(ids)}", callback_data="clr:yes"),
                InlineKeyboardButton(text="Cancel", callback_data="clr:no"),
            ]]),
        )

    async def start_delete(msg: Message, user: User, arg: str, wipe: bool) -> None:
        arg = arg.strip().lower()
        cmd = "/clear" if wipe else "/delete"
        if not arg:
            await msg.answer(
                "What should I clear? The tasks are deleted and the chat is wiped." if wipe
                else "Which tasks should I delete? (The chat stays as it is; /clear also wipes it.)",
                reply_markup=scope_menu(wipe))
            return
        if arg in ("chat", "screen", "messages"):
            await wipe_chat(msg.bot, db, msg.chat.id)  # type: ignore[arg-type]
            await msg.answer("🧹 Chat cleared. Your tasks are kept: /today")
            return
        try:
            label, tasks = await tasks_for_scope(db, user.id, user.timezone, arg)
        except ScopeError:
            await msg.answer(
                f"I did not get that. Try <code>{cmd} today</code>, <code>tomorrow</code>, "
                "<code>week</code>, <code>done</code>, <code>all</code>, <code>friday</code>, "
                "<code>2026-12-24</code>, or numbers like <code>2</code> (today) or <code>tomorrow 1 3</code>."
                + (" <code>/clear chat</code> only wipes the screen." if wipe else ""),
                parse_mode=ParseMode.HTML)
            return
        if not tasks:
            await msg.answer(f"There are no {label} to delete.")
            return
        await ask_delete(msg, user, label, [t.id for t in tasks], wipe)

    @router.message(Command("clear"))
    async def cmd_clear(msg: Message, command: CommandObject) -> None:
        await start_delete(msg, await get_user(msg), command.args or "", wipe=True)

    @router.message(Command("delete", "remove"))
    async def cmd_delete(msg: Message, command: CommandObject) -> None:
        await start_delete(msg, await get_user(msg), command.args or "", wipe=False)

    @router.callback_query(F.data.startswith("clr:"))
    async def on_clear_button(cb: CallbackQuery) -> None:
        user = await db.get_user(cb.from_user.id)
        msg = cb.message
        if not user or not isinstance(msg, Message):
            await cb.answer()
            return
        data = cb.data or ""
        if data.startswith("clr:s:"):
            _, _, mode, scope = data.split(":", 3)
            await cb.answer()
            await start_delete(msg, user, scope, wipe=(mode == "c"))
        elif data == "clr:chat":
            await cb.answer()
            await start_delete(msg, user, "chat", wipe=True)
        elif data == "clr:no":
            pending.pop(user.id, None)
            await cb.answer("Cancelled")
            await msg.edit_text("Cancelled, nothing was deleted.")
        elif data == "clr:yes":
            item = pending.pop(user.id, None)
            if not item:
                await cb.answer("This expired, please ask again.", show_alert=True)
                return
            ids, wipe = item
            deleted = 0
            for tid in ids:
                deleted += bool(await db.delete_task(user.id, tid))
            await cb.answer(f"Deleted {deleted}")
            if wipe:
                await db.clear_history(user.id)  # fresh start: old replies mention deleted ids
                await wipe_chat(msg.bot, db, msg.chat.id)  # type: ignore[arg-type]
                await msg.answer(f"🧹 Deleted {plural(deleted)} and cleared the chat. /all")
            else:
                await msg.edit_text(f"🗑 Deleted {plural(deleted)}.")

    # ---- adding tasks ------------------------------------------------------

    async def add_simple(msg: Message, user: User, text: str) -> None:
        now = timeutil.local_now(user.timezone)
        parsed = parse_tasks(text, now)
        if not parsed:
            await msg.answer("I couldn't find a task in that. Try: <i>buy milk tomorrow at 5pm</i>",
                             parse_mode=ParseMode.HTML)
            return
        ids = []
        for p in parsed:
            tid = await db.add_task(user.id, p.title, p.due_date, p.due_time)
            if p.remind_at:
                when = timeutil.parse_local_datetime(p.remind_at.strftime("%Y-%m-%d %H:%M"), user.timezone)
                if when > timeutil.utcnow():
                    await db.add_reminder(user.id, tid, when)
            ids.append(tid)
        tasks = [t for t in [await db.get_task(user.id, i) for i in ids] if t]
        nums = await views.numbers_for(db, user.id, tasks, now.date())
        lines = []
        for t in tasks:
            day, n = nums.get(t.id, ("", 0))
            where = f"  <i>({day} {n})</i>" if n else ""
            lines.append("• " + render.task_line(t, None, now.date(), user.timezone, show_date=True) + where)
        title = "✨ <b>Added</b>" if len(tasks) == 1 else f"✨ <b>Added {len(tasks)} tasks</b>"
        await msg.answer(
            title + "\n\n" + "\n".join(lines),
            parse_mode=ParseMode.HTML,
            reply_markup=render.undo_button(ids[0]) if len(ids) == 1 else None,
        )

    @router.message(Command("add"))
    async def cmd_add(msg: Message, command: CommandObject) -> None:
        user = await get_user(msg)
        if not command.args:
            await msg.answer("Usage: <code>/add buy milk tomorrow at 5pm</code>", parse_mode=ParseMode.HTML)
            return
        await add_simple(msg, user, command.args)

    async def handle_text(msg: Message, user: User, text: str) -> None:
        if llm is None:
            await add_simple(msg, user, text)
            return
        await msg.bot.send_chat_action(msg.chat.id, ChatAction.TYPING)  # type: ignore[union-attr]
        try:
            reply, executor = await run_turn(db, llm, user, text, cfg.history_turns)
        except LLMError as exc:
            await msg.answer(f"⚠️ {exc}\nYou can still use /add, /today and the buttons.")
            return
        except Exception:
            log.exception("agent turn failed")
            await msg.answer("⚠️ Something went wrong. Please try again.")
            return
        for chunk in render.split_message(reply):
            await msg.answer(chunk, parse_mode=None)
        for action in executor.actions:
            if action["type"] == "confirm_delete":
                await ask_delete(msg, user, action["label"], action["ids"], action["wipe"])
            elif action["type"] == "wipe_chat":
                await wipe_chat(msg.bot, db, msg.chat.id)  # type: ignore[arg-type]

    @router.message(F.text & ~F.text.startswith("/"))
    async def on_text(msg: Message) -> None:
        user = await get_user(msg)
        await handle_text(msg, user, msg.text or "")

    @router.message(F.voice | F.audio | F.video_note)
    async def on_voice(msg: Message, bot: Bot) -> None:
        user = await get_user(msg)
        if transcriber is None or llm is None:
            await msg.answer(
                "🎙 Voice messages need an AI key and a speech-to-text key "
                "(OPENAI_API_KEY or TRANSCRIBE_API_KEY). Please type your tasks for now."
            )
            return
        media = msg.voice or msg.audio or msg.video_note
        duration = getattr(media, "duration", 0) or 0
        size = getattr(media, "file_size", 0) or 0
        if duration > MAX_VOICE_SECONDS or size > MAX_VOICE_BYTES:
            await msg.answer("That recording is too long. Please keep voice notes under 10 minutes.")
            return
        await bot.send_chat_action(msg.chat.id, ChatAction.TYPING)

        # The audio only ever lives in this in-memory buffer: it is never
        # written to disk and is released as soon as it's transcribed.
        buf = io.BytesIO()
        try:
            await bot.download(media, destination=buf)  # type: ignore[arg-type]
            filename = "voice.ogg" if msg.voice else ("video.mp4" if msg.video_note else
                                                      (getattr(media, "file_name", None) or "audio.mp3"))
            text = await transcriber.transcribe(buf.getvalue(), filename)
        except LLMError as exc:
            await msg.answer(f"⚠️ {exc}")
            return
        except Exception:
            log.exception("voice download/transcription failed")
            await msg.answer("⚠️ I couldn't process that voice message. Please try again.")
            return
        finally:
            buf.close()
            del buf

        if not text:
            await msg.answer("I couldn't hear anything in that recording.")
            return
        await msg.answer(f"🎙 <i>{escape(text)}</i>", parse_mode=ParseMode.HTML)
        await handle_text(msg, user, text)

    @router.message()
    async def on_other(msg: Message) -> None:
        if msg.text and msg.text.startswith("/"):
            await msg.answer("Unknown command. See /help")
        else:
            await msg.answer("Send me text" + (" or a voice message" if transcriber and llm else "") + ".")

    # ---- buttons -----------------------------------------------------------

    @router.callback_query(F.data.regexp(r"^(done|undo|snz|tmr):\d+$"))
    async def on_button(cb: CallbackQuery) -> None:
        action, raw_id = cb.data.split(":")  # type: ignore[union-attr]
        task_id = int(raw_id)
        user = await db.get_user(cb.from_user.id)
        task = await db.get_task(cb.from_user.id, task_id) if user else None
        if not user or not task:
            await cb.answer("That task no longer exists.")
            return
        tz = user.timezone
        if action == "done":
            await db.complete_task(user.id, task_id)
            await cb.answer(f"🎉 Done: {task.title}"[:190])
            if cb.message:
                await cb.message.answer(f"🎉 Nice! <s>{task.emoji} {escape(task.title)}</s>",
                                        parse_mode=ParseMode.HTML,
                                        reply_markup=render.undo_button(task_id))
        elif action == "undo":
            if task.status == "done":
                await db.reopen_task(user.id, task_id)
                await cb.answer("Reopened")
            else:
                await db.delete_task(user.id, task_id)
                await cb.answer("Removed")
            if cb.message:
                await cb.message.edit_reply_markup(reply_markup=None)
        elif action == "snz":
            when = timeutil.utcnow() + timedelta(hours=1)
            await db.add_reminder(user.id, task_id, when)
            await cb.answer(f"⏰ I'll remind you at {timeutil.fmt_local(when, tz)}")
            if cb.message:
                await cb.message.edit_reply_markup(reply_markup=None)
        elif action == "tmr":
            tomorrow = timeutil.local_now(tz).date() + timedelta(days=1)
            await db.update_task(user.id, task_id, due_date=tomorrow.isoformat())
            await db.clear_reminders(user.id, task_id)
            when = timeutil.next_at(tomorrow, task.due_time or user.remind_time, tz)
            await db.add_reminder(user.id, task_id, when)
            await cb.answer(f"➡️ Moved to tomorrow, reminder {timeutil.fmt_local(when, tz)}")
            if cb.message:
                await cb.message.edit_reply_markup(reply_markup=None)

    return router
