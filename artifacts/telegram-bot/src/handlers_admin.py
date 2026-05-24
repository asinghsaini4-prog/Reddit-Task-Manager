"""
Admin-only handlers (v3):

Commands:
  /addtask     — 7-step wizard, saves task as draft
  /drafts      — show queued drafts with Send All button
  /sendall     — post all drafts to their channels at once
  /pending     — list users awaiting approval
  /admin_stats — analytics dashboard
  /strike      — add a strike to a worker (3 = auto-blacklist)
  /unblacklist — remove blacklist from a user
  /setaccounts — change approved Reddit account count
  /log         — completed task log
  /broadcast   — message all approved workers
  /restart     — safely restart the bot process
  /adminhelp   — full command list

Callbacks:
  approve1_<uid>      — approve with 1 account
  approve2_<uid>      — approve with 2 accounts
  reject_<uid>        — reject user
  sendall_confirm     — fire all drafts
  deletedraft_<id>    — delete a single draft
  markpaid_<claim_id> — mark payment as paid
  markpending_<id>    — mark payment as pending
  wdone_<wid>         — mark withdrawal done
  wreject_<wid>       — reject withdrawal
"""

import os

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


# ── /addtask conversation states ──────────────────────────────────────────────
(
    ASK_TYPE,
    ASK_CHANNEL,
    ASK_DESC,
    ASK_URL,
    ASK_RANDOM_COMMENT,
    ASK_REAL_CONTENT,
    ASK_EDIT_HOURS,
    ASK_PRICE,
) = range(8)


# ── /addtask conversation ─────────────────────────────────────────────────────
@admin_only
async def cmd_addtask(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📝 <b>Add Task — Step 1 of 8</b>\n\n"
        "What type of task?\n"
        "Reply <code>comment</code> or <code>post</code>",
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
        "📝 <b>Step 2 of 8</b>\n\n"
        "Send the <b>channel username or chat ID</b>.\n"
        "Example: <code>@mychannel</code> or <code>-1001234567890</code>",
        parse_mode=ParseMode.HTML
    )
    return ASK_CHANNEL


async def addtask_channel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["channel"] = update.message.text.strip()
    await update.message.reply_text(
        "📝 <b>Step 3 of 8</b>\n\n"
        "Write the <b>task description</b> (shown publicly in the channel).",
        parse_mode=ParseMode.HTML
    )
    return ASK_DESC


async def addtask_desc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["description"] = update.message.text.strip()
    await update.message.reply_text(
        "📝 <b>Step 4 of 8</b>\n\n"
        "Send the <b>Reddit target URL</b>.",
        parse_mode=ParseMode.HTML
    )
    return ASK_URL


async def addtask_url(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["reddit_url"] = update.message.text.strip()
    await update.message.reply_text(
        "📝 <b>Step 5 of 8 — Initial Random Comment</b>\n\n"
        "What <b>dummy comment</b> should workers post <i>immediately</i> after claiming?\n\n"
        "The real edit content will stay hidden until the timer fires.",
        parse_mode=ParseMode.HTML
    )
    return ASK_RANDOM_COMMENT


async def addtask_random_comment(update: Update,
                                  context: ContextTypes.DEFAULT_TYPE):
    context.user_data["random_comment"] = update.message.text.strip()
    await update.message.reply_text(
        "📝 <b>Step 6 of 8 — Real Edit Content</b>\n\n"
        "What is the <b>real content</b> workers should edit their comment to?\n\n"
        "⚠️ Workers will only receive this after the edit timer fires.",
        parse_mode=ParseMode.HTML
    )
    return ASK_REAL_CONTENT


async def addtask_real_content(update: Update,
                                context: ContextTypes.DEFAULT_TYPE):
    context.user_data["real_content"] = update.message.text.strip()
    await update.message.reply_text(
        "📝 <b>Step 7 of 8 — Edit Timer</b>\n\n"
        "After how many <b>hours</b> should workers edit their comment?\n"
        "Reply with a number, e.g. <code>8</code> or <code>10</code>",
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
            "❌ Please send a positive number, e.g. <code>8</code>",
            parse_mode=ParseMode.HTML
        )
        return ASK_EDIT_HOURS

    context.user_data["edit_after_hours"] = hours

    # Suggest a default price based on task type
    task_type    = context.user_data.get("task_type", "comment")
    default_pay  = int(db.PAYOUT_POST if task_type == "post" else db.PAYOUT_COMMENT)

    await update.message.reply_text(
        f"📝 <b>Step 8 of 8 — Task Payout</b>\n\n"
        f"How much (₹) should workers earn for completing this task?\n\n"
        f"Suggested for <b>{task_type}</b>: <code>{default_pay}</code>\n"
        f"Send a number, e.g. <code>15</code>",
        parse_mode=ParseMode.HTML
    )
    return ASK_PRICE


async def addtask_price(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Step 8 — set the payout and save the draft."""
    try:
        price = float(update.message.text.strip())
        if price <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "❌ Please send a positive number, e.g. <code>10</code>",
            parse_mode=ParseMode.HTML
        )
        return ASK_PRICE

    task_id = await db.create_task(
        task_type        = context.user_data["task_type"],
        description      = context.user_data["description"],
        reddit_url       = context.user_data["reddit_url"],
        target_channel   = context.user_data["channel"],
        random_comment   = context.user_data["random_comment"],
        real_content     = context.user_data["real_content"],
        edit_after_hours = context.user_data["edit_after_hours"],
        task_payout      = price,
    )
    context.user_data.clear()

    await update.message.reply_text(
        f"✅ <b>Draft #{task_id} saved!</b> (Payout: ₹{price:.0f})\n\n"
        f"Use /drafts to see all queued tasks, then /sendall to post them.",
        parse_mode=ParseMode.HTML
    )
    return ConversationHandler.END


async def addtask_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text("Task creation cancelled.")
    return ConversationHandler.END


# ── /drafts ───────────────────────────────────────────────────────────────────
@admin_only
async def cmd_drafts(update: Update, context: ContextTypes.DEFAULT_TYPE):
    drafts = await db.get_draft_tasks()
    if not drafts:
        await update.message.reply_text(
            "📭 No draft tasks queued. Use /addtask to create one."
        )
        return

    lines = [f"📋 <b>{len(drafts)} Draft Task(s) Queued</b>\n"]
    for t in drafts:
        lines.append(messages.draft_summary(t))

    await update.message.reply_text(
        "\n\n".join(lines), parse_mode=ParseMode.HTML
    )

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

    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton(
            f"🚀 Send All {len(drafts)} Task(s) to Channel(s)",
            callback_data="sendall_confirm"
        )
    ]])
    await update.message.reply_text(
        "Ready to publish all drafts?", reply_markup=keyboard
    )


# ── /sendall ──────────────────────────────────────────────────────────────────
@admin_only
async def cmd_sendall(update: Update, context: ContextTypes.DEFAULT_TYPE):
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
    drafts   = await db.get_draft_tasks()
    if not drafts:
        await reply_fn("📭 No draft tasks to send.")
        return

    sent_ok  = []
    sent_err = []
    for task in drafts:
        channel  = task.get("target_channel", "")
        payout   = task.get("task_payout") or 10
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("🙋 Claim Task", callback_data=f"claim_{task['id']}")
        ]])
        try:
            msg = await bot.send_message(
                chat_id      = channel,
                text         = messages.task_message(task, status="open", payout=payout),
                parse_mode   = ParseMode.HTML,
                reply_markup = keyboard
            )
            await db.set_task_message(task["id"], msg.message_id, msg.chat_id)
            sent_ok.append(task["id"])
        except Exception as e:
            sent_err.append((task["id"], str(e)))

    result = []
    if sent_ok:
        result.append("✅ Posted: Task(s) " + ", ".join(f"#{i}" for i in sent_ok))
    for tid, err in sent_err:
        result.append(f"❌ Task #{tid} failed: {err}")

    await reply_fn(
        "<b>Send All complete</b>\n\n" + "\n".join(result),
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


# ── Approval / rejection callbacks ────────────────────────────────────────────
async def callback_approve(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != ADMIN_ID:
        await query.answer("Not authorised.", show_alert=True)
        return
    await query.answer()

    parts    = query.data.split("_")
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
        f"✅ User <code>{uid}</code> approved with {accounts} account(s).",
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
                "Contact the admin if you believe this is a mistake."
            ),
            parse_mode = ParseMode.HTML
        )
    except Exception:
        pass

    await query.edit_message_text(
        f"❌ User <code>{uid}</code> rejected.", parse_mode=ParseMode.HTML
    )


# ── Payment callbacks ─────────────────────────────────────────────────────────
async def callback_markpaid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != ADMIN_ID:
        await query.answer("Not authorised.", show_alert=True)
        return
    await query.answer()
    claim_id = int(query.data.split("_")[1])
    await db.mark_claim_paid(claim_id)
    await query.edit_message_reply_markup(reply_markup=None)
    await query.message.reply_text(
        f"💚 Claim #{claim_id} marked as <b>Paid</b>.", parse_mode=ParseMode.HTML
    )


async def callback_markpending(update: Update,
                                context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != ADMIN_ID:
        await query.answer("Not authorised.", show_alert=True)
        return
    await query.answer()
    claim_id = int(query.data.split("_")[1])
    await db.mark_claim_pending(claim_id)
    await query.edit_message_reply_markup(reply_markup=None)
    await query.message.reply_text(
        f"🟡 Claim #{claim_id} marked as <b>Pending</b>.", parse_mode=ParseMode.HTML
    )


# ── Withdrawal callbacks ───────────────────────────────────────────────────────
async def callback_wdone(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != ADMIN_ID:
        await query.answer("Not authorised.", show_alert=True)
        return
    await query.answer()

    wid  = int(query.data.split("_")[1])
    # Fetch withdrawal to know how much to deduct
    async with __import__("aiosqlite").connect(db.DB_PATH) as conn:
        conn.row_factory = __import__("aiosqlite").Row
        async with conn.execute(
            "SELECT * FROM withdrawals WHERE id = ?", (wid,)
        ) as cur:
            w = dict(await cur.fetchone() or {})

    if w:
        await db.deduct_wallet_balance(w["telegram_id"], w["amount"])
        await db.set_withdrawal_status(wid, "done")
        try:
            await context.bot.send_message(
                chat_id    = w["telegram_id"],
                text       = (
                    f"💸 <b>Withdrawal #{wid} processed!</b>\n"
                    f"₹{w['amount']:.2f} has been sent to you."
                ),
                parse_mode = ParseMode.HTML
            )
        except Exception:
            pass

    await query.edit_message_text(
        f"✅ Withdrawal #{wid} marked as done.", parse_mode=ParseMode.HTML
    )


async def callback_wreject(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    First click: prompt admin to type a decline reason.
    Admin should then use /rejectwithdraw <wid> <reason>.
    """
    query = update.callback_query
    if update.effective_user.id != ADMIN_ID:
        await query.answer("Not authorised.", show_alert=True)
        return
    await query.answer()

    wid = int(query.data.split("_")[1])
    await query.edit_message_reply_markup(reply_markup=None)
    await query.message.reply_text(
        f"📝 To decline withdrawal <b>#{wid}</b>, send:\n\n"
        f"<code>/rejectwithdraw {wid} your reason here</code>",
        parse_mode=ParseMode.HTML
    )


@admin_only
async def cmd_rejectwithdraw(update: Update,
                              context: ContextTypes.DEFAULT_TYPE):
    """
    Usage: /rejectwithdraw <withdrawal_id> <reason>
    Marks withdrawal rejected and DMs the worker the reason.
    """
    args = context.args
    if len(args) < 2:
        await update.message.reply_text(
            "Usage: <code>/rejectwithdraw &lt;id&gt; &lt;reason&gt;</code>",
            parse_mode=ParseMode.HTML
        )
        return

    try:
        wid = int(args[0])
    except ValueError:
        await update.message.reply_text("❌ Withdrawal ID must be a number.")
        return

    reason = " ".join(args[1:])

    import aiosqlite as _aio
    async with _aio.connect(db.DB_PATH) as conn:
        conn.row_factory = _aio.Row
        async with conn.execute(
            "SELECT * FROM withdrawals WHERE id = ?", (wid,)
        ) as cur:
            w = dict(await cur.fetchone() or {})

    if not w:
        await update.message.reply_text(f"❌ Withdrawal #{wid} not found.")
        return

    await db.set_withdrawal_status(wid, "rejected")
    try:
        await context.bot.send_message(
            chat_id    = w["telegram_id"],
            text       = (
                f"❌ <b>Withdrawal #{wid} declined</b>\n\n"
                f"<b>Reason:</b> {reason}\n\n"
                "If you think this is a mistake, contact the admin."
            ),
            parse_mode = ParseMode.HTML
        )
    except Exception:
        pass

    await update.message.reply_text(
        f"❌ Withdrawal #{wid} rejected.\n<b>Reason sent:</b> {reason}",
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
        cqs         = u.get("cqs_proof") or ""
        cqs_display = cqs if not cqs.startswith("AgA") else "(photo sent separately)"
        await update.message.reply_text(
            f"👤 @{u['username']} (ID: <code>{u['telegram_id']}</code>)\n"
            f"🔗 Reddit: {u.get('reddit_profile', 'N/A')}\n"
            f"🧾 CQS: {cqs_display}\n"
            f"📅 Applied: {u['created_at']}",
            parse_mode   = ParseMode.HTML,
            reply_markup = keyboard
        )
        if cqs.startswith("AgA") or (len(cqs) > 40 and " " not in cqs and "/" not in cqs):
            try:
                await context.bot.send_photo(
                    chat_id = ADMIN_ID,
                    photo   = cqs,
                    caption = f"CQS screenshot for user {u['telegram_id']}"
                )
            except Exception:
                pass


# ── /admin_stats ──────────────────────────────────────────────────────────────
@admin_only
async def cmd_admin_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    s = await db.get_admin_stats()
    await update.message.reply_text(
        f"📊 <b>Admin Dashboard</b>\n"
        f"{'─' * 28}\n"
        f"📋 Tasks posted today:    <b>{s['tasks_today']}</b>\n"
        f"✅ Completed today:       <b>{s['completed_today']}</b>\n"
        f"⏳ Pending proofs:        <b>{s['pending_proofs']}</b>\n"
        f"💰 Total paid out (₹):   <b>₹{s['total_payouts']:.2f}</b>\n"
        f"👥 Active workers today:  <b>{s['active_workers_today']}</b>\n"
        f"🏅 Total approved workers:<b>{s['total_approved']}</b>\n"
        f"💸 Pending withdrawals:   <b>{s['pending_withdrawals']}</b>",
        parse_mode=ParseMode.HTML
    )


# ── /strike ───────────────────────────────────────────────────────────────────
@admin_only
async def cmd_strike(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Usage: /strike <telegram_id> [reason]"""
    args = context.args
    if not args:
        await update.message.reply_text(
            "Usage: <code>/strike &lt;telegram_id&gt; [reason]</code>",
            parse_mode=ParseMode.HTML
        )
        return

    try:
        uid = int(args[0])
    except ValueError:
        await update.message.reply_text("❌ Telegram ID must be a number.")
        return

    reason       = " ".join(args[1:]) if len(args) > 1 else "No reason given"
    new_strikes  = await db.add_strike(uid)
    blacklisted  = new_strikes >= 3

    await update.message.reply_text(
        f"⚠️ Strike added to user <code>{uid}</code>\n"
        f"Total strikes: <b>{new_strikes}/3</b>"
        f"{chr(10) + '🚫 User has been BLACKLISTED.' if blacklisted else ''}",
        parse_mode=ParseMode.HTML
    )

    # Notify the worker
    try:
        msg = (
            f"⚠️ <b>You received a strike.</b>\n"
            f"Reason: {reason}\n"
            f"Strikes: {new_strikes}/3\n\n"
        )
        if blacklisted:
            msg += "🚫 <b>Your account has been blacklisted.</b> Contact admin for appeal."
        else:
            msg += f"{3 - new_strikes} more strike(s) will result in blacklisting."
        await context.bot.send_message(
            chat_id=uid, text=msg, parse_mode=ParseMode.HTML
        )
    except Exception:
        pass


# ── /unblacklist ──────────────────────────────────────────────────────────────
@admin_only
async def cmd_unblacklist(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Usage: /unblacklist <telegram_id>"""
    if not context.args:
        await update.message.reply_text(
            "Usage: <code>/unblacklist &lt;telegram_id&gt;</code>",
            parse_mode=ParseMode.HTML
        )
        return
    try:
        uid = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Telegram ID must be a number.")
        return

    await db.set_blacklist(uid, False)
    await update.message.reply_text(
        f"✅ User <code>{uid}</code> has been removed from the blacklist.",
        parse_mode=ParseMode.HTML
    )
    try:
        await context.bot.send_message(
            chat_id    = uid,
            text       = "✅ Your account blacklist has been lifted. You can claim tasks again.",
            parse_mode = ParseMode.HTML
        )
    except Exception:
        pass


# ── /setaccounts ──────────────────────────────────────────────────────────────
@admin_only
async def cmd_setaccounts(update: Update, context: ContextTypes.DEFAULT_TYPE):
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
    await update.message.reply_text(f"✅ Broadcast sent to {sent} worker(s).")


# ── /openclaims & /closeclaims ────────────────────────────────────────────────

@admin_only
async def cmd_openclaims(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Usage: /openclaims <task_id> [@user1 @user2 ...]

    Opens a task for claiming.
    If one or more @usernames are given, ONLY those users can claim it.
    If no usernames are given, all approved workers can claim.
    """
    if not context.args:
        await update.message.reply_text(
            "Usage:\n"
            "<code>/openclaims &lt;task_id&gt;</code> — open for everyone\n"
            "<code>/openclaims &lt;task_id&gt; @user1 @user2</code> — restricted",
            parse_mode=ParseMode.HTML
        )
        return

    try:
        task_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Task ID must be a number.")
        return

    task = await db.get_task(task_id)
    if not task:
        await update.message.reply_text(f"❌ Task #{task_id} not found.")
        return
    if task["status"] not in ("open", "draft"):
        await update.message.reply_text(
            f"❌ Task #{task_id} is already {task['status']} — can't change claiming."
        )
        return

    # Parse optional username whitelist from remaining args
    raw_names   = context.args[1:]                                  # e.g. ["@alice", "bob"]
    usernames   = [u.lstrip("@").lower() for u in raw_names if u]  # strip @ and lowercase
    allowed_str = ",".join(usernames) if usernames else None        # None = open to all

    await db.set_task_claiming(task_id, True, allowed_str)

    # Update channel message button to "Claim Task"
    if task.get("message_id") and task.get("chat_id"):
        try:
            keyboard = InlineKeyboardMarkup([[
                InlineKeyboardButton("🙋 Claim Task", callback_data=f"claim_{task_id}")
            ]])
            await context.bot.edit_message_reply_markup(
                chat_id      = task["chat_id"],
                message_id   = task["message_id"],
                reply_markup = keyboard
            )
        except Exception:
            pass

    if usernames:
        names_display = " ".join(f"@{u}" for u in usernames)
        await update.message.reply_text(
            f"✅ <b>Task #{task_id} is now OPEN — restricted to:</b>\n"
            f"{names_display}\n\n"
            "Only these workers can click Claim Task.",
            parse_mode=ParseMode.HTML
        )
    else:
        await update.message.reply_text(
            f"✅ <b>Task #{task_id} claiming is now OPEN.</b>\n"
            "All approved workers can click Claim Task.",
            parse_mode=ParseMode.HTML
        )


@admin_only
async def cmd_closeclaims(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Usage: /closeclaims <task_id>
    Locks a task — workers see a popup telling them to wait.
    Updates the channel message button to show it's locked.
    """
    if not context.args:
        await update.message.reply_text(
            "Usage: <code>/closeclaims &lt;task_id&gt;</code>",
            parse_mode=ParseMode.HTML
        )
        return
    try:
        task_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Task ID must be a number.")
        return

    task = await db.get_task(task_id)
    if not task:
        await update.message.reply_text(f"❌ Task #{task_id} not found.")
        return

    await db.set_task_claiming(task_id, False)

    # Update channel message button to show locked state
    if task.get("message_id") and task.get("chat_id"):
        try:
            keyboard = InlineKeyboardMarkup([[
                InlineKeyboardButton("🔒 Claiming Paused", callback_data=f"claim_{task_id}")
            ]])
            await context.bot.edit_message_reply_markup(
                chat_id      = task["chat_id"],
                message_id   = task["message_id"],
                reply_markup = keyboard
            )
        except Exception:
            pass

    await update.message.reply_text(
        f"🔒 <b>Task #{task_id} claiming is now CLOSED.</b>\n"
        "Workers who tap the button will see a 'please wait' popup.",
        parse_mode=ParseMode.HTML
    )


# ── /restart ──────────────────────────────────────────────────────────────────
@admin_only
async def cmd_restart(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Safely restart the bot.
    All data is already persisted in SQLite so nothing is lost.
    The Replit workflow manager will automatically relaunch the process.
    """
    await update.message.reply_text(
        "🔄 <b>Bot is restarting…</b>\n\n"
        "All data has been saved. The bot will be back online in a few seconds.",
        parse_mode=ParseMode.HTML
    )
    # os._exit(0) terminates immediately; the workflow auto-restarts the process
    os._exit(0)


# ── /adminhelp ────────────────────────────────────────────────────────────────
@admin_only
async def cmd_adminhelp(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🛠 <b>Admin Commands</b>\n\n"
        "<b>Tasks</b>\n"
        "/addtask — create a task (saved as draft)\n"
        "/drafts — view queued drafts\n"
        "/sendall — post all drafts to channels\n\n"
        "<b>Workers</b>\n"
        "/pending — review pending verifications\n"
        "/setaccounts &lt;uid&gt; &lt;1|2&gt; — set approved accounts\n"
        "/strike &lt;uid&gt; [reason] — add a strike\n"
        "/unblacklist &lt;uid&gt; — remove blacklist\n\n"
        "<b>Analytics & Comms</b>\n"
        "/admin_stats — dashboard\n"
        "/log — completed task log\n"
        "/leaderboard — top referrers\n"
        "/broadcast &lt;message&gt; — message all workers\n\n"
        "<b>Task Claiming Control</b>\n"
        "/openclaims &lt;task_id&gt; — open a task for claiming\n"
        "/closeclaims &lt;task_id&gt; — lock a task (workers see 'wait' popup)\n\n"
        "<b>System</b>\n"
        "/restart — restart the bot\n"
        "/adminhelp — show this list",
        parse_mode=ParseMode.HTML
    )


# ── Register ──────────────────────────────────────────────────────────────────
def register(app):
    """Attach all admin handlers to the Application."""

    # /addtask — 8-step conversation
    app.add_handler(ConversationHandler(
        entry_points = [CommandHandler("addtask", cmd_addtask)],
        states = {
            ASK_TYPE:           [MessageHandler(filters.TEXT & ~filters.COMMAND, addtask_type)],
            ASK_CHANNEL:        [MessageHandler(filters.TEXT & ~filters.COMMAND, addtask_channel)],
            ASK_DESC:           [MessageHandler(filters.TEXT & ~filters.COMMAND, addtask_desc)],
            ASK_URL:            [MessageHandler(filters.TEXT & ~filters.COMMAND, addtask_url)],
            ASK_RANDOM_COMMENT: [MessageHandler(filters.TEXT & ~filters.COMMAND, addtask_random_comment)],
            ASK_REAL_CONTENT:   [MessageHandler(filters.TEXT & ~filters.COMMAND, addtask_real_content)],
            ASK_EDIT_HOURS:     [MessageHandler(filters.TEXT & ~filters.COMMAND, addtask_edit_hours)],
            ASK_PRICE:          [MessageHandler(filters.TEXT & ~filters.COMMAND, addtask_price)],
        },
        fallbacks = [CommandHandler("cancel", addtask_cancel)],
    ))

    app.add_handler(CommandHandler("drafts",       cmd_drafts))
    app.add_handler(CommandHandler("sendall",      cmd_sendall))
    app.add_handler(CommandHandler("pending",      cmd_pending))
    app.add_handler(CommandHandler("admin_stats",  cmd_admin_stats))
    app.add_handler(CommandHandler("strike",       cmd_strike))
    app.add_handler(CommandHandler("unblacklist",  cmd_unblacklist))
    app.add_handler(CommandHandler("setaccounts",  cmd_setaccounts))
    app.add_handler(CommandHandler("log",          cmd_log))
    app.add_handler(CommandHandler("broadcast",    cmd_broadcast))
    app.add_handler(CommandHandler("restart",         cmd_restart))
    app.add_handler(CommandHandler("adminhelp",       cmd_adminhelp))
    app.add_handler(CommandHandler("rejectwithdraw",  cmd_rejectwithdraw))
    app.add_handler(CommandHandler("openclaims",      cmd_openclaims))
    app.add_handler(CommandHandler("closeclaims",     cmd_closeclaims))
    # /clear is registered in handlers_user — works for admin too since cmd_clear
    # checks user.id == ADMIN_ID and shows the appropriate home screen.

    # Inline button callbacks
    app.add_handler(CallbackQueryHandler(callback_approve,    pattern=r"^approve[12]_\d+$"))
    app.add_handler(CallbackQueryHandler(callback_reject,     pattern=r"^reject_\d+$"))
    app.add_handler(CallbackQueryHandler(callback_sendall,    pattern=r"^sendall_confirm$"))
    app.add_handler(CallbackQueryHandler(callback_deletedraft,pattern=r"^deletedraft_\d+$"))
    app.add_handler(CallbackQueryHandler(callback_markpaid,   pattern=r"^markpaid_\d+$"))
    app.add_handler(CallbackQueryHandler(callback_markpending,pattern=r"^markpending_\d+$"))
    app.add_handler(CallbackQueryHandler(callback_wdone,      pattern=r"^wdone_\d+$"))
    app.add_handler(CallbackQueryHandler(callback_wreject,    pattern=r"^wreject_\d+$"))
