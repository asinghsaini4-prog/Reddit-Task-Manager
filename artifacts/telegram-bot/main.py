"""
Reddit Task Management Bot — entry point.

Run with:  python main.py
"""

import asyncio
import logging
from telegram.ext import Application

from src.config import BOT_TOKEN
from src import database as db
from src import handlers_user, handlers_admin

# ── Logging setup ─────────────────────────────────────────────────────────────
logging.basicConfig(
    format="%(asctime)s | %(levelname)-8s | %(name)s — %(message)s",
    level=logging.INFO,
)
# Silence overly-verbose telegram internals
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)


async def post_init(app: Application):
    """Called once after the bot connects — initialise the database."""
    await db.init_db()
    logger.info("Database initialised.")

    # Set bot commands visible in the Telegram menu
    from telegram import BotCommand
    await app.bot.set_my_commands([
        BotCommand("start",     "Welcome & instructions"),
        BotCommand("verify",    "Submit verification (Reddit + CQS)"),
        BotCommand("mystatus",  "Check your approval status"),
        BotCommand("tasks",     "View open tasks (approved workers only)"),
        BotCommand("submit",    "Submit completed task link"),
        BotCommand("cancel",    "Cancel current conversation"),
    ])
    logger.info("Bot commands registered.")


def main():
    logger.info("Starting Reddit Task Bot…")

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .build()
    )

    # Register handlers — admin handlers first so admin callbacks take priority
    handlers_admin.register(app)
    handlers_user.register(app)

    logger.info("Handlers registered. Polling…")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
