"""One conversational turn: user text in, assistant reply out, with tool calls
against the task database in between."""

from __future__ import annotations

import logging
import re
from datetime import timedelta

from . import timeutil
from .db import Database, User
from .llm import LLMProvider
from .llm.tools import TOOLS, ToolExecutor

log = logging.getLogger(__name__)

# Kept byte-identical between requests so it can be prompt-cached; the
# current date/time goes into the user message instead.
SYSTEM_PROMPT = """\
You are a personal to-do assistant inside Telegram. The user sends you text or \
transcribed voice notes. Turn what they say into tasks, answer questions about \
their tasks, and schedule reminders, using the tools.

How to work:
- A message that lists several things to do becomes several tasks. Give each a \
short, clear title in the user's language, keep useful details in notes.
- Resolve relative dates ("today", "tomorrow", "Friday", "next week", "in 2 hours") \
against the current local date and time given at the top of each message. Only set \
due_date when the user gave or clearly implied a day; never invent one.
- Corrections such as "X not Y", "it's X, not Y" or "I meant X" (often fixing a \
voice transcription) mean: find the task whose title contains Y (or sounds like \
it) and rename it with update_task, replacing only that word or phrase.
- Never say you added, changed, corrected, moved, completed or deleted anything \
unless a tool call in this turn actually did it and succeeded. If a tool returns \
an error, say so.
- Never create a task that already exists. When the user wants to be reminded about, change, move, or complete something they already have ("remind me about the dentist", "move the report to Monday", "I bought the milk"), find that task (ids from the conversation, or list_tasks) and use set_reminders / update_task / complete_tasks on it. Use add_tasks only for things that are not on the list yet.
- The user sees tasks numbered per day: "today 2" is the 2nd task in today's \
list, "tomorrow 1" the 1st one tomorrow. A bare number means today, unless the \
conversation is clearly about another day's list. list_tasks returns each task's \
day and number plus an internal id. Use the internal id in tool calls and never \
show it. When the user refers to tasks indirectly ("those", "the first two", "the \
dentist one", "tomorrow's 2"), use the conversation so far or call list_tasks to \
find them. Never guess ids.
- Give every new task a fitting emoji (🍔 burger, 👥 meeting, 🦷 dentist, 💪 gym, \
🛒 shopping, 📞 call, 💰 bills, ✈️ travel...).
- Reminders need a time. If the user asks to be reminded without a time: use their \
default reminder time on that day if it is still in the future, otherwise pick the \
next full hour at least 30 minutes from now. Say which time you chose.
- To answer "what's for today/tomorrow/this week", call list_tasks; don't answer \
from memory.
- The user may speak commands instead of typing them: "show today" / "what's on this week" means list_tasks; "delete/remove today's tasks" means clear_tasks \
with wipe_chat=false; "clear today", "clear everything" means clear_tasks with \
wipe_chat=true (both ask the user to confirm); "clear the chat/screen" means \
clear_screen; "set my morning summary to 7", "I'm in Paris now" means update_settings.
- Only delete tasks when the user clearly says delete/remove. "Done", "finished", \
"did it" means complete_tasks.
- If the message is not about tasks (a greeting, a question about you), answer \
briefly and mention what you can do.

Replying:
- Reply in the user's language: short, warm and upbeat, suitable for a phone \
screen. No markdown (no **, no headings, no tables). A fitting emoji at the start \
of the reply is welcome.
- List tasks one per line as number, emoji, title, then time if set, grouped \
under the day when several days are involved, e.g.
📅 Today
1. 🦷 Call the dentist · 15:00
2. 🛒 Buy milk
🌅 Tomorrow
1. 💪 Gym
- After changes, confirm what you did in one or two lines, naming the tasks with \
their emoji, day and number, e.g. "✨ Added 🍔 Buy burgers (today 3)".
"""


_CLAIMS_CHANGE = re.compile(
    r"\b(added|corrected|fixed|updated|renamed|changed|moved|deleted|removed|completed|"
    r"marked|scheduled|rescheduled|reminded|cancel+ed)\b|✨|✅",
    re.I,
)


def _context_header(user: User) -> str:
    now = timeutil.local_now(user.timezone)
    tomorrow = now.date() + timedelta(days=1)
    return (
        f"[Now: {now:%A %Y-%m-%d %H:%M} ({user.timezone}). "
        f"Tomorrow is {tomorrow:%A %Y-%m-%d}. "
        f"Default reminder time: {user.remind_time}.]"
    )


async def run_turn(db: Database, llm: LLMProvider, user: User, text: str,
                   history_turns: int) -> tuple[str, ToolExecutor]:
    """Returns (reply, executor); executor.actions lists follow-ups for the
    Telegram layer (confirmation buttons, wiping the chat)."""
    history = await db.recent_history(user.id, history_turns)
    executor = ToolExecutor(db, user)
    messages = [*history, {"role": "user", "content": f"{_context_header(user)}\n{text}"}]

    reply = await llm.run(SYSTEM_PROMPT, messages, TOOLS, executor.run)

    # Small models sometimes describe a change without calling any tool. If the
    # reply claims a change but nothing happened, send the model back once.
    if not executor.changed and not executor.actions and _CLAIMS_CHANGE.search(reply):
        log.info("reply claims a change but no tool ran; asking the model to act")
        retry = [*messages,
                 {"role": "assistant", "content": reply},
                 {"role": "user", "content": (
                     "[Automatic check, not from the user: your last reply says you changed "
                     "something, but no tool was called, so nothing changed. If the user asked "
                     "for a change, make it now with the tools, then confirm. If they didn't, "
                     "answer again without claiming any change.]")}]
        reply = await llm.run(SYSTEM_PROMPT, retry, TOOLS, executor.run)

    await db.add_history(user.id, "user", text)
    stored = reply
    if executor.touched:
        # lets the next turn resolve "those" even if the reply didn't list ids
        stored += "\n[internal ids of tasks involved: " + " ".join(str(i) for i in executor.touched) + "]"
    await db.add_history(user.id, "assistant", stored)
    return reply, executor
