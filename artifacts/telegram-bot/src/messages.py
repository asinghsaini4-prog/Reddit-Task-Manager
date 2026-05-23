"""
Message text helpers — all user-facing strings in one place.
"""


def task_message(task: dict, status: str = "open",
                 submission_url: str | None = None,
                 payout: float | None = None) -> str:
    """
    Public channel task message.
    Worker identity is NEVER included — only shown in admin DMs.
    """
    icon  = {"open": "🟢", "claimed": "🟡", "completed": "✅"}.get(status, "⚪")
    label = {"open": "OPEN", "claimed": "CLAIMED", "completed": "COMPLETED"}.get(
        status, status.upper()
    )
    task_type = task["type"].upper()
    payout    = payout or task.get("task_payout") or 10

    lines = [
        f"{icon} <b>Task #{task['id']} — {task_type}</b>  [{label}]",
        "",
        f"📋 <b>Description:</b>",
        task["description"],
        "",
        f"🔗 <b>Target URL:</b> {task['reddit_url']}",
        f"💰 <b>Payout:</b> ₹{payout:.0f}",
    ]

    if status == "completed" and submission_url:
        lines += ["", f"✅ <b>Submission:</b> {submission_url}"]

    return "\n".join(lines)


def draft_summary(task: dict) -> str:
    """One-line draft overview for /drafts list."""
    hours  = task.get("edit_after_hours") or 8
    payout = task.get("task_payout") or 10
    return (
        f"• <b>Draft #{task['id']}</b> [{task['type'].upper()}] → {task['target_channel']}\n"
        f"  {task['description'][:60]}{'…' if len(task['description']) > 60 else ''}\n"
        f"  ⏱ Edit after {hours}h  |  💰 ₹{payout:.0f}"
    )


def claim_dm_full(task: dict, edit_hours: float) -> str:
    """
    Full task card DM sent to worker immediately after claiming.
    Shown with a 'Task Done' button — worker taps it to submit proof.
    """
    payout = task.get("task_payout") or 10
    return (
        f"✅ <b>Task #{task['id']} Claimed!</b>\n"
        f"{'─' * 30}\n"
        f"📋 <b>Type:</b> {task['type'].upper()}\n"
        f"💰 <b>Payout:</b> ₹{payout:.0f}\n\n"
        f"📌 <b>Description:</b>\n{task['description']}\n\n"
        f"🔗 <b>Target URL:</b>\n{task['reddit_url']}\n\n"
        f"{'─' * 30}\n"
        f"📝 <b>STEP 1 — Post this comment RIGHT NOW:</b>\n\n"
        f"<blockquote>{task['random_comment']}</blockquote>\n\n"
        f"⏳ In <b>{int(edit_hours)} hour(s)</b> you'll receive the real edit content.\n\n"
        f"{'─' * 30}\n"
        f"When you have completed all steps, tap <b>✅ Task Done</b> below."
    )


def claim_dm_after_edit(task: dict, real_content: str) -> str:
    """
    Updated task card DM shown after the edit timer fires.
    Replaces the original DM — still has the Task Done button.
    """
    payout = task.get("task_payout") or 10
    return (
        f"⏰ <b>Task #{task['id']} — Time to Edit!</b>\n"
        f"{'─' * 30}\n"
        f"💰 <b>Payout:</b> ₹{payout:.0f}\n\n"
        f"🔗 <b>Go to:</b> {task['reddit_url']}\n\n"
        f"✏️ <b>Edit your comment to:</b>\n\n"
        f"<blockquote>{real_content}</blockquote>\n\n"
        f"{'─' * 30}\n"
        f"Once edited, tap <b>✅ Task Done</b> below to submit proof."
    )


# Keep old name as alias (used nowhere now but prevents import errors)
def claim_instructions(task: dict, edit_hours: float) -> str:
    return claim_dm_full(task, edit_hours)


def edit_reminder(task_id: int, real_content: str, reddit_url: str) -> str:
    """Fallback plain DM if the original DM card can't be edited."""
    return (
        f"⏰ <b>Time to edit your comment for Task #{task_id}!</b>\n\n"
        f"🔗 Go to: {reddit_url}\n\n"
        f"<b>Edit your comment to:</b>\n"
        f"<blockquote>{real_content}</blockquote>\n\n"
        f"Tap <b>✅ Task Done</b> in your earlier task message to submit proof."
    )


def task_message_admin_note(task: dict, username: str) -> str:
    return (
        f"🔔 <b>Task #{task['id']}</b> claimed by @{username or 'unknown'}."
    )


def verification_received() -> str:
    return (
        "✅ <b>Verification submitted!</b>\n\n"
        "Your Reddit profile and CQS proof have been sent to the admin.\n"
        "You'll be notified once approved."
    )


def already_verified() -> str:
    return (
        "✅ You're already an approved worker!\n"
        "Use /tasks to see open tasks."
    )


def not_approved() -> str:
    return (
        "🚫 You are not an approved worker yet.\n"
        "Use /verify to submit your verification."
    )


def claim_limit_reached() -> str:
    return (
        "🚫 You have reached the maximum number of claims "
        "allowed in the past 30 minutes."
    )
