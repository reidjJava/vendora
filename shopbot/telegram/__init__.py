"""Telegram notifications and minimal quick commands. Contains no Playerok SDK dependency."""

from .handlers import configure_bot_menu, create_dispatcher
from .notifications import flush_notifications

__all__ = ["configure_bot_menu", "create_dispatcher", "flush_notifications"]
