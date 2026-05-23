"""
Database module — handles all SQLite operations.
Uses aiosqlite for async access from python-telegram-bot handlers.
"""

import aiosqlite
import os

DB_PATH = os.path.join(os.path.dirname(__file__), "..", "bot.db")


async def init_db():
    """Create all tables and apply any missing column migrations."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript("""
            -- Users who have applied or been approved/rejected
            CREATE TABLE IF NOT EXISTS users (
                telegram_id     INTEGER PRIMARY KEY,
                username        TEXT,
                reddit_profile  TEXT,
                cqs_proof       TEXT,
                status          TEXT DEFAULT 'pending',  -- pending / approved / rejected
                reddit_accounts INTEGER DEFAULT 1,
                created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            -- Tasks (drafts or live)
            CREATE TABLE IF NOT EXISTS tasks (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                type              TEXT,           -- 'comment' or 'post'
                description       TEXT,           -- shown publicly in channel
                reddit_url        TEXT,           -- target Reddit thread URL
                target_channel    TEXT,           -- e.g. @mychannel or -1001234
                random_comment    TEXT,           -- initial dummy comment workers post first
                real_content      TEXT,           -- actual edit content, revealed after timer
                edit_after_hours  REAL DEFAULT 8, -- hours after claim before edit is revealed
                message_id        INTEGER,        -- Telegram message ID in channel (set after send)
                chat_id           INTEGER,        -- Telegram chat ID (set after send)
                status            TEXT DEFAULT 'draft',  -- draft / open / claimed / completed
                created_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            -- Claims made by approved users
            CREATE TABLE IF NOT EXISTS claims (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id         INTEGER REFERENCES tasks(id),
                telegram_id     INTEGER REFERENCES users(telegram_id),
                claimed_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                edit_due_at     TIMESTAMP,      -- when worker should edit their comment
                edit_notified   INTEGER DEFAULT 0,  -- 1 once the edit reminder was sent
                completed_at    TIMESTAMP,
                submission_url  TEXT,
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

        # ── Safe migrations for existing databases ──────────────────────────
        # Add any columns that were introduced after the initial schema.
        migrations = [
            ("tasks",  "target_channel",   "TEXT"),
            ("tasks",  "random_comment",   "TEXT"),
            ("tasks",  "real_content",     "TEXT"),
            ("tasks",  "edit_after_hours", "REAL DEFAULT 8"),
            ("claims", "edit_due_at",      "TIMESTAMP"),
            ("claims", "edit_notified",    "INTEGER DEFAULT 0"),
        ]
        for table, col, col_type in migrations:
            try:
                await db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_type}")
                await db.commit()
            except Exception:
                pass  # column already exists — that's fine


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
            return [dict(r) for r in await cur.fetchall()]


async def set_user_status(telegram_id: int, status: str,
                          reddit_accounts: int = 1):
    """Approve or reject a user. Also sets the number of Reddit accounts."""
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


# ── Task helpers ──────────────────────────────────────────────────────────────

async def create_task(task_type: str, description: str, reddit_url: str,
                      target_channel: str, random_comment: str,
                      real_content: str, edit_after_hours: float) -> int:
    """Insert a new draft task and return its ID."""
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
            INSERT INTO tasks
                (type, description, reddit_url, target_channel,
                 random_comment, real_content, edit_after_hours, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'draft')
        """, (task_type, description, reddit_url, target_channel,
              random_comment, real_content, edit_after_hours))
        await db.commit()
        return cur.lastrowid


async def get_draft_tasks() -> list[dict]:
    """Return all tasks that are still in draft (not yet posted to channel)."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM tasks WHERE status = 'draft' ORDER BY created_at"
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def set_task_message(task_id: int, message_id: int, chat_id: int):
    """Store the Telegram message ID once the task is posted to a channel."""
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


async def delete_draft_task(task_id: int):
    """Remove a draft task (before it's been posted)."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "DELETE FROM tasks WHERE id = ? AND status = 'draft'", (task_id,)
        )
        await db.commit()


# ── Claim helpers ─────────────────────────────────────────────────────────────

async def create_claim(task_id: int, telegram_id: int,
                       edit_due_at: str) -> int:
    """
    Create a claim and record when the edit reminder should fire.
    edit_due_at is an ISO datetime string (UTC).
    """
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
            INSERT INTO claims (task_id, telegram_id, edit_due_at)
            VALUES (?, ?, ?)
        """, (task_id, telegram_id, edit_due_at))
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


async def get_due_edit_claims() -> list[dict]:
    """
    Return all claims where the edit timer has elapsed but the
    edit reminder has not yet been sent.
    """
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


async def mark_edit_notified(claim_id: int):
    """Mark that the edit reminder has been sent for this claim."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE claims SET edit_notified = 1 WHERE id = ?", (claim_id,)
        )
        await db.commit()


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
