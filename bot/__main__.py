"""Entry point: python -m bot"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand
from aiohttp import web

from .cleanup import TrackSentMessages
from .config import ConfigError, load_config
from .db import Database
from .handlers import setup_router
from .llm import make_provider
from .scheduler import run_scheduler
from .transcribe import Transcriber

log = logging.getLogger("bot")

COMMANDS = [
    BotCommand(command="today", description="Today and overdue"),
    BotCommand(command="tomorrow", description="Tomorrow's tasks"),
    BotCommand(command="week", description="Next 7 days"),
    BotCommand(command="all", description="All open tasks"),
    BotCommand(command="someday", description="Tasks without a date"),
    BotCommand(command="add", description="Add tasks without AI"),
    BotCommand(command="delete", description="Delete tasks"),
    BotCommand(command="clear", description="Delete tasks and wipe the chat"),
    BotCommand(command="settings", description="Timezone, summary, reminders"),
    BotCommand(command="forget", description="Clear conversation memory"),
    BotCommand(command="help", description="How to use the bot"),
]


async def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # keep request URLs (which contain the bot token) out of the logs
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)

    try:
        cfg = load_config()
    except ConfigError as exc:
        log.error("Configuration error: %s", exc)
        sys.exit(2)

    db = Database(cfg.database_path)
    await db.connect()

    llm = make_provider(cfg) if cfg.ai_enabled else None
    transcriber = (
        Transcriber(cfg.transcribe_api_key, cfg.transcribe_model, cfg.transcribe_base_url)
        if cfg.voice_enabled else None
    )
    log.info("AI: %s | voice: %s | allowed users: %d | mode: %s",
             cfg.llm_provider, "on" if transcriber and llm else "off",
             len(cfg.allowed_user_ids), "webhook" if cfg.webhook_url else "polling")
    if cfg.access_password:
        log.info("new users must send ACCESS_PASSWORD once")
    elif not cfg.allowed_user_ids:
        log.warning("neither ALLOWED_USER_IDS nor ACCESS_PASSWORD is set: "
                    "the bot will only reply with the sender's user id")

    bot = Bot(cfg.telegram_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    bot.session.middleware(TrackSentMessages(db))  # remembers message ids for /clear
    dp = Dispatcher()
    dp.include_router(setup_router(cfg, db, llm, transcriber))

    try:
        await bot.set_my_commands(COMMANDS)
    except Exception:
        log.warning("could not set the command menu", exc_info=True)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows
            pass

    scheduler = asyncio.create_task(run_scheduler(bot, db, stop))
    try:
        if cfg.webhook_url:
            await run_webhook(cfg, bot, dp, stop)
        else:
            await bot.delete_webhook(drop_pending_updates=False)
            polling = asyncio.create_task(dp.start_polling(bot, handle_signals=False))
            await asyncio.wait({polling, asyncio.create_task(stop.wait())},
                               return_when=asyncio.FIRST_COMPLETED)
            await dp.stop_polling()
    finally:
        stop.set()
        await scheduler
        await bot.session.close()
        await db.close()
        log.info("stopped")


async def run_webhook(cfg, bot: Bot, dp: Dispatcher, stop: asyncio.Event) -> None:
    from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application

    path = "/telegram/webhook"
    app = web.Application()
    app.router.add_get("/health", lambda _: web.json_response({"ok": True}))
    app.router.add_get("/", lambda _: web.Response(text="ok"))
    SimpleRequestHandler(dispatcher=dp, bot=bot, secret_token=cfg.webhook_secret).register(app, path=path)
    setup_application(app, dp, bot=bot)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", cfg.webhook_port)
    await site.start()
    await bot.set_webhook(cfg.webhook_url + path, secret_token=cfg.webhook_secret,
                          allowed_updates=dp.resolve_used_update_types())
    log.info("webhook listening on :%d", cfg.webhook_port)
    try:
        await stop.wait()
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
