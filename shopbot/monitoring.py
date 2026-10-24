"""Durable per-shop health signals and deduplicated incident notifications.

No network calls are made here; all observations are tenant-scoped database reads.
Messages never contain credentials, buyer names, error payloads or chat contents.
"""

import json
from datetime import UTC, datetime, timedelta

from .delivery_parts import delivery_unresolved
from .domain import utcnow

MONITOR_INTERVAL_SECONDS = 60
PENDING_ALERT_AFTER = timedelta(minutes=15)
UNCERTAIN_ALERT_AFTER = timedelta(minutes=10)
POLL_ALERT_AFTER = timedelta(minutes=10)
ERROR_WINDOW = timedelta(minutes=10)
REMINDER_AFTER = timedelta(hours=6)
RATE_LIMIT_THRESHOLD = 3
NETWORK_ERROR_THRESHOLD = 5

_ALERTS = {
    "pending": "Необработанные оплаченные заказы",
    "uncertain": "Выдачи, требующие проверки",
    "poll": "Опрос Playerok не работает",
    "rate_limit": "Playerok ограничивает запросы (429)",
    "network": "Много сетевых ошибок Playerok",
}


def _timestamp(value):
    if not value:
        return None
    try:
        result = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return result.replace(tzinfo=UTC) if result.tzinfo is None else result.astimezone(UTC)


def _seconds_since(value, now):
    observed = _timestamp(value)
    return max(0, int((now - observed).total_seconds())) if observed else 0


def _read_json(value, default):
    try:
        result = json.loads(value) if value else default
        return result if isinstance(result, dict) else default
    except (TypeError, ValueError):
        return default


class MonitoringOperations:
    def monitor_record_error(self, kind: str, *, at: str | None = None):
        """Rolling error counters survive worker restart without leaking exception text."""
        if kind not in {"rate_limit", "network"}:
            raise ValueError("Unknown monitor error category")
        now = _timestamp(at or utcnow())
        with self.transaction():
            data = _read_json(self.setting("monitor:errors"), {})
            started = _timestamp(data.get("started_at"))
            if started is None or now - started >= ERROR_WINDOW or now < started:
                data = {"started_at": now.isoformat(), "rate_limit": 0, "network": 0}
            data[kind] = int(data.get(kind, 0)) + 1
            self.setting("monitor:errors", json.dumps(data))
            return data[kind]

    def monitor_check(self, *, at: str | None = None, poll_interval: int = 15) -> dict:
        """Snapshot gauges and emit at most one incident + one recovery per transition."""
        now = _timestamp(at or utcnow())
        with self.transaction():
            started_at = self.setting("monitor:first_seen_at")
            if not _timestamp(started_at):
                started_at = now.isoformat()
                self.setting("monitor:first_seen_at", started_at)
            pending = self.one(
                "SELECT COUNT(*) AS total, MIN(created_at) AS oldest FROM orders "
                "WHERE history_imported=0 AND market_status='PAID' "
                "AND state NOT IN ('delivered','cancelled')"
            )
            unfulfilled = self.one(
                "SELECT COUNT(*) AS total FROM orders WHERE history_imported=0 "
                "AND market_status='PAID' AND delivery_message_id IS NULL "
                "AND state NOT IN ('sent','delivered','cancelled')"
            )
            candidates = self.all(
                "SELECT state,delivery_checkpoint,delivery_message_id,delivery_attempted_at,"
                "created_at FROM orders WHERE history_imported=0 "
                "AND delivery_message_id IS NULL AND (state IN ('sending','uncertain') "
                "OR delivery_checkpoint IS NOT NULL)"
            )
            unresolved = []
            for row in candidates:
                try:
                    unknown = delivery_unresolved(row)
                except (ValueError, KeyError, TypeError):
                    # Corrupt/unknown evidence requires review too; never include
                    # its raw contents in an incident or metric line.
                    unknown = True
                if unknown:
                    unresolved.append(row["delivery_attempted_at"] or row["created_at"])
            uncertain = {"total": len(unresolved), "oldest": min(unresolved, default=None)}
            pending_age = _seconds_since(pending["oldest"], now)
            uncertain_age = _seconds_since(uncertain["oldest"], now)
            last_success = self.setting("worker:last_success_at")
            poll_age = _seconds_since(last_success or started_at, now)
            errors = _read_json(self.setting("monitor:errors"), {})
            first_error = _timestamp(errors.get("started_at"))
            valid_errors = (
                first_error is not None and first_error <= now and now - first_error < ERROR_WINDOW
            )
            rate_limit_count = int(errors.get("rate_limit", 0)) if valid_errors else 0
            network_count = int(errors.get("network", 0)) if valid_errors else 0
            poll_deadline = max(POLL_ALERT_AFTER.total_seconds(), poll_interval * 6)
            active = {
                "pending": pending["total"] > 0
                and pending_age >= PENDING_ALERT_AFTER.total_seconds(),
                "uncertain": uncertain["total"] > 0
                and uncertain_age >= UNCERTAIN_ALERT_AFTER.total_seconds(),
                "poll": poll_age >= poll_deadline,
                "rate_limit": rate_limit_count >= RATE_LIMIT_THRESHOLD,
                "network": network_count >= NETWORK_ERROR_THRESHOLD,
            }
            snapshot = {
                "checked_at": now.isoformat(),
                "pending_paid_count": pending["total"],
                "unfulfilled_paid_count": unfulfilled["total"],
                "oldest_pending_paid_seconds": pending_age,
                "uncertain_count": uncertain["total"],
                "oldest_uncertain_seconds": uncertain_age,
                "last_successful_poll_at": last_success,
                "seconds_since_successful_poll": poll_age,
                "rate_limit_errors_10m": rate_limit_count,
                "network_errors_10m": network_count,
                "active_alerts": [key for key, value in active.items() if value],
            }
            self.setting("monitor:snapshot", json.dumps(snapshot, ensure_ascii=False))
            details = {
                "pending": (
                    f"Оплаченных незавершённых заказов: {pending['total']}. "
                    f"Самый старый: {pending_age // 60} мин."
                ),
                "uncertain": (
                    f"Неопределённых отправок: {uncertain['total']}. "
                    "Не повторяйте выдачу без проверки чата."
                ),
                "poll": f"Нет успешного опроса Playerok уже {poll_age // 60} мин.",
                "rate_limit": f"Ограничений 429 за 10 минут: {rate_limit_count}.",
                "network": f"Сетевых ошибок Playerok за 10 минут: {network_count}.",
            }
            for name, abnormal in active.items():
                key = f"monitor:incident:{name}"
                incident = _read_json(self.setting(key), {})
                was_active = incident.get("active") is True
                sequence = max(0, int(incident.get("sequence", 0)))
                last_sent = _timestamp(incident.get("last_alert_at"))
                reminder = was_active and (last_sent is None or now - last_sent >= REMINDER_AFTER)
                if abnormal and (not was_active or reminder):
                    sequence += 1
                    self.notify(
                        f"monitor:{name}:{sequence}",
                        f"🚨 {_ALERTS[name]}\n{details[name]}\n"
                        "Проверьте магазин и заказы в панели Vendora.",
                    )
                    incident = {
                        "active": True,
                        "sequence": sequence,
                        "last_alert_at": now.isoformat(),
                    }
                elif abnormal:
                    continue
                elif was_active:
                    self.notify(
                        f"monitor:{name}:recovered:{sequence}",
                        f"✅ Восстановлено: {_ALERTS[name].lower()}.",
                    )
                    incident["active"] = False
                else:
                    continue
                self.setting(key, json.dumps(incident, ensure_ascii=False))
            return snapshot
