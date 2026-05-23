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
