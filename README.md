# Telegram To-Do Bot

A self-hosted Telegram bot for your to-do list. Tell it what you need to do in text or a voice note, and it splits that into tasks with dates, reminds you on time, and sends a morning summary.

```text
You:  call the dentist tomorrow, buy milk, finish the report by friday
Bot:  Added:
      • #12 Call the dentist (Wed)
      • #13 Buy milk
      • #14 Finish the report (Fri)

You:  remind me about the first two today at 5pm
Bot:  Done, I'll remind you at 17:00 today about #12 and #13.

You:  what's for tomorrow?
Bot:  • #12 Call the dentist
```

## Features

- **Free text in any language**: several tasks in one message are split into separate tasks, with dates like "tomorrow", "Friday" or "in 2 hours" worked out in your timezone.
- **Voice messages**: transcribed and handled like text. The audio is kept in memory only and discarded right after transcription; nothing is written to disk.
- **Lively lists**: every task gets a fitting emoji (🍔, 👥, 🦷, 💪…), tasks are grouped by day and numbered from 1 each day, so "tomorrow 2" always points at one task.
- **Reminders** with buttons: ✅ Done, ⏰ +1h, ➡️ Tomorrow.
- **Morning summary** of today's and overdue tasks at a time you choose.
- **Clean up by command or voice**: delete a day's tasks, finished ones or everything, and wipe the chat in one go.
- **Follows the conversation**: "remind me about those", "move the dentist one to Monday", "I finished the first two".
- **Works without AI**: with no API key, commands, buttons, reminders and simple English phrases ("buy milk tomorrow at 5pm") still work.
- **Anthropic (Claude) or OpenAI**, or any OpenAI-compatible server.
- **Private**: new users must send a password once (or be on an id allowlist). One SQLite file, one small Docker container.

## Commands

| Command | What it does |
|---|---|
| `/today` | Today's tasks plus overdue ones |
| `/tomorrow` | Tomorrow's tasks |
| `/week` | The next 7 days |
| `/all` | Every open task |
| `/someday` | Tasks without a date |
| `/add <text>` | Add tasks with the simple parser (no AI) |
| `/delete <what>` | Delete tasks after a Yes/Cancel confirmation. `<what>` is `today`, `tomorrow`, `week`, `overdue`, `done`, `all`, a weekday, a date (`2026-12-24`) or per-day numbers (`2`, `tomorrow 1 3`). Same as `/remove` |
| `/clear <what>` | Same as `/delete`, and also wipes the chat. `/clear chat` only wipes the screen |
| `/settings` | Show settings |
| `/tz <Area/City>` | Set your timezone, e.g. `/tz Europe/Berlin` |
| `/digest 08:00` or `/digest off` | Morning summary time |
| `/remindtime 09:00` | Default time for reminders without a time |
| `/forget` | Clear the conversation memory (tasks stay) |

With an AI key, everything above also works by voice or plain text: "show me this week", "delete tomorrow's tasks" (deletes), "clear today" (deletes and wipes the chat), "clear the chat", "set my morning summary to 7". Deleting always asks for confirmation first.

Telegram only lets bots delete messages younger than 48 hours, so older messages stay on screen after a clear.

## Setup

### 1. Create the bot

1. In Telegram, open [@BotFather](https://t.me/BotFather), send `/newbot` and follow the steps.
2. Copy the token it gives you.

### 2. Get API keys (optional)

- **Anthropic**: [console.anthropic.com](https://console.anthropic.com/), for understanding messages.
- **OpenAI**: [platform.openai.com](https://platform.openai.com/api-keys), for understanding messages and/or voice transcription.

One key is enough for text. Voice needs an OpenAI key or another OpenAI-compatible speech-to-text service (see `TRANSCRIBE_*` in `.env.example`). Without any key the bot runs in basic mode.

### 3. Configure

```bash
git clone https://github.com/elieobeid7/telegram-todo-bot.git
cd telegram-todo-bot
cp .env.example .env
```

Edit `.env`: set `TELEGRAM_BOT_TOKEN`, your API key(s), `DEFAULT_TIMEZONE` (e.g. `Europe/London`) and an `ACCESS_PASSWORD` (generate one with `openssl rand -base64 18`).

### 4. Run

```bash
docker compose up -d --build
```

Open your bot in Telegram and send the password. The bot deletes that message and unlocks your account for good. Then send `/start`.

### Access control

- **Password** (`ACCESS_PASSWORD`): anyone who writes to the bot is asked for it once, in a private chat. Give it to the people you want to share the bot with. Five wrong tries lock that user out for an hour. Changing the password signs out everyone who unlocked with the old one.
- **Allowlist** (`ALLOWED_USER_IDS`): Telegram user ids that never need the password. If you set neither option, the bot only replies with the sender's user id, which helps you fill in the list.

Everyone who has access gets their own separate task list.

## Deployment

The bot only needs to make outgoing connections, so it runs anywhere Docker runs: a small VPS, a home server or a Raspberry Pi. No domain, open port or certificate is needed in the default **polling** mode.

### Polling (default)

Leave `WEBHOOK_URL` empty. The bot keeps a connection open to Telegram and fetches new messages itself. This is the simplest setup and works behind NAT and firewalls.

### Webhook (optional)

If you have a domain with HTTPS, Telegram can push updates to the bot instead:

1. Set `WEBHOOK_URL=https://todo.example.com` and a random `WEBHOOK_SECRET` (`openssl rand -hex 32`).
2. Route HTTPS traffic for that domain to the container's port `8080` with a reverse proxy (Caddy, Traefik, nginx) or a tunnel (e.g. Cloudflare Tunnel). Telegram only delivers webhooks over HTTPS with a valid certificate.
3. If you use Docker Compose with a proxy on the same host, uncomment the `ports` section in `docker-compose.yml`.

The webhook is served at `/telegram/webhook`, and `/health` answers for health checks.

### Platforms like Dokploy, Coolify, CapRover

Create an application from this repository using the `Dockerfile` (or `docker-compose.yml`), add the variables from `.env.example` in the platform's environment settings, and mount a persistent volume at `/data`. For webhook mode, attach your domain to container port `8080` and set `WEBHOOK_URL` to it.

### Updating

```bash
git pull
docker compose up -d --build
```

### Backups

Everything lives in one SQLite file in the `/data` volume. To copy it out:

```bash
docker compose cp bot:/data/todo.db ./todo-backup.db
```

## Configuration

All settings are environment variables; see [`.env.example`](.env.example) for the full list with comments.

| Variable | Default | Notes |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | (required) | From @BotFather |
| `ACCESS_PASSWORD` | empty | Asked once from every new user |
| `ALLOWED_USER_IDS` | empty | Telegram user ids that skip the password |
| `LLM_PROVIDER` | `auto` | `auto`, `anthropic`, `openai` or `none` |
| `ANTHROPIC_MODEL` | `claude-opus-5-5` | `claude-haiku-5-5` is cheaper and fine for most lists |
| `ANTHROPIC_EFFORT` | `low` | `low`, `medium`, `high` |
| `OPENAI_MODEL` | `gpt-5.4-mini` | Any chat model with function calling |
| `TRANSCRIBE_MODEL` | `gpt-4o-mini-transcribe` | E.g. `gpt-4o-transcribe`, `whisper-1`, or `whisper-large-v3` on Groq |
| `DEFAULT_TIMEZONE` | `UTC` | IANA name; each user can change theirs with `/tz` |
| `WEBHOOK_URL` | empty | Empty = polling |

## Costs and privacy

You run your own copy with your own keys, so nothing passes through anyone else's server. Each message you send is one short API request (a few if it involves several actions), and voice messages are billed per minute of audio by the transcription service. Task text and the last few messages of the conversation go to the AI provider you configured. Audio goes to the transcription service and is never stored by the bot.

## Development

```bash
python -m venv .venv
. .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
python -m pytest
python -m bot               # reads settings from the environment
```

Project layout:

```text
bot/
  __main__.py       startup, polling/webhook
  config.py         environment settings
  db.py             SQLite storage
  handlers.py       Telegram commands, messages, buttons
  agent.py          one AI conversation turn
  llm/              Anthropic and OpenAI tool-calling loops, tool definitions
  simple_parser.py  rule-based parser used without AI
  scheduler.py      reminders and the morning summary
  transcribe.py     speech to text
```

## License

[MIT](LICENSE)
