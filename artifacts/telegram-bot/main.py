"""
Reddit Task Management Bot — entry point (v3).

Periodic background jobs:
  - check_edit_reminders  (every 60 s) — DM workers when edit timer fires
  - check_expired_claims  (every 60 s) — reopen tasks whose proof deadline passed

Run with:  python main.py
"""

import logging
from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application

from src.config import BOT_TOKEN, ADMIN_ID
from src import database as db
from src import handlers_user, handlers_admin
from src import messages

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    format="%(asctime)s | %(levelname)-8s | %(name)s — %(message)s",
    level=logging.INFO,
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)


# ── Periodic job: send edit reminders ────────────────────────────────────────
async def check_edit_reminders(context) -> None:
    """
    Runs every 60 s.
    Finds claims whose edit timer elapsed but reminder not yet sent,
    then DMs the worker the real content to edit to.
    """
    due_claims = await db.get_due_edit_claims()
    for claim in due_claims:
        task_id   = claim["task_id"]
        worker_id = claim["telegram_id"]
        try:
            task = await db.get_task(task_id)

            # Preferred: edit the original DM task card to show real content + keep button
            dm_msg_id = claim.get("dm_message_id")
            edited    = False
            if dm_msg_id and task:
                try:
                    keyboard = InlineKeyboardMarkup([[
                        InlineKeyboardButton(
                            "✅ Task Done",
                            callback_data=f"taskdone_{task_id}"
                        )
                    ]])
                    await context.bot.edit_message_text(
                        chat_id      = worker_id,
                        message_id   = dm_msg_id,
                        text         = messages.claim_dm_after_edit(
                                           task, claim["real_content"]
                                       ),
                        parse_mode   = "HTML",
                        reply_markup = keyboard
                    )
                    edited = True
                except Exception:
                    pass  # Fall through to sending a new DM

            # Fallback: send a new DM reminder if editing failed
            if not edited:
                await context.bot.send_message(
                    chat_id    = worker_id,
                    text       = messages.edit_reminder(
                                     task_id      = task_id,
                                     real_content = claim["real_content"],
                                     reddit_url   = claim["reddit_url"],
                                 ),
                    parse_mode = "HTML"
                )

            await db.mark_edit_notified(claim["id"])
            logger.info(
                "Edit reminder sent: task #%s → user %s (edited=%s)",
                task_id, worker_id, edited
            )
        except Exception as e:
            logger.warning(
                "Could not send edit reminder to %s: %s", worker_id, e
            )


# ── Periodic job: auto-reopen expired claims ──────────────────────────────────
async def check_expired_claims(context) -> None:
    """
    Runs every 60 s.
    If a worker claimed a task but didn't submit proof within the deadline,
    the task is automatically reopened for others to claim.
    """
    expired = await db.get_expired_claims()
    for claim in expired:
        task_id  = claim["task_id"]
        claim_id = claim["id"]

        await db.reopen_expired_task(task_id, claim_id)
        logger.info("Task #%s expired — reopened.", task_id)

        # Notify the worker whose claim expired
        try:
            await context.bot.send_message(
                chat_id    = claim["telegram_id"],
                text       = (
                    f"⏰ <b>Task #{task_id} expired</b>\n\n"
                    "You did not submit proof within the deadline.\n"
                    "The task has been reopened for others.\n\n"
                    "Use /tasks to find new available tasks."
                ),
                parse_mode = "HTML"
            )
        except Exception:
            pass

        # Restore the channel message to "open" with Claim button
        task = await db.get_task(task_id)
        if task and task.get("message_id") and task.get("chat_id"):
            try:
                keyboard = InlineKeyboardMarkup([[
                    InlineKeyboardButton(
                        "🙋 Claim Task",
                        callback_data=f"claim_{task_id}"
                    )
                ]])
                await context.bot.edit_message_text(
                    chat_id      = task["chat_id"],
                    message_id   = task["message_id"],
                    text         = messages.task_message(task, status="open"),
                    parse_mode   = "HTML",
                    reply_markup = keyboard
                )
            except Exception:
                pass

        # Notify admin
        try:
            await context.bot.send_message(
                chat_id    = ADMIN_ID,
                text       = (
                    f"⏰ <b>Task #{task_id} expired & reopened</b>\n"
                    f"Worker ID <code>{claim['telegram_id']}</code> missed the deadline."
                ),
                parse_mode = "HTML"
            )
        except Exception:
            pass


# ── Post-init ─────────────────────────────────────────────────────────────────
async def post_init(app: Application) -> None:
    """Runs once after the bot connects — sets up DB, commands, and jobs."""
    await db.init_db()
    logger.info("Database initialised.")

    # Log active license
    from src import license as lic
    lic_row = await db.get_bot_license()
    if lic_row:
        import datetime
        exp  = datetime.date.fromisoformat(lic_row["expires_at"])
        days = (exp - datetime.date.today()).days
        if days > 0:
            logger.info("License: %s plan — %d day(s) remaining", lic_row["plan"], days)
        else:
            logger.warning("License EXPIRED (%s) — features degraded to Basic", lic_row["expires_at"])
    else:
        logger.info("License: legacy mode (no plan activated — full access)")

    # Command menu (shown in Telegram client)
    await app.bot.set_my_commands([
        BotCommand("start",       "Welcome & instructions"),
        BotCommand("verify",      "Submit verification (Reddit + CQS)"),
        BotCommand("mystatus",    "Check your approval status"),
        BotCommand("tasks",       "View open tasks (approved workers only)"),
        BotCommand("submit",      "Submit completed task link"),
        BotCommand("user_stats",  "Your earnings, strikes & profile"),
        BotCommand("balance",     "Check wallet balance"),
        BotCommand("withdraw",    "Request a payout"),
        BotCommand("leaderboard", "Top referrers"),
        BotCommand("cancel",      "Cancel current conversation"),
    ])
    logger.info("Bot commands registered.")

    # Background jobs
    app.job_queue.run_repeating(check_edit_reminders, interval=60, first=10)
    app.job_queue.run_repeating(check_expired_claims, interval=60, first=15)
    logger.info("Background jobs scheduled.")


# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    logger.info("Starting Reddit Task Bot v3…")

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .build()
    )

    # Admin handlers first so their callbacks take priority over user handlers
    handlers_admin.register(app)
    handlers_user.register(app)

    logger.info("Handlers registered. Polling…")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
