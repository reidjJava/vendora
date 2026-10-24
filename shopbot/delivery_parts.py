"""Durable receipts for deliveries exceeding Playerok's per-message text limit."""

import json

from .delivery import delivery_parts
from .domain import utcnow


def part_plan(order):
    checkpoint = json.loads(order["delivery_checkpoint"] or "null")
    if not isinstance(checkpoint, dict):
        return None
    if checkpoint.get("kind") != "parts" or checkpoint.get("version") != 1:
        raise ValueError("Неизвестный формат сохранённой выдачи")
    return checkpoint


def delivery_unresolved(order):
    if order["delivery_message_id"] or order["state"] in {"sent", "delivered"}:
        return False
    plan = part_plan(order)
    if plan:
        return any(part["state"] == "sending" and not part["message_id"] for part in plan["parts"])
    return order["state"] in {"sending", "uncertain"} or order["delivery_checkpoint"] is not None


class DeliveryPartOperations:
    def delivery_part_plan(self, deal_id):
        order = self.order(deal_id)
        return part_plan(order) if order else None

    def prepare_delivery_parts(self, deal_id):
        with self.transaction():
            order = self.order(deal_id)
            if not order or not order["delivery_cipher"] or order["history_imported"]:
                return None
            previous = part_plan(order)
            if previous:
                return previous
            if order["state"] not in {"queued", "paused", "held"}:
                return None
            chunks = delivery_parts(self.vault.decrypt(order["delivery_cipher"]))
            if len(chunks) < 2:
                return None
            plan = {
                "kind": "parts",
                "version": 1,
                "parts": [
                    {"cipher": self.vault.encrypt(text), "state": "queued", "message_id": None}
                    for text in chunks
                ],
            }
            self.db.execute(
                "UPDATE orders SET delivery_checkpoint=?,updated_at=? WHERE id=?",
                (json.dumps(plan), utcnow(), deal_id),
            )
            return plan

    def claim_delivery_part(self, deal_id, index, baseline):
        with self.transaction():
            order = self.order(deal_id)
            if not order or order["state"] in {"sent", "delivered", "cancelled"}:
                return False
            plan = part_plan(order)
            part = plan["parts"][index]
            if part["state"] != "queued" or any(
                not previous["message_id"] for previous in plan["parts"][:index]
            ):
                return False
            if not self.delivery_allowed(order):
                return False
            if self._unresolved_chat_delivery(order):
                return False
            part.update(state="sending", baseline=baseline)
            attempted_at = utcnow()
            self.db.execute(
                "UPDATE orders SET delivery_checkpoint=?,state='sending',reason='',"
                "delivery_attempted_at=?,updated_at=? "
                "WHERE id=?",
                (json.dumps(plan), attempted_at, attempted_at, deal_id),
            )
            return True

    def confirm_delivery_part(self, deal_id, index, message_id):
        with self.transaction():
            plan = self.delivery_part_plan(deal_id)
            part = plan["parts"][index]
            if part["message_id"] == message_id:
                return
            if (
                not message_id
                or part["state"] != "sending"
                or message_id in part.get("baseline", [])
                or any(item["message_id"] == message_id for item in plan["parts"])
            ):
                raise ValueError("Проверьте подтверждение части выдачи")
            part.update(state="sent", message_id=message_id)
            self.db.execute(
                "UPDATE orders SET delivery_checkpoint=?,updated_at=? WHERE id=?",
                (json.dumps(plan), utcnow(), deal_id),
            )
            # A partial send already exposes this reserved unit to its buyer.
            self._finance_capture_sale_cost_locked(deal_id, "main")

    def retry_delivery_part(self, deal_id, index):
        """Only the explicit owner retry may clear an unresolved send claim."""
        with self.transaction():
            plan = self.delivery_part_plan(deal_id)
            part = plan["parts"][index]
            if part["state"] == "sending" and not part["message_id"]:
                part["state"] = "queued"
                self.db.execute(
                    "UPDATE orders SET delivery_checkpoint=?,updated_at=? WHERE id=?",
                    (json.dumps(plan), utcnow(), deal_id),
                )
