"""Owner-recorded extra goods already issued, without delivery or warehouse side effects."""

import hashlib
import json
from uuid import UUID

from ..domain import utcnow
from .costs import DELIVERY_COST_AUDIT, SALE_COSTS
from .money import validate_cents

EXTRA_DELIVERY_SCHEMA = """
CREATE TABLE IF NOT EXISTS finance_extra_deliveries (
 id INTEGER PRIMARY KEY,
 deal_id TEXT NOT NULL REFERENCES orders(id),
 kind TEXT NOT NULL CHECK(kind IN ('replacement','bonus')),
 quantity INTEGER NOT NULL CHECK(quantity>0 AND quantity<=10000),
 unit_cost_cents INTEGER NOT NULL CHECK(unit_cost_cents>=0),
 returned_quantity INTEGER NOT NULL DEFAULT 0
 CHECK(returned_quantity>=0 AND returned_quantity<=quantity),
 revision INTEGER NOT NULL DEFAULT 1 CHECK(revision>0),
 note TEXT NOT NULL DEFAULT '',
 event_key TEXT NOT NULL UNIQUE,
 request_hash TEXT NOT NULL,
 actor_id INTEGER NOT NULL,
 captured_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS finance_extra_deliveries_deal ON finance_extra_deliveries(deal_id,id);
CREATE TABLE IF NOT EXISTS finance_base_delivery_returns (
 id INTEGER PRIMARY KEY,
 sale_cost_id INTEGER NOT NULL UNIQUE REFERENCES finance_sale_costs(id),
 returned INTEGER NOT NULL CHECK(returned IN (0,1)),
 revision INTEGER NOT NULL CHECK(revision>0),
 actor_id INTEGER NOT NULL, recorded_at TEXT NOT NULL
);
"""

ALL_SALE_COSTS = (
    "(SELECT b.id,b.deal_id,b.product_id,b.stock_kind,b.unit_id,b.captured_at,"
    "CASE WHEN r.returned=1 THEN 0 ELSE b.cost_cents END AS cost_cents,"
    "b.source,b.cost_revision,1 AS units_count "
    f"FROM {SALE_COSTS} b LEFT JOIN finance_base_delivery_returns r ON r.sale_cost_id=b.id "
    "UNION ALL "
    "SELECT x.id,x.deal_id,o.product_id,'extra-'||CAST(x.id AS TEXT),NULL,x.captured_at,"
    "(x.quantity-x.returned_quantity)*x.unit_cost_cents,'owner_confirmed',x.revision,x.quantity "
    "FROM finance_extra_deliveries x JOIN orders o ON o.id=x.deal_id)"
)


class ExtraDeliveryOperations:
    def finance_order_deliveries(self, deal_id):
        order = self.order(deal_id)
        if not order:
            raise ValueError("Сделка не найдена.")
        base = self.all(
            "SELECT a.*,c.id,c.unit_id,COALESCE(r.returned,0) AS returned,"
            "COALESCE(r.revision,0) AS return_revision "
            f"FROM {DELIVERY_COST_AUDIT} a LEFT JOIN finance_sale_costs c "
            "ON c.deal_id=a.deal_id AND c.stock_kind=a.stock_kind "
            "LEFT JOIN finance_base_delivery_returns r ON r.sale_cost_id=c.id "
            "WHERE a.deal_id=? ORDER BY a.stock_kind DESC",
            (deal_id,),
        )
        entries = self.all(
            "SELECT id,kind,quantity,unit_cost_cents,returned_quantity,revision,note,captured_at "
            "FROM finance_extra_deliveries WHERE deal_id=? ORDER BY id",
            (deal_id,),
        )
        extra = sum(
            (x["quantity"] - x["returned_quantity"]) * x["unit_cost_cents"] for x in entries
        )
        known = any(x["stock_kind"] == "main" for x in base) and all(
            x["returned"] or x["cost_cents"] is not None for x in base
        )
        return {
            "base": base,
            "entries": entries,
            "history_imported": bool(order["history_imported"]),
            "bot_delivery_unconfirmed": order["state"] == "held"
            and not order["delivery_message_id"],
            "main_delivery_status": "recorded"
            if any(x["stock_kind"] == "main" and not x["snapshot_missing"] for x in base)
            else "unrecorded"
            if any(x["stock_kind"] == "main" for x in base)
            else "pending",
            "extra_cost_cents": extra,
            "total_cost_cents": sum(0 if x["returned"] else x["cost_cents"] for x in base) + extra
            if known
            else None,
        }

    def finance_add_extra_delivery(
        self, deal_id, kind, quantity, unit_cost_cents, note, key, actor
    ):
        if not isinstance(kind, str) or kind not in {"replacement", "bonus"}:
            raise ValueError("Выберите замену или дополнительный бонус.")
        if type(quantity) is not int or not 1 <= quantity <= 10000:
            raise ValueError("Количество: от 1 до 10000.")
        validate_cents(unit_cost_cents)
        validate_cents(unit_cost_cents * quantity)
        if not isinstance(note, str) or len(note) > 500:
            raise ValueError("Примечание: до 500 символов.")
        try:
            event_key = str(UUID(key))
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValueError("Некорректный ключ записи.") from exc
        payload = json.dumps([deal_id, kind, quantity, unit_cost_cents, note], ensure_ascii=False)
        digest = hashlib.sha256(payload.encode()).hexdigest()
        with self.transaction():
            if not self.order(deal_id):
                raise ValueError("Сделка не найдена.")
            previous = self.one(
                "SELECT * FROM finance_extra_deliveries WHERE event_key=?", (event_key,)
            )
            if previous:
                if previous["request_hash"] != digest:
                    raise ValueError("Повторный запрос содержит другие данные.")
                return self.finance_order_deliveries(deal_id)
            self.db.execute(
                "INSERT INTO finance_extra_deliveries "
                "(deal_id,kind,quantity,unit_cost_cents,note,event_key,request_hash,"
                "actor_id,captured_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    deal_id,
                    kind,
                    quantity,
                    unit_cost_cents,
                    note,
                    event_key,
                    digest,
                    actor,
                    utcnow(),
                ),
            )
            self.audit(actor, "finance.extra_delivery.add", payload)
        return self.finance_order_deliveries(deal_id)

    def finance_return_extra_delivery(self, deal_id, entry_id, quantity, revision, actor):
        with self.transaction():
            row = self.one(
                "SELECT * FROM finance_extra_deliveries WHERE id=? AND deal_id=?",
                (entry_id, deal_id),
            )
            if not row:
                raise ValueError("Выдача не найдена.")
            if type(quantity) is not int or not 0 <= quantity <= row["quantity"]:
                raise ValueError("Проверьте количество вернувшихся единиц.")
            if type(revision) is not int or revision != row["revision"]:
                raise ValueError("Запись уже изменена. Обновите журнал.")
            self.db.execute(
                "UPDATE finance_extra_deliveries SET returned_quantity=?,revision=revision+1 "
                "WHERE id=?",
                (quantity, entry_id),
            )
            self.audit(
                actor,
                "finance.extra_delivery.return",
                json.dumps(
                    {
                        "id": entry_id,
                        "previous": row["returned_quantity"],
                        "returned": quantity,
                    }
                ),
            )
        return self.finance_order_deliveries(deal_id)

    def finance_return_base_delivery(self, deal_id, stock_kind, returned, revision, actor):
        if stock_kind not in {"main", "bonus"} or type(returned) is not bool:
            raise ValueError("Проверьте выдачу и отметку возврата.")
        with self.transaction():
            snapshot = self.one(
                "SELECT id FROM finance_sale_costs WHERE deal_id=? AND stock_kind=?",
                (deal_id, stock_kind),
            )
            if not snapshot:
                raise ValueError(
                    "Сначала укажите себестоимость исходной выдачи в финансовом учёте."
                )
            row = self.one(
                "SELECT * FROM finance_base_delivery_returns WHERE sale_cost_id=?",
                (snapshot["id"],),
            )
            expected = row["revision"] if row else 0
            if type(revision) is not int or revision != expected:
                raise ValueError("Запись уже изменена. Обновите журнал.")
            if row:
                self.db.execute(
                    "UPDATE finance_base_delivery_returns SET returned=?,revision=?,"
                    "actor_id=?,recorded_at=? WHERE id=?",
                    (int(returned), expected + 1, actor, utcnow(), row["id"]),
                )
            else:
                self.db.execute(
                    "INSERT INTO finance_base_delivery_returns "
                    "(sale_cost_id,returned,revision,actor_id,recorded_at) VALUES (?,?,?,?,?)",
                    (snapshot["id"], int(returned), 1, actor, utcnow()),
                )
            self.audit(
                actor,
                "finance.base_delivery.return",
                json.dumps(
                    {
                        "deal": deal_id,
                        "kind": stock_kind,
                        "returned": returned,
                    }
                ),
            )
        return self.finance_order_deliveries(deal_id)
