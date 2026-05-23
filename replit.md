# Reddit Task Management Bot

A Telegram bot that manages Reddit tasks for a team channel. Workers verify with Reddit profiles and CQS screenshots, admins approve them, then workers claim and complete posted tasks.

## Run & Operate

- **Start bot:** The `Reddit Task Bot` workflow runs it automatically — `cd artifacts/telegram-bot && python main.py`
- Database is created automatically at `artifacts/telegram-bot/bot.db` on first run
- Required secrets: `BOT_TOKEN`, `ADMIN_TELEGRAM_ID`

## Stack

- Python 3.11
- python-telegram-bot 20.7 (async)
- SQLite via aiosqlite
- No web frontend — pure Telegram bot

## Where things live

```
artifacts/telegram-bot/
  main.py                  — entry point, Application setup
  src/
    config.py              — reads BOT_TOKEN, ADMIN_TELEGRAM_ID from env
    database.py            — all SQLite helpers (users, tasks, claims, log)
    messages.py            — user-facing message text
    handlers_user.py       — /start, /verify, /mystatus, /tasks, /submit + claim callback
    handlers_admin.py      — /addtask, /pending, /setaccounts, /log, /broadcast
  bot.db                   — SQLite database (auto-created)
```

## Bot Commands (User-facing)

| Command | Description |
|---------|-------------|
| `/start` | Welcome and instructions |
| `/verify` | Submit Reddit profile + CQS screenshot for approval |
| `/mystatus` | Check your verification status |
| `/tasks` | View open tasks (approved workers only) |
| `/submit <task_id> <reddit_url>` | Submit completed task link |
| `/cancel` | Cancel current conversation |

## Bot Commands (Admin-only)

| Command | Description |
|---------|-------------|
| `/addtask` | Interactive wizard to post a task to a channel |
| `/pending` | List all pending verification requests with approve/reject buttons |
| `/setaccounts <uid> <1\|2>` | Set how many Reddit accounts a user has approved |
| `/log` | View completed task log (last 20) |
| `/broadcast <message>` | Send a message to all approved workers |
| `/adminhelp` | Show admin command list |

## How it works

1. **Verification:** Worker sends `/verify` → submits Reddit URL + CQS proof → admin sees request with approve buttons
2. **Approval:** Admin clicks "Approve (1 account)" or "Approve (2 accounts)" → worker is notified
3. **Tasks:** Admin runs `/addtask` → bot posts formatted task to a channel with "Claim Task" button
4. **Claiming:** Approved worker clicks "Claim Task":
   - 1 Reddit account = 1 claim per 30 minutes
   - 2 Reddit accounts = 2 claims per 30 minutes
   - Worker username is only visible to admin, not public
5. **Completion:** Worker sends `/submit <task_id> <url>` → channel message auto-updates to ✅ Completed

## Architecture decisions

- SQLite is used for simplicity — zero config, file-based, sufficient for small teams
- Admin guard is checked on every admin handler via `admin_only` decorator
- Worker usernames are never shown in public channel messages — only admin receives DM notifications
- Claims table + completed_log are separate: claims track active state, log is append-only history
- ConversationHandlers used for multi-step flows (/verify, /addtask) to keep state clean

## Product

A zero-infrastructure Reddit task management system: admin posts tasks, workers apply and get approved, claim tasks with rate limiting, and submit proof of completion — all via Telegram.

## User preferences

- Code should be clean and beginner-friendly with docstrings
- python-telegram-bot library
- SQLite database

## Gotchas

- The bot must be added as an **admin** of the channel before `/addtask` can post to it
- `ADMIN_TELEGRAM_ID` must be an integer (your Telegram user ID, get it from @userinfobot)
- Bot commands are set in Telegram via `set_my_commands` on startup — may take a few seconds to appear
- `/submit` requires exact format: `/submit 5 https://reddit.com/...`
