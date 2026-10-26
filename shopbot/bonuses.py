"""Product bonuses: independently encrypted stock and at-most-once chat delivery.

Only validated completed orders qualify; a review is never scored or inspected
for content. No Playerok network calls run while a database transaction is held.
"""

import hashlib
import json
import math
from datetime import UTC, datetime, timedelta
from string import Formatter

from .delivery import delivery_parts, validate_download_url
from .domain import utcnow

DEFAULT_BONUS_TEMPLATE = "🎁 Спасибо за покупку!\nВаш подарок: {bonus}"
KINDS = {"unique", "text", "link", "manual"}
TRIGGERS = {"purchase", "review"}

BONUS_SCHEMA = """
CREATE TABLE IF NOT EXISTS bonus_rules (
 id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL UNIQUE REFERENCES products(id),
 enabled INTEGER NOT NULL DEFAULT 0, trigger TEXT NOT NULL DEFAULT 'purchase',
 kind TEXT NOT NULL DEFAULT 'unique',
 template TEXT NOT NULL, payload_cipher TEXT,
 activated_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bonus_stock (
 id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL REFERENCES products(id),
 cipher TEXT NOT NULL, fingerprint TEXT NOT NULL UNIQUE,
 state TEXT NOT NULL DEFAULT 'available', created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS bonus_stock_available ON bonus_stock(product_id,state,id);
CREATE TABLE IF NOT EXISTS bonus_review_checks (
 id INTEGER PRIMARY KEY, order_id TEXT NOT NULL UNIQUE REFERENCES orders(id),
 checked_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bonus_deliveries (
 id INTEGER PRIMARY KEY, order_id TEXT NOT NULL UNIQUE REFERENCES orders(id),
 product_id INTEGER NOT NULL REFERENCES products(id),
 stock_id INTEGER UNIQUE REFERENCES bonus_stock(id),
 state TEXT NOT NULL, message_cipher TEXT, checkpoint TEXT, message_id TEXT,
 reason TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS bonus_deliveries_state ON bonus_deliveries(state,created_at);
"""


def validate_bonus_template(template: str) -> str:
    if not isinstance(template, str) or not 1 <= len(template.strip()) <= 3000:
        raise ValueError("Текст сообщения: от 1 до 3000 символов.")
    fields = set()
    try:
        for _, field, format_spec, conversion in Formatter().parse(template):
            if field is not None:
                if field not in {"bonus", "product", "order_id"} or format_spec or conversion:
                    raise ValueError("Можно использовать только {bonus}, {product}, {order_id}.")
                fields.add(field)
    except (TypeError, ValueError) as exc:
        raise ValueError("Проверьте шаблон бонусного сообщения.") from exc
    if "bonus" not in fields:
        raise ValueError("Добавьте в текст сообщения {bonus}.")
    return template


def revision(row: dict | None) -> str:
    if not row:
        return ""
    keys = ("enabled", "trigger", "kind", "template", "payload_cipher", "updated_at")
    return hashlib.sha256(
        json.dumps({key: row[key] for key in keys}, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def bonus_part_plan(row: dict) -> dict | None:
    checkpoint = json.loads(row["checkpoint"] or "null")
    if not isinstance(checkpoint, dict):
        return None
    if checkpoint.get("kind") == "bonus_wait" and checkpoint.get("version") == 1:
        return None
    if checkpoint.get("kind") != "bonus_parts" or checkpoint.get("version") != 1:
        raise ValueError("Неизвестный формат сохранённого бонуса")
    return checkpoint


class BonusOperations:
    """Store mixin, shared by SQLite tests and tenant-scoped PostgreSQL."""

    def bonus_details(self, product_id: int) -> dict:
        self.product(product_id)
        rule = self.one("SELECT * FROM bonus_rules WHERE product_id=?", (product_id,))
        available = self.one(
            "SELECT COUNT(*) AS n FROM bonus_stock WHERE product_id=? AND state='available'",
            (product_id,),
        )["n"]
        result = {
            "enabled": bool(rule["enabled"]) if rule else False,
            "trigger": rule["trigger"] if rule else "purchase",
            "kind": rule["kind"] if rule else "unique",
            "template": rule["template"] if rule else DEFAULT_BONUS_TEMPLATE,
            "payload": (
                self.vault.decrypt(rule["payload_cipher"])
                if rule and rule["payload_cipher"] and rule["kind"] != "unique"
                else ""
            ),
            "available": available,
            "revision": revision(rule),
            "history": [],
        }
        for delivery in self.all(
            "SELECT b.order_id,b.state,b.reason,b.created_at,b.updated_at "
            "FROM bonus_deliveries b WHERE b.product_id=? ORDER BY b.id DESC LIMIT 20",
            (product_id,),
        ):
            # No delivery payload, credentials, or buyer passwords leave the store.
            result["history"].append(delivery)
        return result

    def bonus_configure(self, product_id: int, changes: dict, expected: str, actor: int):
        if set(changes) != {"enabled", "trigger", "kind", "template", "payload"}:
            raise ValueError("Проверьте настройки бонуса.")
        enabled, trigger, kind = (changes[k] for k in ("enabled", "trigger", "kind"))
        if type(enabled) is not bool or trigger not in TRIGGERS or kind not in KINDS:
            raise ValueError("Проверьте условие и тип бонуса.")
        template = validate_bonus_template(changes["template"])
        payload = changes["payload"]
        if not isinstance(payload, str) or len(payload) > 1500:
            raise ValueError("Данные бонуса: не больше 1500 символов.")
        if kind == "unique":
            if payload.strip():
                raise ValueError("Уникальные данные загружаются отдельно в бонусный склад.")
            encrypted = None
        else:
            payload = payload.strip()
            if enabled and not payload:
                raise ValueError("Заполните содержимое подарка.")
            if kind == "link" and payload:
                validate_download_url(payload)
            encrypted = self.vault.encrypt(payload) if payload else None
        with self.transaction():
            product = self.product(product_id)
            if product["archived"]:
                raise ValueError("Архивный товар нельзя изменять.")
            old = self.one("SELECT * FROM bonus_rules WHERE product_id=?", (product_id,))
            from .catalog import CatalogConflict

            if expected != revision(old):
                raise CatalogConflict("Бонус изменён. Обновите карточку перед сохранением.")
            now = utcnow()
            if old:
                self.db.execute(
                    "UPDATE bonus_rules SET enabled=?,trigger=?,kind=?,template=?,"
                    "payload_cipher=?,activated_at=?,updated_at=? WHERE product_id=?",
                    (int(enabled), trigger, kind, template, encrypted, now, now, product_id),
                )
            else:
                self.db.execute(
                    "INSERT INTO bonus_rules(product_id,enabled,trigger,kind,template,"
                    "payload_cipher,activated_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
                    (product_id, int(enabled), trigger, kind, template, encrypted, now, now),
                )
            self.audit(actor, "bonus.configure", str(product_id))
        return self.bonus_details(product_id)

    def bonus_import(self, product_id: int, items: list[str], actor: int) -> dict:
        """Load only the dedicated bonus warehouse; never consult regular stock."""
        self.product(product_id)
        if not 1 <= len(items) <= 1000:
            raise ValueError("Загрузите от 1 до 1000 уникальных бонусов.")
        if any(not isinstance(value, str) or not 1 <= len(value) <= 1500 for value in items):
            raise ValueError("Каждый бонус должен содержать от 1 до 1500 символов.")
        result = {"added": 0, "duplicates": 0, "already_bonus": 0, "repeated_lines": 0}
        seen: set[str] = set()
        with self.transaction():
            for value in items:
                fingerprint = self.vault.fingerprint(value)
                if fingerprint in seen:
                    result["repeated_lines"] += 1
                    result["duplicates"] += 1
                    continue
                seen.add(fingerprint)
                if self.one("SELECT id FROM bonus_stock WHERE fingerprint=?", (fingerprint,)):
                    result["already_bonus"] += 1
                    result["duplicates"] += 1
                    continue
                self.db.execute(
                    "INSERT INTO bonus_stock(product_id,cipher,fingerprint,created_at)"
                    " VALUES (?,?,?,?)",
                    (product_id, self.vault.encrypt(value), fingerprint, utcnow()),
                )
                result["added"] += 1
            self.audit(actor, "bonus.stock_import", f"{product_id}:{result['added']}")
        result["available"] = self.bonus_details(product_id)["available"]
        return result

    def bonus_inventory(self, product_id: int, offset: int = 0) -> dict:
        """Page only available gifts in a product-specific, authenticated warehouse."""
        self.product(product_id)
        if type(offset) is not int or not 0 <= offset <= 1_000_000:
            raise ValueError("Неверная страница бонусного склада.")
        rows = self.all(
            "SELECT id,cipher FROM bonus_stock "
            "WHERE product_id=? AND state='available' "
            "ORDER BY id LIMIT 21 OFFSET ?",
            (product_id, offset),
        )
        total = self.bonus_details(product_id)["available"]
        return {
            "total": total,
            "offset": offset,
            "next_offset": offset + 20 if len(rows) > 20 else None,
            "units": [
                {"id": row["id"], "payload": self.vault.decrypt(row["cipher"])} for row in rows[:20]
            ],
        }

    def bonus_remove(self, product_id: int, unit_id: int, actor: int):
        """Never delete a gift already reserved for a buyer or sent."""
        self.product(product_id)
        with self.transaction():
            removed = self.db.execute(
                "DELETE FROM bonus_stock WHERE product_id=? AND id=? AND state='available'"
                " AND NOT EXISTS(SELECT 1 FROM bonus_deliveries"
                " WHERE stock_id=bonus_stock.id)",
                (product_id, unit_id),
            ).rowcount
            if removed != 1:
                raise ValueError("Бонус уже выдан, зарезервирован или удалён. Обновите склад.")
            self.audit(actor, "bonus.stock_remove", f"{product_id}:{unit_id}")

    def bonus_clear(self, product_id: int, actor: int):
        self.product(product_id)
        with self.transaction():
            deleted = self.db.execute(
                "DELETE FROM bonus_stock WHERE product_id=? AND state='available'",
                (product_id,),
            ).rowcount
            self.audit(actor, "bonus.stock_clear", f"{product_id}:{deleted}")
        return deleted

    def bonus_candidates(self) -> list[dict]:
        """Fairly rotate eligible purchases; review checks are rate-limited per deal."""
        from datetime import UTC, datetime, timedelta

        cutoff = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
        return self.all(
            "SELECT o.id,o.item_id,o.chat_id,o.buyer,o.product_id,o.item_name,"
            "r.trigger,r.updated_at AS rule_version FROM orders o "
            "JOIN bonus_rules r ON r.product_id=o.product_id "
            "JOIN products p ON p.id=o.product_id "
            "LEFT JOIN bonus_review_checks c ON c.order_id=o.id "
            "WHERE o.state='delivered' AND o.history_imported=0 AND r.enabled=1 AND p.archived=0 "
            "AND p.enabled=1 AND o.created_at>=r.activated_at "
            "AND (r.trigger='purchase' OR c.checked_at IS NULL OR c.checked_at<=?) "
            "AND NOT EXISTS(SELECT 1 FROM bonus_deliveries b WHERE b.order_id=o.id) "
            "ORDER BY CASE WHEN r.trigger='purchase' THEN 0 ELSE 1 END,"
            "c.checked_at ASC,o.created_at ASC LIMIT 30",
            (cutoff,),
        )

    def bonus_review_checked(self, deal_id: str):
        """Remember each polling attempt without requiring a successful review."""
        with self.transaction():
            existing = self.one("SELECT id FROM bonus_review_checks WHERE order_id=?", (deal_id,))
            if existing:
                self.db.execute(
                    "UPDATE bonus_review_checks SET checked_at=? WHERE order_id=?",
                    (utcnow(), deal_id),
                )
            else:
                self.db.execute(
                    "INSERT INTO bonus_review_checks(order_id,checked_at) VALUES (?,?)",
                    (deal_id, utcnow()),
                )

    def bonus_pending(self) -> list[dict]:
        rows = self.all(
            "SELECT b.*,o.chat_id,o.item_id,o.buyer,o.item_name "
            "FROM bonus_deliveries b JOIN orders o ON o.id=b.order_id "
            "WHERE b.state IN ('reserved','sending','uncertain') "
            "ORDER BY b.id LIMIT 30"
        )
        now = datetime.now(UTC).isoformat()
        return [
            row
            for row in rows
            if not isinstance(checkpoint := json.loads(row["checkpoint"] or "null"), dict)
            or checkpoint.get("retry_at", "") <= now
        ]

    def bonus_prepare(self, deal_id: str, rule_version: str) -> dict | None:
        """Atomically reserve one bonus. A (store, order) unique key prevents double gifts."""
        with self.transaction():
            order = self.order(deal_id)
            if (
                not order
                or order["history_imported"]
                or order["state"] != "delivered"
                or not order["product_id"]
            ):
                return None
            if self.one("SELECT id FROM bonus_deliveries WHERE order_id=?", (deal_id,)):
                return None
            rule = self.one("SELECT * FROM bonus_rules WHERE product_id=?", (order["product_id"],))
            product = self.product(order["product_id"])
            if not rule or not rule["enabled"] or rule["updated_at"] != rule_version:
                return None
            if (
                not product["enabled"]
                or product["archived"]
                or order["created_at"] < rule["activated_at"]
            ):
                return None
            stock_id, payload = None, None
            if rule["kind"] == "unique":
                stock = self.one(
                    "SELECT * FROM bonus_stock WHERE product_id=? AND state='available' "
                    "ORDER BY id LIMIT 1",
                    (order["product_id"],),
                )
                if not stock:
                    self.notify(
                        f"bonus-stock:{deal_id}",
                        f"🎁 Закончились бонусы товара «{product['name']}». "
                        "Загрузите дополнительные бонусы в карточке.",
                    )
                    return None
                stock_id, payload = stock["id"], self.vault.decrypt(stock["cipher"])
                self.db.execute("UPDATE bonus_stock SET state='reserved' WHERE id=?", (stock_id,))
            else:
                payload = (
                    self.vault.decrypt(rule["payload_cipher"]) if rule["payload_cipher"] else ""
                )
            if not payload:
                return None
            if rule["kind"] == "manual":
                state, cipher = "manual", None
                self.notify(
                    f"bonus-manual:{deal_id}",
                    f"🎁 Требуется ручной бонус по сделке {deal_id}: {product['name']}. "
                    "Откройте карточку товара → Бонусы.",
                )
            else:
                text = rule["template"].format(
                    bonus=payload,
                    product=product["name"],
                    order_id=deal_id,
                )
                if len(text) > 3500:
                    raise ValueError("Бонусное сообщение длиннее 3500 символов.")
                state, cipher = "reserved", self.vault.encrypt(text)
            self.db.execute(
                "INSERT INTO bonus_deliveries(order_id,product_id,stock_id,state,"
                "message_cipher,created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
                (deal_id, order["product_id"], stock_id, state, cipher, utcnow(), utcnow()),
            )
            return self.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (deal_id,))

    def bonus_delivery_allowed(self, deal_id: str) -> bool:
        row = self.one(
            "SELECT b.state,o.state AS order_state,p.enabled AS product_enabled,"
            "p.archived,r.enabled AS bonus_enabled FROM bonus_deliveries b "
            "JOIN orders o ON o.id=b.order_id "
            "JOIN products p ON p.id=b.product_id "
            "JOIN bonus_rules r ON r.product_id=b.product_id WHERE b.order_id=?",
            (deal_id,),
        )
        return bool(
            row
            and row["order_state"] == "delivered"
            and row["product_enabled"]
            and not row["archived"]
            and row["bonus_enabled"]
            and self.setting("fulfillment_paused") != "1"
        )

    def bonus_prepare_send(self, deal_id: str, baseline: list[str]) -> bool:
        with self.transaction():
            record = self.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (deal_id,))
            if (
                not record
                or record["state"] != "reserved"
                or not self.bonus_delivery_allowed(deal_id)
            ):
                return False
            self.db.execute(
                "UPDATE bonus_deliveries SET checkpoint=?,state='sending',updated_at=? "
                "WHERE order_id=?",
                (json.dumps(baseline), utcnow(), deal_id),
            )
            return True

    def bonus_prepare_parts(self, deal_id: str) -> dict | None:
        with self.transaction():
            row = self.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (deal_id,))
            if not row or not row["message_cipher"]:
                return None
            plan = bonus_part_plan(row)
            if plan:
                return plan
            # Legacy uncertain sends must remain read-only: they may have arrived.
            if row["state"] != "reserved":
                return None
            chunks = delivery_parts(self.vault.decrypt(row["message_cipher"]))
            if len(chunks) < 2:
                return None
            plan = {
                "kind": "bonus_parts",
                "version": 1,
                "parts": [
                    {"cipher": self.vault.encrypt(text), "state": "queued", "message_id": None}
                    for text in chunks
                ],
            }
            self.db.execute(
                "UPDATE bonus_deliveries SET checkpoint=?,updated_at=? WHERE order_id=?",
                (json.dumps(plan), utcnow(), deal_id),
            )
            return plan

    def bonus_claim_part(self, deal_id: str, index: int, baseline: list[str]) -> bool:
        with self.transaction():
            row = self.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (deal_id,))
            if not row or row["state"] not in {"reserved", "sending", "uncertain"}:
                return False
            plan = bonus_part_plan(row)
            part = plan["parts"][index]
            if (
                part["state"] != "queued"
                or any(not previous["message_id"] for previous in plan["parts"][:index])
                or not self.bonus_delivery_allowed(deal_id)
            ):
                return False
            part.update(state="sending", baseline=baseline)
            self.db.execute(
                "UPDATE bonus_deliveries SET checkpoint=?,state='sending',updated_at=? "
                "WHERE order_id=?",
                (json.dumps(plan), utcnow(), deal_id),
            )
            return True

    def bonus_confirm_part(self, deal_id: str, index: int, message_id: str):
        with self.transaction():
            row = self.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (deal_id,))
            plan = bonus_part_plan(row)
            part = plan["parts"][index]
            if part["message_id"] == message_id and message_id:
                return
            if (
                not isinstance(message_id, str)
                or not message_id
                or part["state"] != "sending"
                or message_id in part["baseline"]
                or any(previous["message_id"] == message_id for previous in plan["parts"])
            ):
                raise ValueError("Проверьте подтверждение части бонуса")
            part.update(state="sent", message_id=message_id)
            self.db.execute(
                "UPDATE bonus_deliveries SET checkpoint=?,updated_at=? WHERE order_id=?",
                (json.dumps(plan), utcnow(), deal_id),
            )
            # Even a partial message can expose the reserved gift to its buyer.
            self._finance_capture_sale_cost_locked(deal_id, "bonus")

    def bonus_rate_limited(self, deal_id: str, retry_after=None, index: int | None = None):
        """Defer only a request explicitly rejected with HTTP 429, never an unknown send."""
        delay = retry_after if isinstance(retry_after, (int, float)) else 60
        if not math.isfinite(delay):
            delay = 60
        with self.transaction():
            row = self.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (deal_id,))
            if not row or row["state"] != "sending":
                return
            plan = bonus_part_plan(row)
            if plan:
                part = plan["parts"][index]
                if part["state"] != "sending" or part["message_id"]:
                    return
                part.update(state="queued")
            else:
                plan = {"kind": "bonus_wait", "version": 1}
            plan["retry_at"] = (datetime.now(UTC) + timedelta(seconds=max(60, delay))).isoformat()
            self.db.execute(
                "UPDATE bonus_deliveries SET state='reserved',checkpoint=?,reason=?,updated_at=? "
                "WHERE order_id=?",
                (
                    json.dumps(plan),
                    "Ожидает снятия ограничения частоты Playerok",
                    utcnow(),
                    deal_id,
                ),
            )

    def bonus_abort_part_before_send(self, deal_id: str, index: int) -> bool:
        """Requeue an unsent part, preserving the frozen gift and earlier receipts.

        Only the worker that knows it has not started the HTTP call may use this.
        A previously confirmed part must never be discarded or issued again.
        """
        with self.transaction():
            row = self.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (deal_id,))
            if not row or row["state"] != "sending":
                return False
            plan = bonus_part_plan(row)
            if not plan or not 0 <= index < len(plan["parts"]):
                return False
            part = plan["parts"][index]
            if part["state"] != "sending" or part["message_id"]:
                return False
            part["state"] = "queued"
            part.pop("baseline", None)
            self.db.execute(
                "UPDATE bonus_deliveries SET state='reserved',checkpoint=?,updated_at=? "
                "WHERE order_id=?",
                (json.dumps(plan), utcnow(), deal_id),
            )
            return True

    def bonus_abort_before_send(self, deal_id: str):
        """Return to pending if the pause was detected before any network mutation."""
        with self.transaction():
            self.db.execute(
                "UPDATE bonus_deliveries SET state='reserved',checkpoint=NULL,updated_at=? "
                "WHERE order_id=? AND state='sending'",
                (utcnow(), deal_id),
            )

    def bonus_undetermined(self, deal_id: str, reason: str):
        with self.transaction():
            row = self.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (deal_id,))
            if not row or row["state"] not in {"sending", "uncertain"}:
                return
            self.db.execute(
                "UPDATE bonus_deliveries SET state='uncertain',reason=?,updated_at=? "
                "WHERE order_id=?",
                (reason, utcnow(), deal_id),
            )
            self.notify(
                f"bonus-uncertain:{deal_id}",
                f"⚠️ Результат выдачи бонуса по сделке {deal_id} неизвестен. "
                "Повторная отправка заблокирована. Проверьте чат Playerok.",
            )

    def bonus_sent(self, deal_id: str, message_id: str):
        with self.transaction():
            row = self.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (deal_id,))
            if not row or row["state"] not in {"sending", "uncertain"}:
                raise ValueError("Нельзя повторно завершить выдачу бонуса.")
            plan = bonus_part_plan(row)
            if plan and (
                any(not part["message_id"] for part in plan["parts"])
                or message_id != plan["parts"][-1]["message_id"]
            ):
                raise ValueError("Не все части бонуса подтверждены Playerok.")
            if self.one(
                "SELECT id FROM bonus_deliveries WHERE message_id=? AND order_id<>?",
                (message_id, deal_id),
            ):
                raise ValueError("Сообщение уже связано с другим бонусом.")
            self.db.execute(
                "UPDATE bonus_deliveries SET state='sent',message_id=?,reason='',updated_at=? "
                "WHERE order_id=?",
                (message_id, utcnow(), deal_id),
            )
            if row["stock_id"]:
                self.db.execute(
                    "UPDATE bonus_stock SET state='sent' WHERE id=?", (row["stock_id"],)
                )
            # Keep bonus cost independent from main stock and atomic with delivery.
            self._finance_capture_sale_cost_locked(deal_id, "bonus")
            self.notify(
                f"bonus-sent:{deal_id}",
                f"🎁 Бонус по сделке {deal_id} успешно отправлен.",
            )

    def bonus_recover(self):
        for row in self.all("SELECT order_id FROM bonus_deliveries WHERE state='sending'"):
            self.bonus_undetermined(
                row["order_id"], "Проверка после перезапуска: результат отправки неизвестен"
            )

    def bonus_complete_manual(self, product_id: int, deal_id: str, actor: int):
        with self.transaction():
            self.product(product_id)
            row = self.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (deal_id,))
            if not row or row["state"] != "manual" or row["product_id"] != product_id:
                raise ValueError("Нет ожидающего ручного бонуса для этой сделки.")
            self.db.execute(
                "UPDATE bonus_deliveries SET state='sent',updated_at=? WHERE order_id=?",
                (utcnow(), deal_id),
            )
            self._finance_capture_sale_cost_locked(deal_id, "bonus")
            self.audit(actor, "bonus.manual_complete", deal_id)
