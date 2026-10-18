"""Durable checkpoints for returning a sold listing to sale after fulfillment."""

import json

from .delivery import KINDS
from .domain import utcnow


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
        # Do not offer more stock while another purchase still needs attention.
        if self.one(
            "SELECT id FROM orders WHERE item_id=? "
            "AND state NOT IN ('delivered','cancelled') LIMIT 1",
            (listing["item_id"],),
        ):
            return None
        order = self.one(
            "SELECT id FROM orders WHERE item_id=? AND state='delivered' "
            "ORDER BY created_at DESC,id DESC LIMIT 1",
            (listing["item_id"],),
        )
        return {**listing, "deal_id": order["id"]} if order else None

    def republication_candidates(self):
        result = []
        for row in self.all("SELECT id FROM listings WHERE enabled=1"):
            candidate = self._republication_candidate(row["id"])
            if candidate:
                result.append(candidate)
        return result

    def republication_checkpoint(self, listing_id):
        value = self.setting(f"republication:{listing_id}")
        return json.loads(value) if value else None

    def claim_republication(self, listing_id, deal_id):
        with self.transaction():
            candidate = self._republication_candidate(listing_id)
            if not candidate or candidate["deal_id"] != deal_id:
                return False
            previous = self.republication_checkpoint(listing_id)
            if previous and previous["deal_id"] == deal_id:
                return False
            self.setting(
                f"republication:{listing_id}",
                json.dumps({"deal_id": deal_id, "state": "sending", "updated_at": utcnow()}),
            )
            return True

    def republication_result(self, listing_id, deal_id, state):
        if state not in {"confirmed", "uncertain"}:
            raise ValueError("Некорректное состояние повторной публикации")
        with self.transaction():
            previous = self.republication_checkpoint(listing_id)
            if previous and previous["deal_id"] == deal_id:
                self.setting(
                    f"republication:{listing_id}",
                    json.dumps({"deal_id": deal_id, "state": state, "updated_at": utcnow()}),
                )
