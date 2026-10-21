"""Report calendars; stored timestamps remain UTC."""

from datetime import UTC, datetime, timedelta, timezone


def report_timezone(name: str):
    if name == "UTC":
        return UTC
    if name == "Europe/Moscow":
        return timezone(timedelta(hours=3), name)
    raise ValueError("Неизвестный часовой пояс финансового отчёта.")


def report_day(value, tz=UTC):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.astimezone(tz).date().isoformat() if stamp.tzinfo else None
    except ValueError:
        return None
