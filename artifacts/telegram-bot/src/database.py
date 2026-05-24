"""
Database module — all SQLite operations.
Uses aiosqlite for async access from python-telegram-bot handlers.

v3 additions:
  - wallet_balance, strike_count, is_blacklisted, referred_by, referral_earnings on users
  - task_payout on tasks
  - payment_status, proof_deadline_at on claims
  - withdrawals table
"""

import aiosqlite
import os

DB_PATH = os.path.join(os.path.dirname(__file__), "..", "bot.db")

# Default payouts per task type (₹)
PAYOUT_COMMENT = 10.0
PAYOUT_POST    = 20.0
# Referral bonus per task type (₹ credited to referrer)
REFERRAL_COMMENT = 10.0
REFERRAL_POST    = 20.0


async def init_db():
    """Create all tables and apply safe column migrations for existing DBs."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript("""
            -- ── Users ────────────────────────────────────────────────────────
            CREATE TABLE IF NOT EXISTS users (
                telegram_id      INTEGER PRIMARY KEY,
                username         TEXT,
                reddit_profile   TEXT,
                cqs_proof        TEXT,
                status           TEXT DEFAULT 'pending',   -- pending/approved/rejected
                reddit_accounts  INTEGER DEFAULT 1,
                strike_count     INTEGER DEFAULT 0,
                is_blacklisted   INTEGER DEFAULT 0,        -- 1 = banned
                wallet_balance   REAL DEFAULT 0,
                referral_earnings REAL DEFAULT 0,
                referred_by      INTEGER,                  -- telegram_id of referrer
                created_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            -- ── Tasks ─────────────────────────────────────────────────────────
            CREATE TABLE IF NOT EXISTS tasks (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                type             TEXT,          -- 'comment' or 'post'
                description      TEXT,
                reddit_url       TEXT,
                target_channel   TEXT,
                random_comment   TEXT,          -- dummy comment posted first
                real_content     TEXT,          -- revealed after edit timer
                edit_after_hours REAL DEFAULT 8,
                task_payout      REAL DEFAULT 10, -- ₹ earned by worker on completion
                message_id       INTEGER,
                chat_id          INTEGER,
                status           TEXT DEFAULT 'draft',  -- draft/open/claimed/completed
                created_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            -- ── Claims ────────────────────────────────────────────────────────
            CREATE TABLE IF NOT EXISTS claims (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id          INTEGER REFERENCES tasks(id),
                telegram_id      INTEGER REFERENCES users(telegram_id),
                claimed_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                edit_due_at      TIMESTAMP,    -- when edit reminder fires
                proof_deadline_at TIMESTAMP,   -- task auto-reopens after this
                edit_notified    INTEGER DEFAULT 0,
                completed_at     TIMESTAMP,
                submission_url   TEXT,
                payment_status   TEXT DEFAULT 'pending',  -- pending/paid
                status           TEXT DEFAULT 'claimed'   -- claimed/completed/expired
            );

            -- ── Withdrawals ───────────────────────────────────────────────────
            CREATE TABLE IF NOT EXISTS withdrawals (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id  INTEGER REFERENCES users(telegram_id),
                amount       REAL,
                status       TEXT DEFAULT 'pending',  -- pending/done/rejected
                requested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                processed_at TIMESTAMP
            );

            -- ── Completed log (append-only) ───────────────────────────────────
            CREATE TABLE IF NOT EXISTS completed_log (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id        INTEGER,
                telegram_id    INTEGER,
                username       TEXT,
                submission_url TEXT,
                completed_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            -- ── License keys (developer's issued-key ledger) ──────────────────
            CREATE TABLE IF NOT EXISTS license_keys (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                key             TEXT UNIQUE NOT NULL,
                plan            TEXT NOT NULL,
                client_username TEXT DEFAULT '',
                client_company  TEXT DEFAULT '',
                duration_label  TEXT DEFAULT 'monthly',
                expires_at      TEXT NOT NULL,
                is_active       INTEGER DEFAULT 1,
                created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            -- ── Active bot license (singleton, one row per bot instance) ──────
            CREATE TABLE IF NOT EXISTS bot_license (
                id              INTEGER PRIMARY KEY CHECK (id = 1),
                key             TEXT NOT NULL,
                plan            TEXT NOT NULL,
                expires_at      TEXT NOT NULL,
                client_username TEXT DEFAULT '',
                activated_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
        """)
        await db.commit()

        # ── Safe migrations: add new columns to existing databases ────────────
        migrations = [
            ("users",       "strike_count",      "INTEGER DEFAULT 0"),
            ("users",       "is_blacklisted",    "INTEGER DEFAULT 0"),
            ("users",       "wallet_balance",    "REAL DEFAULT 0"),
            ("users",       "referral_earnings", "REAL DEFAULT 0"),
            ("users",       "referred_by",       "INTEGER"),
            ("tasks",       "target_channel",    "TEXT"),
            ("tasks",       "random_comment",    "TEXT"),
            ("tasks",       "real_content",      "TEXT"),
            ("tasks",       "edit_after_hours",  "REAL DEFAULT 8"),
            ("tasks",       "task_payout",       "REAL DEFAULT 10"),
            ("claims",      "edit_due_at",       "TIMESTAMP"),
            ("claims",      "proof_deadline_at", "TIMESTAMP"),
            ("claims",      "edit_notified",     "INTEGER DEFAULT 0"),
            ("claims",      "payment_status",    "TEXT DEFAULT 'pending'"),
            ("withdrawals", "upi_id",            "TEXT DEFAULT ''"),
            ("tasks",       "claiming_open",     "INTEGER DEFAULT 1"),
            ("tasks",       "allowed_usernames", "TEXT"),   # NULL = open to all
            ("claims",      "dm_message_id",     "INTEGER"),
        ]
        for table, col, col_type in migrations:
            try:
                await db.execute(
                    f"ALTER TABLE {table} ADD COLUMN {col} {col_type}"
                )
                await db.commit()
            except Exception:
                pass  # column already exists — skip silently

        # Auto-set task_payout for old rows that have NULL payout
        await db.execute("""
            UPDATE tasks SET task_payout = 10
            WHERE task_payout IS NULL AND type = 'comment'
        """)
        await db.execute("""
            UPDATE tasks SET task_payout = 20
            WHERE task_payout IS NULL AND type = 'post'
        """)
        await db.commit()


# ═══════════════════════════════════════════════════════════════════════════════
# USER HELPERS
# ═══════════════════════════════════════════════════════════════════════════════

async def upsert_user(telegram_id: int, username: str,
                      reddit_profile: str, cqs_proof: str):
    """
    Insert or update a user's verification application.
    Never downgrades an already-approved user back to 'pending'.
    """
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO users (telegram_id, username, reddit_profile, cqs_proof, status)
            VALUES (?, ?, ?, ?, 'pending')
            ON CONFLICT(telegram_id) DO UPDATE SET
                username       = excluded.username,
                reddit_profile = excluded.reddit_profile,
                cqs_proof      = excluded.cqs_proof,
                status         = CASE
                                   WHEN status = 'approved' THEN 'approved'
                                   ELSE 'pending'
                                 END
        """, (telegram_id, username, reddit_profile, cqs_proof))
        await db.commit()


async def ensure_user_exists(telegram_id: int, username: str):
    """Create a minimal user row if one does not exist yet (for referral tracking)."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT OR IGNORE INTO users (telegram_id, username)
            VALUES (?, ?)
        """, (telegram_id, username or str(telegram_id)))
        await db.commit()


async def set_referred_by(telegram_id: int, referrer_id: int):
    """Record who invited this user (only if not already set)."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            UPDATE users SET referred_by = ?
            WHERE telegram_id = ? AND referred_by IS NULL
        """, (referrer_id, telegram_id))
        await db.commit()


async def get_user(telegram_id: int) -> dict | None:
    """Fetch a single user row as a dict."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def get_pending_users() -> list[dict]:
    """Return all users waiting for admin review."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM users WHERE status = 'pending' ORDER BY created_at"
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def set_user_status(telegram_id: int, status: str,
                          reddit_accounts: int = 1):
    """Approve or reject a user. Sets approved account count too."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            UPDATE users SET status = ?, reddit_accounts = ?
            WHERE telegram_id = ?
        """, (status, reddit_accounts, telegram_id))
        await db.commit()


async def get_approved_users() -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM users WHERE status = 'approved'"
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def get_worker_stats(telegram_id: int) -> dict:
    """Return all stats for /user_stats command."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row

        async with db.execute(
            "SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)
        ) as cur:
            user = dict(await cur.fetchone() or {})

        async with db.execute(
            "SELECT COUNT(*) FROM claims WHERE telegram_id = ? AND status = 'completed'",
            (telegram_id,)
        ) as cur:
            user["completed_tasks"] = (await cur.fetchone())[0]

        async with db.execute(
            "SELECT COUNT(*) FROM claims WHERE telegram_id = ? AND status = 'claimed'",
            (telegram_id,)
        ) as cur:
            user["pending_tasks"] = (await cur.fetchone())[0]

        return user


# ── Strike / blacklist ────────────────────────────────────────────────────────

async def add_strike(telegram_id: int) -> int:
    """
    Increment strike count. If it reaches 3, auto-blacklist the user.
    Returns the new strike count.
    """
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            UPDATE users SET strike_count = strike_count + 1
            WHERE telegram_id = ?
        """, (telegram_id,))
        # Auto-blacklist at 3 strikes
        await db.execute("""
            UPDATE users SET is_blacklisted = 1
            WHERE telegram_id = ? AND strike_count >= 3
        """, (telegram_id,))
        await db.commit()

        async with db.execute(
            "SELECT strike_count FROM users WHERE telegram_id = ?",
            (telegram_id,)
        ) as cur:
            row = await cur.fetchone()
            return row[0] if row else 0


async def set_blacklist(telegram_id: int, blacklisted: bool):
    """Manually blacklist or unblacklist a user."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            UPDATE users SET is_blacklisted = ? WHERE telegram_id = ?
        """, (1 if blacklisted else 0, telegram_id))
        await db.commit()


# ── Wallet ────────────────────────────────────────────────────────────────────

async def add_wallet_balance(telegram_id: int, amount: float,
                             is_referral: bool = False):
    """
    Add `amount` to a user's wallet_balance.
    If is_referral=True, also increments referral_earnings for display.
    """
    async with aiosqlite.connect(DB_PATH) as db:
        if is_referral:
            await db.execute("""
                UPDATE users
                SET wallet_balance    = wallet_balance + ?,
                    referral_earnings = referral_earnings + ?
                WHERE telegram_id = ?
            """, (amount, amount, telegram_id))
        else:
            await db.execute("""
                UPDATE users SET wallet_balance = wallet_balance + ?
                WHERE telegram_id = ?
            """, (amount, telegram_id))
        await db.commit()


async def deduct_wallet_balance(telegram_id: int, amount: float):
    """Deduct from wallet (used when withdrawal is processed)."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            UPDATE users SET wallet_balance = MAX(0, wallet_balance - ?)
            WHERE telegram_id = ?
        """, (amount, telegram_id))
        await db.commit()


# ── Withdrawals ───────────────────────────────────────────────────────────────

async def has_pending_withdrawal(telegram_id: int) -> bool:
    """Return True if the user already has a pending withdrawal in flight."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM withdrawals WHERE telegram_id = ? AND status = 'pending'",
            (telegram_id,)
        ) as cur:
            row = await cur.fetchone()
            return (row[0] or 0) > 0


async def create_withdrawal(telegram_id: int, amount: float,
                            upi_id: str = "") -> int:
    """Insert a withdrawal request (with UPI ID) and return its ID."""
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
            INSERT INTO withdrawals (telegram_id, amount, upi_id) VALUES (?, ?, ?)
        """, (telegram_id, amount, upi_id))
        await db.commit()
        return cur.lastrowid


async def update_reddit_accounts(telegram_id: int, reddit_accounts: int):
    """Update only the reddit_accounts count — does NOT touch status."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            UPDATE users SET reddit_accounts = ? WHERE telegram_id = ?
        """, (reddit_accounts, telegram_id))
        await db.commit()


async def get_user_completed_tasks(telegram_id: int) -> list[dict]:
    """Return all completed claims for a user with task details."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT c.id AS claim_id, c.completed_at, c.payment_status,
                   c.submission_url,
                   t.id AS task_id, t.type AS task_type, t.task_payout,
                   t.description
            FROM claims c
            JOIN tasks t ON t.id = c.task_id
            WHERE c.telegram_id = ? AND c.status = 'completed'
            ORDER BY c.completed_at DESC
        """, (telegram_id,)) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def get_pending_withdrawals() -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT w.*, u.username, u.reddit_profile
            FROM withdrawals w
            JOIN users u ON u.telegram_id = w.telegram_id
            WHERE w.status = 'pending'
            ORDER BY w.requested_at
        """) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def set_withdrawal_status(withdrawal_id: int, status: str):
    """Mark withdrawal as done or rejected."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            UPDATE withdrawals
            SET status = ?, processed_at = CURRENT_TIMESTAMP
            WHERE id = ?
        """, (status, withdrawal_id))
        await db.commit()


# ═══════════════════════════════════════════════════════════════════════════════
# TASK HELPERS
# ═══════════════════════════════════════════════════════════════════════════════

async def create_task(task_type: str, description: str, reddit_url: str,
                      target_channel: str, random_comment: str,
                      real_content: str, edit_after_hours: float,
                      task_payout: float | None = None) -> int:
    """Insert a new draft task. Payout can be set by admin; falls back to type default."""
    if task_payout is None:
        task_payout = PAYOUT_POST if task_type == "post" else PAYOUT_COMMENT
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
            INSERT INTO tasks
                (type, description, reddit_url, target_channel,
                 random_comment, real_content, edit_after_hours,
                 task_payout, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'draft')
        """, (task_type, description, reddit_url, target_channel,
              random_comment, real_content, edit_after_hours, task_payout))
        await db.commit()
        return cur.lastrowid


async def get_draft_tasks() -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM tasks WHERE status = 'draft' ORDER BY created_at"
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def set_task_message(task_id: int, message_id: int, chat_id: int):
    """Store Telegram message ID and mark task open after posting."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            UPDATE tasks SET message_id = ?, chat_id = ?, status = 'open'
            WHERE id = ?
        """, (message_id, chat_id, task_id))
        await db.commit()


async def get_task(task_id: int) -> dict | None:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM tasks WHERE id = ?", (task_id,)
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def set_task_status(task_id: int, status: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE tasks SET status = ? WHERE id = ?", (status, task_id)
        )
        await db.commit()


async def set_task_claiming(task_id: int, open_flag: bool,
                            allowed_usernames: str | None = None):
    """
    Enable or disable claiming for a task.
    allowed_usernames: comma-separated lowercase usernames (no @), or None for everyone.
    """
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE tasks SET claiming_open = ?, allowed_usernames = ? WHERE id = ?",
            (1 if open_flag else 0, allowed_usernames, task_id)
        )
        await db.commit()


async def delete_draft_task(task_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "DELETE FROM tasks WHERE id = ? AND status = 'draft'", (task_id,)
        )
        await db.commit()


# ═══════════════════════════════════════════════════════════════════════════════
# CLAIM HELPERS
# ═══════════════════════════════════════════════════════════════════════════════

async def create_claim(task_id: int, telegram_id: int,
                       edit_due_at: str, proof_deadline_at: str) -> int:
    """Create a claim with edit and proof deadlines. Returns claim ID."""
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
            INSERT INTO claims (task_id, telegram_id, edit_due_at, proof_deadline_at)
            VALUES (?, ?, ?, ?)
        """, (task_id, telegram_id, edit_due_at, proof_deadline_at))
        await db.commit()
        return cur.lastrowid


async def get_claim_for_task(task_id: int) -> dict | None:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM claims WHERE task_id = ? AND status = 'claimed'",
            (task_id,)
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def recent_claims_count(telegram_id: int, minutes: int = 30) -> int:
    """How many tasks this user has claimed in the last `minutes` minutes."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("""
            SELECT COUNT(*) FROM claims
            WHERE telegram_id = ?
              AND claimed_at >= datetime('now', ? || ' minutes')
              AND status IN ('claimed', 'completed')
        """, (telegram_id, f"-{minutes}")) as cur:
            row = await cur.fetchone()
            return row[0] if row else 0


async def get_due_edit_claims() -> list[dict]:
    """Claims where edit timer has elapsed but reminder not yet sent."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT c.*, t.real_content, t.reddit_url, t.description
            FROM claims c
            JOIN tasks t ON t.id = c.task_id
            WHERE c.status = 'claimed'
              AND c.edit_notified = 0
              AND c.edit_due_at <= datetime('now')
        """) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def set_claim_dm_message(claim_id: int, message_id: int):
    """Store the Telegram message_id of the DM task card sent to the worker."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE claims SET dm_message_id = ? WHERE id = ?",
            (message_id, claim_id)
        )
        await db.commit()


async def mark_edit_notified(claim_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE claims SET edit_notified = 1 WHERE id = ?", (claim_id,)
        )
        await db.commit()


async def get_expired_claims() -> list[dict]:
    """
    Claims that have passed their proof deadline without being completed.
    Returns full claim + task info needed for reopening.
    """
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT c.*, t.message_id, t.chat_id, t.type AS task_type
            FROM claims c
            JOIN tasks t ON t.id = c.task_id
            WHERE c.status = 'claimed'
              AND c.proof_deadline_at IS NOT NULL
              AND c.proof_deadline_at <= datetime('now')
        """) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def reopen_expired_task(task_id: int, claim_id: int):
    """Mark an expired claim as expired and reopen the task."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE claims SET status = 'expired' WHERE id = ?", (claim_id,)
        )
        await db.execute(
            "UPDATE tasks SET status = 'open' WHERE id = ?", (task_id,)
        )
        await db.commit()


async def check_duplicate_proof(submission_url: str) -> bool:
    """Returns True if this Reddit URL has already been submitted."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM claims WHERE submission_url = ?",
            (submission_url,)
        ) as cur:
            row = await cur.fetchone()
            return (row[0] or 0) > 0


async def complete_claim(task_id: int, telegram_id: int,
                         submission_url: str):
    """Mark claim completed and append to the log."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            UPDATE claims
            SET status = 'completed',
                completed_at = CURRENT_TIMESTAMP,
                submission_url = ?
            WHERE task_id = ? AND telegram_id = ?
        """, (submission_url, task_id, telegram_id))

        async with db.execute(
            "SELECT username FROM users WHERE telegram_id = ?", (telegram_id,)
        ) as cur:
            row = await cur.fetchone()
            username = row[0] if row else str(telegram_id)

        await db.execute("""
            INSERT INTO completed_log (task_id, telegram_id, username, submission_url)
            VALUES (?, ?, ?, ?)
        """, (task_id, telegram_id, username, submission_url))
        await db.commit()


async def mark_claim_paid(claim_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE claims SET payment_status = 'paid' WHERE id = ?",
            (claim_id,)
        )
        await db.commit()


async def mark_claim_pending(claim_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE claims SET payment_status = 'pending' WHERE id = ?",
            (claim_id,)
        )
        await db.commit()


# ═══════════════════════════════════════════════════════════════════════════════
# LOG / ANALYTICS
# ═══════════════════════════════════════════════════════════════════════════════

async def get_completed_log(limit: int = 50) -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT * FROM completed_log
            ORDER BY completed_at DESC LIMIT ?
        """, (limit,)) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def get_admin_stats() -> dict:
    """Aggregate stats for the /admin_stats command."""
    async with aiosqlite.connect(DB_PATH) as db:
        stats = {}

        async with db.execute(
            "SELECT COUNT(*) FROM tasks WHERE DATE(created_at) = DATE('now')"
        ) as cur:
            stats["tasks_today"] = (await cur.fetchone())[0]

        async with db.execute(
            "SELECT COUNT(*) FROM completed_log WHERE DATE(completed_at) = DATE('now')"
        ) as cur:
            stats["completed_today"] = (await cur.fetchone())[0]

        async with db.execute(
            "SELECT COUNT(*) FROM claims WHERE status = 'claimed'"
        ) as cur:
            stats["pending_proofs"] = (await cur.fetchone())[0]

        async with db.execute("""
            SELECT COALESCE(SUM(t.task_payout), 0)
            FROM claims c JOIN tasks t ON t.id = c.task_id
            WHERE c.payment_status = 'paid'
        """) as cur:
            stats["total_payouts"] = (await cur.fetchone())[0]

        async with db.execute("""
            SELECT COUNT(DISTINCT telegram_id) FROM claims
            WHERE DATE(claimed_at) = DATE('now')
        """) as cur:
            stats["active_workers_today"] = (await cur.fetchone())[0]

        async with db.execute(
            "SELECT COUNT(*) FROM users WHERE status = 'approved'"
        ) as cur:
            stats["total_approved"] = (await cur.fetchone())[0]

        async with db.execute(
            "SELECT COUNT(*) FROM withdrawals WHERE status = 'pending'"
        ) as cur:
            stats["pending_withdrawals"] = (await cur.fetchone())[0]

        return stats


# ── License key ledger (developer's issued keys) ──────────────────────────────

async def create_license_key(key: str, plan: str, client_username: str,
                              client_company: str, duration_label: str,
                              expires_at: str):
    """Store a newly generated license key in the developer ledger."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """INSERT INTO license_keys
               (key, plan, client_username, client_company, duration_label, expires_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (key, plan, client_username, client_company, duration_label, expires_at)
        )
        await db.commit()


async def get_license_key(key: str) -> dict | None:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM license_keys WHERE key = ?", (key.strip().upper(),)
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def revoke_license_key(key: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE license_keys SET is_active = 0 WHERE key = ?",
            (key.strip().upper(),)
        )
        await db.commit()


async def extend_license_key(key: str, new_expiry: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE license_keys SET expires_at = ?, is_active = 1 WHERE key = ?",
            (new_expiry, key.strip().upper())
        )
        await db.commit()


async def get_all_license_keys() -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM license_keys ORDER BY created_at DESC"
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


# ── Active bot license (singleton for this bot instance) ─────────────────────

async def activate_bot_license(key: str, plan: str, expires_at: str,
                                client_username: str = ""):
    """Upsert the singleton bot_license row."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """INSERT INTO bot_license (id, key, plan, expires_at, client_username)
               VALUES (1, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET
                 key=excluded.key, plan=excluded.plan,
                 expires_at=excluded.expires_at,
                 client_username=excluded.client_username,
                 activated_at=CURRENT_TIMESTAMP""",
            (key, plan, expires_at, client_username)
        )
        await db.commit()


async def get_bot_license() -> dict | None:
    """Return the active bot_license row, or None if never activated."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM bot_license WHERE id = 1") as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def get_leaderboard(limit: int = 10) -> list[dict]:
    """Top referrers by referral_earnings."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT username, referral_earnings,
                   (SELECT COUNT(*) FROM users u2
                    WHERE u2.referred_by = u.telegram_id) AS referral_count
            FROM users u
            WHERE referral_earnings > 0
            ORDER BY referral_earnings DESC
            LIMIT ?
        """, (limit,)) as cur:
            return [dict(r) for r in await cur.fetchall()]
