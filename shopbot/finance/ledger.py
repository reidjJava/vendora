"""Append-only double-entry finance journal.

The store's existing short transaction/tenant lock owns each complete operation.
Never perform network I/O from these methods.
"""

import hashlib
import json
from datetime import UTC, datetime, time, timedelta
from uuid import UUID

from ..domain import utcnow
from .calendar import report_day, report_timezone
from .extra_deliveries import ALL_SALE_COSTS
from .money import validate_cents

EXPENSE_CATEGORIES = frozenset({"advertising", "subscriptions", "services", "other"})
PAYMENT_ACCOUNTS = frozenset({"cash", "playerok_receivable"})

# Every expense report/list uses alias o. A correction removes both the original
# expense and its legacy reversal, even when they fall in different periods.
ACTIVE_OPERATION = (
    "NOT EXISTS (SELECT 1 FROM finance_expense_deletions d "
    "WHERE d.operation_id=o.id OR d.operation_id=o.reversal_of)"
)


def _digest(value: dict) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _event_key(value: str) -> str:
    try:
        return "manual:expense:" + str(UUID(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("Некорректный ключ повторного запроса.") from exc


class FinanceOperations:
    """Management accounting methods mixed into the existing Store repositories."""

    def finance_dashboard(self, days: int = 30, *, timezone_name: str = "UTC") -> dict:
        """Daily journal costs, never an inferred profit or wallet balance.

        All writers use UTC timestamps. Group the complete period in its calendar,
        independently of the paginated audit lists and without exposing entries.
        Reversals affect the day on which the compensating posting was recorded.
        """
        if type(days) is not int or days not in {7, 30, 90}:
            raise ValueError("Выберите период: 7, 30 или 90 дней.")
        tz = report_timezone(timezone_name)
        today = datetime.now(tz).date()
        first = today - timedelta(days=days - 1)
        start = datetime.combine(first, time.min, tzinfo=tz).astimezone(UTC).isoformat()
        end = (
            datetime.combine(today + timedelta(days=1), time.min, tzinfo=tz)
            .astimezone(UTC)
            .isoformat()
        )
        # UTC hour buckets keep SQL aggregation bounded and portable across both
        # databases. Moscow midnight is 21:00 UTC, so no bucket spans two days.
        bucket_size = 10 if timezone_name == "UTC" else 13

        def calendar_day(bucket):
            return bucket if bucket_size == 10 else report_day(bucket + ":00:00+00:00", tz)

        expenses = self.all(
            f"SELECT substr(o.occurred_at,1,{bucket_size}) AS day,o.category,"
            "SUM(p.debit_cents-p.credit_cents) AS cents "
            "FROM finance_postings p JOIN finance_operations o ON o.id=p.operation_id "
            "WHERE o.status='confirmed' AND p.account='operating_expense' "
            f"AND {ACTIVE_OPERATION} "
            "AND o.occurred_at>=? AND o.occurred_at<? "
            f"GROUP BY substr(o.occurred_at,1,{bucket_size}),o.category",
            (start, end),
        )
        costs = self.all(
            f"SELECT substr(captured_at,1,{bucket_size}) AS day,source,SUM(units_count) AS count,"
            "SUM(CASE WHEN cost_cents IS NOT NULL THEN units_count ELSE 0 END) AS priced_count,"
            "COALESCE(SUM(cost_cents),0) AS cents "
            f"FROM {ALL_SALE_COSTS} c WHERE captured_at>=? AND captured_at<? "
            f"GROUP BY substr(captured_at,1,{bucket_size}),source",
            (start, end),
        )
        unrecorded = self.all(
            f"SELECT substr(o.created_at,1,{bucket_size}) AS day,COUNT(*) AS count FROM orders o "
            "WHERE o.state IN ('sent','delivered') AND o.created_at>=? AND o.created_at<? "
            "AND NOT EXISTS(SELECT 1 FROM finance_sale_costs c "
            "WHERE c.deal_id=o.id AND c.stock_kind='main') "
            f"GROUP BY substr(o.created_at,1,{bucket_size})",
            (start, end),
        )
        series = {
            (first + timedelta(days=i)).isoformat(): {
                "day": (first + timedelta(days=i)).isoformat(),
                "expenses_cents": 0,
                "cost_cents": 0,
                "unpriced_count": 0,
            }
            for i in range(days)
        }
        categories = {}
        for row in expenses:
            cents = int(row["cents"])
            series[calendar_day(row["day"])]["expenses_cents"] += cents
            categories[row["category"]] = categories.get(row["category"], 0) + cents
        delivery_count = estimated_cents = 0
        for row in costs:
            day = calendar_day(row["day"])
            cents = int(row["cents"])
            delivery_count += int(row["count"])
            series[day]["cost_cents"] += cents
            series[day]["unpriced_count"] += int(row["count"]) - int(row["priced_count"])
            if row["source"] == "estimated":
                estimated_cents += cents
        unrecorded_count = 0
        for row in unrecorded:
            count = int(row["count"])
            unrecorded_count += count
            delivery_count += count
            series[calendar_day(row["day"])]["unpriced_count"] += count
        points = list(series.values())
        profit = self.finance_profit_period(
            first.isoformat(),
            today.isoformat(),
            {point["day"]: point["expenses_cents"] for point in points},
            timezone_name=timezone_name,
        )
        for point in points:
            point.update(profit["daily"][point["day"]])
        del profit["daily"]
        return {
            "days": days,
            "start": first.isoformat(),
            "end": today.isoformat(),
            "timezone": timezone_name,
            "revenue_cents": None,
            "profit_cents": profit["profit_cents"],
            "profit": profit,
            "expenses_cents": sum(row["expenses_cents"] for row in points),
            "cost_cents": sum(row["cost_cents"] for row in points),
            "estimated_cost_cents": estimated_cents,
            "delivery_count": delivery_count,
            "unrecorded_delivery_count": unrecorded_count,
            "unpriced_count": sum(row["unpriced_count"] for row in points),
            "categories": [
                {"category": name, "cents": cents}
                for name, cents in sorted(categories.items(), key=lambda item: -item[1])
            ],
            "daily": points,
            "history_complete": False,
            "reconciliation_pending_count": self.finance_wallet_pending_count(),
        }

    def finance_add_expense(
        self,
        amount_cents: int,
        category: str,
        memo: str,
        account: str,
        idempotency_key: str,
        actor: int = 0,
    ) -> dict:
        validate_cents(amount_cents, positive=True)
        if category not in EXPENSE_CATEGORIES:
            raise ValueError("Неизвестная категория расходов.")
        if account not in PAYMENT_ACCOUNTS:
            raise ValueError("Неизвестный счёт списания.")
        if not isinstance(memo, str) or len(memo) > 500:
            raise ValueError("Описание слишком длинное.")
        memo = memo.strip()
        key = _event_key(idempotency_key)
        fingerprint = _digest(
            {"amount": amount_cents, "category": category, "memo": memo, "account": account}
        )
        with self.transaction():
            previous = self.one(
                "SELECT id,payload_hash FROM finance_operations WHERE event_key=?", (key,)
            )
            if previous:
                if previous["payload_hash"] != fingerprint:
                    raise ValueError("Этот ключ запроса уже использован с другими параметрами.")
                return self.finance_operation(previous["id"])
            now = utcnow()
            operation = self.db.execute(
                "INSERT INTO finance_operations "
                "(event_key,payload_hash,kind,category,source,status,amount_cents,memo,"
                "actor_id,occurred_at,created_at) "
                "VALUES (?,?,'expense',?,'manual','confirmed',?,?,?,?,?)",
                (key, fingerprint, category, amount_cents, memo, actor, now, now),
            ).lastrowid
            self.db.execute(
                "INSERT INTO finance_postings(operation_id,account,debit_cents) "
                "VALUES (?,'operating_expense',?)",
                (operation, amount_cents),
            )
            self.db.execute(
                "INSERT INTO finance_postings(operation_id,account,credit_cents) VALUES (?,?,?)",
                (operation, account, amount_cents),
            )
            self.audit(actor, "finance.expense.create", str(operation))
            return self.finance_operation(operation)

    def finance_operation(self, operation_id: int) -> dict:
        record = self.one("SELECT * FROM finance_operations WHERE id=?", (operation_id,))
        if not record:
            raise ValueError("Финансовая операция не найдена.")
        record["postings"] = self.all(
            "SELECT account,debit_cents,credit_cents FROM finance_postings "
            "WHERE operation_id=? ORDER BY id",
            (operation_id,),
        )
        return record

    def finance_list_operations(self, limit: int = 50, offset: int = 0) -> list[dict]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Некорректный размер страницы.")
        if type(offset) is not int or not 0 <= offset <= 1000000:
            raise ValueError("Некорректный номер страницы.")
        rows = self.all(
            f"SELECT o.* FROM finance_operations o WHERE {ACTIVE_OPERATION} "
            "ORDER BY o.id DESC LIMIT ? OFFSET ?",
            (limit, offset),
        )
        if not rows:
            return []
        by_id = {row["id"]: row for row in rows}
        for row in rows:
            row["postings"] = []
        placeholders = ",".join("?" for _ in rows)
        for posting in self.all(
            "SELECT operation_id,account,debit_cents,credit_cents FROM finance_postings "
            f"WHERE operation_id IN ({placeholders}) ORDER BY id",
            tuple(by_id),
        ):
            by_id[posting.pop("operation_id")]["postings"].append(posting)
        return rows

    def finance_delete_expense(self, operation_id: int, actor: int = 0) -> dict:
        """Remove an erroneous expense from reports without destroying evidence."""
        if type(operation_id) is not int or operation_id <= 0:
            raise ValueError("Неверная операция.")
        with self.transaction():
            original = self.finance_operation(operation_id)
            if (
                original["kind"] != "expense"
                or original["source"] != "manual"
                or original["status"] != "confirmed"
            ):
                raise ValueError("Можно удалить только подтверждённый ручной расход.")
            previous = self.one(
                "SELECT id FROM finance_expense_deletions WHERE operation_id=?", (operation_id,)
            )
            if not previous:
                self.db.execute(
                    "INSERT INTO finance_expense_deletions(operation_id,actor_id,deleted_at) "
                    "VALUES (?,?,?)",
                    (operation_id, actor, utcnow()),
                )
                self.audit(actor, "finance.expense.delete", str(operation_id))
            return {"deleted": True, "operation_id": operation_id}

    def finance_reverse_expense(self, operation_id: int, actor: int = 0) -> dict:
        if type(operation_id) is not int or operation_id <= 0:
            raise ValueError("Неверная операция.")
        with self.transaction():
            original = self.finance_operation(operation_id)
            if self.one(
                "SELECT id FROM finance_expense_deletions WHERE operation_id=?", (operation_id,)
            ):
                raise ValueError("Расход уже удалён.")
            if original["kind"] != "expense" or original["status"] != "confirmed":
                raise ValueError("Можно отменить только подтверждённый ручной расход.")
            existing = self.one(
                "SELECT id FROM finance_operations WHERE reversal_of=?", (operation_id,)
            )
            if existing:
                return self.finance_operation(existing["id"])
            now = utcnow()
            key = "manual:reverse:" + str(operation_id)
            fingerprint = _digest({"reversal_of": operation_id})
            reversal = self.db.execute(
                "INSERT INTO finance_operations "
                "(event_key,payload_hash,kind,category,source,status,amount_cents,memo,"
                "actor_id,reversal_of,occurred_at,created_at) "
                "VALUES (?,?,'reversal',?,'manual','confirmed',?,?,?,?,?,?)",
                (
                    key,
                    fingerprint,
                    original["category"],
                    original["amount_cents"],
                    original["memo"],
                    actor,
                    operation_id,
                    now,
                    now,
                ),
            ).lastrowid
            for posting in original["postings"]:
                self.db.execute(
                    "INSERT INTO finance_postings "
                    "(operation_id,account,debit_cents,credit_cents) VALUES (?,?,?,?)",
                    (reversal, posting["account"], posting["credit_cents"], posting["debit_cents"]),
                )
            self.audit(actor, "finance.expense.reverse", str(operation_id))
            return self.finance_operation(reversal)

    def finance_promotion_audit(self, limit: int = 50, offset: int = 0) -> dict:
        """Tariff-priced local attempts only; never claim the wallet was debited.

        Succeeded means the promotion API or a manual review marked it successful,
        not that Playerok provided a verified payment transaction.
        """
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Некорректный размер страницы.")
        if type(offset) is not int or not 0 <= offset <= 1_000_000:
            raise ValueError("Некорректный номер страницы.")
        rows = self.all(
            "SELECT p.id,p.cost AS tariff_cents,p.state,p.created_at,"
            "l.name AS listing_name FROM promotions p "
            "LEFT JOIN listings l ON l.id=p.listing_id "
            "ORDER BY p.id DESC LIMIT ? OFFSET ?",
            (limit, offset),
        )
        stats = self.all(
            "SELECT state,COUNT(*) AS total,COALESCE(SUM(cost),0) AS tariff_cents "
            "FROM promotions GROUP BY state"
        )
        by_state = {
            state: {"count": 0, "tariff_cents": 0}
            for state in ("reserved", "uncertain", "succeeded", "failed")
        }
        for item in stats:
            if item["state"] in by_state:
                by_state[item["state"]] = {
                    "count": int(item["total"]),
                    "tariff_cents": int(item["tariff_cents"]),
                }
        return {
            "entries": rows,
            "limit": limit,
            "offset": offset,
            "total": sum(item["count"] for item in by_state.values()),
            "by_state": by_state,
            "payment_verified": False,
            "reconciliation": "awaiting_playerok_payment_evidence",
        }

    def finance_overview(self) -> dict:
        """No invented revenue, fees or net profit before verified sales synchronization."""
        result = self.one(
            "SELECT COALESCE(SUM(p.debit_cents-p.credit_cents),0) AS expenses_cents "
            "FROM finance_postings p JOIN finance_operations o ON o.id=p.operation_id "
            "WHERE o.status='confirmed' AND p.account='operating_expense' "
            f"AND {ACTIVE_OPERATION}"
        )
        count = self.one(
            "SELECT COUNT(*) AS total FROM finance_operations WHERE kind IN ('sale','refund')"
        )["total"]
        # No sale sync exists yet; even a zero-count account does not prove zero revenue.
        return {
            "revenue_cents": None,
            "profit_cents": None,
            # PostgreSQL SUM(bigint) returns NUMERIC/Decimal, unlike SQLite.
            # Keep the public contract in exact integer kopecks, JSON-safe.
            "expenses_cents": int(result["expenses_cents"]),
            "sales_count": None,
            "reconciliation": "not_synced",
            "has_sales_events": bool(count),
        }
