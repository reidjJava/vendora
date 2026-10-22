"""Store-native costing for both inventories, without a second warehouse.

All methods execute in the same short transactions as the existing Store adapter.
Financial snapshots are frozen on first capture. Inventory credentials never enter finance.
"""

import hashlib
import json
from datetime import date
from uuid import UUID, uuid4

from ..domain import utcnow
from .money import validate_cents

KINDS = {"main": ("stock", "finance_unit_costs"), "bonus": ("bonus_stock", "finance_bonus_costs")}
MODES = {"fixed", "batch", "combined"}
ACCOUNTS = {"cash", "playerok_receivable"}

# Read the frozen snapshot first; owner input only fills an originally unknown cost.
SALE_COSTS = (
    "(SELECT c.id,c.deal_id,c.product_id,c.stock_kind,c.unit_id,c.captured_at,"
    "COALESCE(c.cost_cents,i.cost_cents) AS cost_cents,"
    "CASE WHEN c.cost_cents IS NULL AND i.id IS NOT NULL "
    "THEN 'owner_confirmed' ELSE c.source END AS source,"
    "COALESCE(i.revision,0) AS cost_revision "
    "FROM finance_sale_costs c LEFT JOIN finance_sale_cost_inputs i ON i.sale_cost_id=c.id)"
)


# A historical fulfilled order may predate cost capture. Expose an unknown value
# for owner correction; never apply today's policy retroactively during a read.
DELIVERY_COST_AUDIT = (
    "(SELECT c.id AS sort_id,c.deal_id,c.product_id,c.stock_kind,c.cost_cents,c.source,"
    "c.captured_at,c.cost_revision,0 AS snapshot_missing,p.name AS product_name "
    f"FROM {SALE_COSTS} c LEFT JOIN products p ON p.id=c.product_id "
    "UNION ALL SELECT 0,o.id,o.product_id,'main',NULL,'unknown',o.created_at,0,1,"
    "COALESCE(p.name,NULLIF(o.item_name,'')) FROM orders o "
    "LEFT JOIN products p ON p.id=o.product_id "
    "WHERE (o.state IN ('sent','delivered') OR "
    "(o.state='held' AND o.market_status IN ('SENT','CONFIRMED'))) AND NOT EXISTS "
    "(SELECT 1 FROM finance_sale_costs c WHERE c.deal_id=o.id AND c.stock_kind='main'))"
)


def _kind(value: str) -> tuple[str, str]:
    if not isinstance(value, str) or value not in KINDS:
        raise ValueError("Неизвестный тип склада.")
    return KINDS[value]


class CostOperations:
    """Financial procurement and per-unit cost records, shared by SQLite and PostgreSQL."""

    def finance_product_cost(self, product_id: int, stock_kind: str = "main") -> dict:
        _kind(stock_kind)
        self.product(product_id)
        row = self.one(
            "SELECT revision,mode,fixed_cost_cents,created_at FROM finance_product_cost_policies "
            "WHERE product_id=? AND stock_kind=? ORDER BY revision DESC LIMIT 1",
            (product_id, stock_kind),
        )
        return {
            "product_id": product_id,
            "stock_kind": stock_kind,
            "revision": row["revision"] if row else 0,
            "mode": row["mode"] if row else "combined",
            "fixed_cost_cents": row["fixed_cost_cents"] if row else 0,
            "updated_at": row["created_at"] if row else None,
        }

    def finance_set_product_cost(
        self,
        product_id: int,
        stock_kind: str,
        mode: str,
        fixed_cost_cents: int | None,
        expected_revision: int,
        actor: int = 0,
        *,
        apply_to_unpriced: bool = False,
    ) -> dict:
        _kind(stock_kind)
        if mode not in MODES:
            raise ValueError("Неизвестный режим себестоимости.")
        if fixed_cost_cents is not None:
            validate_cents(fixed_cost_cents)
        if mode == "fixed" and fixed_cost_cents is None:
            raise ValueError("Для фиксированной себестоимости укажите сумму.")
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValueError("Некорректная версия настройки.")
        with self.transaction():
            product = self.product(product_id)
            if product["archived"]:
                raise ValueError("Нельзя менять себестоимость архивного товара.")
            current = self.finance_product_cost(product_id, stock_kind)
            if current["revision"] != expected_revision:
                raise ValueError("Себестоимость изменена в другом окне. Обновите страницу.")
            self.db.execute(
                "INSERT INTO finance_product_cost_policies "
                "(product_id,stock_kind,revision,mode,fixed_cost_cents,actor_id,created_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (
                    product_id,
                    stock_kind,
                    expected_revision + 1,
                    mode,
                    fixed_cost_cents,
                    actor,
                    utcnow(),
                ),
            )
            self.audit(actor, "finance.cost_policy", f"{product_id}:{stock_kind}")
            updated_deliveries = 0
            if apply_to_unpriced and mode in {"fixed", "combined"} and fixed_cost_cents is not None:
                missing = self.all(
                    f"SELECT deal_id FROM {DELIVERY_COST_AUDIT} a "
                    "WHERE product_id=? AND stock_kind=? AND cost_cents IS NULL",
                    (product_id, stock_kind),
                )
                for delivery in missing:
                    self._finance_set_delivery_cost_locked(
                        delivery["deal_id"], stock_kind, fixed_cost_cents, 0, actor
                    )
                updated_deliveries = len(missing)
            result = self.finance_product_cost(product_id, stock_kind)
            if apply_to_unpriced:
                result["updated_deliveries"] = updated_deliveries
            return result

    def finance_create_batch(
        self,
        product_id: int,
        stock_kind: str,
        title: str,
        quantity: int,
        total_cents: int,
        purchased_at: str,
        note: str = "",
        account: str = "cash",
        actor: int = 0,
        idempotency_key: str | None = None,
    ) -> dict:
        _kind(stock_kind)
        validate_cents(total_cents)
        if type(quantity) is not int or not 1 <= quantity <= 1_000_000:
            raise ValueError("Количество: от 1 до 1 000 000.")
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 100:
            raise ValueError("Название партии: от 1 до 100 символов.")
        if not isinstance(note, str) or len(note) > 1000:
            raise ValueError("Комментарий слишком длинный.")
        if not isinstance(account, str) or account not in ACCOUNTS:
            raise ValueError("Некорректный счёт оплаты закупки.")
        try:
            if not isinstance(purchased_at, str) or len(purchased_at) != 10:
                raise ValueError
            date.fromisoformat(purchased_at)
        except ValueError as exc:
            raise ValueError("Дата закупки должна быть в формате ГГГГ-ММ-ДД.") from exc
        try:
            key = str(UUID(idempotency_key)) if idempotency_key is not None else str(uuid4())
        except (ValueError, AttributeError, TypeError) as exc:
            raise ValueError("Некорректный ключ повторного запроса.") from exc
        canonical = {
            "product_id": product_id,
            "stock_kind": stock_kind,
            "title": title.strip(),
            "quantity": quantity,
            "total_cents": total_cents,
            "purchased_at": purchased_at,
            "note": note.strip(),
            "account": account,
        }
        fingerprint = hashlib.sha256(
            json.dumps(
                canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode()
        ).hexdigest()
        with self.transaction():
            previous = self.one(
                "SELECT id,request_hash FROM finance_batches WHERE request_key=?", (key,)
            )
            if previous:
                if previous["request_hash"] != fingerprint:
                    raise ValueError("Этот ключ закупки уже использован с другими параметрами.")
                return self.finance_batch(previous["id"])
            product = self.product(product_id)
            if product["archived"]:
                raise ValueError("Для архивного товара нельзя создать закупку.")
            now = utcnow()
            batch_id = self.db.execute(
                "INSERT INTO finance_batches "
                "(product_id,stock_kind,title,request_key,request_hash,quantity,total_cents,"
                "note,purchased_at,actor_id,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    product_id,
                    stock_kind,
                    title.strip(),
                    key,
                    fingerprint,
                    quantity,
                    total_cents,
                    note.strip(),
                    purchased_at,
                    actor,
                    now,
                ),
            ).lastrowid
            if total_cents > 0:
                payload = json.dumps(
                    {"batch": batch_id, "account": account, "total": total_cents},
                    sort_keys=True,
                )
                op = self.db.execute(
                    "INSERT INTO finance_operations "
                    "(event_key,payload_hash,kind,category,source,status,amount_cents,"
                    "memo,actor_id,occurred_at,created_at) "
                    "VALUES (?,?,'purchase','inventory','manual','confirmed',?,?,?,?,?)",
                    (
                        f"purchase:batch:{batch_id}",
                        hashlib.sha256(payload.encode()).hexdigest(),
                        total_cents,
                        title.strip(),
                        actor,
                        now,
                        now,
                    ),
                ).lastrowid
                self.db.execute(
                    "INSERT INTO finance_postings(operation_id,account,debit_cents)"
                    " VALUES (?,'inventory',?)",
                    (op, total_cents),
                )
                self.db.execute(
                    "INSERT INTO finance_postings(operation_id,account,credit_cents)"
                    " VALUES (?,?,?)",
                    (op, account, total_cents),
                )
            self.audit(actor, "finance.batch.create", str(batch_id))
            return self.finance_batch(batch_id)

    def finance_batch(self, batch_id: int) -> dict:
        row = self.one("SELECT * FROM finance_batches WHERE id=?", (batch_id,))
        if not row:
            raise ValueError("Закупочная партия не найдена.")
        row["remaining"] = row["quantity"] - row["assigned_count"]
        return row

    def finance_batches(self, product_id: int, stock_kind: str = "main") -> list[dict]:
        _kind(stock_kind)
        self.product(product_id)
        rows = self.all(
            "SELECT * FROM finance_batches WHERE product_id=? AND stock_kind=? "
            "ORDER BY id DESC LIMIT 100",
            (product_id, stock_kind),
        )
        for row in rows:
            row["remaining"] = row["quantity"] - row["assigned_count"]
        return rows

    def finance_assign_batch(self, batch_id: int, unit_ids: list[int], actor: int = 0) -> dict:
        if (
            not isinstance(unit_ids, list)
            or not 1 <= len(unit_ids) <= 1000
            or any(type(value) is not int or value <= 0 for value in unit_ids)
            or len(set(unit_ids)) != len(unit_ids)
        ):
            raise ValueError("Выберите от 1 до 1000 разных единиц склада.")
        with self.transaction():
            batch = self.finance_batch(batch_id)
            if len(unit_ids) > batch["remaining"]:
                raise ValueError("В закупочной партии недостаточно нераспределённых единиц.")
            stock, table = _kind(batch["stock_kind"])
            units = []
            for unit_id in sorted(unit_ids):
                unit = self.one(f"SELECT id,product_id,state FROM {stock} WHERE id=?", (unit_id,))
                if (
                    not unit
                    or unit["product_id"] != batch["product_id"]
                    or (unit["state"] != "available")
                ):
                    raise ValueError("Для партии можно выбрать только свободные единицы её товара.")
                if self.one(f"SELECT id FROM {table} WHERE stock_id=?", (unit_id,)):
                    raise ValueError("У этой единицы уже сохранена закупочная себестоимость.")
                units.append(unit_id)
            base, remainder = divmod(batch["total_cents"], batch["quantity"])
            start = batch["assigned_count"]
            for index, unit_id in enumerate(units, start=start):
                unit_cost = base + (1 if index < remainder else 0)
                self.db.execute(
                    f"INSERT INTO {table} "
                    "(product_id,stock_id,batch_id,allocation_index,cost_cents,created_at)"
                    " VALUES (?,?,?,?,?,?)",
                    (batch["product_id"], unit_id, batch_id, index, unit_cost, utcnow()),
                )
            self.db.execute(
                "UPDATE finance_batches SET assigned_count=assigned_count+? WHERE id=?",
                (len(units), batch_id),
            )
            self.audit(actor, "finance.batch.assign", f"{batch_id}:{len(units)}")
            return self.finance_batch(batch_id)

    def finance_assignable_units(self, product_id: int, stock_kind: str, offset: int = 0) -> dict:
        """List free, unpriced inventory IDs only. Never disclose encrypted contents."""
        stock, table = _kind(stock_kind)
        self.product(product_id)
        if type(offset) is not int or not 0 <= offset <= 1_000_000:
            raise ValueError("Некорректная страница склада.")
        where = (
            f" FROM {stock} s LEFT JOIN {table} c ON c.stock_id=s.id"
            " WHERE s.product_id=? AND s.state='available' AND c.id IS NULL"
        )
        total = self.one("SELECT COUNT(*) AS total" + where, (product_id,))["total"]
        units = self.all(
            "SELECT s.id" + where + " ORDER BY s.id LIMIT 20 OFFSET ?",
            (product_id, offset),
        )
        return {
            "units": units,
            "total": total,
            "offset": offset,
            "next_offset": offset + len(units) if offset + len(units) < total else None,
        }

    def finance_unit_cost(self, stock_kind: str, unit_id: int) -> dict:
        stock, table = _kind(stock_kind)
        unit = self.one(f"SELECT id,product_id FROM {stock} WHERE id=?", (unit_id,))
        if not unit:
            raise ValueError("Единица склада не найдена.")
        return self._finance_effective_cost(unit["product_id"], stock_kind, unit_id, table)

    def _finance_effective_cost(
        self, product_id: int, stock_kind: str, unit_id: int | None, table: str
    ) -> dict:
        policy = self.finance_product_cost(product_id, stock_kind)
        if policy["mode"] == "fixed":
            return {
                "cost_cents": policy["fixed_cost_cents"],
                "source": "fixed" if policy["fixed_cost_cents"] is not None else "unknown",
                "batch_id": None,
            }
        actual = (
            self.one(f"SELECT cost_cents,batch_id FROM {table} WHERE stock_id=?", (unit_id,))
            if unit_id is not None
            else None
        )
        if actual:
            return {
                "cost_cents": actual["cost_cents"],
                "source": "batch",
                "batch_id": actual["batch_id"],
            }
        if policy["mode"] == "combined" and policy["fixed_cost_cents"] is not None:
            return {
                "cost_cents": policy["fixed_cost_cents"],
                "source": "estimated",
                "batch_id": None,
            }
        return {"cost_cents": None, "source": "unknown", "batch_id": None}

    def finance_snapshot_sale_cost(self, deal_id: str, stock_kind: str = "main") -> dict:
        """Owner-only manual capture; normal deliveries capture costs atomically."""
        _kind(stock_kind)
        with self.transaction():
            return self._finance_capture_sale_cost_locked(deal_id, stock_kind)

    def _finance_capture_sale_cost_locked(self, deal_id: str, stock_kind: str) -> dict:
        """Caller owns the delivery transaction; never freeze costs before a confirmed send."""
        _, table = _kind(stock_kind)
        existing = self.one(
            "SELECT * FROM finance_sale_costs WHERE deal_id=? AND stock_kind=?",
            (deal_id, stock_kind),
        )
        if existing:
            return existing
        order = self.order(deal_id)
        if not order:
            raise ValueError("Сделка не найдена.")
        if stock_kind == "main":
            if order["state"] not in {"sent", "delivered"}:
                plan = self.delivery_part_plan(deal_id)
                if not plan or not any(part["message_id"] for part in plan["parts"]):
                    raise ValueError("Себестоимость фиксируется только после отправки товара.")
            product_id, unit_id = order["product_id"], order["stock_id"]
        else:
            delivery = self.one(
                "SELECT product_id,stock_id,state,checkpoint FROM bonus_deliveries "
                "WHERE order_id=?",
                (deal_id,),
            )
            if not delivery:
                raise ValueError("Бонус ещё не выдан.")
            if delivery["state"] != "sent":
                from ..bonuses import bonus_part_plan

                plan = bonus_part_plan(delivery)
                if not plan or not any(part["message_id"] for part in plan["parts"]):
                    raise ValueError("Бонус ещё не выдан.")
            product_id, unit_id = delivery["product_id"], delivery["stock_id"]
        cost = (
            self._finance_effective_cost(product_id, stock_kind, unit_id, table)
            if product_id is not None
            else {"cost_cents": None, "source": "unknown"}
        )
        recorded_at = utcnow()
        op_id = self.db.execute(
            "INSERT INTO finance_sale_costs "
            "(deal_id,product_id,stock_kind,unit_id,cost_cents,source,captured_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (
                deal_id,
                product_id,
                stock_kind,
                unit_id,
                cost["cost_cents"],
                cost["source"],
                recorded_at,
            ),
        ).lastrowid
        return self.one("SELECT * FROM finance_sale_costs WHERE id=?", (op_id,))

    def finance_set_delivery_cost(
        self, deal_id: str, stock_kind: str, cost_cents: int, revision: int, actor: int = 0
    ) -> dict:
        """Owner-confirmed historical cost, kept apart from the delivery snapshot."""
        _kind(stock_kind)
        validate_cents(cost_cents)
        if type(revision) is not int or revision < 0:
            raise ValueError("Некорректная версия себестоимости.")
        with self.transaction():
            return self._finance_set_delivery_cost_locked(
                deal_id, stock_kind, cost_cents, revision, actor
            )

    def _finance_set_delivery_cost_locked(self, deal_id, stock_kind, cost_cents, revision, actor):
        """Caller owns the transaction, including any product-policy update."""
        snapshot = self.one(
            "SELECT id,cost_cents FROM finance_sale_costs WHERE deal_id=? AND stock_kind=?",
            (deal_id, stock_kind),
        )
        if not snapshot:
            order = self.order(deal_id)
            fulfilled = order and (
                order["state"] in {"sent", "delivered"}
                or (order["state"] == "held" and order["market_status"] in {"SENT", "CONFIRMED"})
            )
            if not fulfilled or stock_kind != "main":
                raise ValueError("Выдача с записанной себестоимостью не найдена.")
            # Keep the immutable unknown snapshot separate from the owner's correction.
            snapshot_id = self.db.execute(
                "INSERT INTO finance_sale_costs "
                "(deal_id,product_id,stock_kind,unit_id,cost_cents,source,captured_at) "
                "VALUES (?,?,'main',?,NULL,'unknown',?)",
                (deal_id, order["product_id"], order["stock_id"], utcnow()),
            ).lastrowid
            snapshot = {"id": snapshot_id, "cost_cents": None}
        if snapshot["cost_cents"] is not None:
            raise ValueError("Себестоимость этой выдачи уже зафиксирована при продаже.")
        previous = self.one(
            "SELECT * FROM finance_sale_cost_inputs WHERE sale_cost_id=?", (snapshot["id"],)
        )
        current = previous["revision"] if previous else 0
        if revision != current:
            if previous and revision == current - 1 and previous["cost_cents"] == cost_cents:
                return previous  # Retry after a lost response; do not audit twice.
            raise ValueError("Себестоимость уже изменена. Обновите данные.")
        now = utcnow()
        if previous:
            self.db.execute(
                "UPDATE finance_sale_cost_inputs SET cost_cents=?,revision=?,actor_id=?,"
                "recorded_at=? WHERE id=?",
                (cost_cents, current + 1, actor, now, previous["id"]),
            )
        else:
            self.db.execute(
                "INSERT INTO finance_sale_cost_inputs "
                "(sale_cost_id,cost_cents,revision,actor_id,recorded_at) VALUES (?,?,?,?,?)",
                (snapshot["id"], cost_cents, 1, actor, now),
            )
        self.audit(
            actor,
            "finance.delivery.cost",
            json.dumps(
                {
                    "deal_id": deal_id,
                    "stock_kind": stock_kind,
                    "previous_cents": previous["cost_cents"] if previous else None,
                    "cost_cents": cost_cents,
                    "revision": current + 1,
                }
            ),
        )
        return self.one(
            "SELECT * FROM finance_sale_cost_inputs WHERE sale_cost_id=?", (snapshot["id"],)
        )

    def finance_delivery_costs(self, limit: int = 50, offset: int = 0) -> dict:
        """Read-only cost audit of captured deliveries, without buyer credentials or revenue."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Некорректный размер страницы.")
        if type(offset) is not int or not 0 <= offset <= 1_000_000:
            raise ValueError("Некорректный номер страницы.")
        records = self.all(
            "SELECT deal_id,stock_kind,cost_cents,source,captured_at,cost_revision,"
            f"product_name,snapshot_missing FROM {DELIVERY_COST_AUDIT} a "
            "ORDER BY snapshot_missing DESC,sort_id DESC,captured_at DESC,deal_id DESC "
            "LIMIT ? OFFSET ?",
            (limit, offset),
        )
        for record in records:
            if record.pop("snapshot_missing"):
                record["snapshot_missing"] = True
        groups = self.all(
            "SELECT source,COUNT(*) AS count,COALESCE(SUM(cost_cents),0) AS cents,"
            "SUM(snapshot_missing) AS missing_count "
            f"FROM {DELIVERY_COST_AUDIT} c GROUP BY source"
        )
        by_source = {
            source: {"count": 0, "cents": 0}
            for source in ("batch", "fixed", "estimated", "unknown")
        }
        for group in groups:
            by_source[group["source"]] = {
                "count": int(group["count"]),
                "cents": int(group["cents"]),
            }
        return {
            "entries": records,
            "limit": limit,
            "offset": offset,
            "total": sum(group["count"] for group in by_source.values()),
            "by_source": by_source,
            "scope": "deliveries_with_historical_gaps"
            if any(row["missing_count"] for row in groups)
            else "captured_deliveries_only",
            "history_complete": False,
        }
