"""
Admin-only handlers (only work when the message sender is ADMIN_ID):

Commands:
  /addtask    — wizard to build a task and save it as a draft
  /drafts     — show all queued draft tasks with Send All button
  /sendall    — post every draft task to its channel at once
  /pending    — list users awaiting approval with approve/reject buttons
  /setaccounts <uid> <1|2> — change approved Reddit account count
  /log        — show completed task log
  /broadcast  — message all approved workers
  /adminhelp  — show admin command list

Callback queries:
  approve1_<uid>   — approve with 1 Reddit account
  approve2_<uid>   — approve with 2 Reddit accounts
  reject_<uid>     — reject user
  sendall_confirm  — fire all drafts to their channels
  deletedraft_<id> — remove a single draft before sending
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
(
    ASK_TYPE,
    ASK_CHANNEL,
    ASK_DESC,
    ASK_URL,
    ASK_RANDOM_COMMENT,
    ASK_REAL_CONTENT,
    ASK_EDIT_HOURS,
) = range(7)


# ── /addtask conversation ─────────────────────────────────────────────────────
@admin_only
async def cmd_addtask(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📝 <b>Add Task — Step 1 of 7</b>\n\n"
        "What type of task?\n"
        "Reply with <code>comment</code> or <code>post</code>",
        parse_mode=ParseMode.HTML
    )
    return ASK_TYPE


async def addtask_type(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip().lower()
    if text not in ("comment", "post"):
        await update.message.reply_text(
            "Please reply with <code>comment</code> or <code>post</code>.",
            parse_mode=ParseMode.HTML
        )
        return ASK_TYPE

    context.user_data["task_type"] = text
    await update.message.reply_text(
        "📝 <b>Step 2 of 7</b>\n\n"
        "Send the <b>channel username or chat ID</b> where the task will be posted.\n"
        "Example: <code>@myredditchannel</code> or <code>-1001234567890</code>",
        parse_mode=ParseMode.HTML
    )
    return ASK_CHANNEL


async def addtask_channel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["channel"] = update.message.text.strip()
    await update.message.reply_text(
        "📝 <b>Step 3 of 7</b>\n\n"
        "Write the <b>task description</b> (shown publicly in the channel).\n"
        "Be specific — workers will read this before claiming.",
        parse_mode=ParseMode.HTML
    )
    return ASK_DESC


async def addtask_desc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["description"] = update.message.text.strip()
    await update.message.reply_text(
        "📝 <b>Step 4 of 7</b>\n\n"
        "Send the <b>Reddit target URL</b> for this task.\n"
        "Example: <code>https://www.reddit.com/r/example/comments/abc/</code>",
        parse_mode=ParseMode.HTML
    )
    return ASK_URL


async def addtask_url(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["reddit_url"] = update.message.text.strip()
    await update.message.reply_text(
        "📝 <b>Step 5 of 7 — Initial Random Comment</b>\n\n"
        "What <b>random/dummy comment</b> should workers post <i>first</i>?\n\n"
        "Workers will post this immediately after claiming. "
        "The real edit content will be hidden until the timer fires.",
        parse_mode=ParseMode.HTML
    )
    return ASK_RANDOM_COMMENT


async def addtask_random_comment(update: Update,
                                  context: ContextTypes.DEFAULT_TYPE):
    context.user_data["random_comment"] = update.message.text.strip()
    await update.message.reply_text(
        "📝 <b>Step 6 of 7 — Real Edit Content</b>\n\n"
        "What is the <b>real content</b> workers should edit their comment to?\n\n"
        "⚠️ This will be kept hidden from workers until the edit timer fires.",
        parse_mode=ParseMode.HTML
    )
    return ASK_REAL_CONTENT


async def addtask_real_content(update: Update,
                                context: ContextTypes.DEFAULT_TYPE):
    context.user_data["real_content"] = update.message.text.strip()
    await update.message.reply_text(
        "📝 <b>Step 7 of 7 — Edit Timer</b>\n\n"
        "After how many <b>hours</b> should workers edit their comment?\n"
        "Reply with a number, e.g. <code>8</code> or <code>10</code>\n\n"
        "Workers will receive the real content only when this timer expires.",
        parse_mode=ParseMode.HTML
    )
    return ASK_EDIT_HOURS


async def addtask_edit_hours(update: Update,
                              context: ContextTypes.DEFAULT_TYPE):
    try:
        hours = float(update.message.text.strip())
        if hours <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "❌ Please send a positive number of hours, e.g. <code>8</code>",
            parse_mode=ParseMode.HTML
        )
        return ASK_EDIT_HOURS

    task_id = await db.create_task(
        task_type      = context.user_data["task_type"],
        description    = context.user_data["description"],
        reddit_url     = context.user_data["reddit_url"],
        target_channel = context.user_data["channel"],
        random_comment = context.user_data["random_comment"],
        real_content   = context.user_data["real_content"],
        edit_after_hours = hours,
    )
    context.user_data.clear()

    await update.message.reply_text(
        f"✅ <b>Draft #{task_id} saved!</b>\n\n"
        f"Use /drafts to see all queued tasks, then /sendall to post them all at once.",
        parse_mode=ParseMode.HTML
    )
    return ConversationHandler.END


async def addtask_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text("Task creation cancelled.")
    return ConversationHandler.END


# ── /drafts — show queued tasks ───────────────────────────────────────────────
@admin_only
async def cmd_drafts(update: Update, context: ContextTypes.DEFAULT_TYPE):
    drafts = await db.get_draft_tasks()
    if not drafts:
        await update.message.reply_text(
            "📭 No draft tasks queued.\n"
            "Use /addtask to create one."
        )
        return

    lines = [f"📋 <b>{len(drafts)} Draft Task(s) Queued</b>\n"]
    for t in drafts:
        lines.append(messages.draft_summary(t))

    # Show each draft with a delete button, plus a "Send All" button at the end
    await update.message.reply_text(
        "\n\n".join(lines),
        parse_mode=ParseMode.HTML
    )

    # Per-draft delete buttons
    for t in drafts:
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton(
                f"🗑 Delete Draft #{t['id']}",
                callback_data=f"deletedraft_{t['id']}"
            )
        ]])
        await update.message.reply_text(
            f"Draft #{t['id']}: {t['description'][:80]}",
            reply_markup=keyboard
        )

    # The big Send All button
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton(
            f"🚀 Send All {len(drafts)} Task(s) to Channel(s)",
            callback_data="sendall_confirm"
        )
    ]])
    await update.message.reply_text(
        "Ready to publish all drafts?",
        reply_markup=keyboard
    )


# ── /sendall — post all drafts at once ───────────────────────────────────────
@admin_only
async def cmd_sendall(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Shortcut command — same as clicking the Send All button."""
    await _do_sendall(update.message.reply_text, context.bot)


async def callback_sendall(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != ADMIN_ID:
        await query.answer("Not authorised.", show_alert=True)
        return
    await query.answer()
    await query.edit_message_reply_markup(reply_markup=None)
    await _do_sendall(query.message.reply_text, context.bot)


async def _do_sendall(reply_fn, bot):
    """Core logic: fetch all drafts and post each to its channel."""
    drafts = await db.get_draft_tasks()
    if not drafts:
        await reply_fn("📭 No draft tasks to send.")
        return

    sent_ok  = []
    sent_err = []

    for task in drafts:
        channel = task.get("target_channel", "")
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("🙋 Claim Task", callback_data=f"claim_{task['id']}")
        ]])
        try:
            msg = await bot.send_message(
                chat_id      = channel,
                text         = messages.task_message(task, status="open"),
                parse_mode   = ParseMode.HTML,
                reply_markup = keyboard
            )
            await db.set_task_message(task["id"], msg.message_id, msg.chat_id)
            sent_ok.append(task["id"])
        except Exception as e:
            sent_err.append((task["id"], str(e)))

    result_lines = []
    if sent_ok:
        ids = ", ".join(f"#{i}" for i in sent_ok)
        result_lines.append(f"✅ Posted: Task(s) {ids}")
    for tid, err in sent_err:
        result_lines.append(f"❌ Task #{tid} failed: {err}")

    await reply_fn(
        "<b>Send All complete</b>\n\n" + "\n".join(result_lines),
        parse_mode=ParseMode.HTML
    )


# ── Delete draft callback ─────────────────────────────────────────────────────
async def callback_deletedraft(update: Update,
                                context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != ADMIN_ID:
        await query.answer("Not authorised.", show_alert=True)
        return
    await query.answer()

    task_id = int(query.data.split("_")[1])
    await db.delete_draft_task(task_id)
    await query.edit_message_text(f"🗑 Draft #{task_id} deleted.")


# ── Approval callbacks ────────────────────────────────────────────────────────
async def callback_approve(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != ADMIN_ID:
        await query.answer("Not authorised.", show_alert=True)
        return
    await query.answer()

    parts    = query.data.split("_")           # approve1_uid or approve2_uid
    accounts = int(parts[0].replace("approve", ""))
    uid      = int(parts[1])

    await db.set_user_status(uid, "approved", reddit_accounts=accounts)

    try:
        await context.bot.send_message(
            chat_id    = uid,
            text       = (
                f"🎉 <b>Your account has been approved!</b>\n\n"
                f"You have <b>{accounts} Reddit account(s)</b> approved.\n"
                f"Use /tasks to see available work."
            ),
            parse_mode = ParseMode.HTML
        )
    except Exception:
        pass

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
            chat_id    = uid,
            text       = (
                "❌ <b>Your verification was not approved.</b>\n\n"
                "If you believe this is a mistake, please contact the admin."
            ),
            parse_mode = ParseMode.HTML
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
        cqs         = u["cqs_proof"]
        cqs_display = cqs if not cqs.startswith("AgA") else "(photo sent separately)"
        await update.message.reply_text(
            f"👤 @{u['username']} (ID: <code>{u['telegram_id']}</code>)\n"
            f"🔗 Reddit: {u['reddit_profile']}\n"
            f"🧾 CQS: {cqs_display}\n"
            f"📅 Applied: {u['created_at']}",
            parse_mode   = ParseMode.HTML,
            reply_markup = keyboard
        )
        # Forward photo if cqs_proof looks like a file_id
        if cqs.startswith("AgA") or (len(cqs) > 40 and " " not in cqs and "/" not in cqs):
            try:
                await update.message.bot.send_photo(
                    chat_id = ADMIN_ID,
                    photo   = cqs,
                    caption = f"CQS screenshot for user {u['telegram_id']}"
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
        uid   = int(args[0])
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
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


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

    text     = " ".join(context.args)
    approved = await db.get_approved_users()
    sent     = 0
    for u in approved:
        try:
            await context.bot.send_message(
                chat_id    = u["telegram_id"],
                text       = f"📢 <b>Admin announcement:</b>\n\n{text}",
                parse_mode = ParseMode.HTML
            )
            sent += 1
        except Exception:
            pass

    await update.message.reply_text(
        f"✅ Broadcast sent to {sent} approved worker(s)."
    )


# ── /adminhelp ────────────────────────────────────────────────────────────────
@admin_only
async def cmd_adminhelp(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🛠 <b>Admin Commands</b>\n\n"
        "/addtask — create a task (saves as draft)\n"
        "/drafts — view all queued drafts\n"
        "/sendall — post all drafts to their channels at once\n"
        "/pending — review pending verification requests\n"
        "/setaccounts &lt;uid&gt; &lt;1|2&gt; — set approved Reddit accounts\n"
        "/log — view completed task log\n"
        "/broadcast &lt;message&gt; — message all approved workers\n"
        "/adminhelp — show this help",
        parse_mode=ParseMode.HTML
    )


# ── Register all admin handlers ───────────────────────────────────────────────
def register(app):
    """Attach all admin handlers to the Application."""

    # /addtask — 7-step conversation
    app.add_handler(ConversationHandler(
        entry_points = [CommandHandler("addtask", cmd_addtask)],
        states = {
            ASK_TYPE:          [MessageHandler(filters.TEXT & ~filters.COMMAND, addtask_type)],
            ASK_CHANNEL:       [MessageHandler(filters.TEXT & ~filters.COMMAND, addtask_channel)],
            ASK_DESC:          [MessageHandler(filters.TEXT & ~filters.COMMAND, addtask_desc)],
            ASK_URL:           [MessageHandler(filters.TEXT & ~filters.COMMAND, addtask_url)],
            ASK_RANDOM_COMMENT:[MessageHandler(filters.TEXT & ~filters.COMMAND, addtask_random_comment)],
            ASK_REAL_CONTENT:  [MessageHandler(filters.TEXT & ~filters.COMMAND, addtask_real_content)],
            ASK_EDIT_HOURS:    [MessageHandler(filters.TEXT & ~filters.COMMAND, addtask_edit_hours)],
        },
        fallbacks = [CommandHandler("cancel", addtask_cancel)],
    ))

    app.add_handler(CommandHandler("drafts",      cmd_drafts))
    app.add_handler(CommandHandler("sendall",     cmd_sendall))
    app.add_handler(CommandHandler("pending",     cmd_pending))
    app.add_handler(CommandHandler("setaccounts", cmd_setaccounts))
    app.add_handler(CommandHandler("log",         cmd_log))
    app.add_handler(CommandHandler("broadcast",   cmd_broadcast))
    app.add_handler(CommandHandler("adminhelp",   cmd_adminhelp))

    # Inline button callbacks
    app.add_handler(CallbackQueryHandler(callback_approve,    pattern=r"^approve[12]_\d+$"))
    app.add_handler(CallbackQueryHandler(callback_reject,     pattern=r"^reject_\d+$"))
    app.add_handler(CallbackQueryHandler(callback_sendall,    pattern=r"^sendall_confirm$"))
    app.add_handler(CallbackQueryHandler(callback_deletedraft,pattern=r"^deletedraft_\d+$"))
