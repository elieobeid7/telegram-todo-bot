import json
from datetime import datetime, timedelta

import pytest

from bot import render, timeutil, views
from bot.agent import run_turn
from bot.config import load_config
from bot.db import Database
from bot.llm.tools import TOOLS, ToolExecutor
from bot.simple_parser import parse_tasks

TZ = "Asia/Dubai"
NOW = datetime(2026, 12, 1, 10, 0)  # a Tuesday


# ---- rule-based parser ------------------------------------------------------

def test_parser_splits_and_dates():
    tasks = parse_tasks("buy milk tomorrow at 5pm\ncall mom friday 18:30; pay rent on 2026-12-05", NOW)
    assert [(t.title, t.due_date, t.due_time) for t in tasks] == [
        ("Buy milk", "2026-12-02", "17:00"),
        ("Call mom", "2026-12-04", "18:30"),
        ("Pay rent", "2026-12-05", None),
    ]


def test_parser_reminder_and_bare_numbers():
    (t,) = parse_tasks("remind me to send the invoice today at 15:00", NOW)
    assert t.title == "Send the invoice" and t.remind_at == datetime(2026, 12, 1, 15, 0)
    (t,) = parse_tasks("buy 2 apples", NOW)
    assert (t.title, t.due_date, t.due_time) == ("Buy 2 apples", None, None)


def test_parser_time_only_rolls_to_tomorrow_when_past():
    (t,) = parse_tasks("gym at 08:00", NOW)
    assert t.due_date == "2026-12-02"


def test_parser_in_hours():
    (t,) = parse_tasks("check oven in 2 hours", NOW)
    assert (t.due_date, t.due_time) == ("2026-12-01", "12:00")


# ---- config -----------------------------------------------------------------

def test_config_runs_without_ai_keys(monkeypatch):
    for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "LLM_PROVIDER", "TRANSCRIBE_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    cfg = load_config()
    assert cfg.llm_provider == "none" and not cfg.ai_enabled and not cfg.voice_enabled


def test_config_auto_picks_available_key(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")  # key missing -> falls back to none, no crash
    assert load_config().llm_provider == "none"
    monkeypatch.setenv("LLM_PROVIDER", "auto")
    cfg = load_config()
    assert cfg.llm_provider == "openai" and cfg.voice_enabled


# ---- database + tools -------------------------------------------------------

@pytest.fixture
async def db():
    d = Database(":memory:")
    await d.connect()
    yield d
    await d.close()


@pytest.fixture
async def user(db):
    return await db.ensure_user(1, 1, TZ, "08:00", "09:00")


async def test_tools_add_list_remind_complete(db, user):
    ex = ToolExecutor(db, user)
    today = timeutil.local_now(TZ).date()
    tomorrow = (today + timedelta(days=1)).isoformat()
    out, err = await ex.run("add_tasks", {"tasks": [
        {"title": "Call dentist", "due_date": today.isoformat()},
        {"title": "Buy milk", "due_date": tomorrow, "due_time": "17:00", "priority": "high"},
    ]})
    assert not err
    ids = [t["id"] for t in json.loads(out)["created"]]

    out, _ = await ex.run("list_tasks", {"scope": "today"})
    assert [t["title"] for t in json.loads(out)["tasks"]] == ["Call dentist"]
    out, _ = await ex.run("list_tasks", {"scope": "tomorrow"})
    assert [t["title"] for t in json.loads(out)["tasks"]] == ["Buy milk"]

    when = (timeutil.local_now(TZ) + timedelta(hours=2)).strftime("%Y-%m-%d %H:%M")
    out, err = await ex.run("set_reminders", {"reminders": [{"task_id": i, "remind_at": when} for i in ids]})
    assert not err and len(json.loads(out)["scheduled"]) == 2

    out, err = await ex.run("complete_tasks", {"task_ids": [ids[0], 999]})
    assert json.loads(out) == {"ok": [ids[0]], "not_found": [999]}
    task = await db.get_task(1, ids[0])
    assert task.status == "done" and task.reminders == []  # reminders cleared on completion
    assert ex.touched == ids


async def test_tools_reject_bad_input(db, user):
    ex = ToolExecutor(db, user)
    _, err = await ex.run("add_tasks", {"tasks": [{"title": "x", "due_date": "next friday"}]})
    assert err
    _, err = await ex.run("set_reminders", {"reminders": [{"task_id": 1, "remind_at": "2000-01-01 10:00"}]})
    assert err
    _, err = await ex.run("nope", {})
    assert err
    assert await db.list_tasks(1, status=None) == []  # nothing half-created


async def test_users_are_isolated(db, user):
    await db.ensure_user(2, 2, TZ, "08:00", "09:00")
    tid = await db.add_task(1, "mine")
    assert await db.get_task(2, tid) is None
    assert not await db.complete_task(2, tid)


def test_tool_schemas_are_valid_json_schema_objects():
    for t in TOOLS:
        assert t["parameters"]["type"] == "object" and t["name"] and t["description"]


# ---- agent loop with a fake model ------------------------------------------

class FakeLLM:
    def __init__(self):
        self.seen = None

    async def run(self, system, messages, tools, run_tool):
        self.seen = messages
        await run_tool("add_tasks", {"tasks": [{"title": "Water plants"}]})
        return "Added #1 Water plants"


async def test_run_turn_records_history_with_ids(db, user):
    llm = FakeLLM()
    reply, ex = await run_turn(db, llm, user, "water the plants", 8)
    assert reply == "Added #1 Water plants" and ex.changed
    assert "[Now:" in llm.seen[-1]["content"]
    hist = await db.recent_history(1, 8)
    assert hist[0] == {"role": "user", "content": "water the plants"}
    assert hist[1]["content"].endswith("[internal ids of tasks involved: 1]")


# ---- rendering ----------------------------------------------------------------

async def test_render_escapes_html(db, user):
    tid = await db.add_task(1, "<b>evil</b> & co")
    tasks = await db.list_tasks(1)
    today = timeutil.local_now(TZ).date()
    text = render.grouped([views.Group(None, tasks)], today, TZ, "")
    assert "&lt;b&gt;evil&lt;/b&gt; &amp; co" in text and "<b>1.</b>" in text
    assert render.done_buttons(tasks).inline_keyboard[0][0].callback_data == f"done:{tid}"


def test_split_message():
    chunks = render.split_message("a" * 5000 + "\nb", 4000)
    assert all(len(c) <= 4000 for c in chunks) and "".join(chunks).replace("\n", "") == "a" * 5000 + "b"


def test_parser_ignores_weekday_lookalikes():
    (t,) = parse_tasks("buy sun cream", NOW)
    assert t.due_date is None


# ---- password access ----------------------------------------------------------

class FakeMsg:
    def __init__(self, text, uid=42):
        self.text = text
        self.message_id = 1
        self.from_user = type("U", (), {"id": uid})()
        self.chat = type("C", (), {"type": "private", "id": uid})()
        self.answers, self.deleted = [], False

    async def answer(self, text, **kw):
        self.answers.append(text)

    async def delete(self):
        self.deleted = True


def _cfg(monkeypatch, password="correct horse battery", allowed=""):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("ACCESS_PASSWORD", password)
    monkeypatch.setenv("ALLOWED_USER_IDS", allowed)
    for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    return load_config()


async def _send(mw, msg):
    calls = []

    async def handler(event, data):
        calls.append(event)

    await mw(handler, msg, {})
    return calls


async def test_password_flow(monkeypatch, db):
    from bot import handlers

    monkeypatch.setattr(handlers, "Message", FakeMsg)  # let the middleware treat FakeMsg as a message
    mw = handlers.AccessMiddleware(_cfg(monkeypatch), db)

    m = FakeMsg("hello")  # first contact: asked for the password, not counted as a wrong try
    assert await _send(mw, m) == [] and "send the access password" in m.answers[0] and not m.deleted

    m = FakeMsg("hello again")
    assert await _send(mw, m) == [] and "Wrong password" in m.answers[0] and m.deleted

    m = FakeMsg("correct horse battery")
    assert await _send(mw, m) == [] and "Access granted" in m.answers[0] and m.deleted

    m = FakeMsg("buy milk")
    assert await _send(mw, m) == [m]  # now passes through

    # changing the password signs the user out
    mw2 = handlers.AccessMiddleware(_cfg(monkeypatch, password="a brand new secret"), db)
    assert await _send(mw2, FakeMsg("buy milk")) == []


async def test_password_lockout(monkeypatch, db):
    from bot import handlers

    monkeypatch.setattr(handlers, "Message", FakeMsg)
    mw = handlers.AccessMiddleware(_cfg(monkeypatch), db)
    for _ in range(handlers.MAX_PASSWORD_FAILURES + 1):  # +1: first contact is not counted
        await _send(mw, FakeMsg("guess"))
    m = FakeMsg("correct horse battery")
    await _send(mw, m)
    assert "Too many" in m.answers[0]  # even the right password is refused while locked


async def test_allowlist_skips_password(monkeypatch, db):
    from bot import handlers

    monkeypatch.setattr(handlers, "Message", FakeMsg)
    mw = handlers.AccessMiddleware(_cfg(monkeypatch, allowed="42"), db)
    m = FakeMsg("buy milk")
    assert await _send(mw, m) == [m]


def test_password_normalization_handles_phone_keyboards():
    from bot.handlers import normalize_password

    assert normalize_password(" abc–123​ ") == "abc-123"  # en dash, zero-width space
    assert normalize_password("abc—123") == "abc-123"  # em dash
    assert normalize_password("ａｂｃ-123") == "abc-123"  # full-width letters


# ---- clearing ------------------------------------------------------------------

async def test_clear_scopes(db, user):
    from bot.cleanup import ScopeError, tasks_for_scope

    today = timeutil.local_now(TZ).date()
    a = await db.add_task(1, "today", today.isoformat())
    b = await db.add_task(1, "tomorrow", (today + timedelta(days=1)).isoformat())
    c = await db.add_task(1, "overdue", (today - timedelta(days=2)).isoformat())
    d = await db.add_task(1, "undated")
    await db.complete_task(1, d)

    ids = lambda ts: sorted(t.id for t in ts)
    assert ids((await tasks_for_scope(db, 1, TZ, "today"))[1]) == sorted([a, c])
    assert ids((await tasks_for_scope(db, 1, TZ, "Tomorrow"))[1]) == [b]
    assert ids((await tasks_for_scope(db, 1, TZ, "done"))[1]) == [d]
    assert ids((await tasks_for_scope(db, 1, TZ, "all"))[1]) == sorted([a, b, c, d])
    # per-day numbers: today's list is [overdue c, today a]; tomorrow's is [b]
    assert ids((await tasks_for_scope(db, 1, TZ, "2"))[1]) == [a]
    assert ids((await tasks_for_scope(db, 1, TZ, "1 2"))[1]) == sorted([a, c])
    assert ids((await tasks_for_scope(db, 1, TZ, "tomorrow 1"))[1]) == [b]
    assert ids((await tasks_for_scope(db, 1, TZ, "tomorrow 9"))[1]) == []  # unknown numbers ignored
    weekday = (today + timedelta(days=1)).strftime("%A").lower()
    assert ids((await tasks_for_scope(db, 1, TZ, weekday))[1]) == [b]
    with pytest.raises(ScopeError):
        await tasks_for_scope(db, 1, TZ, "banana")


async def test_clear_tool_only_asks_for_confirmation(db, user):
    await db.add_task(1, "x", timeutil.local_now(TZ).date().isoformat())
    ex = ToolExecutor(db, user)
    out, err = await ex.run("clear_tasks", {"scope": "today"})
    assert not err and json.loads(out)["matched"] == 1
    assert ex.actions[0]["type"] == "confirm_delete" and ex.actions[0]["wipe"] is False
    await ex.run("clear_tasks", {"scope": "today", "wipe_chat": True})
    assert ex.actions[1]["wipe"] is True
    assert len(await db.list_tasks(1)) == 1  # nothing deleted before the user taps Yes


async def test_settings_tool(db, user):
    ex = ToolExecutor(db, user)
    _, err = await ex.run("update_settings", {"digest_time": "07:30", "timezone": "Europe/Paris"})
    assert not err
    u = await db.get_user(1)
    assert (u.digest_time, u.timezone) == ("07:30", "Europe/Paris")
    _, err = await ex.run("update_settings", {"timezone": "Mars/Base"})
    assert err


async def test_chat_log(db):
    await db.log_message(5, 10)
    await db.log_message(5, 11)
    await db.log_message(5, 11)  # duplicates ignored
    assert await db.pop_chat_messages(5) == [10, 11]
    assert await db.pop_chat_messages(5) == []



# ---- per-day numbers and emoji -------------------------------------------------

async def test_numbers_restart_each_day(db, user):
    today = timeutil.local_now(TZ).date()
    t1 = await db.add_task(1, "Meeting with Sam", today.isoformat(), "10:00")
    t2 = await db.add_task(1, "Buy burgers", today.isoformat())
    t3 = await db.add_task(1, "Gym", (today + timedelta(days=1)).isoformat())
    tasks = await db.list_tasks(1)
    nums = await views.numbers_for(db, 1, tasks, today)
    assert nums[t1] == ("today", 1) and nums[t2] == ("today", 2) and nums[t3] == ("tomorrow", 1)

    groups = await views.groups_for_range(db, 1, today, None, today, include_someday=True)
    text = render.grouped(groups, today, TZ, "")
    assert "Today" in text and "Tomorrow" in text
    assert text.count("<b>1.</b>") == 2  # numbering restarts for tomorrow


async def test_emoji_guess_and_ai_choice(db, user):
    from bot.emoji import clean, guess

    assert guess("Buy a burger") == "🍔" and guess("Team meeting") == "👥" and guess("xyz") == "📌"
    assert clean("🍔") == "🍔" and clean("burger") is None and clean("") is None
    ex = ToolExecutor(db, user)
    out, err = await ex.run("add_tasks", {"tasks": [{"title": "Lunch with Ana", "emoji": "🥗"},
                                                    {"title": "Dentist"}]})
    created = json.loads(out)["created"]
    assert not err and created[0]["emoji"] == "🥗" and created[1]["emoji"] == "🦷"
    assert created[0]["day"] == "someday" and created[0]["number"] == 1


class LazyLLM:
    """Claims a change without calling a tool the first time, acts when re-asked."""

    def __init__(self):
        self.calls = 0

    async def run(self, system, messages, tools, run_tool):
        self.calls += 1
        if self.calls == 1:
            return "✅ Corrected the task names."
        assert "Automatic check" in messages[-1]["content"]
        await run_tool("update_task", {"task_id": 1, "title": "Work on Alignrr"})
        return "✅ Renamed it to Work on Alignrr."


async def test_claimed_change_without_tool_is_retried(db, user):
    await db.add_task(1, "Work on a liner")
    llm = LazyLLM()
    reply, ex = await run_turn(db, llm, user, "alignrr not a liner", 8)
    assert llm.calls == 2 and ex.changed
    assert (await db.get_task(1, 1)).title == "Work on Alignrr"


async def test_plain_answer_is_not_retried(db, user):
    class Talker:
        calls = 0

        async def run(self, system, messages, tools, run_tool):
            Talker.calls += 1
            return "📅 Today you have nothing planned."

    await run_turn(db, Talker(), user, "what's today?", 8)
    assert Talker.calls == 1
