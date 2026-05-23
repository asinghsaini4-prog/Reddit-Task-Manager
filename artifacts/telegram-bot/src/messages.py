"""
Message text helpers — keeps all user-facing strings in one place.
"""


def task_message(task: dict, status: str = "open",
                 worker_username: str | None = None,
                 submission_url: str | None = None) -> str:
    """
    Formats the public task message shown in the channel.
    Worker username is intentionally hidden from this text.
    """
    icon = "🟢" if status == "open" else "🟡" if status == "claimed" else "✅"
    label = "OPEN" if status == "open" else "CLAIMED" if status == "claimed" else "COMPLETED"

    task_type = task["type"].upper()
    lines = [
        f"{icon} <b>Task #{task['id']} — {task_type}</b>  [{label}]",
        "",
        f"📋 <b>Description:</b>",
        task["description"],
        "",
        f"🔗 <b>Target URL:</b> {task['reddit_url']}",
    ]

    if status == "completed" and submission_url:
        lines += ["", f"✅ <b>Completed submission:</b> {submission_url}"]

    return "\n".join(lines)


def task_message_admin_note(task: dict, username: str) -> str:
    """Admin-only DM that reveals who claimed the task."""
    return (
        f"🔔 <b>Task #{task['id']}</b> was just claimed by "
        f"@{username or 'unknown'}."
    )


def verification_received() -> str:
    return (
        "✅ <b>Verification submitted!</b>\n\n"
        "Your Reddit profile and CQS proof have been sent to the admin for review.\n"
        "You'll be notified once a decision is made."
    )


def already_verified() -> str:
    return "✅ You are already an approved worker! Use /tasks to see open tasks."


def not_approved() -> str:
    return (
        "🚫 You are not an approved worker yet.\n"
        "Use /verify to submit your verification, or wait for admin approval."
    )


def cooldown_message(minutes_left: int) -> str:
    return (
        f"⏳ You need to wait <b>{minutes_left} more minute(s)</b> before claiming another task.\n"
        f"Workers with 1 Reddit account may claim 1 task per 30 minutes."
    )


def claim_limit_reached() -> str:
    return (
        "🚫 You have already claimed the maximum number of tasks "
        "allowed in the past 30 minutes."
    )
