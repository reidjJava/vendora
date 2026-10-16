"""Validation shared by the HTTP boundary and the Playerok worker."""

from uuid import UUID


def chat_id(value):
    try:
        return str(UUID(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("Неверный идентификатор чата.") from exc


def chat_cursor(value):
    if value is not None and (not isinstance(value, str) or not 1 <= len(value) <= 2048):
        raise ValueError("Неверная страница переписки.")
    return value


def reply_text(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 4000:
        raise ValueError("Введите сообщение от 1 до 4000 символов.")
    return value.strip()
