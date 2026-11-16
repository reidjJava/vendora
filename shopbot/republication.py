"""Durable checkpoints for returning a sold listing to sale after fulfillment."""

import json
from datetime import UTC, datetime

from .delivery import KINDS
from .domain import utcnow

REPUBLICATION_CONFIRMATION_GRACE_SECONDS = 60


class RepublicationOperations:
    def _republication_candidate(self, listing_id):
        if self.setting("fulfillment_paused") == "1":
            return None
        listing = self.one("SELECT * FROM listings WHERE id=? AND enabled=1", (listing_id,))
        if not listing:
            return None
        product = self.one(
            "SELECT * FROM products WHERE id=? AND enabled=1 AND archived=0",
            (listing["product_id"],),
        )
        if not product:
            return None
        if KINDS[product["kind"]].unique_stock:
            if not self.stock_count(product["id"]):
                return None
        elif not product["link_cipher"]:
            return None
        order = self.one(
            "SELECT id,history_imported,created_at FROM orders "
            "WHERE item_id=? AND state='delivered' "
            "ORDER BY created_at DESC,id DESC LIMIT 1",
            (listing["item_id"],),
        )
        if not order or order["history_imported"]:
            return None
        # Historical manual review/completed deals must not block a newer fulfilled purchase.
        # Keep its review state/reservation intact; current unresolved sends still block.
        if self.one(
            "SELECT id FROM orders WHERE item_id=? "
            "AND state NOT IN ('delivered','cancelled') "
            "AND NOT ((state='held' OR (state='uncertain' "
            "AND market_status IN ('SENT','CONFIRMED'))) "
            "AND created_at<?) LIMIT 1",
            (listing["item_id"], order["created_at"]),
        ):
            return None
        return {
            **listing,
            "deal_id": order["id"],
            "republication_mode": product["republication_mode"],
            "republication_max_cost": product["republication_max_cost"],
        }

    def republication_candidates(self):
        if self.setting("fulfillment_paused") == "1":
            return []
        kinds = tuple(key for key, kind in KINDS.items() if kind.unique_stock)
        placeholders = ",".join("?" for _ in kinds)
        # This projection only finds candidates. claim_republication still performs
        # the authoritative stock/order checks inside the mutation transaction.
        return self.all(
            "SELECT l.*,o.id AS deal_id,p.republication_mode,p.republication_max_cost "
            "FROM listings l "
            "JOIN products p ON p.id=l.product_id "
            "JOIN orders o ON o.id=(SELECT recent.id FROM orders recent "
            "WHERE recent.item_id=l.item_id AND recent.state='delivered' "
            "ORDER BY recent.created_at DESC,recent.id DESC LIMIT 1) "
            "WHERE o.history_imported=0 AND l.enabled=1 AND p.enabled=1 AND p.archived=0 "
            f"AND ((p.kind IN ({placeholders}) AND EXISTS(SELECT 1 FROM stock s "
            "WHERE s.product_id=p.id AND s.state='available')) "
            f"OR (p.kind NOT IN ({placeholders}) AND p.link_cipher IS NOT NULL "
            "AND p.link_cipher<>'')) "
            "AND NOT EXISTS(SELECT 1 FROM orders pending WHERE pending.item_id=l.item_id "
            "AND pending.state NOT IN ('delivered','cancelled') "
            "AND NOT ((pending.state='held' OR (pending.state='uncertain' "
            "AND pending.market_status IN ('SENT','CONFIRMED'))) "
            "AND pending.created_at<o.created_at)) ORDER BY l.id",
            kinds + kinds,
        )

    def republication_checkpoint(self, listing_id):
        value = self.setting(f"republication:{listing_id}")
        return json.loads(value) if value else None

    def claim_republication(self, listing_id, deal_id, *, mode="free", cost=0):
        with self.transaction():
            candidate = self._republication_candidate(listing_id)
            if not candidate or candidate["deal_id"] != deal_id:
                return False
            previous = self.republication_checkpoint(listing_id)
            if previous and previous["deal_id"] == deal_id:
                return False
            if mode != candidate["republication_mode"]:
                return False
            if type(cost) is not int or cost < 0 or (mode == "free" and cost != 0):
                raise ValueError("Некорректная стоимость перевыставления")
            promotion_id = (
                self._reserve_promotion(listing_id, cost, purpose="republication")
                if mode == "premium"
                else None
            )
            self.setting(
                f"republication:{listing_id}",
                json.dumps(
                    {
                        "deal_id": deal_id,
                        "state": "sending",
                        "attempted_at": utcnow(),
                        "updated_at": utcnow(),
                        "mode": mode,
                        "promotion_id": promotion_id,
                    }
                ),
            )
            return True

    def republication_sent(self, listing_id, deal_id):
        """A successful publish response confirms payment, before the status recheck."""
        with self.transaction():
            previous = self.republication_checkpoint(listing_id)
            if previous and previous["deal_id"] == deal_id:
                if previous.get("promotion_id"):
                    self.promotion_result(previous["promotion_id"], "succeeded")
                self.setting(
                    f"republication:{listing_id}",
                    json.dumps(
                        {
                            **previous,
                            "published": True,
                            "published_at": utcnow(),
                            "updated_at": utcnow(),
                        }
                    ),
                )

    def republication_result(self, listing_id, deal_id, state):
        if state not in {"confirmed", "uncertain"}:
            raise ValueError("Некорректное состояние повторной публикации")
        with self.transaction():
            previous = self.republication_checkpoint(listing_id)
            if previous and previous["deal_id"] == deal_id:
                if previous.get("promotion_id"):
                    # APPROVED alone cannot prove whether a timed-out Premium purchase charged.
                    self.db.execute(
                        "UPDATE promotions SET state='uncertain' WHERE id=? AND state='reserved'",
                        (previous["promotion_id"],),
                    )
                self.setting(
                    f"republication:{listing_id}",
                    json.dumps({**previous, "state": state, "updated_at": utcnow()}),
                )
                if state == "confirmed":
                    self.db.execute(
                        "DELETE FROM outbox WHERE event_key=? AND sent=0",
                        (f"order:{deal_id}:republication",),
                    )

    def republication_notify_uncertain(self, listing_id, deal_id):
        """Allow status propagation before warning, without replaying publication/payment."""
        with self.transaction():
            checkpoint = self.republication_checkpoint(listing_id)
            if (
                not checkpoint
                or checkpoint["deal_id"] != deal_id
                or checkpoint["state"] == "confirmed"
            ):
                return False
            started = (
                checkpoint.get("published_at")
                or checkpoint.get("attempted_at")
                or checkpoint["updated_at"]
            )
            age = (datetime.now(UTC) - datetime.fromisoformat(started)).total_seconds()
            if age < REPUBLICATION_CONFIRMATION_GRACE_SECONDS:
                return False
            listing = self.one("SELECT name FROM listings WHERE id=?", (listing_id,))
            if not listing:
                return False
            self.notify(
                f"order:{deal_id}:republication",
                f"⚠️ Повторная публикация «{listing['name']}» не подтверждена. "
                "Проверьте объявление на Playerok. Автоматический повтор запроса остановлен; "
                "если товар уже в продаже, бот подтвердит это при следующей проверке.",
            )
            return True
