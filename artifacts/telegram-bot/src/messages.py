"""
Message text helpers — keeps all user-facing strings in one place.
"""


def task_message(task: dict, status: str = "open",
                 submission_url: str | None = None) -> str:
    """
    Formats the public task message shown in the channel.
    Worker username is intentionally NEVER included here.
    real_content is also never shown here — it's DM'd privately at edit time.
    """
    icon  = {"open": "🟢", "claimed": "🟡", "completed": "✅"}.get(status, "⚪")
    label = {"open": "OPEN", "claimed": "CLAIMED", "completed": "COMPLETED"}.get(status, status.upper())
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


def draft_summary(task: dict) -> str:
    """One-line summary of a draft task for the /drafts list."""
    hours = task.get("edit_after_hours") or 8
    return (
        f"• <b>Draft #{task['id']}</b> [{task['type'].upper()}] → {task['target_channel']}\n"
        f"  {task['description'][:60]}{'…' if len(task['description']) > 60 else ''}\n"
        f"  ⏱ Edit after {hours}h"
    )


def claim_instructions(task: dict, edit_hours: float) -> str:
    """DM sent to a worker immediately after they claim a task."""
    return (
        f"✅ <b>You claimed Task #{task['id']}!</b>\n\n"
        f"📋 <b>Description:</b> {task['description']}\n"
        f"🔗 <b>Target URL:</b> {task['reddit_url']}\n\n"
        f"<b>Step 1 — Post this comment now:</b>\n"
        f"<blockquote>{task['random_comment']}</blockquote>\n\n"
        f"⏳ <b>In {edit_hours} hour(s)</b> you'll receive the real content to edit your comment to.\n\n"
        f"Once you've edited, send:\n"
        f"<code>/submit {task['id']} https://reddit.com/r/.../your-comment</code>"
    )


def edit_reminder(task_id: int, real_content: str, reddit_url: str) -> str:
    """DM sent to a worker when the edit timer fires."""
    return (
        f"⏰ <b>Time to edit your comment for Task #{task_id}!</b>\n\n"
        f"🔗 <b>Go to:</b> {reddit_url}\n\n"
        f"<b>Edit your comment to this exact text:</b>\n"
        f"<blockquote>{real_content}</blockquote>\n\n"
        f"Once done, submit with:\n"
        f"<code>/submit {task_id} https://reddit.com/r/.../your-comment</code>"
    )


def task_message_admin_note(task: dict, username: str) -> str:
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
