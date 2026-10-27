"""Atomic management operations shared by the web UI and repositories."""

import hashlib
import json
from datetime import UTC, datetime

from .catalog import CatalogConflict
from .delivery_parts import delivery_unresolved
from .domain import utcnow

ORDER_STATES = {
    "received",
    "waiting_stock",
    "unmapped",
    "paused",
    "queued",
    "sending",
    "uncertain",
    "sent",
    "delivered",
    "held",
    "cancelled",
}


def revision(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


class ManagementOperations:
    @staticmethod
    def _management_listing(row, product_name, uncertain, budget):
        result = {
            key: row[key]
            for key in (
                "id",
                "product_id",
                "item_id",
                "name",
                "enabled",
                "bump_enabled",
                "bump_minutes",
                "bump_max_cost",
                "bump_mode",
                "bump_position_threshold",
                "bump_renewal_tariff_id",
                "next_bump_at",
                "last_bump_result",
            )
        }
        result["product_name"] = product_name
        result["uncertain"] = uncertain
        result["revision"] = revision({**result, "budget": budget})
        return result

    def management_listing(self, listing_id):
        row = self.listing(listing_id)
        return self._management_listing(
            row,
            self.product(row["product_id"])["name"],
            self.all(
                "SELECT id,cost,created_at FROM promotions "
                "WHERE listing_id=? AND state='uncertain' ORDER BY id",
                (listing_id,),
            ),
            self.setting("daily_bump_budget") or "0",
        )

    def management_listings(self):
        rows = self.all(
            "SELECT l.*,p.name AS product_name FROM listings l "
            "JOIN products p ON p.id=l.product_id WHERE p.archived=0 ORDER BY l.id DESC"
        )
        if not rows:
            return []
        uncertain = {}
        for item in self.all(
            "SELECT m.listing_id,m.id,m.cost,m.created_at FROM promotions m "
            "JOIN listings l ON l.id=m.listing_id JOIN products p ON p.id=l.product_id "
            "WHERE m.state='uncertain' AND p.archived=0 ORDER BY m.id"
        ):
            uncertain.setdefault(item.pop("listing_id"), []).append(item)
        budget = self.setting("daily_bump_budget") or "0"
        return [
            self._management_listing(row, row["product_name"], uncertain.get(row["id"], []), budget)
            for row in rows
        ]

    def management_save_listing(self, listing_id, changes, expected, actor):
        legacy = set(changes) == {"enabled", "interval", "cost"}
        fields = {
            "enabled",
            "interval",
            "cost",
            "mode",
            "threshold",
            "renewal_tariff_id",
            "confirmed",
        }
        if not isinstance(changes, dict) or (not legacy and set(changes) != fields):
            raise ValueError("Проверьте настройки лота.")
        enabled, interval, cost = (changes[key] for key in ("enabled", "interval", "cost"))
        mode = "interval" if legacy else changes["mode"]
        threshold = 5 if legacy else changes["threshold"]
        tariff_id = "" if legacy else changes["renewal_tariff_id"]
        confirmed = False if legacy else changes["confirmed"]
        if (
            type(enabled) is not bool
            or type(interval) is not int
            or (interval != 0 and not 30 <= interval <= 10080)
            or type(cost) is not int
            or not 0 <= cost <= 100000
            or type(mode) is not str
            or mode not in {"off", "interval", "position"}
            or type(threshold) is not int
            or not 1 <= threshold <= 1000
            or not isinstance(tariff_id, str)
            or len(tariff_id) > 128
            or type(confirmed) is not bool
            or (mode == "off" and interval != 0)
            or (mode != "off" and interval == 0)
            or (mode == "position" and (not tariff_id or not confirmed))
        ):
            raise ValueError("Проверьте режим, порог, интервал и подтверждённый тариф.")
        with self.transaction():
            old = self.management_listing(listing_id)
            if old["revision"] != expected:
                raise CatalogConflict("Лот изменился. Обновите карточку и подтвердите заново.")
            active = enabled and mode != "off"
            saved_mode = "position" if mode == "position" else "interval"
            saved_tariff = tariff_id if mode == "position" else ""
            previous_interval = old["bump_minutes"] if old["bump_enabled"] else 0
            next_at = old["next_bump_at"]
            if active and (
                not old["bump_enabled"]
                or previous_interval != interval
                or old["bump_mode"] != saved_mode
                or old["bump_position_threshold"] != threshold
                or old["bump_renewal_tariff_id"] != saved_tariff
            ):
                next_at = utcnow()
            self.db.execute(
                "UPDATE listings SET enabled=?,bump_enabled=?,bump_minutes=?,"
                "bump_max_cost=?,bump_mode=?,bump_position_threshold=?,"
                "bump_renewal_tariff_id=?,next_bump_at=? WHERE id=?",
                (
                    int(enabled),
                    int(active),
                    max(30, interval),
                    cost,
                    saved_mode,
                    threshold,
                    saved_tariff,
                    next_at,
                    listing_id,
                ),
            )
            self.audit(actor, "listing.configure", str(listing_id))

    def management_budget(self):
        value = int(self.setting("daily_bump_budget") or "0")
        today = datetime.now(UTC).date().isoformat()
        reserved = self.one(
            "SELECT COALESCE(SUM(cost),0) AS n FROM promotions "
            "WHERE purpose='bump' AND state IN ('reserved','uncertain')"
        )["n"]
        spent = self.one(
            "SELECT COALESCE(SUM(cost),0) AS n FROM promotions "
            "WHERE purpose='bump' AND state='succeeded' AND created_at>=?",
            (today,),
        )["n"]
        rows = self.all(
            "SELECT p.id,p.cost,p.state,p.created_at,p.purpose,l.name FROM promotions p "
            "JOIN listings l ON l.id=p.listing_id ORDER BY p.id DESC LIMIT 30"
        )
        return {
            "cents": value,
            "spent": spent,
            "reserved": reserved,
            "revision": revision(value),
            "operations": rows,
        }

    def management_save_budget(self, amount, expected, actor):
        if type(amount) is not int or not 0 <= amount <= 1000000:
            raise ValueError("Дневной бюджет: 0–10000 ₽.")
        with self.transaction():
            if self.management_budget()["revision"] != expected:
                raise CatalogConflict("Бюджет уже изменён. Подтвердите новый лимит заново.")
            self.setting("daily_bump_budget", str(amount))
            self.audit(actor, "budget.configure", str(amount))

    def management_orders(self, offset=0, state="", query=""):
        if type(offset) is not int or not 0 <= offset <= 1000000:
            raise ValueError("Неверная страница.")
        market_states = {"PENDING", "PAID", "SENT", "CONFIRMED", "ROLLED_BACK", "FAILED"}
        if state and state not in ORDER_STATES and state not in market_states | {"attention"}:
            raise ValueError("Неизвестный статус сделки.")
        if not isinstance(query, str) or len(query) > 120:
            raise ValueError("Слишком длинный поисковый запрос.")

        conditions, args = [], []
        if state == "attention":
            conditions.append("state IN ('waiting_stock','unmapped','paused','uncertain','held')")
        elif state:
            column = "market_status" if state in market_states else "state"
            conditions.append(f"{column}=?")
            args.append(state)
        # Bound SQL parameters, with wildcards escaped so a literal % or _
        # does not unexpectedly match unrelated buyers or orders.
        if query.strip():
            escaped = (
                query.strip().lower().replace("!", "!!").replace("%", "!%").replace("_", "!_")
            )
            pattern = f"%{escaped}%"
            conditions.append(
                "(LOWER(buyer) LIKE ? ESCAPE '!' OR LOWER(item_name) LIKE ? ESCAPE '!' "
                "OR LOWER(id) LIKE ? ESCAPE '!')"
            )
            args.extend((pattern, pattern, pattern))
        where = "WHERE " + " AND ".join(conditions) if conditions else ""
        rows = self.all(
            "SELECT id,buyer,amount,state,market_status,item_id,item_name,created_at,updated_at "
            f"FROM orders {where} ORDER BY created_at DESC,id DESC LIMIT 21 OFFSET ?",
            (*args, offset),
        )
        return {
            "orders": rows[:20],
            "offset": offset,
            "next_offset": offset + 20 if len(rows) > 20 else None,
        }

    def management_order(self, deal_id):
        row = self.order(deal_id)
        if not row:
            raise ValueError("Сделка не найдена.")
        result = {
            key: row[key]
            for key in (
                "id",
                "buyer",
                "chat_id",
                "amount",
                "state",
                "market_status",
                "item_id",
                "stock_id",
                "reason",
                "created_at",
                "updated_at",
                "product_id",
                "history_imported",
                "delivery_attempted_at",
            )
        }
        result["item_name"] = self.order_name(deal_id)
        result["delivery_text"] = (
            self.vault.decrypt(row["delivery_cipher"]) if row["delivery_cipher"] else ""
        )
        plan = self.delivery_part_plan(deal_id)
        parts = plan["parts"] if plan else []
        result["confirmed_messages"] = (
            sum(bool(part["message_id"]) for part in parts)
            if parts
            else int(bool(row["delivery_message_id"]))
        )
        result["total_messages"] = len(parts) or (1 if row["delivery_cipher"] else 0)
        result["has_reserve"] = row["stock_id"] is not None
        result["has_saved_delivery"] = bool(row["delivery_cipher"])
        result["unresolved_send"] = delivery_unresolved(row)
        result["can_retry"] = (
            bool(row["delivery_cipher"])
            and not row["delivery_message_id"]
            and not row["history_imported"]
            and row["state"] in {"uncertain", "held"}
            and row["market_status"] in {"PAID", "SENT"}
        )
        result["revision"] = revision(result)
        return result

    def management_review(self, listing_id, charged, expected, actor):
        if type(charged) is not bool:
            raise ValueError("Подтвердите результат списания.")
        with self.transaction():
            if self.management_listing(listing_id)["revision"] != expected:
                raise CatalogConflict("Операции изменились. Проверьте списания заново.")
            self.review_promotions(listing_id, charged, actor)
