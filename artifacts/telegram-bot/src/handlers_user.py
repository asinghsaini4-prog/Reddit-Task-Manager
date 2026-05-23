"""
User-facing handlers (v3):

Commands:
  /start       — welcome; admin gets instant panel; approved workers skip verify prompt
  /verify      — submit Reddit profile + CQS (skipped if already approved)
  /mystatus    — check verification status
  /tasks       — list open tasks (approved, non-blacklisted workers only)
  /submit      — submit completed Reddit link
  /user_stats  — full worker profile: earnings, strikes, referrals, etc.
  /balance     — check wallet balance
  /withdraw    — request a withdrawal (conversation)
  /leaderboard — top referrers
  /cancel      — cancel active conversation

Callbacks:
  claim_<task_id> — claim an open task
"""

import os
import math
import datetime
import aiosqlite

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ContextTypes, CommandHandler, MessageHandler,
    CallbackQueryHandler, ConversationHandler, filters
)
from telegram.constants import ParseMode

from . import database as db
from .config import ADMIN_ID, CLAIM_COOLDOWN_MINUTES
from . import messages

# ── Conversation states ───────────────────────────────────────────────────────
ASK_REDDIT, ASK_CQS = 0, 1   # /verify
ASK_UPI_ID          = 2       # /withdraw — step 1: user sends their UPI ID


# ═══════════════════════════════════════════════════════════════════════════════
# /start — smart entry point
# ═══════════════════════════════════════════════════════════════════════════════

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Handles three cases:
      1. Admin → instant admin panel (no verification required)
      2. Already-approved worker → welcome back, skip verify
      3. New user (possibly with referral code) → normal onboarding
    """
    user = update.effective_user

    # ── Case 1: Admin fast start ───────────────────────────────────────────
    if user.id == ADMIN_ID:
        await update.message.reply_text(
            f"👑 <b>Admin Panel</b>\n\n"
            "Welcome back! Here are your admin commands:\n\n"
            "/addtask — create a new task (saved as draft)\n"
            "/drafts — view queued drafts\n"
            "/sendall — post all drafts to channels\n"
            "/pending — review pending verifications\n"
            "/admin_stats — analytics dashboard\n"
            "/log — completed task log\n"
            "/broadcast — message all approved workers\n"
            "/leaderboard — top referrers\n"
            "/adminhelp — full admin command list",
            parse_mode=ParseMode.HTML
        )
        return

    # ── Case 2: Already approved — no need to re-verify ───────────────────
    user_row = await db.get_user(user.id)
    if user_row and user_row["status"] == "approved":
        await update.message.reply_text(
            f"👋 Welcome back, <b>{user.first_name}</b>!\n\n"
            "You're already an approved worker.\n\n"
            "/tasks — see open tasks\n"
            "/user_stats — your profile & earnings\n"
            "/balance — check your wallet",
            parse_mode=ParseMode.HTML
        )
        return

    # ── Handle referral deep link: /start ref_<referrer_id> ───────────────
    if context.args:
        arg = context.args[0]
        if arg.startswith("ref_"):
            try:
                referrer_id = int(arg.split("_")[1])
                if referrer_id != user.id:
                    # Make sure user row exists before setting referred_by
                    await db.ensure_user_exists(user.id, user.username or user.first_name)
                    await db.set_referred_by(user.id, referrer_id)
            except (ValueError, IndexError):
                pass  # Bad referral code — ignore

    # ── Case 3: New / pending / rejected user — show onboarding ───────────
    await update.message.reply_text(
        f"👋 Welcome, <b>{user.first_name}</b>!\n\n"
        "This bot manages Reddit tasks for our team.\n\n"
        "<b>Getting started:</b>\n"
        "1️⃣ Use /verify to submit your Reddit profile & CQS proof\n"
        "2️⃣ Wait for admin approval\n"
        "3️⃣ Once approved, use /tasks to see available work\n\n"
        "<b>Commands:</b>\n"
        "/verify — submit verification\n"
        "/mystatus — check your approval status\n"
        "/tasks — view open tasks (approved users only)\n"
        "/submit — submit a completed task link\n"
        "/user_stats — your earnings & profile",
        parse_mode=ParseMode.HTML
    )


# ═══════════════════════════════════════════════════════════════════════════════
# /mystatus
# ═══════════════════════════════════════════════════════════════════════════════

async def cmd_mystatus(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_row = await db.get_user(update.effective_user.id)
    if not user_row:
        await update.message.reply_text(
            "You have not submitted a verification yet. Use /verify to apply."
        )
        return

    icon = {"pending": "⏳", "approved": "✅", "rejected": "❌"}.get(
        user_row["status"], "❓"
    )
    blacklist_note = "\n🚫 <b>Account blacklisted</b>" if user_row.get("is_blacklisted") else ""
    await update.message.reply_text(
        f"{icon} <b>Status:</b> {user_row['status'].upper()}{blacklist_note}\n"
        f"🔗 <b>Reddit:</b> {user_row.get('reddit_profile', 'N/A')}\n"
        f"🧾 <b>Approved accounts:</b> {user_row.get('reddit_accounts', 1)}\n"
        f"⚠️ <b>Strikes:</b> {user_row.get('strike_count', 0)}/3",
        parse_mode=ParseMode.HTML
    )


# ═══════════════════════════════════════════════════════════════════════════════
# /verify — 2-step conversation
# ═══════════════════════════════════════════════════════════════════════════════

async def cmd_verify(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Skip entirely if user is already approved (persistent verification)."""
    if update.effective_user.id == ADMIN_ID:
        await update.message.reply_text("Admins don't need to verify.")
        return ConversationHandler.END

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
    if update.message.photo:
        cqs_proof = update.message.photo[-1].file_id
    elif update.message.text:
        cqs_proof = update.message.text.strip()
    else:
        await update.message.reply_text(
            "Please send either an image or a URL as your CQS proof."
        )
        return ASK_CQS

    user           = update.effective_user
    reddit_profile = context.user_data.get("reddit_profile", "")

    await db.upsert_user(
        telegram_id    = user.id,
        username       = user.username or user.first_name,
        reddit_profile = reddit_profile,
        cqs_proof      = cqs_proof
    )
    await update.message.reply_text(
        messages.verification_received(), parse_mode=ParseMode.HTML
    )

    cqs_display = cqs_proof if not cqs_proof.startswith("AgA") else "(photo below)"
    await context.bot.send_message(
        chat_id    = ADMIN_ID,
        text       = (
            f"🆕 <b>New verification request</b>\n\n"
            f"👤 User: @{user.username or user.first_name} "
            f"(ID: <code>{user.id}</code>)\n"
            f"🔗 Reddit: {reddit_profile}\n"
            f"🧾 CQS: {cqs_display}"
        ),
        parse_mode = ParseMode.HTML
    )
    if update.message.photo:
        await context.bot.send_photo(
            chat_id = ADMIN_ID,
            photo   = cqs_proof,
            caption = f"CQS screenshot from user ID {user.id}"
        )

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Approve (1 acct)",  callback_data=f"approve1_{user.id}"),
            InlineKeyboardButton("✅✅ Approve (2 accts)", callback_data=f"approve2_{user.id}"),
        ],
        [InlineKeyboardButton("❌ Reject", callback_data=f"reject_{user.id}")]
    ])
    await context.bot.send_message(
        chat_id      = ADMIN_ID,
        text         = "What would you like to do with this user?",
        reply_markup = keyboard
    )
    return ConversationHandler.END


async def verify_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Verification cancelled. Use /verify to try again.")
    return ConversationHandler.END


# ═══════════════════════════════════════════════════════════════════════════════
# /user_stats — worker profile
# ═══════════════════════════════════════════════════════════════════════════════

async def cmd_user_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user    = update.effective_user
    stats   = await db.get_worker_stats(user.id)

    if not stats or not stats.get("status"):
        await update.message.reply_text(
            "You don't have a profile yet. Use /verify to get started."
        )
        return

    blacklist_line = "\n🚫 <b>Status: BLACKLISTED</b>" if stats.get("is_blacklisted") else ""
    referral_link  = f"https://t.me/{context.bot.username}?start=ref_{user.id}"

    await update.message.reply_text(
        f"👤 <b>Your Worker Profile</b>\n"
        f"{'─' * 28}\n"
        f"✅ <b>Completed tasks:</b> {stats.get('completed_tasks', 0)}\n"
        f"⏳ <b>Active claims:</b> {stats.get('pending_tasks', 0)}\n"
        f"💰 <b>Wallet balance:</b> ₹{stats.get('wallet_balance', 0):.2f}\n"
        f"🤝 <b>Referral earnings:</b> ₹{stats.get('referral_earnings', 0):.2f}\n"
        f"⚠️ <b>Strikes:</b> {stats.get('strike_count', 0)}/3\n"
        f"🧾 <b>Approved accounts:</b> {stats.get('reddit_accounts', 1)}"
        f"{blacklist_line}\n\n"
        f"🔗 <b>Your referral link:</b>\n"
        f"<code>{referral_link}</code>",
        parse_mode=ParseMode.HTML
    )


# ═══════════════════════════════════════════════════════════════════════════════
# /balance
# ═══════════════════════════════════════════════════════════════════════════════

async def cmd_balance(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_row = await db.get_user(update.effective_user.id)
    if not user_row:
        await update.message.reply_text("You don't have an account yet. Use /verify.")
        return

    balance  = user_row.get("wallet_balance", 0) or 0
    referral = user_row.get("referral_earnings", 0) or 0
    await update.message.reply_text(
        f"💰 <b>Your Wallet</b>\n\n"
        f"Main balance:     <b>₹{balance:.2f}</b>\n"
        f"Referral earnings: <b>₹{referral:.2f}</b>\n\n"
        f"Use /withdraw to request a payout.",
        parse_mode=ParseMode.HTML
    )


# ═══════════════════════════════════════════════════════════════════════════════
# /withdraw — conversation (UPI-based)
# ═══════════════════════════════════════════════════════════════════════════════

async def cmd_withdraw(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Step 1: Check balance, show completed task history, ask for UPI ID.
    """
    user     = update.effective_user
    user_row = await db.get_user(user.id)

    if not user_row or user_row["status"] != "approved":
        await update.message.reply_text(
            messages.not_approved(), parse_mode=ParseMode.HTML
        )
        return ConversationHandler.END

    balance = user_row.get("wallet_balance", 0) or 0
    if balance <= 0:
        await update.message.reply_text(
            "💰 Your wallet balance is <b>₹0</b>. Complete tasks to earn!",
            parse_mode=ParseMode.HTML
        )
        return ConversationHandler.END

    # Build completed task list to show worker
    completed = await db.get_user_completed_tasks(user.id)
    task_lines = []
    for t in completed:
        paid_icon = "💚" if t["payment_status"] == "paid" else "🟡"
        date_str  = (t["completed_at"] or "")[:10]
        task_lines.append(
            f"{paid_icon} Task #{t['task_id']} [{t['task_type'].upper()}] "
            f"₹{t['task_payout']:.0f} — {date_str}"
        )

    task_summary = "\n".join(task_lines) if task_lines else "No completed tasks yet."

    context.user_data["withdraw_amount"] = balance
    context.user_data["withdraw_uid"]    = user.id

    await update.message.reply_text(
        f"💸 <b>Withdrawal Request</b>\n\n"
        f"💰 <b>Available balance:</b> ₹{balance:.2f}\n\n"
        f"<b>Your completed tasks:</b>\n"
        f"{task_summary}\n\n"
        f"Please send your <b>UPI ID</b> to receive payment.\n"
        f"Example: <code>yourname@upi</code>",
        parse_mode=ParseMode.HTML
    )
    return ASK_UPI_ID


async def received_upi_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Step 2: Receive UPI ID, submit withdrawal request, notify admin."""
    upi_id  = update.message.text.strip()
    user    = update.effective_user
    amount  = context.user_data.get("withdraw_amount", 0)

    # Basic UPI format check
    if "@" not in upi_id or len(upi_id) < 5:
        await update.message.reply_text(
            "❌ That doesn't look like a valid UPI ID.\n"
            "Please send something like <code>yourname@upi</code>",
            parse_mode=ParseMode.HTML
        )
        return ASK_UPI_ID

    w_id = await db.create_withdrawal(user.id, amount, upi_id=upi_id)

    await update.message.reply_text(
        f"✅ <b>Withdrawal request #{w_id} submitted!</b>\n\n"
        f"💰 Amount: <b>₹{amount:.2f}</b>\n"
        f"🏦 UPI ID: <code>{upi_id}</code>\n\n"
        "The admin will review and send the payment. "
        "You'll be notified once it's processed.",
        parse_mode=ParseMode.HTML
    )

    # Build the task list for admin
    completed  = await db.get_user_completed_tasks(user.id)
    task_lines = []
    total_owed = 0.0
    for t in completed:
        paid_icon = "💚" if t["payment_status"] == "paid" else "🟡"
        task_lines.append(
            f"{paid_icon} Task #{t['task_id']} [{t['task_type'].upper()}] "
            f"₹{t['task_payout']:.0f}"
        )
        if t["payment_status"] != "paid":
            total_owed += t["task_payout"] or 0

    task_block = "\n".join(task_lines) if task_lines else "—"

    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("💚 Mark Paid",   callback_data=f"wdone_{w_id}"),
        InlineKeyboardButton("❌ Decline",     callback_data=f"wreject_{w_id}"),
    ]])
    await context.bot.send_message(
        chat_id      = ADMIN_ID,
        text         = (
            f"💸 <b>Withdrawal Request #{w_id}</b>\n\n"
            f"👤 @{user.username or user.first_name} "
            f"(ID: <code>{user.id}</code>)\n"
            f"💰 <b>Requesting:</b> ₹{amount:.2f}\n"
            f"🏦 <b>UPI ID:</b> <code>{upi_id}</code>\n\n"
            f"<b>Completed task history:</b>\n{task_block}\n\n"
            f"🟡 = unpaid  💚 = already paid\n"
            f"Total unpaid this request: ₹{total_owed:.2f}"
        ),
        parse_mode   = ParseMode.HTML,
        reply_markup = keyboard
    )
    context.user_data.clear()
    return ConversationHandler.END


async def withdraw_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text("Withdrawal cancelled.")
    return ConversationHandler.END


# ═══════════════════════════════════════════════════════════════════════════════
# /leaderboard
# ═══════════════════════════════════════════════════════════════════════════════

async def cmd_leaderboard(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = await db.get_leaderboard()
    if not rows:
        await update.message.reply_text(
            "🏆 No referral earnings yet. Share your /start link to earn!"
        )
        return

    lines = ["🏆 <b>Referral Leaderboard</b>\n"]
    medals = ["🥇", "🥈", "🥉"]
    for i, r in enumerate(rows):
        medal = medals[i] if i < 3 else f"{i+1}."
        lines.append(
            f"{medal} @{r['username']} — "
            f"₹{r['referral_earnings']:.0f} "
            f"({r['referral_count']} referral(s))"
        )
    await update.message.reply_text(
        "\n".join(lines), parse_mode=ParseMode.HTML
    )


# ═══════════════════════════════════════════════════════════════════════════════
# /tasks
# ═══════════════════════════════════════════════════════════════════════════════

async def cmd_tasks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_row = await db.get_user(update.effective_user.id)

    if not user_row or user_row["status"] != "approved":
        await update.message.reply_text(
            messages.not_approved(), parse_mode=ParseMode.HTML
        )
        return

    if user_row.get("is_blacklisted"):
        await update.message.reply_text(
            "🚫 Your account has been blacklisted. Please contact the admin."
        )
        return

    async with aiosqlite.connect(db.DB_PATH) as conn:
        conn.row_factory = aiosqlite.Row
        async with conn.execute(
            "SELECT * FROM tasks WHERE status = 'open' ORDER BY created_at DESC LIMIT 10"
        ) as cur:
            open_tasks = [dict(r) for r in await cur.fetchall()]

    if not open_tasks:
        await update.message.reply_text("📭 No open tasks right now. Check back soon!")
        return

    for task in open_tasks:
        payout = task.get("task_payout") or 10
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("🙋 Claim Task", callback_data=f"claim_{task['id']}")
        ]])
        await update.message.reply_text(
            messages.task_message(task, status="open", payout=payout),
            parse_mode   = ParseMode.HTML,
            reply_markup = keyboard
        )


# ═══════════════════════════════════════════════════════════════════════════════
# Claim callback
# ═══════════════════════════════════════════════════════════════════════════════

async def callback_claim(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query   = update.callback_query
    await query.answer()

    user    = update.effective_user
    task_id = int(query.data.split("_")[1])

    # ── Eligibility checks ────────────────────────────────────────────────
    user_row = await db.get_user(user.id)
    if not user_row or user_row["status"] != "approved":
        await query.answer("🚫 You are not an approved worker.", show_alert=True)
        return

    if user_row.get("is_blacklisted"):
        await query.answer(
            "🚫 Your account has been blacklisted. Contact admin.", show_alert=True
        )
        return

    task = await db.get_task(task_id)
    if not task or task["status"] != "open":
        await query.answer("This task is no longer available.", show_alert=True)
        return

    # ── Claiming gate check ───────────────────────────────────────────────
    if not task.get("claiming_open", 1):
        await query.answer(
            "🔒 Admin hasn't opened this task for collection yet.\n"
            "Please wait — claiming will be enabled soon!",
            show_alert=True
        )
        return

    # ── Rate-limit ────────────────────────────────────────────────────────
    reddit_accounts = user_row.get("reddit_accounts", 1)
    recent          = await db.recent_claims_count(user.id, CLAIM_COOLDOWN_MINUTES)

    if recent >= reddit_accounts:
        async with aiosqlite.connect(db.DB_PATH) as conn:
            async with conn.execute("""
                SELECT claimed_at FROM claims
                WHERE telegram_id = ?
                ORDER BY claimed_at DESC LIMIT 1
            """, (user.id,)) as cur:
                row = await cur.fetchone()
        if row:
            claimed_at = datetime.datetime.fromisoformat(row[0])
            elapsed    = (datetime.datetime.utcnow() - claimed_at).total_seconds() / 60
            remaining  = math.ceil(CLAIM_COOLDOWN_MINUTES - elapsed)
            await query.answer(
                f"⏳ Wait {max(remaining, 1)} more minute(s) before claiming again.",
                show_alert=True
            )
        else:
            await query.answer(messages.claim_limit_reached(), show_alert=True)
        return

    # ── Record the claim ──────────────────────────────────────────────────
    edit_after_hours   = task.get("edit_after_hours") or 8
    now                = datetime.datetime.utcnow()
    edit_due_at        = (now + datetime.timedelta(hours=edit_after_hours)).strftime("%Y-%m-%d %H:%M:%S")
    # Proof deadline = edit time + 6h buffer to actually do the edit and submit
    proof_deadline_at  = (now + datetime.timedelta(hours=edit_after_hours + 6)).strftime("%Y-%m-%d %H:%M:%S")

    await db.create_claim(task_id, user.id, edit_due_at, proof_deadline_at)
    await db.set_task_status(task_id, "claimed")

    # Update channel message (no worker name shown publicly)
    if task.get("message_id") and task.get("chat_id"):
        try:
            await context.bot.edit_message_text(
                chat_id    = task["chat_id"],
                message_id = task["message_id"],
                text       = messages.task_message(task, status="claimed"),
                parse_mode = ParseMode.HTML
            )
        except Exception:
            pass

    await query.answer("✅ Task claimed! Check your DMs for instructions.", show_alert=True)

    # DM worker: instructions + random comment to post first
    await context.bot.send_message(
        chat_id    = user.id,
        text       = messages.claim_instructions(task, edit_after_hours),
        parse_mode = ParseMode.HTML
    )

    # Admin log (worker identity stays private)
    await context.bot.send_message(
        chat_id    = ADMIN_ID,
        text       = (
            f"🔔 <b>Task #{task_id} claimed</b>\n\n"
            f"👤 @{user.username or user.first_name} "
            f"(ID: <code>{user.id}</code>)\n"
            f"🔗 Reddit: {user_row.get('reddit_profile', 'N/A')}\n"
            f"⏱ Edit due: {edit_due_at} UTC\n"
            f"⏳ Proof deadline: {proof_deadline_at} UTC"
        ),
        parse_mode = ParseMode.HTML
    )


# ═══════════════════════════════════════════════════════════════════════════════
# /submit
# ═══════════════════════════════════════════════════════════════════════════════

async def cmd_submit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user     = update.effective_user
    user_row = await db.get_user(user.id)

    if not user_row or user_row["status"] != "approved":
        await update.message.reply_text(
            messages.not_approved(), parse_mode=ParseMode.HTML
        )
        return

    if user_row.get("is_blacklisted"):
        await update.message.reply_text("🚫 Your account is blacklisted.")
        return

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
        await update.message.reply_text("❌ Please provide a valid Reddit URL.")
        return

    # ── Duplicate proof check ──────────────────────────────────────────────
    if await db.check_duplicate_proof(submission_url):
        await update.message.reply_text(
            "❌ <b>Duplicate proof!</b>\n"
            "This Reddit link has already been submitted by someone. "
            "Please submit a unique link.",
            parse_mode=ParseMode.HTML
        )
        return

    task  = await db.get_task(task_id)
    if not task:
        await update.message.reply_text(f"❌ Task #{task_id} not found.")
        return

    claim = await db.get_claim_for_task(task_id)
    if not claim or claim["telegram_id"] != user.id:
        await update.message.reply_text(
            "❌ You haven't claimed this task, or it's already been completed."
        )
        return

    # ── Complete the task ──────────────────────────────────────────────────
    await db.complete_claim(task_id, user.id, submission_url)
    await db.set_task_status(task_id, "completed")

    # Credit wallet
    payout = task.get("task_payout") or 10
    await db.add_wallet_balance(user.id, payout)

    # Credit referral bonus to whoever referred this worker
    if user_row.get("referred_by"):
        ref_bonus = (
            db.REFERRAL_POST if task["type"] == "post" else db.REFERRAL_COMMENT
        )
        await db.add_wallet_balance(
            user_row["referred_by"], ref_bonus, is_referral=True
        )

    # Update channel message
    if task.get("message_id") and task.get("chat_id"):
        try:
            await context.bot.edit_message_text(
                chat_id    = task["chat_id"],
                message_id = task["message_id"],
                text       = messages.task_message(
                                 task, status="completed",
                                 submission_url=submission_url),
                parse_mode = ParseMode.HTML
            )
        except Exception:
            pass

    await update.message.reply_text(
        f"🎉 <b>Task #{task_id} completed!</b>\n"
        f"💰 <b>₹{payout:.0f} added to your wallet.</b>\n"
        f"Submission: {submission_url}",
        parse_mode=ParseMode.HTML
    )

    # Admin detailed log with payment buttons
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("💚 Mark Paid",    callback_data=f"markpaid_{claim['id']}"),
        InlineKeyboardButton("🟡 Mark Pending", callback_data=f"markpending_{claim['id']}"),
    ]])
    await context.bot.send_message(
        chat_id      = ADMIN_ID,
        text         = (
            f"✅ <b>Task #{task_id} submitted</b>\n\n"
            f"👤 @{user.username or user.first_name} "
            f"(ID: <code>{user.id}</code>)\n"
            f"🔗 Reddit account: {user_row.get('reddit_profile', 'N/A')}\n"
            f"📋 Task type: {task['type'].upper()}\n"
            f"💰 Payout: ₹{payout:.0f}\n"
            f"🔗 Proof: {submission_url}"
        ),
        parse_mode   = ParseMode.HTML,
        reply_markup = keyboard
    )


# ═══════════════════════════════════════════════════════════════════════════════
# Register
# ═══════════════════════════════════════════════════════════════════════════════

def register(app):
    """Attach all user handlers to the Application."""

    # /verify conversation
    app.add_handler(ConversationHandler(
        entry_points = [CommandHandler("verify", cmd_verify)],
        states = {
            ASK_REDDIT: [MessageHandler(filters.TEXT & ~filters.COMMAND, received_reddit)],
            ASK_CQS:    [
                MessageHandler(filters.PHOTO, received_cqs),
                MessageHandler(filters.TEXT & ~filters.COMMAND, received_cqs),
            ],
        },
        fallbacks = [CommandHandler("cancel", verify_cancel)],
    ))

    # /withdraw conversation
    app.add_handler(ConversationHandler(
        entry_points = [CommandHandler("withdraw", cmd_withdraw)],
        states = {
            ASK_UPI_ID: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, received_upi_id)
            ],
        },
        fallbacks = [CommandHandler("cancel", withdraw_cancel)],
    ))

    app.add_handler(CommandHandler("start",       cmd_start))
    app.add_handler(CommandHandler("mystatus",    cmd_mystatus))
    app.add_handler(CommandHandler("tasks",       cmd_tasks))
    app.add_handler(CommandHandler("submit",      cmd_submit))
    app.add_handler(CommandHandler("user_stats",  cmd_user_stats))
    app.add_handler(CommandHandler("balance",     cmd_balance))
    app.add_handler(CommandHandler("leaderboard", cmd_leaderboard))
    app.add_handler(CallbackQueryHandler(callback_claim, pattern=r"^claim_\d+$"))
