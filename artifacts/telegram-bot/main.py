"""
Reddit Task Management Bot — entry point.

Features added in v2:
  - Edit-timer system: workers post a random comment first, then
    receive the real content only after the configured hours have elapsed.
  - Draft queue + batch send: admin builds up tasks as drafts and
    posts them all to the channel at once via /sendall or the Send All button.

Run with:  python main.py
"""

import logging
import asyncio
from telegram import BotCommand
from telegram.ext import Application

from src.config import BOT_TOKEN, ADMIN_ID
from src import database as db
from src import handlers_user, handlers_admin
from src import messages

# ── Logging setup ─────────────────────────────────────────────────────────────
logging.basicConfig(
    format="%(asctime)s | %(levelname)-8s | %(name)s — %(message)s",
    level=logging.INFO,
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)


# ── Periodic job: fire edit reminders ────────────────────────────────────────
async def check_edit_reminders(context) -> None:
    """
    Runs every 60 seconds.
    Finds any claims whose edit timer has elapsed but whose edit reminder
    has not been sent yet, then DMs the worker the real content to edit to.
    """
    due_claims = await db.get_due_edit_claims()
    for claim in due_claims:
        try:
            await context.bot.send_message(
                chat_id    = claim["telegram_id"],
                text       = messages.edit_reminder(
                                 task_id      = claim["task_id"],
                                 real_content = claim["real_content"],
                                 reddit_url   = claim["reddit_url"]
                             ),
                parse_mode = "HTML"
            )
            await db.mark_edit_notified(claim["id"])
            logger.info(
                "Edit reminder sent for task #%s to user %s",
                claim["task_id"], claim["telegram_id"]
            )
        except Exception as e:
            logger.warning(
                "Could not send edit reminder to %s: %s",
                claim["telegram_id"], e
            )


# ── Post-init: DB + commands + job queue ─────────────────────────────────────
async def post_init(app: Application) -> None:
    """Called once after the bot successfully connects to Telegram."""
    await db.init_db()
    logger.info("Database initialised.")

    # Register the command menu users see in Telegram
    await app.bot.set_my_commands([
        BotCommand("start",    "Welcome & instructions"),
        BotCommand("verify",   "Submit verification (Reddit + CQS)"),
        BotCommand("mystatus", "Check your approval status"),
        BotCommand("tasks",    "View open tasks (approved workers only)"),
        BotCommand("submit",   "Submit completed task link"),
        BotCommand("cancel",   "Cancel current conversation"),
    ])
    logger.info("Bot commands registered.")

    # Schedule the edit-reminder checker to run every 60 seconds
    app.job_queue.run_repeating(
        check_edit_reminders,
        interval = 60,   # seconds
        first    = 10,   # start 10 s after boot to let the bot settle
    )
    logger.info("Edit-reminder job scheduled (every 60 s).")


# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    logger.info("Starting Reddit Task Bot v2…")

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .build()
    )

    # Admin handlers must be registered first so their callbacks take priority
    handlers_admin.register(app)
    handlers_user.register(app)

    logger.info("Handlers registered. Polling…")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
