"""SQLite storage (aiosqlite). One file, created on first run."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import aiosqlite

from . import timeutil
from .emoji import guess as guess_emoji

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id               INTEGER PRIMARY KEY,          -- Telegram user id
    chat_id          INTEGER NOT NULL,
    timezone         TEXT    NOT NULL,
    digest_time      TEXT,                         -- HH:MM local, NULL = off
    remind_time      TEXT    NOT NULL,             -- default reminder time HH:MM
    last_digest_date TEXT,                         -- YYYY-MM-DD local
    created_at       TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title        TEXT    NOT NULL,
    notes        TEXT,
    due_date     TEXT,                             -- YYYY-MM-DD local, NULL = someday
    due_time     TEXT,                             -- HH:MM local
    priority     INTEGER NOT NULL DEFAULT 2,       -- 1 high, 2 normal, 3 low
    status       TEXT    NOT NULL DEFAULT 'open',  -- open | done
    created_at   TEXT    NOT NULL,
    completed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_tasks_user_status ON tasks(user_id, status, due_date);

CREATE TABLE IF NOT EXISTS reminders (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id   INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    user_id   INTEGER NOT NULL,
    remind_at TEXT    NOT NULL,                    -- UTC ISO
    sent      INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders(sent, remind_at);

CREATE TABLE IF NOT EXISTS history (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL,
    role       TEXT    NOT NULL,                   -- user | assistant
    content    TEXT    NOT NULL,
    created_at TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_history_user ON history(user_id, id);

-- message ids shown in each chat, so /clear can wipe the screen
CREATE TABLE IF NOT EXISTS chat_log (
    chat_id    INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    created_at TEXT    NOT NULL,
    PRIMARY KEY (chat_id, message_id)
);

CREATE TABLE IF NOT EXISTS access (
    user_id      INTEGER PRIMARY KEY,
    auth_tag     TEXT,                             -- fingerprint of the password used
    failures     INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT                              -- UTC ISO
);
"""


@dataclass
class User:
    id: int
    chat_id: int
    timezone: str
    digest_time: str | None
    remind_time: str
    last_digest_date: str | None


@dataclass
class Task:
    id: int
    user_id: int
    title: str
    notes: str | None
    due_date: str | None
    due_time: str | None
    priority: int
    status: str
    reminders: list[str]  # UTC ISO strings of pending reminders
    emoji: str = "📌"

    def as_dict(self, tz: str) -> dict:
        d = {
            "id": self.id,
            "emoji": self.emoji,
            "title": self.title,
            "due_date": self.due_date,
            "due_time": self.due_time,
            "priority": {1: "high", 2: "normal", 3: "low"}.get(self.priority, "normal"),
            "status": self.status,
        }
        if self.notes:
            d["notes"] = self.notes
        if self.reminders:
            d["reminders"] = [
                timeutil.from_iso_utc(r).astimezone(ZoneInfo(tz)).strftime("%Y-%m-%d %H:%M")
                for r in self.reminders
            ]
        return d


class Database:
    def __init__(self, path: str):
        self.path = path
        self.conn: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        if self.path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        self.conn = await aiosqlite.connect(self.path)
        self.conn.row_factory = aiosqlite.Row
        await self.conn.execute("PRAGMA foreign_keys = ON")
        await self.conn.execute("PRAGMA journal_mode = WAL")
        await self.conn.executescript(SCHEMA)
        await self._migrate()
        await self.conn.commit()

    async def _migrate(self) -> None:
        """Small in-place upgrades for databases created by older versions."""
        cur = await self.c.execute("PRAGMA table_info(tasks)")
        cols = {r["name"] for r in await cur.fetchall()}
        if "emoji" not in cols:
            await self.c.execute("ALTER TABLE tasks ADD COLUMN emoji TEXT")

    async def close(self) -> None:
        if self.conn:
            await self.conn.close()

    @property
    def c(self) -> aiosqlite.Connection:
        assert self.conn is not None, "call connect() first"
        return self.conn

    # ---- users -------------------------------------------------------------

    async def get_user(self, user_id: int) -> User | None:
        cur = await self.c.execute(
            "SELECT id, chat_id, timezone, digest_time, remind_time, last_digest_date "
            "FROM users WHERE id = ?",
            (user_id,),
        )
        row = await cur.fetchone()
        return User(**dict(row)) if row else None

    async def ensure_user(
        self, user_id: int, chat_id: int, tz: str, digest_time: str, remind_time: str
    ) -> User:
        user = await self.get_user(user_id)
        if user:
            if user.chat_id != chat_id:
                await self.c.execute("UPDATE users SET chat_id = ? WHERE id = ?", (chat_id, user_id))
                await self.c.commit()
                user.chat_id = chat_id
            return user
        today = timeutil.local_now(tz).date().isoformat()
        await self.c.execute(
            "INSERT INTO users (id, chat_id, timezone, digest_time, remind_time, last_digest_date, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, chat_id, tz, digest_time or None, remind_time, today,
             timeutil.to_iso_utc(timeutil.utcnow())),
        )
        await self.c.commit()
        return await self.get_user(user_id)  # type: ignore[return-value]

    async def update_user(self, user_id: int, **fields) -> None:
        allowed = {"timezone", "digest_time", "remind_time", "last_digest_date"}
        sets = {k: v for k, v in fields.items() if k in allowed}
        if not sets:
            return
        cols = ", ".join(f"{k} = ?" for k in sets)
        await self.c.execute(f"UPDATE users SET {cols} WHERE id = ?", (*sets.values(), user_id))
        await self.c.commit()

    async def all_users(self) -> list[User]:
        cur = await self.c.execute(
            "SELECT id, chat_id, timezone, digest_time, remind_time, last_digest_date FROM users"
        )
        return [User(**dict(r)) for r in await cur.fetchall()]

    # ---- tasks -------------------------------------------------------------

    async def add_task(
        self,
        user_id: int,
        title: str,
        due_date: str | None = None,
        due_time: str | None = None,
        priority: int = 2,
        notes: str | None = None,
        emoji: str | None = None,
    ) -> int:
        cur = await self.c.execute(
            "INSERT INTO tasks (user_id, title, notes, due_date, due_time, priority, emoji, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, title, notes, due_date, due_time, priority, emoji or guess_emoji(title),
             timeutil.to_iso_utc(timeutil.utcnow())),
        )
        await self.c.commit()
        return cur.lastrowid  # type: ignore[return-value]

    async def _attach_reminders(self, tasks: list[Task]) -> list[Task]:
        if not tasks:
            return tasks
        ids = [t.id for t in tasks]
        marks = ",".join("?" * len(ids))
        cur = await self.c.execute(
            f"SELECT task_id, remind_at FROM reminders WHERE sent = 0 AND task_id IN ({marks}) "
            "ORDER BY remind_at",
            ids,
        )
        by_task: dict[int, list[str]] = {}
        for r in await cur.fetchall():
            by_task.setdefault(r["task_id"], []).append(r["remind_at"])
        for t in tasks:
            t.reminders = by_task.get(t.id, [])
        return tasks

    @staticmethod
    def _row_to_task(row) -> Task:
        return Task(
            id=row["id"], user_id=row["user_id"], title=row["title"], notes=row["notes"],
            due_date=row["due_date"], due_time=row["due_time"], priority=row["priority"],
            status=row["status"], reminders=[],
            emoji=row["emoji"] or guess_emoji(row["title"]),
        )

    async def get_task(self, user_id: int, task_id: int) -> Task | None:
        cur = await self.c.execute(
            "SELECT * FROM tasks WHERE id = ? AND user_id = ?", (task_id, user_id)
        )
        row = await cur.fetchone()
        if not row:
            return None
        return (await self._attach_reminders([self._row_to_task(row)]))[0]

    async def list_tasks(
        self,
        user_id: int,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        include_overdue_before: date | None = None,
        include_undated: bool = False,
        status: str | None = "open",
        limit: int = 200,
    ) -> list[Task]:
        """Tasks whose due date falls in [date_from, date_to]. Optionally also
        open tasks due before `include_overdue_before`, and undated ones."""
        where = ["user_id = ?"]
        args: list = [user_id]
        if status:
            where.append("status = ?")
            args.append(status)
        ors = []
        if date_from or date_to:
            rng = ["due_date IS NOT NULL"]
            if date_from:
                rng.append("due_date >= ?")
                args.append(date_from.isoformat())
            if date_to:
                rng.append("due_date <= ?")
                args.append(date_to.isoformat())
            ors.append("(" + " AND ".join(rng) + ")")
        if include_overdue_before:
            ors.append("(due_date < ? AND status = 'open')")
            args.append(include_overdue_before.isoformat())
        if include_undated:
            ors.append("due_date IS NULL")
        if ors:
            where.append("(" + " OR ".join(ors) + ")")
        sql = (
            "SELECT * FROM tasks WHERE " + " AND ".join(where) +
            " ORDER BY due_date IS NULL, due_date, due_time IS NULL, due_time, priority, id LIMIT ?"
        )
        args.append(limit)
        cur = await self.c.execute(sql, args)
        tasks = [self._row_to_task(r) for r in await cur.fetchall()]
        return await self._attach_reminders(tasks)

    async def update_task(self, user_id: int, task_id: int, **fields) -> bool:
        allowed = {"title", "notes", "due_date", "due_time", "priority", "status", "completed_at", "emoji"}
        sets = {k: v for k, v in fields.items() if k in allowed}
        if not sets:
            return False
        cols = ", ".join(f"{k} = ?" for k in sets)
        cur = await self.c.execute(
            f"UPDATE tasks SET {cols} WHERE id = ? AND user_id = ?",
            (*sets.values(), task_id, user_id),
        )
        await self.c.commit()
        return cur.rowcount > 0

    async def complete_task(self, user_id: int, task_id: int) -> bool:
        ok = await self.update_task(
            user_id, task_id, status="done",
            completed_at=timeutil.to_iso_utc(timeutil.utcnow()),
        )
        if ok:
            await self.clear_reminders(user_id, task_id)
        return ok

    async def reopen_task(self, user_id: int, task_id: int) -> bool:
        return await self.update_task(user_id, task_id, status="open", completed_at=None)

    async def delete_task(self, user_id: int, task_id: int) -> bool:
        cur = await self.c.execute(
            "DELETE FROM tasks WHERE id = ? AND user_id = ?", (task_id, user_id)
        )
        await self.c.commit()
        return cur.rowcount > 0

    # ---- reminders ---------------------------------------------------------

    async def add_reminder(self, user_id: int, task_id: int, remind_at: datetime) -> int:
        cur = await self.c.execute(
            "INSERT INTO reminders (task_id, user_id, remind_at) VALUES (?, ?, ?)",
            (task_id, user_id, timeutil.to_iso_utc(remind_at)),
        )
        await self.c.commit()
        return cur.lastrowid  # type: ignore[return-value]

    async def clear_reminders(self, user_id: int, task_id: int) -> int:
        cur = await self.c.execute(
            "DELETE FROM reminders WHERE task_id = ? AND user_id = ? AND sent = 0",
            (task_id, user_id),
        )
        await self.c.commit()
        return cur.rowcount

    async def due_reminders(self, now: datetime) -> list[aiosqlite.Row]:
        cur = await self.c.execute(
            "SELECT r.id AS reminder_id, r.task_id, r.user_id, t.title, t.emoji, t.due_date, t.due_time, "
            "t.status, u.chat_id, u.timezone "
            "FROM reminders r JOIN tasks t ON t.id = r.task_id JOIN users u ON u.id = r.user_id "
            "WHERE r.sent = 0 AND r.remind_at <= ? ORDER BY r.remind_at",
            (timeutil.to_iso_utc(now),),
        )
        return list(await cur.fetchall())

    async def mark_reminder_sent(self, reminder_id: int) -> None:
        await self.c.execute("UPDATE reminders SET sent = 1 WHERE id = ?", (reminder_id,))
        await self.c.commit()

    # ---- chat log (for wiping the screen) -------------------------------------

    async def log_message(self, chat_id: int, message_id: int) -> None:
        await self.c.execute(
            "INSERT OR IGNORE INTO chat_log (chat_id, message_id, created_at) VALUES (?, ?, ?)",
            (chat_id, message_id, timeutil.to_iso_utc(timeutil.utcnow())),
        )
        await self.c.commit()

    async def pop_chat_messages(self, chat_id: int) -> list[int]:
        """Return and forget the chat's logged message ids. Telegram only lets
        bots delete messages younger than 48 hours, so older ones are dropped."""
        cutoff = timeutil.to_iso_utc(timeutil.utcnow() - timedelta(hours=48))
        cur = await self.c.execute(
            "SELECT message_id FROM chat_log WHERE chat_id = ? AND created_at >= ? ORDER BY message_id",
            (chat_id, cutoff),
        )
        ids = [r["message_id"] for r in await cur.fetchall()]
        await self.c.execute("DELETE FROM chat_log WHERE chat_id = ?", (chat_id,))
        await self.c.commit()
        return ids

    async def prune_chat_log(self) -> None:
        cutoff = timeutil.to_iso_utc(timeutil.utcnow() - timedelta(hours=48))
        await self.c.execute("DELETE FROM chat_log WHERE created_at < ?", (cutoff,))
        await self.c.commit()

    # ---- access (password) -------------------------------------------------

    async def get_access(self, user_id: int) -> dict | None:
        cur = await self.c.execute(
            "SELECT auth_tag, failures, locked_until FROM access WHERE user_id = ?", (user_id,)
        )
        row = await cur.fetchone()
        return dict(row) if row else None

    async def grant_access(self, user_id: int, auth_tag: str) -> None:
        await self.c.execute(
            "INSERT INTO access (user_id, auth_tag, failures, locked_until) VALUES (?, ?, 0, NULL) "
            "ON CONFLICT(user_id) DO UPDATE SET auth_tag = excluded.auth_tag, failures = 0, locked_until = NULL",
            (user_id, auth_tag),
        )
        await self.c.commit()

    async def record_failure(self, user_id: int, max_failures: int, lock_until: datetime) -> bool:
        """Count a wrong password. Returns True when the user is now locked."""
        await self.c.execute(
            "INSERT INTO access (user_id, failures) VALUES (?, 1) "
            "ON CONFLICT(user_id) DO UPDATE SET failures = failures + 1",
            (user_id,),
        )
        cur = await self.c.execute("SELECT failures FROM access WHERE user_id = ?", (user_id,))
        failures = (await cur.fetchone())["failures"]
        locked = failures >= max_failures
        if locked:
            await self.c.execute(
                "UPDATE access SET failures = 0, locked_until = ? WHERE user_id = ?",
                (timeutil.to_iso_utc(lock_until), user_id),
            )
        await self.c.commit()
        return locked

    async def touch_access(self, user_id: int) -> None:
        """Remember that this user has been asked for the password."""
        await self.c.execute("INSERT OR IGNORE INTO access (user_id) VALUES (?)", (user_id,))
        await self.c.commit()

    # ---- conversation history ---------------------------------------------

    async def add_history(self, user_id: int, role: str, content: str) -> None:
        await self.c.execute(
            "INSERT INTO history (user_id, role, content, created_at) VALUES (?, ?, ?, ?)",
            (user_id, role, content, timeutil.to_iso_utc(timeutil.utcnow())),
        )
        # keep the table small
        await self.c.execute(
            "DELETE FROM history WHERE user_id = ? AND id NOT IN "
            "(SELECT id FROM history WHERE user_id = ? ORDER BY id DESC LIMIT 100)",
            (user_id, user_id),
        )
        await self.c.commit()

    async def recent_history(self, user_id: int, turns: int) -> list[dict]:
        cur = await self.c.execute(
            "SELECT role, content FROM history WHERE user_id = ? ORDER BY id DESC LIMIT ?",
            (user_id, turns * 2),
        )
        rows = list(reversed(await cur.fetchall()))
        msgs = [{"role": r["role"], "content": r["content"]} for r in rows]
        # must start with a user turn and alternate
        while msgs and msgs[0]["role"] != "user":
            msgs.pop(0)
        return msgs

    async def clear_history(self, user_id: int) -> None:
        await self.c.execute("DELETE FROM history WHERE user_id = ?", (user_id,))
        await self.c.commit()
