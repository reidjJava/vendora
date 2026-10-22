"""Catalog projections and atomic edits shared by management interfaces."""

import hashlib
import json

from .delivery import (
    KINDS,
    delivery_schema,
    delivery_text,
    preview_delivery,
    validate_delivery_payload,
    validate_payload,
    validate_schema,
    validate_template,
)


class CatalogConflict(ValueError):
    pass


def product_revision(product: dict) -> str:
    fields = (
        "name",
        "enabled",
        "low_stock",
        "template",
        "delivery_schema",
        "link_cipher",
        "republication_mode",
        "republication_max_cost",
    )
    value = json.dumps({name: product[name] for name in fields}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(value.encode()).hexdigest()


class CatalogOperations:
    """Repository operations; PostgreSQL supplies actor checks, RLS and a store lock."""

    def catalog_products(self) -> list[dict]:
        products = self.all(
            "SELECT p.*,"
            "(SELECT COUNT(*) FROM stock s WHERE s.product_id=p.id "
            "AND s.state='available') AS available,"
            "(SELECT COUNT(*) FROM bonus_stock b WHERE b.product_id=p.id "
            "AND b.state='available') AS bonus_available,"
            "(SELECT COUNT(*) FROM listings l WHERE l.product_id=p.id "
            "AND l.enabled=1) AS active_listings "
            "FROM products p WHERE p.archived=0 ORDER BY p.id DESC"
        )
        # Return only public list metadata, never template, account data, or link_cipher.
        return [
            {
                "id": product["id"],
                "name": product["name"],
                "kind": product["kind"],
                "enabled": bool(product["enabled"]),
                "low_stock": product["low_stock"],
                "available": product["available"],
                "bonus_available": product["bonus_available"],
                "has_link": bool(product["link_cipher"]),
                "active_listings": product["active_listings"],
                "created_at": product["created_at"],
                "revision": product_revision(product),
            }
            for product in products
        ]

    def catalog_bulk(self, action: str, items: list[dict], actor: int) -> dict:
        """Validate the complete selection before applying any changes atomically."""
        if action not in {"enable", "pause", "archive"}:
            raise ValueError("Неизвестное массовое действие с товарами.")
        if type(items) is not list or not 1 <= len(items) <= 100:
            raise ValueError("Выберите от 1 до 100 товаров.")
        ids = []
        for item in items:
            if (
                type(item) is not dict
                or set(item) != {"id", "revision"}
                or type(item["id"]) is not int
                or item["id"] <= 0
                or type(item["revision"]) is not str
                or len(item["revision"]) != 64
            ):
                raise ValueError("Некорректный список товаров.")
            ids.append(item["id"])
        if len(ids) != len(set(ids)):
            raise ValueError("В списке есть повторяющиеся товары.")
        deleted = 0
        with self.transaction():
            for item in items:
                product = self.product(item["id"])
                if item["revision"] != product_revision(product):
                    raise CatalogConflict(
                        "Один из товаров уже изменён. Обновите каталог перед повтором."
                    )
            for item in items:
                product_id = item["id"]
                if action == "archive":
                    self.db.execute(
                        "UPDATE products SET archived=1,enabled=0,link_cipher=NULL WHERE id=?",
                        (product_id,),
                    )
                    self.db.execute(
                        "UPDATE listings SET enabled=0,bump_enabled=0 WHERE product_id=?",
                        (product_id,),
                    )
                    removed = self.db.execute(
                        "DELETE FROM stock WHERE product_id=? AND state IN ('available','removed') "
                        "AND NOT EXISTS(SELECT 1 FROM orders WHERE stock_id=stock.id)",
                        (product_id,),
                    ).rowcount
                    deleted += removed
                    self.audit(actor, "product.archive", str(product_id))
                    self.audit(actor, "stock.purge", f"{product_id}:{removed}")
                else:
                    enabled = int(action == "enable")
                    self.db.execute(
                        "UPDATE products SET enabled=? WHERE id=?", (enabled, product_id)
                    )
                    self.audit(actor, "product.enabled", str(product_id))
        return {"updated": len(items), "deleted_stock": deleted}

    def catalog_product(self, product_id: int) -> dict:
        product = self.product(product_id)
        return {
            "id": product["id"],
            "name": product["name"],
            "kind": product["kind"],
            "enabled": bool(product["enabled"]),
            "low_stock": product["low_stock"],
            "republication_mode": product["republication_mode"],
            "republication_max_cost": product["republication_max_cost"],
            "template": delivery_text(product),
            "schema": delivery_schema(product),
            "revision": product_revision(product),
            "available": self.stock_count(product_id),
            "bonus_available": self.one(
                "SELECT COUNT(*) AS n FROM bonus_stock WHERE product_id=? AND state='available'",
                (product_id,),
            )["n"],
            "download_payload": (
                self.vault.decrypt(product["link_cipher"]) if product["link_cipher"] else ""
            ),
            "listings": self.listings(product_id),
        }

    def catalog_save(self, product_id: int, changes: dict, revision: str, actor: int):
        allowed = {
            "name",
            "enabled",
            "low_stock",
            "template",
            "schema",
            "republication_mode",
            "republication_max_cost",
        }
        if not changes or set(changes) - allowed:
            raise ValueError("Проверьте поля товара.")
        with self.transaction():
            product = self.product(product_id)
            if revision != product_revision(product):
                raise CatalogConflict("Товар уже изменён. Обновите карточку перед сохранением.")
            name = changes.get("name", product["name"])
            enabled = changes.get("enabled", bool(product["enabled"]))
            threshold = changes.get("low_stock", product["low_stock"])
            text = changes.get("template", delivery_text(product))
            republication_mode = changes.get("republication_mode", product["republication_mode"])
            republication_max_cost = changes.get(
                "republication_max_cost", product["republication_max_cost"]
            )
            if (
                type(republication_mode) is not str
                or republication_mode not in {"free", "premium"}
                or type(republication_max_cost) is not int
                or not 0 <= republication_max_cost <= 100000
                or (republication_mode == "premium" and republication_max_cost == 0)
            ):
                raise ValueError("Выберите способ перевыставления и лимит Premium: 0,01–1000 ₽.")
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
                raise ValueError("Название должно содержать от 1 до 100 символов.")
            if type(enabled) is not bool:
                raise ValueError("Выберите состояние автовыдачи.")
            if type(threshold) is not int or not 0 <= threshold <= 1000:
                raise ValueError("Порог остатка: целое число от 0 до 1000.")
            if not isinstance(text, str):
                raise ValueError("Текст выдачи должен быть строкой.")
            schema = validate_schema(changes.get("schema", delivery_schema(product)))
            if schema != delivery_schema(product):
                if KINDS[product["kind"]].unique_stock and self.stock_count(product_id):
                    raise ValueError("Перед изменением полей выдачи освободите или очистите склад.")
                if product["kind"] == "link" and product["link_cipher"]:
                    raise ValueError("Перед изменением полей выдачи очистите ссылку скачивания.")
            text = delivery_text({**product, "template": text})
            validate_template(text, product["kind"], schema)
            self.db.execute(
                "UPDATE products SET name=?,enabled=?,low_stock=?,template=?,delivery_schema=?,"
                "republication_mode=?,republication_max_cost=? "
                "WHERE id=?",
                (
                    name.strip(),
                    int(enabled),
                    threshold,
                    text,
                    json.dumps(schema),
                    republication_mode,
                    republication_max_cost,
                    product_id,
                ),
            )
            self.audit(actor, "product.configure", str(product_id))

    def catalog_link(self, product_id: int, value: str, revision: str, actor: int):
        with self.transaction():
            product = self.product(product_id)
            if product["kind"] != "link":
                raise ValueError("Для этого товара используйте склад.")
            if revision != product_revision(product):
                raise CatalogConflict("Товар уже изменён. Обновите карточку.")
            payload = None
            if value.strip():
                value = validate_payload(value)
                validate_delivery_payload(product, value)
                payload = self.vault.encrypt(value)
            self.db.execute("UPDATE products SET link_cipher=? WHERE id=?", (payload, product_id))
            self.audit(actor, "product.link_cipher", str(product_id))

    def catalog_preview(self, product_id: int, text: str, schema: dict) -> dict:
        product = self.product(product_id)
        schema = validate_schema(schema)
        product = {
            **product,
            "template": delivery_text({**product, "template": text}),
            "delivery_schema": schema,
        }
        validate_template(product["template"], product["kind"], schema)
        payload = None
        if KINDS[product["kind"]].unique_stock:
            first = self.one(
                "SELECT cipher FROM stock WHERE product_id=? AND state='available' "
                "ORDER BY id LIMIT 1",
                (product_id,),
            )
            if first:
                payload = self.vault.decrypt(first["cipher"])
        elif product["link_cipher"]:
            payload = self.vault.decrypt(product["link_cipher"])
        return {"text": preview_delivery(product, payload), "real": payload is not None}

    def _catalog_stock_state(self, product_id: int) -> dict:
        rows = self.all(
            "SELECT id,state,fingerprint,created_at FROM stock "
            "WHERE product_id=? AND state IN ('available','removed') "
            "AND NOT EXISTS(SELECT 1 FROM orders WHERE stock_id=stock.id) ORDER BY id",
            (product_id,),
        )
        digest = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
        return {"revision": digest, "clearable": len(rows)}

    def catalog_inventory(self, product_id: int, offset: int = 0) -> dict:
        product = self.product(product_id)
        if not KINDS[product["kind"]].unique_stock:
            raise ValueError("У этого товара используется ссылка скачивания.")
        if type(offset) is not int or not 0 <= offset <= 1000000:
            raise ValueError("Неверная страница склада.")
        rows = self.all(
            "SELECT id,cipher FROM stock WHERE product_id=? AND state='available' "
            "ORDER BY id LIMIT 21 OFFSET ?",
            (product_id, offset),
        )
        return {
            **self._catalog_stock_state(product_id),
            "total": self.stock_count(product_id),
            "offset": offset,
            "next_offset": offset + 20 if len(rows) > 20 else None,
            "units": [
                {"id": row["id"], "payload": self.vault.decrypt(row["cipher"])} for row in rows[:20]
            ],
        }

    def catalog_pause(self, paused: bool, actor: int):
        if type(paused) is not bool:
            raise ValueError("Выберите состояние автовыдачи.")
        with self.transaction():
            self.setting("fulfillment_paused", "1" if paused else "0")
            self.audit(actor, "shop.fulfillment_pause", str(int(paused)))
