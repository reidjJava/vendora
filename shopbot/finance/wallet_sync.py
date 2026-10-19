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
                fingerprint = seen[item["id"]]
                existing = self.one(
                    "SELECT id FROM finance_wallet_events "
                    "WHERE transaction_id=? AND payload_hash=?",
                    (item["id"], fingerprint),
                )
                if existing:
                    continue
                self.db.execute(
                    "INSERT INTO finance_wallet_events "
                    "(transaction_id,payload_hash,operation,direction,status,value_cents,"
                    "fee_cents,created_at,completed_at,observed_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?)",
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
                )
                inserted += 1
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
            "SELECT MAX(id) AS id FROM finance_wallet_events "
            "GROUP BY transaction_id ORDER BY id DESC LIMIT ? OFFSET ?",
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
