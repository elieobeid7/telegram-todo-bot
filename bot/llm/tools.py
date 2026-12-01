"""Tools the language model can call, and the code that runs them.

Schemas are written once in a provider-neutral form and converted for
Anthropic / OpenAI in the provider modules."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from .. import timeutil
from ..db import Database, User
from ..emoji import clean as emoji_clean
from ..views import numbers_for

_PRIORITY = {"high": 1, "normal": 2, "low": 3}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "add_tasks",
        "description": (
            "Create one or more tasks. Split a message that mentions several things to do "
            "into separate tasks. Dates and times are in the user's local timezone."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "tasks": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string", "description": "Short imperative title, e.g. 'Call the dentist'"},
                            "emoji": {"type": "string", "description": "One emoji that fits the task, e.g. 🍔 burger, 👥 meeting, 🦷 dentist, 💪 gym, 🛒 shopping, 📞 call"},
                            "due_date": {"type": "string", "description": "YYYY-MM-DD, omit if no day was given"},
                            "due_time": {"type": "string", "description": "HH:MM 24h, only if a time was given"},
                            "priority": {"type": "string", "enum": ["high", "normal", "low"]},
                            "notes": {"type": "string"},
                            "remind_at": {"type": "string", "description": "YYYY-MM-DD HH:MM, only if the user asked to be reminded"},
                        },
                        "required": ["title"],
                    },
                }
            },
            "required": ["tasks"],
        },
    },
    {
        "name": "list_tasks",
        "description": (
            "List tasks. Use scope for common views, or date_from/date_to (YYYY-MM-DD) for a custom range. "
            "'today' also includes overdue open tasks. Each task has an internal 'id' (use it in tool calls, "
            "never show it) and the 'day' + 'number' the user sees, e.g. day 'tomorrow', number 2."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "enum": ["today", "tomorrow", "week", "overdue", "someday", "all", "range"]},
                "date_from": {"type": "string"},
                "date_to": {"type": "string"},
                "include_done": {"type": "boolean", "description": "Also return completed tasks"},
            },
            "required": ["scope"],
        },
    },
    {
        "name": "update_task",
        "description": "Change a task's title, notes, due date/time or priority. Pass null to clear due_date or due_time.",
        "parameters": {
            "type": "object",
            "properties": {
                "task_id": {"type": "integer"},
                "title": {"type": "string"},
                "emoji": {"type": "string"},
                "notes": {"type": "string"},
                "due_date": {"type": ["string", "null"]},
                "due_time": {"type": ["string", "null"]},
                "priority": {"type": "string", "enum": ["high", "normal", "low"]},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "complete_tasks",
        "description": "Mark tasks as done.",
        "parameters": {
            "type": "object",
            "properties": {"task_ids": {"type": "array", "items": {"type": "integer"}}},
            "required": ["task_ids"],
        },
    },
    {
        "name": "reopen_tasks",
        "description": "Mark done tasks as open again.",
        "parameters": {
            "type": "object",
            "properties": {"task_ids": {"type": "array", "items": {"type": "integer"}}},
            "required": ["task_ids"],
        },
    },
    {
        "name": "delete_tasks",
        "description": "Delete tasks permanently. Only when the user clearly asks to delete/remove them.",
        "parameters": {
            "type": "object",
            "properties": {"task_ids": {"type": "array", "items": {"type": "integer"}}},
            "required": ["task_ids"],
        },
    },
    {
        "name": "set_reminders",
        "description": (
            "Schedule reminder messages for existing tasks. remind_at is local 'YYYY-MM-DD HH:MM' "
            "and must be in the future. Set replace=true to drop the task's other pending reminders."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "reminders": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "task_id": {"type": "integer"},
                            "remind_at": {"type": "string"},
                            "replace": {"type": "boolean"},
                        },
                        "required": ["task_id", "remind_at"],
                    },
                }
            },
            "required": ["reminders"],
        },
    },
    {
        "name": "clear_tasks",
        "description": (
            "Delete a whole group of tasks. Use wipe_chat=false when the user says delete or remove "
            "(e.g. 'delete tomorrow tasks'), and wipe_chat=true when they say clear (e.g. 'clear today', "
            "'clear everything'), which also wipes the chat. The user gets Yes/Cancel buttons; nothing "
            "is deleted until they tap Yes, so tell them to confirm. scope is one of: today, tomorrow, "
            "week, overdue, done, someday, all, a weekday name, a date YYYY-MM-DD, or task ids like '12 13'."
        ),
        "parameters": {
            "type": "object",
            "properties": {"scope": {"type": "string"}, "wipe_chat": {"type": "boolean"}},
            "required": ["scope"],
        },
    },
    {
        "name": "clear_screen",
        "description": "Delete the recent messages from the chat screen (tasks are kept). For 'clear the chat/screen'.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "update_settings",
        "description": (
            "Change the user's settings: timezone (IANA name like 'Europe/Paris'), digest_time (HH:MM for "
            "the morning summary, or 'off'), remind_time (HH:MM default reminder time)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "timezone": {"type": "string"},
                "digest_time": {"type": "string"},
                "remind_time": {"type": "string"},
            },
        },
    },
    {
        "name": "cancel_reminders",
        "description": "Cancel all pending reminders for the given tasks.",
        "parameters": {
            "type": "object",
            "properties": {"task_ids": {"type": "array", "items": {"type": "integer"}}},
            "required": ["task_ids"],
        },
    },
]


class ToolError(Exception):
    pass


def _check_date(value: str | None, field: str) -> str | None:
    if value in (None, ""):
        return None
    try:
        return timeutil.parse_date(value).isoformat()
    except ValueError as exc:
        raise ToolError(f"{field} must be YYYY-MM-DD, got {value!r}") from exc


def _check_time(value: str | None, field: str) -> str | None:
    if value in (None, ""):
        return None
    try:
        return timeutil.parse_hhmm(value).strftime("%H:%M")
    except ValueError as exc:
        raise ToolError(f"{field} must be HH:MM, got {value!r}") from exc


def _ids(args: dict) -> list[int]:
    ids = args.get("task_ids")
    if not isinstance(ids, list) or not all(isinstance(i, int) for i in ids):
        raise ToolError("task_ids must be a list of integers")
    return ids


class ToolExecutor:
    """Runs tool calls for one user. Records which task ids were touched so the
    conversation history can refer back to them ("remind me about those")."""

    def __init__(self, db: Database, user: User):
        self.db = db
        self.user = user
        self.touched: list[int] = []
        self.changed = False
        # side effects the Telegram layer carries out after the reply is sent
        self.actions: list[dict] = []

    async def _describe(self, tasks) -> list[dict]:
        today = timeutil.local_now(self.user.timezone).date()
        nums = await numbers_for(self.db, self.user.id, tasks, today)
        out = []
        for task in tasks:
            d = task.as_dict(self.user.timezone)
            if task.id in nums:
                d["day"], d["number"] = nums[task.id]
            out.append(d)
        return out

    def _touch(self, *ids: int) -> None:
        for i in ids:
            if i not in self.touched:
                self.touched.append(i)

    async def run(self, name: str, args: dict) -> tuple[str, bool]:
        """Returns (result_json, is_error)."""
        handler = getattr(self, f"_t_{name}", None)
        if handler is None:
            return json.dumps({"error": f"unknown tool {name}"}), True
        if not isinstance(args, dict):
            return json.dumps({"error": "arguments must be an object"}), True
        try:
            result = await handler(args)
            return json.dumps(result, ensure_ascii=False), False
        except ToolError as exc:
            return json.dumps({"error": str(exc)}), True

    def _future_utc(self, local: str):
        try:
            when = timeutil.parse_local_datetime(local, self.user.timezone)
        except ValueError as exc:
            raise ToolError(f"remind_at must be 'YYYY-MM-DD HH:MM', got {local!r}") from exc
        if when <= timeutil.utcnow() - timedelta(minutes=1):
            raise ToolError(f"remind_at {local} is in the past (now is "
                            f"{timeutil.local_now(self.user.timezone):%Y-%m-%d %H:%M})")
        return when

    async def _t_add_tasks(self, args: dict) -> dict:
        items = args.get("tasks")
        if not isinstance(items, list) or not items:
            raise ToolError("tasks must be a non-empty list")
        # validate everything first so a bad item doesn't leave a half-done batch
        prepared = []
        for i, t in enumerate(items):
            if not isinstance(t, dict) or not str(t.get("title", "")).strip():
                raise ToolError(f"tasks[{i}] needs a title")
            prepared.append({
                "title": str(t["title"]).strip()[:300],
                "emoji": emoji_clean(t.get("emoji")),
                "due_date": _check_date(t.get("due_date"), f"tasks[{i}].due_date"),
                "due_time": _check_time(t.get("due_time"), f"tasks[{i}].due_time"),
                "priority": _PRIORITY.get(t.get("priority") or "normal", 2),
                "notes": (str(t["notes"]).strip() or None) if t.get("notes") else None,
                "remind_at": self._future_utc(t["remind_at"]) if t.get("remind_at") else None,
            })
        created = []
        for p in prepared:
            remind_at = p.pop("remind_at")
            tid = await self.db.add_task(self.user.id, **p)
            if remind_at:
                await self.db.add_reminder(self.user.id, tid, remind_at)
            self._touch(tid)
            created.append(await self.db.get_task(self.user.id, tid))
        self.changed = True
        return {"created": await self._describe(created)}

    async def _t_list_tasks(self, args: dict) -> dict:
        scope = args.get("scope", "today")
        today = timeutil.local_now(self.user.timezone).date()
        status = None if args.get("include_done") else "open"
        kw: dict = {"status": status}
        if scope == "today":
            kw.update(date_from=today, date_to=today, include_overdue_before=today)
        elif scope == "tomorrow":
            d = today + timedelta(days=1)
            kw.update(date_from=d, date_to=d)
        elif scope == "week":
            a, b = timeutil.week_bounds(today)
            kw.update(date_from=a, date_to=b, include_overdue_before=today)
        elif scope == "overdue":
            kw.update(include_overdue_before=today)
        elif scope == "someday":
            kw.update(include_undated=True)
        elif scope == "range":
            a = _check_date(args.get("date_from"), "date_from")
            b = _check_date(args.get("date_to"), "date_to")
            if not a and not b:
                raise ToolError("scope=range needs date_from and/or date_to")
            kw.update(date_from=timeutil.parse_date(a) if a else None,
                      date_to=timeutil.parse_date(b) if b else None)
        elif scope != "all":
            raise ToolError(f"unknown scope {scope!r}")
        tasks = await self.db.list_tasks(self.user.id, **kw)
        return {"scope": scope, "count": len(tasks), "tasks": await self._describe(tasks)}

    async def _t_update_task(self, args: dict) -> dict:
        tid = args.get("task_id")
        if not isinstance(tid, int) or not await self.db.get_task(self.user.id, tid):
            raise ToolError(f"task {tid} not found")
        fields: dict = {}
        if "title" in args and str(args["title"]).strip():
            fields["title"] = str(args["title"]).strip()[:300]
        if "notes" in args:
            fields["notes"] = str(args["notes"]).strip() or None
        if "due_date" in args:
            fields["due_date"] = _check_date(args["due_date"], "due_date")
        if "due_time" in args:
            fields["due_time"] = _check_time(args["due_time"], "due_time")
        if "priority" in args:
            fields["priority"] = _PRIORITY.get(args["priority"], 2)
        if emoji_clean(args.get("emoji")):
            fields["emoji"] = emoji_clean(args.get("emoji"))
        if not fields:
            raise ToolError("nothing to update")
        await self.db.update_task(self.user.id, tid, **fields)
        self._touch(tid)
        self.changed = True
        task = await self.db.get_task(self.user.id, tid)
        return {"updated": (await self._describe([task]))[0]}

    async def _bulk(self, args: dict, fn) -> dict:
        done, missing = [], []
        for tid in _ids(args):
            (done if await fn(self.user.id, tid) else missing).append(tid)
        self._touch(*done)
        if done:
            self.changed = True
        out: dict = {"ok": done}
        if missing:
            out["not_found"] = missing
        return out

    async def _t_complete_tasks(self, args: dict) -> dict:
        return await self._bulk(args, self.db.complete_task)

    async def _t_reopen_tasks(self, args: dict) -> dict:
        return await self._bulk(args, self.db.reopen_task)

    async def _t_delete_tasks(self, args: dict) -> dict:
        return await self._bulk(args, self.db.delete_task)

    async def _t_cancel_reminders(self, args: dict) -> dict:
        return await self._bulk(args, lambda uid, tid: self._cancel(uid, tid))

    async def _cancel(self, uid: int, tid: int) -> bool:
        if not await self.db.get_task(uid, tid):
            return False
        await self.db.clear_reminders(uid, tid)
        return True

    async def _t_set_reminders(self, args: dict) -> dict:
        items = args.get("reminders")
        if not isinstance(items, list) or not items:
            raise ToolError("reminders must be a non-empty list")
        prepared = []
        for i, r in enumerate(items):
            if not isinstance(r, dict) or not isinstance(r.get("task_id"), int):
                raise ToolError(f"reminders[{i}] needs an integer task_id")
            task = await self.db.get_task(self.user.id, r["task_id"])
            if not task:
                raise ToolError(f"task {r['task_id']} not found")
            if task.status != "open":
                raise ToolError(f"task {task.id} is already done")
            prepared.append((task.id, self._future_utc(str(r.get("remind_at", ""))), bool(r.get("replace"))))
        scheduled = []
        for tid, when, replace in prepared:
            if replace:
                await self.db.clear_reminders(self.user.id, tid)
            await self.db.add_reminder(self.user.id, tid, when)
            self._touch(tid)
            scheduled.append({"task_id": tid, "remind_at": timeutil.fmt_local(when, self.user.timezone)})
        self.changed = True
        return {"scheduled": scheduled}

    async def _t_clear_tasks(self, args: dict) -> dict:
        from ..cleanup import ScopeError, tasks_for_scope

        scope = str(args.get("scope", "")).strip()
        try:
            label, tasks = await tasks_for_scope(self.db, self.user.id, self.user.timezone, scope)
        except ScopeError:
            raise ToolError(f"unknown scope {scope!r}") from None
        if not tasks:
            return {"matched": 0, "note": f"no {label} to delete"}
        self.actions.append({"type": "confirm_delete", "label": label, "ids": [t.id for t in tasks],
                             "wipe": bool(args.get("wipe_chat"))})
        return {"matched": len(tasks), "label": label,
                "status": "waiting for the user to tap Yes on the confirmation buttons"}

    async def _t_clear_screen(self, args: dict) -> dict:
        self.actions.append({"type": "wipe_chat"})
        return {"status": "the chat will be cleared after this reply"}

    async def _t_update_settings(self, args: dict) -> dict:
        fields: dict = {}
        if args.get("timezone"):
            if not timeutil.is_valid_tz(args["timezone"]):
                raise ToolError(f"unknown timezone {args['timezone']!r}")
            fields["timezone"] = args["timezone"]
            fields["last_digest_date"] = timeutil.local_now(args["timezone"]).date().isoformat()
        if args.get("digest_time"):
            v = str(args["digest_time"]).strip().lower()
            fields["digest_time"] = None if v in ("off", "none", "no") else _check_time(v, "digest_time")
        if args.get("remind_time"):
            fields["remind_time"] = _check_time(args["remind_time"], "remind_time")
        if not fields:
            raise ToolError("nothing to change")
        await self.db.update_user(self.user.id, **fields)
        self.changed = True
        for k, v in fields.items():
            if hasattr(self.user, k):
                setattr(self.user, k, v)
        return {"updated": {k: v for k, v in fields.items() if k != "last_digest_date"}}
