"""
Admin-only handlers (only work when the message sender is ADMIN_ID):

Commands:
  /addtask     — post a new task to a channel
  /pending     — list users awaiting approval
  /setaccounts — change number of approved Reddit accounts for a user
  /log         — show completed task log
  /broadcast   — send a message to all approved workers

Callback queries:
  approve1_<uid>  — approve user with 1 Reddit account
  approve2_<uid>  — approve user with 2 Reddit accounts
  reject_<uid>    — reject user
"""

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ContextTypes, CommandHandler, MessageHandler,
    CallbackQueryHandler, ConversationHandler, filters
)
from telegram.constants import ParseMode

from . import database as db
from .config import ADMIN_ID
from . import messages

# ── Guard decorator ───────────────────────────────────────────────────────────

def admin_only(func):
    """Silently ignore commands from non-admin users."""
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if update.effective_user.id != ADMIN_ID:
            return
        return await func(update, context)
    return wrapper


# ── Conversation states for /addtask ─────────────────────────────────────────
ASK_TYPE, ASK_CHANNEL, ASK_DESC, ASK_URL = range(4)


# ── /addtask conversation ─────────────────────────────────────────────────────
@admin_only
async def cmd_addtask(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📝 <b>Add Task — Step 1 of 4</b>\n\n"
        "What type of task?\n"
        "Reply with <code>comment</code> or <code>post</code>",
        parse_mode=ParseMode.HTML
    )
    return ASK_TYPE


async def addtask_type(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip().lower()
    if text not in ("comment", "post"):
        await update.message.reply_text("Please reply with <code>comment</code> or <code>post</code>.",
                                        parse_mode=ParseMode.HTML)
        return ASK_TYPE

    context.user_data["task_type"] = text
    await update.message.reply_text(
        "📝 <b>Step 2 of 4</b>\n\n"
        "Send the <b>channel username or chat ID</b> where the task should be posted.\n"
        "Example: <code>@myredditchannel</code> or <code>-1001234567890</code>",
        parse_mode=ParseMode.HTML
    )
    return ASK_CHANNEL


async def addtask_channel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["channel"] = update.message.text.strip()
    await update.message.reply_text(
        "📝 <b>Step 3 of 4</b>\n\n"
        "Write the <b>task description</b>.\n"
        "Be specific — workers will read this before claiming.",
        parse_mode=ParseMode.HTML
    )
    return ASK_DESC


async def addtask_desc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["description"] = update.message.text.strip()
    await update.message.reply_text(
        "📝 <b>Step 4 of 4</b>\n\n"
        "Send the <b>Reddit target URL</b> for this task.\n"
        "Example: <code>https://www.reddit.com/r/example/comments/abc/</code>",
        parse_mode=ParseMode.HTML
    )
    return ASK_URL


async def addtask_url(update: Update, context: ContextTypes.DEFAULT_TYPE):
    reddit_url = update.message.text.strip()

    task_type   = context.user_data["task_type"]
    channel     = context.user_data["channel"]
    description = context.user_data["description"]

    # Persist task (no message_id yet)
    task_id = await db.create_task(task_type, description, reddit_url)
    task = await db.get_task(task_id)

    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("🙋 Claim Task", callback_data=f"claim_{task_id}")
    ]])

    try:
        sent = await update.message.bot.send_message(
            chat_id=channel,
            text=messages.task_message(task, status="open"),
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard
        )
        await db.set_task_message(task_id, sent.message_id, sent.chat_id)
        await update.message.reply_text(
            f"✅ <b>Task #{task_id} posted</b> to {channel}!",
            parse_mode=ParseMode.HTML
        )
    except Exception as e:
        await update.message.reply_text(
            f"❌ Could not post to {channel}.\n"
            f"Make sure the bot is an admin in that channel.\n\nError: {e}"
        )

    context.user_data.clear()
    return ConversationHandler.END


async def addtask_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text("Task creation cancelled.")
    return ConversationHandler.END


# ── Approval callbacks ────────────────────────────────────────────────────────
async def callback_approve(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != ADMIN_ID:
        await query.answer("Not authorised.", show_alert=True)
        return
    await query.answer()

    parts = query.data.split("_")
    # approve1_uid  or  approve2_uid
    accounts = int(parts[0].replace("approve", ""))
    uid = int(parts[1])

    await db.set_user_status(uid, "approved", reddit_accounts=accounts)

    try:
        await context.bot.send_message(
            chat_id=uid,
            text=(
                f"🎉 <b>Your account has been approved!</b>\n\n"
                f"You have <b>{accounts} Reddit account(s)</b> approved.\n"
                f"Use /tasks to see available work."
            ),
            parse_mode=ParseMode.HTML
        )
    except Exception:
        pass  # User may have blocked the bot

    await query.edit_message_text(
        f"✅ User <code>{uid}</code> approved with {accounts} Reddit account(s).",
        parse_mode=ParseMode.HTML
    )


async def callback_reject(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != ADMIN_ID:
        await query.answer("Not authorised.", show_alert=True)
        return
    await query.answer()

    uid = int(query.data.split("_")[1])
    await db.set_user_status(uid, "rejected")

    try:
        await context.bot.send_message(
            chat_id=uid,
            text=(
                "❌ <b>Your verification was not approved.</b>\n\n"
                "If you believe this is a mistake, please contact the admin."
            ),
            parse_mode=ParseMode.HTML
        )
    except Exception:
        pass

    await query.edit_message_text(
        f"❌ User <code>{uid}</code> rejected.",
        parse_mode=ParseMode.HTML
    )


# ── /pending ──────────────────────────────────────────────────────────────────
@admin_only
async def cmd_pending(update: Update, context: ContextTypes.DEFAULT_TYPE):
    pending = await db.get_pending_users()
    if not pending:
        await update.message.reply_text("📭 No pending verification requests.")
        return

    for u in pending:
        keyboard = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("✅ Approve (1)", callback_data=f"approve1_{u['telegram_id']}"),
                InlineKeyboardButton("✅✅ Approve (2)", callback_data=f"approve2_{u['telegram_id']}"),
            ],
            [InlineKeyboardButton("❌ Reject", callback_data=f"reject_{u['telegram_id']}")]
        ])
        cqs = u["cqs_proof"]
        cqs_display = cqs if not cqs.startswith("AgA") else "(photo sent separately)"
        await update.message.reply_text(
            f"👤 @{u['username']} (ID: <code>{u['telegram_id']}</code>)\n"
            f"🔗 Reddit: {u['reddit_profile']}\n"
            f"🧾 CQS: {cqs_display}\n"
            f"📅 Applied: {u['created_at']}",
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard
        )
        # Forward photo if cqs_proof is a file_id
        if cqs.startswith("AgA") or (len(cqs) > 40 and " " not in cqs and "/" not in cqs):
            try:
                await update.message.bot.send_photo(
                    chat_id=ADMIN_ID,
                    photo=cqs,
                    caption=f"CQS screenshot for user {u['telegram_id']}"
                )
            except Exception:
                pass


# ── /setaccounts ──────────────────────────────────────────────────────────────
@admin_only
async def cmd_setaccounts(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Usage: /setaccounts <telegram_id> <1|2>"""
    args = context.args
    if len(args) != 2:
        await update.message.reply_text(
            "Usage: <code>/setaccounts &lt;telegram_id&gt; &lt;1 or 2&gt;</code>",
            parse_mode=ParseMode.HTML
        )
        return
    try:
        uid = int(args[0])
        count = int(args[1])
        assert count in (1, 2)
    except (ValueError, AssertionError):
        await update.message.reply_text("Invalid arguments. Count must be 1 or 2.")
        return

    await db.set_user_status(uid, "approved", reddit_accounts=count)
    await update.message.reply_text(
        f"✅ User <code>{uid}</code> now has <b>{count}</b> approved Reddit account(s).",
        parse_mode=ParseMode.HTML
    )


# ── /log ──────────────────────────────────────────────────────────────────────
@admin_only
async def cmd_log(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = await db.get_completed_log(limit=20)
    if not rows:
        await update.message.reply_text("📭 No completed tasks yet.")
        return

    lines = ["📋 <b>Completed Task Log (last 20)</b>\n"]
    for r in rows:
        lines.append(
            f"• Task #{r['task_id']} — @{r['username']} — {r['completed_at'][:16]}\n"
            f"  {r['submission_url']}"
        )
    await update.message.reply_text(
        "\n".join(lines), parse_mode=ParseMode.HTML
    )


# ── /broadcast ────────────────────────────────────────────────────────────────
@admin_only
async def cmd_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Usage: /broadcast <message text>"""
    if not context.args:
        await update.message.reply_text(
            "Usage: <code>/broadcast Your message here</code>",
            parse_mode=ParseMode.HTML
        )
        return

    text = " ".join(context.args)
    approved = await db.get_approved_users()
    sent = 0
    for u in approved:
        try:
            await context.bot.send_message(
                chat_id=u["telegram_id"],
                text=f"📢 <b>Admin announcement:</b>\n\n{text}",
                parse_mode=ParseMode.HTML
            )
            sent += 1
        except Exception:
            pass

    await update.message.reply_text(f"✅ Broadcast sent to {sent} approved worker(s).")


# ── /adminhelp ────────────────────────────────────────────────────────────────
@admin_only
async def cmd_adminhelp(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🛠 <b>Admin Commands</b>\n\n"
        "/addtask — post a new task to a channel\n"
        "/pending — review pending verification requests\n"
        "/setaccounts &lt;uid&gt; &lt;1|2&gt; — set approved Reddit accounts for a user\n"
        "/log — view completed task log\n"
        "/broadcast &lt;message&gt; — message all approved workers\n"
        "/adminhelp — show this help",
        parse_mode=ParseMode.HTML
    )


# ── Register all admin handlers ───────────────────────────────────────────────
def register(app):
    """Attach all admin handlers to the Application."""
    # /addtask conversation (admin only — guarded inside handlers)
    app.add_handler(ConversationHandler(
        entry_points=[CommandHandler("addtask", cmd_addtask)],
        states={
            ASK_TYPE:    [MessageHandler(filters.TEXT & ~filters.COMMAND, addtask_type)],
            ASK_CHANNEL: [MessageHandler(filters.TEXT & ~filters.COMMAND, addtask_channel)],
            ASK_DESC:    [MessageHandler(filters.TEXT & ~filters.COMMAND, addtask_desc)],
            ASK_URL:     [MessageHandler(filters.TEXT & ~filters.COMMAND, addtask_url)],
        },
        fallbacks=[CommandHandler("cancel", addtask_cancel)],
    ))

    app.add_handler(CommandHandler("pending", cmd_pending))
    app.add_handler(CommandHandler("setaccounts", cmd_setaccounts))
    app.add_handler(CommandHandler("log", cmd_log))
    app.add_handler(CommandHandler("broadcast", cmd_broadcast))
    app.add_handler(CommandHandler("adminhelp", cmd_adminhelp))

    # Approval/rejection buttons
    app.add_handler(CallbackQueryHandler(callback_approve, pattern=r"^approve[12]_\d+$"))
    app.add_handler(CallbackQueryHandler(callback_reject, pattern=r"^reject_\d+$"))
