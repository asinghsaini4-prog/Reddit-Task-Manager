"""
User-facing handlers:
  /start        — welcome message
  /verify       — submit Reddit profile + CQS proof
  /tasks        — list open tasks (approved users only)
  /submit       — submit completed Reddit link
  /mystatus     — check own verification status

Callback queries:
  claim_<task_id>  — claim an open task
"""

import math
import datetime
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ContextTypes, CommandHandler, MessageHandler,
    CallbackQueryHandler, ConversationHandler, filters
)
from telegram.constants import ParseMode

from . import database as db
from .config import ADMIN_ID, CLAIM_COOLDOWN_MINUTES
from . import messages

# ── Conversation states for /verify ──────────────────────────────────────────
ASK_REDDIT, ASK_CQS = range(2)


# ── /start ────────────────────────────────────────────────────────────────────
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    await update.message.reply_text(
        f"👋 Welcome, <b>{user.first_name}</b>!\n\n"
        "This bot manages Reddit tasks for our team.\n\n"
        "<b>Getting started:</b>\n"
        "1. Use /verify to submit your Reddit profile & CQS proof\n"
        "2. Wait for admin approval\n"
        "3. Once approved, use /tasks to see available work\n\n"
        "<b>Commands:</b>\n"
        "/verify — submit verification\n"
        "/mystatus — check your approval status\n"
        "/tasks — view open tasks (approved users only)\n"
        "/submit — submit a completed task link",
        parse_mode=ParseMode.HTML
    )


# ── /mystatus ─────────────────────────────────────────────────────────────────
async def cmd_mystatus(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_row = await db.get_user(update.effective_user.id)
    if not user_row:
        await update.message.reply_text(
            "You have not submitted a verification yet. Use /verify to apply."
        )
        return

    status_icon = {"pending": "⏳", "approved": "✅", "rejected": "❌"}.get(
        user_row["status"], "❓"
    )
    accounts = user_row.get("reddit_accounts", 1)
    await update.message.reply_text(
        f"{status_icon} <b>Status:</b> {user_row['status'].upper()}\n"
        f"🔗 <b>Reddit:</b> {user_row['reddit_profile']}\n"
        f"🧾 <b>Approved accounts:</b> {accounts}",
        parse_mode=ParseMode.HTML
    )


# ── /verify conversation ──────────────────────────────────────────────────────
async def cmd_verify(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_row = await db.get_user(update.effective_user.id)
    if user_row and user_row["status"] == "approved":
        await update.message.reply_text(messages.already_verified())
        return ConversationHandler.END

    await update.message.reply_text(
        "📋 <b>Verification — Step 1 of 2</b>\n\n"
        "Please send your Reddit profile URL.\n"
        "Example: <code>https://www.reddit.com/user/yourname</code>",
        parse_mode=ParseMode.HTML
    )
    return ASK_REDDIT


async def received_reddit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    if "reddit.com/user/" not in text:
        await update.message.reply_text(
            "❌ That doesn't look like a valid Reddit profile URL.\n"
            "Please send a link like: https://www.reddit.com/user/yourname"
        )
        return ASK_REDDIT

    context.user_data["reddit_profile"] = text
    await update.message.reply_text(
        "📋 <b>Verification — Step 2 of 2</b>\n\n"
        "Now send your <b>CQS screenshot or link</b>.\n"
        "You can paste a URL or send an image.",
        parse_mode=ParseMode.HTML
    )
    return ASK_CQS


async def received_cqs(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Accept either a photo or a text/URL
    if update.message.photo:
        cqs_proof = update.message.photo[-1].file_id  # highest resolution
    elif update.message.text:
        cqs_proof = update.message.text.strip()
    else:
        await update.message.reply_text(
            "Please send either an image or a URL as your CQS proof."
        )
        return ASK_CQS

    user = update.effective_user
    reddit_profile = context.user_data.get("reddit_profile", "")

    await db.upsert_user(
        telegram_id=user.id,
        username=user.username or user.first_name,
        reddit_profile=reddit_profile,
        cqs_proof=cqs_proof
    )

    await update.message.reply_text(
        messages.verification_received(),
        parse_mode=ParseMode.HTML
    )

    # Notify admin
    await context.bot.send_message(
        chat_id=ADMIN_ID,
        text=(
            f"🆕 <b>New verification request</b>\n\n"
            f"👤 User: @{user.username or user.first_name} (ID: <code>{user.id}</code>)\n"
            f"🔗 Reddit: {reddit_profile}\n"
            f"🧾 CQS proof: {cqs_proof if not cqs_proof.startswith('AgA') else '(photo, see below)'}"
        ),
        parse_mode=ParseMode.HTML
    )

    # If proof is a photo file_id, also forward the photo to admin
    if update.message.photo:
        await context.bot.send_photo(
            chat_id=ADMIN_ID,
            photo=cqs_proof,
            caption=f"CQS screenshot from user ID {user.id}"
        )

    # Show admin action buttons
    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "✅ Approve (1 account)",
                callback_data=f"approve1_{user.id}"
            ),
            InlineKeyboardButton(
                "✅✅ Approve (2 accounts)",
                callback_data=f"approve2_{user.id}"
            ),
        ],
        [
            InlineKeyboardButton(
                "❌ Reject",
                callback_data=f"reject_{user.id}"
            )
        ]
    ])
    await context.bot.send_message(
        chat_id=ADMIN_ID,
        text=f"What would you like to do with this user?",
        reply_markup=keyboard
    )

    return ConversationHandler.END


async def verify_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Verification cancelled. Use /verify to try again.")
    return ConversationHandler.END


# ── /tasks ────────────────────────────────────────────────────────────────────
async def cmd_tasks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_row = await db.get_user(update.effective_user.id)
    if not user_row or user_row["status"] != "approved":
        await update.message.reply_text(
            messages.not_approved(), parse_mode=ParseMode.HTML
        )
        return

    async with __import__("aiosqlite").connect(db.DB_PATH) as conn:
        conn.row_factory = __import__("aiosqlite").Row
        async with conn.execute(
            "SELECT * FROM tasks WHERE status = 'open' ORDER BY created_at DESC LIMIT 10"
        ) as cur:
            open_tasks = [dict(r) for r in await cur.fetchall()]

    if not open_tasks:
        await update.message.reply_text("📭 No open tasks right now. Check back soon!")
        return

    for task in open_tasks:
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("🙋 Claim Task", callback_data=f"claim_{task['id']}")
        ]])
        await update.message.reply_text(
            messages.task_message(task, status="open"),
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard
        )


# ── Claim callback ────────────────────────────────────────────────────────────
async def callback_claim(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    user = update.effective_user
    task_id = int(query.data.split("_")[1])

    # Must be approved
    user_row = await db.get_user(user.id)
    if not user_row or user_row["status"] != "approved":
        await query.answer(
            "🚫 You are not an approved worker.", show_alert=True
        )
        return

    # Check task still open
    task = await db.get_task(task_id)
    if not task or task["status"] != "open":
        await query.answer("This task is no longer available.", show_alert=True)
        return

    # Rate-limit check
    reddit_accounts = user_row.get("reddit_accounts", 1)
    recent = await db.recent_claims_count(user.id, CLAIM_COOLDOWN_MINUTES)

    if recent >= reddit_accounts:
        if reddit_accounts == 1:
            # Calculate minutes left in cooldown
            async with __import__("aiosqlite").connect(db.DB_PATH) as conn:
                async with conn.execute("""
                    SELECT claimed_at FROM claims
                    WHERE telegram_id = ?
                    ORDER BY claimed_at DESC LIMIT 1
                """, (user.id,)) as cur:
                    row = await cur.fetchone()
                if row:
                    claimed_at = datetime.datetime.fromisoformat(row[0])
                    elapsed = (datetime.datetime.utcnow() - claimed_at).total_seconds() / 60
                    remaining = math.ceil(CLAIM_COOLDOWN_MINUTES - elapsed)
                    await query.answer(
                        f"⏳ Wait {remaining} more minute(s) before claiming again.",
                        show_alert=True
                    )
                else:
                    await query.answer(messages.claim_limit_reached(), show_alert=True)
        else:
            await query.answer(messages.claim_limit_reached(), show_alert=True)
        return

    # Claim it
    await db.create_claim(task_id, user.id)
    await db.set_task_status(task_id, "claimed")

    # Edit the channel message to show "claimed"
    if task.get("message_id") and task.get("chat_id"):
        try:
            await context.bot.edit_message_text(
                chat_id=task["chat_id"],
                message_id=task["message_id"],
                text=messages.task_message(task, status="claimed"),
                parse_mode=ParseMode.HTML
            )
        except Exception:
            pass  # message may not be editable (e.g. too old)

    await query.answer("✅ Task claimed! Now complete it and use /submit to send the link.", show_alert=True)

    # DM the user instructions
    await context.bot.send_message(
        chat_id=user.id,
        text=(
            f"✅ <b>You claimed Task #{task_id}!</b>\n\n"
            f"📋 {task['description']}\n"
            f"🔗 Target: {task['reddit_url']}\n\n"
            f"Once done, reply with:\n"
            f"<code>/submit {task_id} https://reddit.com/r/.../your-comment</code>"
        ),
        parse_mode=ParseMode.HTML
    )

    # Notify admin (worker username only visible here)
    await context.bot.send_message(
        chat_id=ADMIN_ID,
        text=messages.task_message_admin_note(task, user.username or user.first_name),
        parse_mode=ParseMode.HTML
    )


# ── /submit ───────────────────────────────────────────────────────────────────
async def cmd_submit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    user_row = await db.get_user(user.id)

    if not user_row or user_row["status"] != "approved":
        await update.message.reply_text(
            messages.not_approved(), parse_mode=ParseMode.HTML
        )
        return

    # Expected: /submit <task_id> <reddit_url>
    args = context.args
    if len(args) < 2:
        await update.message.reply_text(
            "Usage: <code>/submit &lt;task_id&gt; &lt;reddit_url&gt;</code>\n"
            "Example: <code>/submit 5 https://reddit.com/r/...</code>",
            parse_mode=ParseMode.HTML
        )
        return

    try:
        task_id = int(args[0])
    except ValueError:
        await update.message.reply_text("❌ Task ID must be a number.")
        return

    submission_url = args[1].strip()
    if "reddit.com" not in submission_url:
        await update.message.reply_text(
            "❌ Please provide a valid Reddit URL."
        )
        return

    task = await db.get_task(task_id)
    if not task:
        await update.message.reply_text(f"❌ Task #{task_id} not found.")
        return

    claim = await db.get_claim_for_task(task_id)
    if not claim or claim["telegram_id"] != user.id:
        await update.message.reply_text(
            "❌ You haven't claimed this task, or it's already been completed."
        )
        return

    # Mark completed
    await db.complete_claim(task_id, user.id, submission_url)
    await db.set_task_status(task_id, "completed")

    # Edit channel message
    if task.get("message_id") and task.get("chat_id"):
        try:
            await context.bot.edit_message_text(
                chat_id=task["chat_id"],
                message_id=task["message_id"],
                text=messages.task_message(task, status="completed",
                                           submission_url=submission_url),
                parse_mode=ParseMode.HTML
            )
        except Exception:
            pass

    await update.message.reply_text(
        f"🎉 <b>Task #{task_id} marked as completed!</b>\n"
        f"Submission: {submission_url}",
        parse_mode=ParseMode.HTML
    )

    # Admin notification
    await context.bot.send_message(
        chat_id=ADMIN_ID,
        text=(
            f"✅ <b>Task #{task_id} completed</b> by "
            f"@{user.username or user.first_name} (ID: <code>{user.id}</code>)\n"
            f"Submission: {submission_url}"
        ),
        parse_mode=ParseMode.HTML
    )


# ── Register all user handlers ────────────────────────────────────────────────
def register(app):
    """Attach all user handlers to the Application."""
    # /verify conversation
    app.add_handler(ConversationHandler(
        entry_points=[CommandHandler("verify", cmd_verify)],
        states={
            ASK_REDDIT: [MessageHandler(filters.TEXT & ~filters.COMMAND, received_reddit)],
            ASK_CQS: [
                MessageHandler(filters.PHOTO, received_cqs),
                MessageHandler(filters.TEXT & ~filters.COMMAND, received_cqs),
            ],
        },
        fallbacks=[CommandHandler("cancel", verify_cancel)],
    ))

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("mystatus", cmd_mystatus))
    app.add_handler(CommandHandler("tasks", cmd_tasks))
    app.add_handler(CommandHandler("submit", cmd_submit))
    app.add_handler(CallbackQueryHandler(callback_claim, pattern=r"^claim_\d+$"))
