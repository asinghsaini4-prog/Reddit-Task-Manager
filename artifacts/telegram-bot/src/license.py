"""
SaaS license system for Reddit Task Bot.

Key format:  PLAN-YYYYMMDD-RANDOM6-SIG8
Example:     PRO-20261230-A3F9K2-8B4C5D1E

The developer (bot seller) generates keys via /genkey on their own bot.
Each client activates their bot instance via /activate <key>.
Keys are validated with HMAC-SHA256 using SESSION_SECRET — no central server needed.

Legacy mode: if no license has ever been activated, the bot has full access
(backward compatible for existing installs). Once any key is activated,
feature gates apply based on the plan.
"""

import hmac
import hashlib
import secrets
import string
import datetime
from typing import Optional


def _get_secret() -> bytes:
    """Lazy-load session secret to avoid circular imports at module level."""
    from .config import SESSION_SECRET
    s = SESSION_SECRET
    return s.encode() if isinstance(s, str) else s


# ── Plan registry ─────────────────────────────────────────────────────────────

PLANS = ["basic", "pro", "enterprise"]

PLAN_DISPLAY = {
    "basic":      "🟢 Basic",
    "pro":        "🔵 Pro",
    "enterprise": "🟣 Enterprise",
}

PRICING = {
    "basic": {
        "monthly": 29,
        "yearly":  249,
        "tagline": "Great for getting started",
        "features": [
            "Post tasks to any channel",
            "Comment & post task types",
            "Draft queue + batch send",
            "Simple task log (/log)",
            "Open / close claiming per task",
        ],
    },
    "pro": {
        "monthly": 79,
        "yearly":  699,
        "tagline": "Full worker management",
        "features": [
            "Everything in Basic, plus —",
            "Worker verification system",
            "Claim cooldown & rate limiting",
            "DM task card + proof submission",
            "Referral system & leaderboard",
            "Strike & blacklist system",
            "Payment tracking (mark paid/pending)",
            "Username whitelist per task",
            "Auto claim expiry",
            "Broadcast to all workers",
        ],
    },
    "enterprise": {
        "monthly": 149,
        "yearly":  999,
        "tagline": "Unlimited, future-proof",
        "features": [
            "Everything in Pro, plus —",
            "Worker wallet system",
            "UPI withdrawal requests",
            "Admin analytics dashboard",
            "Auto task recheck & cleanup",
            "Bot restart command",
            "Referral & recruiter rewards",
            "Private admin logs",
            "Unlimited workers",
            "All future updates (priority support)",
        ],
    },
}

# ── Feature sets (cumulative) ─────────────────────────────────────────────────

_BASIC = frozenset({
    "addtask", "comment_tasks", "post_tasks", "channel_post",
    "drafts", "sendall", "simple_stats", "log_basic",
    "openclaims", "closeclaims",
})

_PRO = _BASIC | frozenset({
    "user_verification", "pending_approval",
    "claim_cooldown", "proof_submission", "dm_task_system",
    "referral_system", "strike_system", "setaccounts",
    "leaderboard", "payment_tracking", "expired_claims",
    "broadcast", "recruiter_leaderboard",
})

_ENTERPRISE = _PRO | frozenset({
    "wallet_system", "balance_system", "withdraw_system",
    "admin_analytics", "auto_recheck", "bot_restart",
    "referral_rewards", "advanced_admin",
    "unlimited_workers", "private_admin_logs",
})

PLAN_FEATURES: dict[str, frozenset] = {
    "basic":      _BASIC,
    "pro":        _PRO,
    "enterprise": _ENTERPRISE,
}

FEATURE_MIN_PLAN: dict[str, str] = {}
for _plan in PLANS:
    for _feat in PLAN_FEATURES[_plan]:
        if _feat not in FEATURE_MIN_PLAN:
            FEATURE_MIN_PLAN[_feat] = _plan


# ── Key generation & validation ───────────────────────────────────────────────

def _sign(payload: str) -> str:
    return hmac.new(
        _get_secret(), payload.encode(), hashlib.sha256
    ).hexdigest()[:8].upper()


def generate_key(plan: str, expires_at: datetime.date) -> str:
    """
    Generate a signed license key string.
    Format: PLAN-YYYYMMDD-RANDOM6-SIG8
    """
    p       = plan.upper()
    expiry  = expires_at.strftime("%Y%m%d")
    rand    = "".join(
        secrets.choice(string.ascii_uppercase + string.digits) for _ in range(6)
    )
    payload = f"{p}-{expiry}-{rand}"
    return f"{payload}-{_sign(payload)}"


def parse_key(key: str) -> Optional[dict]:
    """
    Validate a license key.
    Returns dict(plan, expires_at, is_expired) or None if invalid/tampered.
    """
    parts = key.strip().upper().split("-")
    if len(parts) != 4:
        return None
    plan, expiry, rand, sig = parts
    if plan.lower() not in PLANS:
        return None
    payload = f"{plan}-{expiry}-{rand}"
    if _sign(payload) != sig:
        return None
    try:
        exp_date = datetime.datetime.strptime(expiry, "%Y%m%d").date()
    except ValueError:
        return None
    return {
        "plan":       plan.lower(),
        "expires_at": exp_date,
        "is_expired": exp_date < datetime.date.today(),
    }


# ── Runtime plan & feature checks ─────────────────────────────────────────────

async def get_active_license() -> Optional[dict]:
    """Return the bot_license row, or None if no license stored."""
    from . import database as _db
    return await _db.get_bot_license()


async def current_plan() -> Optional[str]:
    """Return active plan name ('basic'/'pro'/'enterprise'), or None if expired/missing."""
    from . import database as _db
    row = await _db.get_bot_license()
    if not row:
        return None
    if datetime.date.fromisoformat(row["expires_at"]) < datetime.date.today():
        return None
    return row["plan"]


async def check(feature: str) -> bool:
    """
    True if the current bot license includes `feature`.

    Rules:
      • No license ever activated  →  legacy/full-access mode (all True)
      • License exists but expired →  Basic features only
      • Valid license              →  plan's feature set
    """
    from . import database as _db
    row = await _db.get_bot_license()
    if row is None:
        return True   # Legacy mode — no restrictions
    exp = datetime.date.fromisoformat(row["expires_at"])
    if exp < datetime.date.today():
        return feature in _BASIC   # Expired → degraded to Basic
    return feature in PLAN_FEATURES.get(row["plan"], frozenset())


async def feature_gate(update, feature: str) -> bool:
    """
    Check access to `feature`. If denied, reply with an upgrade prompt.
    Returns True if allowed, False if locked (and message/alert already sent).
    """
    if await check(feature):
        return True

    min_plan   = FEATURE_MIN_PLAN.get(feature, "enterprise")
    plan_label = PLAN_DISPLAY.get(min_plan, min_plan.title())
    msg = (
        f"🔒 <b>This feature requires the {plan_label} Plan.</b>\n\n"
        "Your current plan doesn't include this.\n\n"
        "📋 /plans — see all plans & pricing\n"
        "💳 /buy — get a license key\n"
        "🔑 /activate — enter your license key"
    )
    if getattr(update, "callback_query", None):
        await update.callback_query.answer(
            f"🔒 Requires {plan_label}. Use /plans to upgrade.",
            show_alert=True
        )
    elif getattr(update, "message", None):
        await update.message.reply_text(msg, parse_mode="HTML")
    return False
