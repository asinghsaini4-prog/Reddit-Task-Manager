"""
Database module — handles all SQLite operations.
Uses aiosqlite for async access from python-telegram-bot handlers.
"""

import aiosqlite
import os

DB_PATH = os.path.join(os.path.dirname(__file__), "..", "bot.db")


async def init_db():
    """Create all tables if they don't exist yet."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript("""
            -- Users who have applied or been approved/rejected
            CREATE TABLE IF NOT EXISTS users (
                telegram_id     INTEGER PRIMARY KEY,
                username        TEXT,
                reddit_profile  TEXT,
                cqs_proof       TEXT,       -- URL or file_id of screenshot
                status          TEXT DEFAULT 'pending',  -- pending / approved / rejected
                reddit_accounts INTEGER DEFAULT 1,       -- 1 or 2 approved Reddit accounts
                created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            -- Tasks posted by admins
            CREATE TABLE IF NOT EXISTS tasks (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                type            TEXT,       -- 'comment' or 'post'
                description     TEXT,
                reddit_url      TEXT,       -- target Reddit URL for the task
                message_id      INTEGER,    -- Telegram message ID in the channel
                chat_id         INTEGER,    -- Telegram chat/channel ID
                status          TEXT DEFAULT 'open',    -- open / claimed / completed
                created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            -- Claims made by approved users
            CREATE TABLE IF NOT EXISTS claims (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id         INTEGER REFERENCES tasks(id),
                telegram_id     INTEGER REFERENCES users(telegram_id),
                claimed_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                completed_at    TIMESTAMP,
                submission_url  TEXT,       -- Reddit link submitted after completion
                status          TEXT DEFAULT 'claimed'  -- claimed / completed
            );

            -- Completed task log (append-only history)
            CREATE TABLE IF NOT EXISTS completed_log (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id         INTEGER,
                telegram_id     INTEGER,
                username        TEXT,
                submission_url  TEXT,
                completed_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
        """)
        await db.commit()


# ── User helpers ──────────────────────────────────────────────────────────────

async def upsert_user(telegram_id: int, username: str,
                      reddit_profile: str, cqs_proof: str):
    """Insert or update a user's verification application."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO users (telegram_id, username, reddit_profile, cqs_proof, status)
            VALUES (?, ?, ?, ?, 'pending')
            ON CONFLICT(telegram_id) DO UPDATE SET
                username       = excluded.username,
                reddit_profile = excluded.reddit_profile,
                cqs_proof      = excluded.cqs_proof,
                status         = 'pending'
        """, (telegram_id, username, reddit_profile, cqs_proof))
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
            rows = await cur.fetchall()
            return [dict(r) for r in rows]


async def set_user_status(telegram_id: int, status: str,
                          reddit_accounts: int = 1):
    """Approve or reject a user. Also sets the number of Reddit accounts."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            UPDATE users
            SET status = ?, reddit_accounts = ?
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


# ── Task helpers ──────────────────────────────────────────────────────────────

async def create_task(task_type: str, description: str,
                      reddit_url: str) -> int:
    """Insert a new task and return its ID."""
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
            INSERT INTO tasks (type, description, reddit_url)
            VALUES (?, ?, ?)
        """, (task_type, description, reddit_url))
        await db.commit()
        return cur.lastrowid


async def set_task_message(task_id: int, message_id: int, chat_id: int):
    """Store the Telegram message ID once the task is posted."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            UPDATE tasks SET message_id = ?, chat_id = ? WHERE id = ?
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


# ── Claim helpers ─────────────────────────────────────────────────────────────

async def create_claim(task_id: int, telegram_id: int) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
            INSERT INTO claims (task_id, telegram_id) VALUES (?, ?)
        """, (task_id, telegram_id))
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
    """How many tasks this user claimed in the last `minutes` minutes."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("""
            SELECT COUNT(*) FROM claims
            WHERE telegram_id = ?
              AND claimed_at >= datetime('now', ? || ' minutes')
        """, (telegram_id, f"-{minutes}")) as cur:
            row = await cur.fetchone()
            return row[0] if row else 0


async def complete_claim(task_id: int, telegram_id: int,
                         submission_url: str):
    """Mark a claim as completed and append to the log."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            UPDATE claims
            SET status = 'completed',
                completed_at = CURRENT_TIMESTAMP,
                submission_url = ?
            WHERE task_id = ? AND telegram_id = ?
        """, (submission_url, task_id, telegram_id))

        # Fetch username for the log
        async with db.execute(
            "SELECT username FROM users WHERE telegram_id = ?", (telegram_id,)
        ) as cur:
            row = await cur.fetchone()
            username = row[0] if row else str(telegram_id)

        await db.execute("""
            INSERT INTO completed_log
                (task_id, telegram_id, username, submission_url)
            VALUES (?, ?, ?, ?)
        """, (task_id, telegram_id, username, submission_url))
        await db.commit()


async def get_completed_log(limit: int = 50) -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT * FROM completed_log
            ORDER BY completed_at DESC LIMIT ?
        """, (limit,)) as cur:
            return [dict(r) for r in await cur.fetchall()]
