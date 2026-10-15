import asyncio
import os
import sqlite3
from pathlib import Path

from psycopg import sql

from .config import Settings, load_database
from .delivery import legacy_schema
from .playerok.marketplace import PlayerokMarketplace
from .postgres import PostgresDatabase, lock_key
from .security import Vault

TABLES = ("products", "listings", "stock", "orders", "outbox", "settings", "promotions", "audit")


def import_sqlite(
    database: PostgresDatabase,
    path: Path,
    owner_id: int,
    name: str,
    mode: str,
    master_vault: Vault,
    source_vault: Vault,
    seller_id: str | None = None,
    credentials: dict | None = None,
    max_shops: int = 5,
) -> tuple[int, dict]:
    """One PostgreSQL transaction; source opened read-only and never modified."""
    if not path.is_file() or owner_id <= 0 or not 1 <= len(name.strip()) <= 100:
        raise ValueError("Проверьте путь SQLite, owner-id и название магазина")
    if mode != "live" or not credentials or not credentials.get("token") or not seller_id:
        raise ValueError("Для импорта live сначала проверьте PLAYEROK_TOKEN")
    source = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    source.row_factory = sqlite3.Row
    try:
        source.execute("BEGIN")
        if source.execute("PRAGMA user_version").fetchone()[0] not in {1, 2, 3, 4}:
            raise ValueError("Поддерживается импорт SQLite схемы версии 1–4")
        data = {
            table: [dict(r) for r in source.execute(f"SELECT * FROM {table}")] for table in TABLES
        }
        key_check = next((r["value"] for r in data["settings"] if r["key"] == "key_check"), None)
        if not key_check:
            raise ValueError("В исходной базе нет проверки ключа шифрования")
        source_vault.decrypt(key_check)
    finally:
        source.close()

    import json

    with database.platform() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (lock_key(f"owner:{owner_id}"),))
        conn.execute(
            "INSERT INTO platform_users(telegram_id) VALUES (%s) ON CONFLICT DO NOTHING",
            (owner_id,),
        )
        if (
            conn.execute(
                "SELECT COUNT(*) AS n FROM shops WHERE owner_id=%s AND mode='live'", (owner_id,)
            ).fetchone()["n"]
            >= max_shops
        ):
            raise ValueError("Достигнут лимит магазинов пользователя")
        shop_id = conn.execute(
            "INSERT INTO shops(owner_id,name,mode,seller_id) VALUES (%s,%s,%s,%s) RETURNING id",
            (owner_id, name.strip(), mode, seller_id),
        ).fetchone()["id"]
        vault = master_vault.scoped(shop_id)
        if credentials:
            conn.execute(
                "UPDATE shops SET credentials_cipher=%s WHERE id=%s",
                (vault.encrypt(json.dumps(credentials)), shop_id),
            )
        conn.execute("SELECT set_config('shopbot.store_id',%s,true)", (str(shop_id),))
        maps = {table: {} for table in TABLES}
        for table in TABLES:
            for original in data[table]:
                row = original.copy()
                if table == "products" and "delivery_schema" not in row:
                    row["delivery_schema"] = json.dumps(legacy_schema(row["template"], row["kind"]))
                if "product_id" in row and row["product_id"] is not None:
                    row["product_id"] = maps["products"][row["product_id"]]
                if "listing_id" in row:
                    row["listing_id"] = maps["listings"][row["listing_id"]]
                if row.get("stock_id") is not None:
                    row["stock_id"] = maps["stock"][row["stock_id"]]
                for field in ("cipher", "link_cipher", "delivery_cipher"):
                    if row.get(field):
                        row[field] = vault.encrypt(source_vault.decrypt(row[field]))
                if table == "stock":
                    row["fingerprint"] = vault.fingerprint(source_vault.decrypt(original["cipher"]))
                if table == "settings" and (
                    row["key"] == "key_check" or row["key"].startswith("mock:message:")
                ):
                    row["value"] = vault.encrypt(source_vault.decrypt(row["value"]))
                if table == "outbox":
                    row["admin_id"] = owner_id
                old_id = row.pop("id", None) if table not in {"orders", "settings"} else None
                # Old installations can have several admins. Notifications now go to the owner.
                if table == "outbox":
                    statement = " ON CONFLICT(store_id,event_key,admin_id) DO NOTHING"
                else:
                    statement = ""
                columns = list(row)
                query = sql.SQL(
                    "INSERT INTO {} ({}) VALUES ({})"
                    + statement
                    + (" RETURNING id" if old_id is not None else "")
                ).format(
                    sql.Identifier(table),
                    sql.SQL(",").join(map(sql.Identifier, columns)),
                    sql.SQL(",").join(sql.Placeholder() for _ in columns),
                )
                result = conn.execute(query, list(row.values()))
                if old_id is not None:
                    inserted = result.fetchone()
                    if inserted:
                        maps[table][old_id] = inserted["id"]
        conn.execute(
            "DELETE FROM stock WHERE product_id IN (SELECT id FROM products WHERE archived=1) "
            "AND state IN ('available','removed') "
            "AND NOT EXISTS(SELECT 1 FROM orders WHERE stock_id=stock.id)"
        )
        conn.execute("UPDATE products SET link_cipher=NULL WHERE archived=1")
        conn.execute(
            "INSERT INTO user_preferences(owner_id,selected_shop_id) VALUES (%s,%s) "
            "ON CONFLICT(owner_id) DO UPDATE SET selected_shop_id=excluded.selected_shop_id",
            (owner_id, shop_id),
        )
        counts = {table: len(data[table]) for table in TABLES}
        counts["stock"] = conn.execute("SELECT COUNT(*) AS n FROM stock").fetchone()["n"]
        return shop_id, counts


async def import_command(args):
    url, key = load_database()
    master = Vault(key)
    source = Vault(os.getenv("SQLITE_INVENTORY_KEY") or key)
    credentials, seller, username = None, None, None
    if args.mode == "live":
        credentials = {
            "token": os.getenv("PLAYEROK_TOKEN", ""),
            "user_agent": os.getenv("PLAYEROK_USER_AGENT", ""),
            "proxy": os.getenv("PLAYEROK_PROXY", ""),
        }
        if not credentials["token"]:
            raise ValueError("Для импорта live заполните PLAYEROK_TOKEN в .env")
        settings = Settings(
            "",
            (args.owner_id,),
            credentials["token"],
            key,
            mode="live",
            user_agent=credentials["user_agent"],
            proxy=credentials["proxy"],
        )
        market = PlayerokMarketplace(settings)
        try:
            username = await market.check_connection()
            seller = market.seller_id
        finally:
            await market.close()
    database = await asyncio.to_thread(PostgresDatabase, url)
    try:
        await asyncio.to_thread(database.migrate)
        shop_id, counts = await asyncio.to_thread(
            import_sqlite,
            database,
            args.source,
            args.owner_id,
            username,
            args.mode,
            master,
            source,
            seller,
            credentials,
            int(os.getenv("MAX_SHOPS_PER_USER", "5")),
        )
        print(
            f"Импорт завершён. Магазин #{shop_id}.\n"
            f"Товаров: {counts['products']}; склад: {counts['stock']}; "
            f"сделок: {counts['orders']}.\n"
            "Исходная SQLite-база сохранена без изменений."
        )
    finally:
        await asyncio.to_thread(database.close)
