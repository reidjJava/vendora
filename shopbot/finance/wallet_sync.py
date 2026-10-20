"""Idempotent, append-only Playerok wallet observations; no income/expense postings.

Network reads happen before entering these short transactions. A wallet entry is
not proof that a specific order has settled: mapping requires a separate checked
Playerok deal reference and only owner-facing endpoints may request that check.
"""

import hashlib
import json

from ..domain import utcnow
from .money import validate_cents

STREAM = "playerok_wallet_observations_v1"
FIELDS = (
    "id",
    "operation",
    "direction",
    "status",
    "value_cents",
    "fee_cents",
    "created_at",
    "completed_at",
)


def _checked(item: dict) -> dict:
    if not isinstance(item, dict) or not set(FIELDS).issubset(item):
        raise ValueError("Playerok вернул неполные данные транзакции.")
    data = {field: item[field] for field in FIELDS}
    if not isinstance(data["id"], str) or not 1 <= len(data["id"]) <= 128:
        raise ValueError("Недопустимый ID транзакции.")
    for name in ("operation", "direction", "status"):
        value = data[name]
        if not isinstance(value, str) or not 1 <= len(value) <= 64:
            raise ValueError("Недопустимый статус транзакции.")
    for name in ("value_cents", "fee_cents"):
        if data[name] is not None:
            validate_cents(data[name])
    for name in ("created_at", "completed_at"):
        value = data[name]
        if value is not None and (not isinstance(value, str) or len(value) > 64):
            raise ValueError("Некорректная дата транзакции.")
    return data


def _hash(data: dict) -> str:
    encoded = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


class WalletSyncOperations:
    """Validated immutable observations and explicit verified deal links."""

    def _finance_record_wallet(self, item: dict, *, authoritative: bool = False) -> int:
        fingerprint, now = _hash(item), utcnow()
        existing = self.one(
            "SELECT id FROM finance_wallet_events WHERE transaction_id=? AND payload_hash=?",
            (item["id"], fingerprint),
        )
        event_id = (
            existing["id"]
            if existing
            else self.db.execute(
                "INSERT INTO finance_wallet_events "
                "(transaction_id,payload_hash,operation,direction,status,value_cents,fee_cents,"
                "created_at,completed_at,observed_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    item["id"],
                    fingerprint,
                    item["operation"],
                    item["direction"],
                    item["status"],
                    item["value_cents"],
                    item["fee_cents"],
                    item["created_at"],
                    item["completed_at"],
                    now,
                ),
            ).lastrowid
        )
        head = self.one(
            "SELECT id,event_id FROM finance_wallet_heads WHERE transaction_id=?", (item["id"],)
        )
        if head is None:
            self.db.execute(
                "INSERT INTO finance_wallet_heads(transaction_id,event_id,checked_at) "
                "VALUES (?,?,?)",
                (item["id"], event_id, now),
            )
        elif head["event_id"] != event_id and (not existing or authoritative):
            # A replayed history page cannot undo newer evidence. An explicit get(id)
            # may confirm a return to a previously seen status without duplicating it.
            self.db.execute(
                "UPDATE finance_wallet_heads SET event_id=?,checked_at=? WHERE id=?",
                (event_id, now, head["id"]),
            )
        return int(existing is None)

    def finance_wallet_refresh_transaction(self, transaction: dict) -> None:
        item = _checked(transaction)
        with self.transaction():
            self._finance_record_wallet(item, authoritative=True)

    def finance_wallet_next_refresh_candidate(self) -> str | None:
        with self.transaction():
            cursor = self.setting("finance_wallet_refresh_cursor") or ""
            query = (
                "SELECT h.transaction_id FROM finance_wallet_heads h "
                "JOIN finance_wallet_events e ON e.id=h.event_id "
                "WHERE h.transaction_id>? AND e.operation IN "
                "('SELL','REFUND','ITEM_DEFAULT_PRIORITY','ITEM_PREMIUM_PRIORITY',"
                "'ITEM_CUSTOM_PRIORITY','ITEM_VIP_PRIORITY') "
                "ORDER BY h.transaction_id LIMIT 1"
            )
            row = self.one(query, (cursor,)) or self.one(query, ("",))
            self.setting("finance_wallet_refresh_cursor", row["transaction_id"] if row else "")
            return row["transaction_id"] if row else None

    def finance_wallet_state(self) -> dict:
        row = self.one(
            "SELECT checkpoint,updated_at FROM finance_sync_state WHERE stream=?", (STREAM,)
        )
        return {
            "checkpoint": row["checkpoint"] if row else "",
            "last_checked_at": row["updated_at"] if row else None,
            "reconciliation": "observations_only",
            "history_complete": False,
        }

    def finance_wallet_ingest_page(
        self, transactions: list[dict], cursor: str, next_cursor: str | None
    ) -> dict:
        if not isinstance(transactions, list) or len(transactions) > 20:
            raise ValueError("Страница содержит недопустимое число транзакций.")
        if not isinstance(cursor, str) or len(cursor) > 512:
            raise ValueError("Некорректный курсор.")
        if next_cursor is not None and (
            not isinstance(next_cursor, str)
            or not 1 <= len(next_cursor) <= 512
            or next_cursor == cursor
        ):
            raise ValueError("Playerok вернул некорректный следующий курсор.")
        validated = [_checked(item) for item in transactions]
        seen = {}
        for item in validated:
            digest = _hash(item)
            if item["id"] in seen and seen[item["id"]] != digest:
                raise ValueError("Playerok вернул противоречивые версии одной транзакции.")
            seen[item["id"]] = digest
        with self.transaction():
            state = self.finance_wallet_state()
            if state["checkpoint"] != cursor:
                raise ValueError("Курсор синхронизации изменился. Обновите данные.")
            inserted = 0
            now = utcnow()
            for item in validated:
                inserted += self._finance_record_wallet(item)
            updated = next_cursor or ""
            if state["last_checked_at"] is None:
                self.db.execute(
                    "INSERT INTO finance_sync_state(stream,checkpoint,updated_at) VALUES (?,?,?)",
                    (STREAM, updated, now),
                )
            else:
                self.db.execute(
                    "UPDATE finance_sync_state SET checkpoint=?,updated_at=? WHERE stream=?",
                    (updated, now, STREAM),
                )
        return {
            "received": len(validated),
            "new_observations": inserted,
            "next_cursor": next_cursor,
            "has_more": next_cursor is not None,
            "reconciliation": "observations_only",
            "history_complete": False,
        }

    def finance_wallet_next_match_candidate(self) -> str | None:
        """Durable round-robin scan of delivered orders, one candidate per tick.

        No guessed links and no network I/O in this transaction. Advancing the
        cursor before the external read prevents one unavailable order from
        starving other orders; the next sweep can retry it.
        """
        stream = "playerok_wallet_automatch_v1"
        with self.transaction():
            evidence = self.one(
                "SELECT id FROM finance_wallet_events "
                "WHERE operation='SELL' AND direction='IN' LIMIT 1"
            )
            if evidence is None:
                return None
            state = self.one("SELECT checkpoint FROM finance_sync_state WHERE stream=?", (stream,))
            cursor = state["checkpoint"] if state else ""
            sql = (
                "SELECT o.id FROM orders o "
                "LEFT JOIN finance_wallet_matches m ON m.deal_id=o.id "
                "WHERE o.id>? AND o.state IN ('sent','delivered') "
                "AND m.id IS NULL ORDER BY o.id LIMIT 1"
            )
            candidate = self.one(sql, (cursor,))
            if candidate is None and cursor:
                candidate = self.one(sql, ("",))
            next_cursor = candidate["id"] if candidate is not None else ""
            now = utcnow()
            if state:
                self.db.execute(
                    "UPDATE finance_sync_state SET checkpoint=?,updated_at=? WHERE stream=?",
                    (next_cursor, now, stream),
                )
            else:
                self.db.execute(
                    "INSERT INTO finance_sync_state(stream,checkpoint,updated_at) VALUES (?,?,?)",
                    (stream, next_cursor, now),
                )
            return next_cursor or None

    def finance_wallet_match(self, deal_id: str, transaction_id: str) -> dict:
        """Caller already verified this exact association against Playerok GraphQL."""
        if not isinstance(deal_id, str) or not 1 <= len(deal_id) <= 128:
            raise ValueError("Некорректная сделка.")
        if not isinstance(transaction_id, str) or not 1 <= len(transaction_id) <= 128:
            raise ValueError("Некорректная транзакция.")
        with self.transaction():
            if not self.order(deal_id):
                raise ValueError("Сделка отсутствует в этом магазине.")
            if not self.one(
                "SELECT id FROM finance_wallet_events WHERE transaction_id=? LIMIT 1",
                (transaction_id,),
            ):
                raise ValueError("Сначала загрузите транзакцию из кошелька Playerok.")
            previous = self.one(
                "SELECT deal_id FROM finance_wallet_matches WHERE transaction_id=?",
                (transaction_id,),
            )
            if previous:
                if previous["deal_id"] != deal_id:
                    raise ValueError("Транзакция уже связана с другой сделкой.")
                return {"deal_id": deal_id, "transaction_id": transaction_id, "verified": True}
            if self.one("SELECT id FROM finance_wallet_matches WHERE deal_id=?", (deal_id,)):
                raise ValueError("Сделка уже связана с другой транзакцией.")
            self.db.execute(
                "INSERT INTO finance_wallet_matches(transaction_id,deal_id,matched_at)"
                " VALUES (?,?,?)",
                (transaction_id, deal_id, utcnow()),
            )
            return {"deal_id": deal_id, "transaction_id": transaction_id, "verified": True}

    def finance_wallet_observations(self, limit: int = 50, offset: int = 0) -> dict:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Некорректный размер страницы.")
        if type(offset) is not int or not 0 <= offset <= 1_000_000:
            raise ValueError("Некорректная страница.")
        # Only latest observed version of each transaction. Older versions are retained.
        ids = self.all(
            "SELECT event_id AS id FROM finance_wallet_heads ORDER BY id DESC LIMIT ? OFFSET ?",
            (limit, offset),
        )
        entries = []
        for row in ids:
            item = self.one(
                "SELECT transaction_id,operation,direction,status,value_cents,fee_cents,"
                "created_at,completed_at,observed_at FROM finance_wallet_events WHERE id=?",
                (row["id"],),
            )
            match = self.one(
                "SELECT deal_id FROM finance_wallet_matches WHERE transaction_id=?",
                (item["transaction_id"],),
            )
            item["matched_deal_id"] = match["deal_id"] if match else None
            item["cost_match"] = None
            if item["operation"] == "REFUND":
                cost_match = self.one(
                    "SELECT deal_id AS target FROM finance_refund_matches WHERE transaction_id=?",
                    (item["transaction_id"],),
                )
                if cost_match:
                    item["cost_match"] = {
                        "kind": "refund",
                        **cost_match,
                        "source": "owner_confirmed",
                    }
            elif item["operation"].startswith("ITEM_"):
                cost_match = self.one(
                    "SELECT promotion_id AS target FROM finance_promotion_matches "
                    "WHERE transaction_id=?",
                    (item["transaction_id"],),
                )
                if cost_match:
                    item["cost_match"] = {
                        "kind": "promotion",
                        **cost_match,
                        "source": "owner_confirmed",
                    }
            entries.append(item)
        total = self.one("SELECT COUNT(DISTINCT transaction_id) AS n FROM finance_wallet_events")[
            "n"
        ]
        return {
            "entries": entries,
            "total": int(total),
            "limit": limit,
            "offset": offset,
            "state": self.finance_wallet_state(),
        }

    def finance_wallet_report(self) -> dict:
        """Summarize only the latest wallet status; never book wallet events as profit.

        Confirmed matched SELL/IN values are wallet observations, not verified net
        receipts. Refund events lack trustworthy deal linkage, so no netting.
        """
        row = self.one(
            "SELECT COUNT(*) AS observed_count,"
            "COALESCE(SUM(CASE WHEN e.status='CONFIRMED' THEN 1 ELSE 0 END),0)"
            " AS confirmed_count,"
            "COALESCE(SUM(CASE WHEN e.status='ROLLED_BACK' THEN 1 ELSE 0 END),0)"
            " AS rolled_back_count,"
            "COALESCE(SUM(CASE WHEN e.status IN ('PENDING','PROCESSING')"
            " THEN 1 ELSE 0 END),0) AS pending_count,"
            "COALESCE(SUM(CASE WHEN e.status='FAILED' THEN 1 ELSE 0 END),0)"
            " AS failed_count,"
            "COALESCE(SUM(CASE WHEN m.deal_id IS NOT NULL THEN 1 ELSE 0 END),0)"
            " AS matched_count,"
            "COALESCE(SUM(CASE WHEN e.operation='SELL' AND e.direction='IN'"
            " AND e.status='CONFIRMED' AND m.deal_id IS NOT NULL"
            " THEN 1 ELSE 0 END),0) AS matched_sale_count,"
            "COALESCE(SUM(CASE WHEN e.operation='SELL' AND e.direction='IN'"
            " AND e.status='CONFIRMED' AND m.deal_id IS NOT NULL"
            " AND e.value_cents IS NULL THEN 1 ELSE 0 END),0)"
            " AS matched_sale_missing_amounts,"
            "COALESCE(SUM(CASE WHEN e.operation='SELL' AND e.direction='IN'"
            " AND e.status='CONFIRMED' AND m.deal_id IS NOT NULL"
            " THEN e.value_cents ELSE 0 END),0) AS matched_sale_cents,"
            "COALESCE(SUM(CASE WHEN e.operation='REFUND' AND e.status='CONFIRMED'"
            " THEN 1 ELSE 0 END),0) AS refund_count,"
            "COALESCE(SUM(CASE WHEN e.operation='REFUND' AND e.status='CONFIRMED'"
            " AND e.value_cents IS NULL THEN 1 ELSE 0 END),0)"
            " AS refund_missing_amounts,"
            "COALESCE(SUM(CASE WHEN e.operation='REFUND' AND e.status='CONFIRMED'"
            " THEN e.value_cents ELSE 0 END),0) AS refund_cents "
            "FROM finance_wallet_events e "
            "JOIN finance_wallet_heads latest ON latest.event_id=e.id "
            "LEFT JOIN finance_wallet_matches m ON m.transaction_id=e.transaction_id"
        )

        def safe(key):
            return int(row[key]) if row and row[key] is not None else 0

        return {
            "observed_count": safe("observed_count"),
            "confirmed_count": safe("confirmed_count"),
            "rolled_back_count": safe("rolled_back_count"),
            "pending_count": safe("pending_count"),
            "failed_count": safe("failed_count"),
            "matched_count": safe("matched_count"),
            "confirmed_matched_sale_count": safe("matched_sale_count"),
            "confirmed_matched_wallet_value_cents": (
                None if safe("matched_sale_missing_amounts") else safe("matched_sale_cents")
            ),
            "confirmed_refund_event_count": safe("refund_count"),
            "observed_refund_value_cents": (
                None if safe("refund_missing_amounts") else safe("refund_cents")
            ),
            "needs_amount_review": (
                safe("matched_sale_missing_amounts") + safe("refund_missing_amounts")
            ),
            "state": self.finance_wallet_state(),
            "revenue_cents": None,
            "profit_cents": None,
            "refunds_matched_to_deals": False,
            "history_complete": False,
        }
