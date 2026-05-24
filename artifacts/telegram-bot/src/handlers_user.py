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
import asyncio
import datetime
import aiosqlite

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ContextTypes, CommandHandler, MessageHandler,
    CallbackQueryHandler, ConversationHandler, filters
)
from telegram.constants import ParseMode

from . import database as db
from .config import ADMIN_ID, CLAIM_COOLDOWN_MINUTES, ADMIN_USERNAME, UPI_ID
from . import messages
from . import license as lic

# ── Conversation states ───────────────────────────────────────────────────────
ASK_REDDIT, ASK_CQS  = 0, 1   # /verify
ASK_UPI_ID           = 2       # /withdraw
ASK_PROOF_URL        = 3       # taskdone — step 1: Reddit link
ASK_PROOF_SCREENSHOT = 4       # taskdone — step 2: screenshot
ASK_TXN_ID           = 5       # /buy — step 1: transaction ID
ASK_PAYMENT_PROOF    = 6       # /buy — step 2: payment screenshot


# ═══════════════════════════════════════════════════════════════════════════════
# /start — smart entry point
# ═══════════════════════════════════════════════════════════════════════════════

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Show a welcome screen with two buttons — Tasker or Admin.
    Also handles referral deep links silently in the background.
    """
    user = update.effective_user

    # ── Handle referral deep link: /start ref_<referrer_id> ───────────────
    if context.args:
        arg = context.args[0]
        if arg.startswith("ref_"):
            try:
                referrer_id = int(arg.split("_")[1])
                if referrer_id != user.id:
                    await db.ensure_user_exists(user.id, user.username or user.first_name)
                    await db.set_referred_by(user.id, referrer_id)
            except (ValueError, IndexError):
                pass

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("👷 Work as a Tasker", callback_data="start_worker")],
        [InlineKeyboardButton("👑 Admin Panel",      callback_data="start_admin")],
    ])
    await update.message.reply_text(
        f"👋 Welcome, <b>{user.first_name}</b>!\n\n"
        "This bot manages Reddit tasks for our team.\n\n"
        "Choose your role below to get started:",
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard
    )


async def callback_start_worker(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """User tapped 'Work as a Tasker'."""
    query    = update.callback_query
    user     = update.effective_user
    await query.answer()

    user_row = await db.get_user(user.id)

    # Already approved
    if user_row and user_row["status"] == "approved":
        await query.message.reply_text(
            f"✅ <b>Welcome back, {user.first_name}!</b>\n\n"
            "You're an approved tasker. Here's what you can do:\n\n"
            "📋 /tasks — view open tasks\n"
            "📊 /user_stats — your earnings & profile\n"
            "💰 /balance — check your wallet\n"
            "🏆 /leaderboard — top referrers\n"
            "📝 /mystatus — check your approval status",
            parse_mode=ParseMode.HTML
        )
        return

    # Pending
    if user_row and user_row["status"] == "pending":
        await query.message.reply_text(
            f"⏳ <b>Your verification is pending, {user.first_name}.</b>\n\n"
            "The admin will review your submission shortly.\n\n"
            "/mystatus — check current status",
            parse_mode=ParseMode.HTML
        )
        return

    # Rejected
    if user_row and user_row["status"] == "rejected":
        await query.message.reply_text(
            f"❌ <b>Your previous verification was rejected, {user.first_name}.</b>\n\n"
            "You may re-apply with the correct details:\n\n"
            "/verify — submit a new verification",
            parse_mode=ParseMode.HTML
        )
        return

    # New user — onboarding
    await query.message.reply_text(
        f"👷 <b>Tasker Onboarding</b>\n\n"
        "To start earning, complete these steps:\n\n"
        "1️⃣ /verify — submit your Reddit profile & CQS screenshot\n"
        "2️⃣ Wait for admin approval (usually fast!)\n"
        "3️⃣ Use /tasks to claim & complete tasks\n"
        "4️⃣ /submit — submit your proof to get paid\n\n"
        "💡 <b>Tip:</b> Refer friends with /user_stats to earn extra!\n\n"
        "Ready? Tap /verify to begin.",
        parse_mode=ParseMode.HTML
    )


async def callback_start_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """User tapped 'Admin Panel'."""
    query = update.callback_query
    user  = update.effective_user
    await query.answer()

    if user.id != ADMIN_ID:
        await query.message.reply_text(
            "🚫 <b>Access denied.</b>\n\n"
            "You are not the admin of this bot.\n\n"
            "If you want to earn, tap /start and choose <b>Work as a Tasker</b>.",
            parse_mode=ParseMode.HTML
        )
        return

    await query.message.reply_text(
        "👑 <b>Admin Panel</b>\n\n"
        "<b>Tasks</b>\n"
        "/addtask — create a new task\n"
        "/drafts — view draft queue\n"
        "/sendall — post all drafts to channels\n\n"
        "<b>Workers</b>\n"
        "/pending — review verifications\n"
        "/setaccounts — set Reddit accounts\n"
        "/strike — add a strike\n"
        "/broadcast — message all workers\n\n"
        "<b>Reports</b>\n"
        "/admin_stats — analytics dashboard\n"
        "/log — completed task log\n\n"
        "<b>License</b>\n"
        "/myplan — current bot license\n"
        "/genkey — generate a license key\n"
        "/clients — all issued keys\n\n"
        "/adminhelp — full command list",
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

    if not await lic.feature_gate(update, "user_verification"):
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
    if not await lic.feature_gate(update, "balance_system"):
        return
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
    if not await lic.feature_gate(update, "withdraw_system"):
        return ConversationHandler.END
    user     = update.effective_user
    user_row = await db.get_user(user.id)

    if not user_row or user_row["status"] != "approved":
        await update.message.reply_text(
            messages.not_approved(), parse_mode=ParseMode.HTML
        )
        return ConversationHandler.END

    balance = user_row.get("wallet_balance", 0) or 0
    if balance < 50:
        await update.message.reply_text(
            f"💰 <b>Minimum withdrawal is ₹50.</b>\n\n"
            f"Your current balance: <b>₹{balance:.2f}</b>\n"
            f"You need <b>₹{max(0, 50 - balance):.2f}</b> more to withdraw.\n\n"
            "Complete more tasks to reach the minimum!",
            parse_mode=ParseMode.HTML
        )
        return ConversationHandler.END

    # Block duplicate pending withdrawal requests
    if await db.has_pending_withdrawal(user.id):
        await update.message.reply_text(
            "⏳ <b>You already have a pending withdrawal request.</b>\n\n"
            "Please wait for the admin to process it before submitting a new one.\n\n"
            "Contact admin if it's been too long: " + ADMIN_USERNAME,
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
    if not await lic.feature_gate(update, "leaderboard"):
        return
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
    if not await lic.feature_gate(update, "claim_cooldown"):
        return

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
    # NOTE: Do NOT call query.answer() here — Telegram only honours the first
    # answer. All error checks below answer with show_alert=True so the popup
    # actually appears. The success path answers last with the confirmation text.

    if not await lic.check("claim_cooldown"):
        await query.answer("🔒 Requires Pro Plan. Use /plans to upgrade.", show_alert=True)
        return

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

    # ── Username whitelist check ──────────────────────────────────────────
    allowed_raw = task.get("allowed_usernames")   # "alice,bob" or None
    if allowed_raw:
        allowed = [u.strip().lower() for u in allowed_raw.split(",") if u.strip()]
        worker_username = (user.username or "").lower()
        if worker_username not in allowed:
            await query.answer(
                "🚫 This task is reserved for specific workers.\n"
                "You are not on the allowed list for this task.",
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

    await query.answer("✅ Task claimed! Check your DMs for full details.", show_alert=True)

    # ── DM worker: full task card with "Task Done" button ─────────────────
    dm_keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Task Done", callback_data=f"taskdone_{task_id}")
    ]])
    dm_msg = await context.bot.send_message(
        chat_id      = user.id,
        text         = messages.claim_dm_full(task, edit_after_hours),
        parse_mode   = ParseMode.HTML,
        reply_markup = dm_keyboard
    )

    # Store DM message_id so we can edit/delete it later
    claim_row = await db.get_claim_for_task(task_id)
    if claim_row:
        await db.set_claim_dm_message(claim_row["id"], dm_msg.message_id)

    # Admin log (worker identity stays private from public channel)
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
# Task Done conversation  (button → Reddit link → screenshot → done)
# ═══════════════════════════════════════════════════════════════════════════════

async def callback_taskdone(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Entry point: worker taps '✅ Task Done' in their DM task card.
    Validates ownership first, answers once, then removes button and asks for link.
    """
    query   = update.callback_query
    user    = update.effective_user
    task_id = int(query.data.split("_")[1])

    if not await lic.check("dm_task_system"):
        await query.answer("🔒 Requires Pro Plan. Use /plans to upgrade.", show_alert=True)
        return ConversationHandler.END

    # Verify the user still owns an active claim on this task
    claim = await db.get_claim_for_task(task_id)
    if not claim or claim["telegram_id"] != user.id:
        # Answer with alert (first and only answer — shows the popup correctly)
        await query.answer("🚫 This task isn't your active claim.", show_alert=True)
        return ConversationHandler.END

    # Success — answer without alert, then proceed
    await query.answer()

    # Disable the button so they can't tap it twice
    try:
        await query.edit_message_reply_markup(reply_markup=None)
    except Exception:
        pass

    context.user_data["proof_task_id"] = task_id

    await query.message.reply_text(
        "📎 <b>Step 1 of 2 — Reddit Submission Link</b>\n\n"
        "Please send the <b>direct link</b> to your Reddit comment or post.\n"
        "Example: <code>https://www.reddit.com/r/.../comments/...</code>\n\n"
        "Send /cancel to abort.",
        parse_mode=ParseMode.HTML
    )
    return ASK_PROOF_URL


async def received_proof_url(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Step 1: validate Reddit URL, check for duplicates, ask for screenshot."""
    url = update.message.text.strip()

    if "reddit.com" not in url:
        await update.message.reply_text(
            "❌ That doesn't look like a Reddit link.\n"
            "Please send a URL starting with <code>https://www.reddit.com/</code>",
            parse_mode=ParseMode.HTML
        )
        return ASK_PROOF_URL

    # Duplicate proof guard
    if await db.check_duplicate_proof(url):
        await update.message.reply_text(
            "❌ <b>This link has already been submitted by someone.</b>\n"
            "Please submit a unique Reddit link.",
            parse_mode=ParseMode.HTML
        )
        return ASK_PROOF_URL

    context.user_data["proof_url"] = url

    await update.message.reply_text(
        "📸 <b>Step 2 of 2 — Screenshot Proof</b>\n\n"
        "Send a <b>screenshot</b> of the completed task.\n"
        "You can send an image directly in this chat.\n\n"
        "Send /cancel to abort.",
        parse_mode=ParseMode.HTML
    )
    return ASK_PROOF_SCREENSHOT


async def received_proof_screenshot(update: Update,
                                     context: ContextTypes.DEFAULT_TYPE):
    """
    Step 2: receive screenshot (photo or URL), complete the claim,
    notify admin privately, delete/collapse the DM task card,
    update the public channel message.
    """
    # Accept photo or a screenshot URL
    if update.message.photo:
        screenshot = update.message.photo[-1].file_id
        is_photo   = True
    elif update.message.text and len(update.message.text.strip()) > 4:
        screenshot = update.message.text.strip()
        is_photo   = False
    else:
        await update.message.reply_text(
            "Please send a screenshot image or a URL."
        )
        return ASK_PROOF_SCREENSHOT

    user       = update.effective_user
    task_id    = context.user_data.get("proof_task_id")
    proof_url  = context.user_data.get("proof_url")

    task     = await db.get_task(task_id)
    user_row = await db.get_user(user.id)
    claim    = await db.get_claim_for_task(task_id)

    if not task or not claim:
        await update.message.reply_text(
            "❌ Something went wrong — task not found. Contact admin."
        )
        context.user_data.clear()
        return ConversationHandler.END

    # ── Complete the claim in DB ──────────────────────────────────────────
    await db.complete_claim(task_id, user.id, proof_url)
    await db.set_task_status(task_id, "completed")

    payout = task.get("task_payout") or 10
    await db.add_wallet_balance(user.id, payout)

    # Referral bonus to whoever referred this worker
    if user_row and user_row.get("referred_by"):
        ref_bonus = (
            db.REFERRAL_POST if task["type"] == "post" else db.REFERRAL_COMMENT
        )
        await db.add_wallet_balance(
            user_row["referred_by"], ref_bonus, is_referral=True
        )

    # ── Confirm to the worker ─────────────────────────────────────────────
    await update.message.reply_text(
        f"🎉 <b>Proof submitted for Task #{task_id}!</b>\n\n"
        f"💰 <b>₹{payout:.0f} has been added to your wallet.</b>\n\n"
        "Admin will verify your submission and process payment.",
        parse_mode=ParseMode.HTML
    )

    # ── Delete / collapse the original DM task card ───────────────────────
    dm_msg_id = claim.get("dm_message_id")
    if dm_msg_id:
        try:
            await context.bot.delete_message(
                chat_id=user.id, message_id=dm_msg_id
            )
        except Exception:
            # If delete fails (e.g. too old), collapse it to a plain summary
            try:
                await context.bot.edit_message_text(
                    chat_id    = user.id,
                    message_id = dm_msg_id,
                    text       = f"✅ <b>Task #{task_id} — Proof submitted.</b>",
                    parse_mode = ParseMode.HTML
                )
            except Exception:
                pass

    # ── Update the public channel message (no worker identity) ───────────
    if task.get("message_id") and task.get("chat_id"):
        try:
            await context.bot.edit_message_text(
                chat_id    = task["chat_id"],
                message_id = task["message_id"],
                text       = messages.task_message(
                                 task, status="completed",
                                 submission_url=proof_url
                             ),
                parse_mode = ParseMode.HTML
            )
        except Exception:
            pass

    # ── Notify admin with full proof (private, never public) ─────────────
    claim_id = claim["id"]
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("💚 Mark Paid",    callback_data=f"markpaid_{claim_id}"),
        InlineKeyboardButton("🟡 Mark Pending", callback_data=f"markpending_{claim_id}"),
    ]])
    await context.bot.send_message(
        chat_id      = ADMIN_ID,
        text         = (
            f"✅ <b>Task #{task_id} proof submitted</b>\n\n"
            f"👤 @{user.username or user.first_name} "
            f"(ID: <code>{user.id}</code>)\n"
            f"🔗 Reddit acct: {(user_row or {}).get('reddit_profile', 'N/A')}\n"
            f"📋 Type: {task['type'].upper()}\n"
            f"💰 Payout: ₹{payout:.0f}\n"
            f"🔗 Submission: {proof_url}"
        ),
        parse_mode   = ParseMode.HTML,
        reply_markup = keyboard
    )

    # Send screenshot privately to admin only
    if is_photo:
        try:
            await context.bot.send_photo(
                chat_id = ADMIN_ID,
                photo   = screenshot,
                caption = f"📸 Screenshot proof — Task #{task_id} | User {user.id}"
            )
        except Exception:
            pass
    else:
        await context.bot.send_message(
            chat_id    = ADMIN_ID,
            text       = f"📸 Proof URL: {screenshot}",
            parse_mode = ParseMode.HTML
        )

    context.user_data.clear()
    return ConversationHandler.END


async def taskdone_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Cancels the proof submission conversation."""
    task_id = context.user_data.get("proof_task_id")
    context.user_data.clear()

    # Re-attach the Task Done button to the original DM card if possible
    msg = await update.message.reply_text(
        "❌ Proof submission cancelled.\n"
        "You can still submit later — find the task card above and tap "
        "<b>✅ Task Done</b> again.",
        parse_mode=ParseMode.HTML
    )

    # If we know which task it was, remind them which one
    if task_id:
        claim = await db.get_claim_for_task(task_id)
        if claim and claim.get("dm_message_id"):
            try:
                dm_keyboard = InlineKeyboardMarkup([[
                    InlineKeyboardButton("✅ Task Done",
                                         callback_data=f"taskdone_{task_id}")
                ]])
                await context.bot.edit_message_reply_markup(
                    chat_id      = update.effective_user.id,
                    message_id   = claim["dm_message_id"],
                    reply_markup = dm_keyboard
                )
            except Exception:
                pass
    return ConversationHandler.END


# ═══════════════════════════════════════════════════════════════════════════════
# Subscription / license commands (public-facing)
# ═══════════════════════════════════════════════════════════════════════════════

async def cmd_plans(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show all plans with features and pricing."""
    lines = ["💼 <b>Reddit Task Bot — Subscription Plans</b>\n"]
    for plan in lic.PLANS:
        info = lic.PRICING[plan]
        yearly_savings = (info["monthly"] * 12) - info["yearly"]
        feat_list = "\n  ".join(f"• {f}" for f in info["features"])
        lines.append(
            f"{lic.PLAN_DISPLAY[plan]} — <i>{info['tagline']}</i>\n"
            f"  💰 <b>${info['monthly']}/mo</b>  ·  ${info['yearly']}/yr "
            f"(save ${yearly_savings})\n"
            f"  {feat_list}\n"
        )
    lines.append("📩 /buy — how to get a key\n🔑 /activate — enter your key")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def cmd_buy(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show UPI payment screen with Verify / Cancel buttons."""
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ I've Paid — Verify Now", callback_data="buy_verify")],
        [InlineKeyboardButton("❌ Cancel",                 callback_data="buy_cancel")],
    ])
    await update.message.reply_text(
        "💳 <b>Purchase a License</b>\n\n"
        "📋 <b>Pricing:</b>\n"
        "  🟢 Basic      — $29/mo  ·  $249/yr\n"
        "  🔵 Pro        — $79/mo  ·  $699/yr\n"
        "  🟣 Enterprise — $149/mo ·  $999/yr\n\n"
        "──────────────────────\n"
        f"📲 <b>Pay via UPI:</b>  <code>{UPI_ID}</code>\n"
        f"👤 <b>Contact admin:</b>  {ADMIN_USERNAME}\n"
        "──────────────────────\n\n"
        "After paying, tap <b>✅ I've Paid — Verify Now</b> and send your "
        "transaction ID + payment screenshot for instant verification.",
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard
    )


# ── /buy payment verification conversation ────────────────────────────────────

async def callback_buy_verify(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """User tapped 'I've Paid — Verify Now'."""
    query = update.callback_query
    await query.answer()
    await query.message.reply_text(
        "📝 <b>Step 1 of 2 — Transaction ID</b>\n\n"
        "Please send your <b>Transaction ID / UTR number</b> "
        "from your UPI payment app.\n\n"
        "Example: <code>427815693021</code>",
        parse_mode=ParseMode.HTML
    )
    return ASK_TXN_ID


async def buy_received_txn_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Store the transaction ID and ask for screenshot."""
    txn_id = update.message.text.strip()
    if not txn_id:
        await update.message.reply_text("❌ Please send your transaction ID.")
        return ASK_TXN_ID

    context.user_data["buy_txn_id"] = txn_id
    await update.message.reply_text(
        "📸 <b>Step 2 of 2 — Payment Screenshot</b>\n\n"
        "Now send a <b>screenshot</b> of the payment confirmation "
        "from your UPI app (Google Pay, PhonePe, Paytm, etc.).",
        parse_mode=ParseMode.HTML
    )
    return ASK_PAYMENT_PROOF


async def buy_received_proof(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Receive the payment screenshot, forward everything to the admin,
    and thank the user.
    """
    user   = update.effective_user
    txn_id = context.user_data.get("buy_txn_id", "—")

    # Accept photo or a document (some users forward as file)
    has_media = bool(update.message.photo or update.message.document)
    if not has_media:
        await update.message.reply_text(
            "❌ Please send the screenshot as a <b>photo</b> (not a file).",
            parse_mode=ParseMode.HTML
        )
        return ASK_PAYMENT_PROOF

    # Build admin notification caption
    uname   = f"@{user.username}" if user.username else f"ID {user.id}"
    caption = (
        f"💳 <b>New Payment Verification Request</b>\n\n"
        f"👤 User:  {uname}  (ID: <code>{user.id}</code>)\n"
        f"🔖 Name:  {user.full_name}\n"
        f"🧾 TXN:   <code>{txn_id}</code>\n\n"
        "Verify the payment and send the user their license key using:\n"
        f"<code>/genkey &lt;plan&gt; &lt;months&gt; @{user.username or user.id}</code>"
    )

    # Forward screenshot to admin
    try:
        if update.message.photo:
            await update.message.bot.send_photo(
                chat_id   = ADMIN_ID,
                photo     = update.message.photo[-1].file_id,
                caption   = caption,
                parse_mode= ParseMode.HTML
            )
        else:
            await update.message.bot.send_document(
                chat_id   = ADMIN_ID,
                document  = update.message.document.file_id,
                caption   = caption,
                parse_mode= ParseMode.HTML
            )
    except Exception:
        pass  # Don't block user-facing flow if admin send fails

    context.user_data.clear()
    await update.message.reply_text(
        "✅ <b>Payment proof submitted!</b>\n\n"
        f"Your transaction ID <code>{txn_id}</code> and screenshot "
        "have been sent to the admin.\n\n"
        f"They will verify and reach out to you directly: {ADMIN_USERNAME}\n\n"
        "You'll receive your license key once verified. "
        "Use <code>/activate YOUR-KEY</code> to unlock your plan.",
        parse_mode=ParseMode.HTML
    )
    return ConversationHandler.END


async def callback_buy_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """User tapped Cancel on the buy screen."""
    query = update.callback_query
    await query.answer("Cancelled.")
    await query.message.reply_text(
        "❌ Purchase cancelled.\n\n"
        "Run /buy any time when you're ready, or /plans to compare options."
    )
    context.user_data.clear()
    return ConversationHandler.END


async def buy_cancel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Text /cancel during buy flow."""
    context.user_data.clear()
    await update.message.reply_text("Purchase cancelled. Use /buy to restart.")
    return ConversationHandler.END


async def cmd_myplan_user(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show this bot's current plan to any user."""
    import datetime
    row = await db.get_bot_license()
    if not row:
        await update.message.reply_text(
            "⚪ No license activated on this bot.\n\n"
            "Use /plans to see available plans.",
            parse_mode=ParseMode.HTML
        )
        return
    plan = row["plan"]
    exp  = datetime.date.fromisoformat(row["expires_at"])
    days = (exp - datetime.date.today()).days
    status = f"✅ Active ({days} days left)" if days > 0 else "❌ Expired"
    await update.message.reply_text(
        f"🔑 <b>Bot License</b>\n\n"
        f"Plan:    {lic.PLAN_DISPLAY.get(plan, plan.title())}\n"
        f"Status:  {status}\n\n"
        "Use /plans to see what each plan includes.",
        parse_mode=ParseMode.HTML
    )


async def cmd_renew(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show renewal instructions."""
    import datetime
    row  = await db.get_bot_license()
    base = ""
    if row:
        exp  = datetime.date.fromisoformat(row["expires_at"])
        days = (exp - datetime.date.today()).days
        plan = lic.PLAN_DISPLAY.get(row["plan"], row["plan"].title())
        base = (
            f"📋 Current: {plan} — "
            + (f"expires in {days} day(s)\n\n" if days > 0 else "⚠️ <b>EXPIRED</b>\n\n")
        )
    await update.message.reply_text(
        f"{base}"
        "🔄 <b>How to Renew</b>\n\n"
        "1. Contact the developer for a renewal key\n"
        "2. Run <code>/activate YOUR-NEW-KEY</code>\n\n"
        "The new license replaces the old one immediately.",
        parse_mode=ParseMode.HTML
    )


# ═══════════════════════════════════════════════════════════════════════════════
# /clear — delete recent bot messages and show a fresh home screen
# ═══════════════════════════════════════════════════════════════════════════════

async def cmd_clear(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Attempts to delete the last ~100 messages in this chat (bot messages only),
    then shows a clean home screen. Works for both workers and admin.
    """
    user       = update.effective_user
    chat_id    = update.effective_chat.id
    current_id = update.message.message_id

    # Delete the /clear command itself first
    try:
        await update.message.delete()
    except Exception:
        pass

    # Fire all deletes concurrently — Telegram silently rejects those it can't
    # delete (non-bot messages, too-old messages) so errors are safe to ignore.
    delete_tasks = [
        context.bot.delete_message(chat_id=chat_id, message_id=mid)
        for mid in range(current_id - 1, max(1, current_id - 120), -1)
    ]
    await asyncio.gather(*delete_tasks, return_exceptions=True)

    # Show clean home screen appropriate for admin or worker
    if user.id == ADMIN_ID:
        await context.bot.send_message(
            chat_id    = chat_id,
            text       = (
                "👑 <b>Admin Panel — Clean Slate</b>\n\n"
                "/addtask — create a new task\n"
                "/drafts — view queued drafts\n"
                "/sendall — post all drafts\n"
                "/pending — review verifications\n"
                "/openclaims &lt;id&gt; — open a task for claiming\n"
                "/closeclaims &lt;id&gt; — lock a task\n"
                "/broadcast — message all workers\n"
                "/admin_stats — analytics\n"
                "/log — completed task log\n"
                "/adminhelp — full command list"
            ),
            parse_mode = "HTML"
        )
    else:
        user_row = await db.get_user(user.id)
        status   = (user_row or {}).get("status", "unknown")

        if status == "approved":
            home_text = (
                f"✨ <b>Chat cleared, {user.first_name}!</b>\n\n"
                "/tasks — see open tasks\n"
                "/mystatus — your account status\n"
                "/balance — your wallet balance\n"
                "/withdraw — request a payout\n"
                "/verify — re-verify (if needed)"
            )
        elif status == "pending":
            home_text = (
                f"✨ <b>Chat cleared, {user.first_name}!</b>\n\n"
                "⏳ Your verification is still <b>pending</b> admin review.\n"
                "Use /mystatus to check."
            )
        else:
            home_text = (
                f"✨ <b>Chat cleared, {user.first_name}!</b>\n\n"
                "Use /start to begin or /verify to apply as a worker."
            )

        await context.bot.send_message(
            chat_id    = chat_id,
            text       = home_text,
            parse_mode = "HTML"
        )


# ═══════════════════════════════════════════════════════════════════════════════
# /submit  (kept as a backup command for manual submission)
# ═══════════════════════════════════════════════════════════════════════════════

async def cmd_submit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await lic.feature_gate(update, "proof_submission"):
        return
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

    # Task Done conversation — entry point is a callback button, not a command.
    # Must be registered FIRST so its message states are matched before fallback handlers.
    app.add_handler(ConversationHandler(
        entry_points = [
            CallbackQueryHandler(callback_taskdone, pattern=r"^taskdone_\d+$")
        ],
        states = {
            ASK_PROOF_URL: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, received_proof_url)
            ],
            ASK_PROOF_SCREENSHOT: [
                MessageHandler(filters.PHOTO, received_proof_screenshot),
                MessageHandler(filters.TEXT & ~filters.COMMAND, received_proof_screenshot),
            ],
        },
        fallbacks = [CommandHandler("cancel", taskdone_cancel)],
    ))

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
    app.add_handler(CallbackQueryHandler(callback_start_worker, pattern=r"^start_worker$"))
    app.add_handler(CallbackQueryHandler(callback_start_admin,  pattern=r"^start_admin$"))
    app.add_handler(CommandHandler("mystatus",    cmd_mystatus))
    app.add_handler(CommandHandler("tasks",       cmd_tasks))
    app.add_handler(CommandHandler("submit",      cmd_submit))
    app.add_handler(CommandHandler("user_stats",  cmd_user_stats))
    app.add_handler(CommandHandler("balance",     cmd_balance))
    app.add_handler(CommandHandler("leaderboard", cmd_leaderboard))
    app.add_handler(CommandHandler("clear",       cmd_clear))
    # /buy — payment verification conversation
    app.add_handler(ConversationHandler(
        entry_points = [CallbackQueryHandler(callback_buy_verify, pattern=r"^buy_verify$")],
        states = {
            ASK_TXN_ID:        [MessageHandler(filters.TEXT & ~filters.COMMAND, buy_received_txn_id)],
            ASK_PAYMENT_PROOF: [
                MessageHandler(filters.PHOTO,                            buy_received_proof),
                MessageHandler(filters.Document.ALL & ~filters.COMMAND,  buy_received_proof),
            ],
        },
        fallbacks = [
            CallbackQueryHandler(callback_buy_cancel, pattern=r"^buy_cancel$"),
            CommandHandler("cancel", buy_cancel_cmd),
        ],
    ))
    # Cancel button on the /buy info screen (outside conversation)
    app.add_handler(CallbackQueryHandler(callback_buy_cancel, pattern=r"^buy_cancel$"))

    # License / subscription commands (public-facing)
    # Note: /myplan is registered in handlers_admin for full admin details;
    #       workers can use /plans to see features and /renew for status.
    app.add_handler(CommandHandler("plans",  cmd_plans))
    app.add_handler(CommandHandler("buy",    cmd_buy))
    app.add_handler(CommandHandler("renew",  cmd_renew))
    app.add_handler(CallbackQueryHandler(callback_claim, pattern=r"^claim_\d+$"))
