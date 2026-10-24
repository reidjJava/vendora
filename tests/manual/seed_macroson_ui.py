"""Explicit, transactional UI fixtures for the user-authorized macroson test shop.

No Playerok client, migrations, updates, deletes, notifications or finance entries.
Held/PENDING rows with no chat/checkpoint/receipt are excluded from background
fulfillment, wallet reconciliation, bonuses and republishing. These are not sales.
"""

import argparse
import json
import os
from datetime import UTC, datetime, timedelta

from shopbot.postgres import PostgresDatabase, TenantConnection
from shopbot.security import Vault

TARGET = "macroson"
MARKER = "ТЕСТ VENDORA · не сделка Playerok"
PRODUCT = "[ТЕСТ] Карточки автовыдачи — не продавать"
IDS = ("vendora-ui-test-v1-empty", "vendora-ui-test-v1-reserved")
PAYLOAD = "VENDORA_TEST_ONLY:NOT_A_REAL_ACCOUNT"


class SeedRefused(ValueError):
    pass


def seed_cards(db, vault, *, apply=False):
    """Run under the existing tenant/store transaction; SQLite tests use transaction()."""

    def rows(sql):
        return [dict(row) for row in db.execute(sql).fetchall()]

    orders = rows("SELECT * FROM orders ORDER BY id")
    products = rows("SELECT * FROM products")
    stock = rows("SELECT * FROM stock")
    listings = rows("SELECT * FROM listings")
    if orders or products or stock or listings:
        valid = (
            {row["id"] for row in orders} == set(IDS)
            and len(products) == 1
            and products[0]["name"] == PRODUCT
            and not products[0]["enabled"]
            and not products[0]["archived"]
            and len(stock) == 1
            and stock[0]["state"] == "reserved"
            and stock[0]["product_id"] == products[0]["id"]
            and not listings
            and all(
                row["state"] == "held"
                and row["market_status"] == "PENDING"
                and row["amount"] == 0
                and row["history_imported"] == 0
                and not row["chat_id"]
                and row["delivery_checkpoint"] is None
                and row["delivery_message_id"] is None
                and row["reason"].startswith(MARKER)
                and row["product_id"] == products[0]["id"]
                for row in orders
            )
        )
        by_id = {row["id"]: row for row in orders}
        if valid:
            valid = (
                by_id[IDS[0]]["stock_id"] is None
                and by_id[IDS[0]]["delivery_cipher"] is None
                and by_id[IDS[1]]["stock_id"] == stock[0]["id"]
                and vault.decrypt(stock[0]["cipher"]) == PAYLOAD
                and vault.decrypt(by_id[IDS[1]]["delivery_cipher"]) == PAYLOAD
            )
        if not valid:
            raise SeedRefused("Shop is not empty or its test fixtures changed; nothing overwritten")
        return {"created_orders": 0, "existing_test_orders": 2, "applied": False}
    if not apply:
        return {"created_orders": 0, "planned_orders": 2, "applied": False}
    now = datetime.now(UTC)
    stamp = now.isoformat()
    product = db.execute(
        "INSERT INTO products(name,kind,enabled,template,low_stock,created_at) "
        "VALUES (?,'account',0,'{payload}',0,?)",
        (PRODUCT, stamp),
    ).lastrowid
    cipher = vault.encrypt(PAYLOAD)
    unit = db.execute(
        "INSERT INTO stock(product_id,cipher,fingerprint,state,created_at) "
        "VALUES (?,?,?,'reserved',?)",
        (product, cipher, vault.fingerprint(PAYLOAD), stamp),
    ).lastrowid
    for index, deal_id in enumerate(IDS):
        reserved = bool(index)
        db.execute(
            "INSERT INTO orders(id,item_id,product_id,item_name,chat_id,buyer,amount,"
            "market_status,state,stock_id,delivery_cipher,delivery_attempted_at,reason,"
            "created_at,updated_at) VALUES (?,?,?,?,?,?,0,'PENDING','held',?,?,?,?,?,?)",
            (
                deal_id,
                "vendora-ui-test-unbound",
                product,
                "[ТЕСТ] " + ("С синтетическим резервом" if reserved else "Без резерва"),
                "",
                "Тестовая карточка · без покупателя",
                unit if reserved else None,
                vault.encrypt(PAYLOAD) if reserved else None,
                (now - timedelta(minutes=10)).isoformat() if reserved else None,
                MARKER + ". Только проверка интерфейса. "
                "Время и реквизиты синтетические; выдача не выполнялась.",
                (now - timedelta(minutes=15)).isoformat(),
                stamp,
            ),
        )
    db.execute(
        "INSERT INTO audit(actor,action,reference,created_at) VALUES (0,?,?,?)",
        ("test.seed_ui_cards", "macroson-ui-v1", stamp),
    )
    return {"created_orders": 2, "existing_test_orders": 0, "applied": True}


def seed_named_shop(database, key, *, name=TARGET, apply=False):
    with database.platform() as conn:
        if not conn.execute("SELECT 1 FROM schema_migrations WHERE version=33").fetchone():
            raise SeedRefused("Release with migration 033 must already be deployed")
        rows = conn.execute(
            "SELECT id,owner_id,name,mode,enabled FROM shops WHERE name=%s", (name,)
        ).fetchall()
        if len(rows) != 1 or rows[0]["mode"] != "live" or not rows[0]["enabled"]:
            raise SeedRefused("Expected exactly one enabled named live shop")
        row = rows[0]
    vault = Vault(key).scoped(row["id"])
    tenant = TenantConnection(database, row["id"])
    with tenant.operation():
        current = tenant.execute(
            "SELECT name,mode,enabled FROM shops WHERE id=?", (row["id"],)
        ).fetchone()
        if (
            not current
            or current["name"] != name
            or current["mode"] != "live"
            or not current["enabled"]
        ):
            raise SeedRefused("Shop changed before transaction; nothing written")
        check = tenant.execute("SELECT value FROM settings WHERE key='key_check'").fetchone()
        if not check:
            raise SeedRefused("Shop must already be initialized; no settings will be created")
        vault.decrypt(check["value"])
        result = seed_cards(tenant, vault, apply=apply)
    return {"target": name, "shop_id": row["id"], **result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Create the two macroson UI fixtures")
    args = parser.parse_args()
    database = None
    try:
        database = PostgresDatabase(os.environ["DATABASE_URL"])
        result = seed_named_shop(database, os.environ["INVENTORY_KEY"], apply=args.apply)
    except Exception as exc:
        # DB exceptions can contain connection details; never dump them to CI.
        print(f"Test data operation failed ({type(exc).__name__}); verify before retry")
        return 1
    finally:
        if database is not None:
            database.close()
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
