"""
Central configuration — reads from environment variables.
"""

import os

# Telegram bot token from @BotFather
BOT_TOKEN: str = os.environ["BOT_TOKEN"]

# Telegram user ID of the admin (integer stored as string in env)
ADMIN_ID: int = int(os.environ["ADMIN_TELEGRAM_ID"])

# Claim cooldown window in minutes
CLAIM_COOLDOWN_MINUTES: int = 30

# License signing secret — used to sign and validate license keys.
# Must be identical on all bot instances that share the same key space.
# Change this before distributing your bot to clients.
SESSION_SECRET: str = os.environ.get("SESSION_SECRET", "REDDIT_TASK_BOT_LICENSE_V1")

# Admin Telegram username shown in /buy (include the @ sign)
ADMIN_USERNAME: str = os.environ.get("ADMIN_USERNAME", "@arshdeep_singhh")

# UPI ID shown in the /buy payment screen
UPI_ID: str = os.environ.get("UPI_ID", "asinghsaini4@okaxis")
