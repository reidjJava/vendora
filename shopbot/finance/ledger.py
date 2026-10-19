"""Append-only double-entry finance journal.

The store's existing short transaction/tenant lock owns each complete operation.
Never perform network I/O from these methods.
"""

import hashlib
import json
from uuid import UUID

from ..domain import utcnow
from .money import validate_cents

EXPENSE_CATEGORIES = frozenset({"advertising", "subscriptions", "services", "other"})
PAYMENT_ACCOUNTS = frozenset({"cash", "playerok_receivable"})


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
            "SELECT id FROM finance_operations ORDER BY id DESC LIMIT ? OFFSET ?",
            (limit, offset),
        )
        return [self.finance_operation(row["id"]) for row in rows]

    def finance_reverse_expense(self, operation_id: int, actor: int = 0) -> dict:
        if type(operation_id) is not int or operation_id <= 0:
            raise ValueError("Неверная операция.")
        with self.transaction():
            original = self.finance_operation(operation_id)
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
            "WHERE o.status='confirmed' AND p.account='operating_expense'"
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
