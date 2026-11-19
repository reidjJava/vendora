import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from .autoreplies import AUTOREPLY_SCHEMA, AutoReplyOperations
from .bonuses import BONUS_SCHEMA, BonusOperations
from .catalog import CatalogConflict, CatalogOperations
from .delivery import (
    DEFAULT_TEMPLATE,
    KINDS,
    delivery_schema,
    delivery_text,
    legacy_schema,
    preview_delivery,
    render_delivery,
    validate_delivery_payload,
    validate_schema,
    validate_template,
)
from .delivery_parts import DeliveryPartOperations
from .domain import ORDER_STATES, BuyerChat, BuyerMessage, Sale, utcnow
from .finance.cost_schema import FINANCE_COST_SCHEMA
from .finance.costs import CostOperations
from .finance.extra_deliveries import EXTRA_DELIVERY_SCHEMA, ExtraDeliveryOperations
from .finance.ledger import FinanceOperations
from .finance.profit import ProfitOperations
from .finance.profit_schema import FINANCE_PROFIT_SCHEMA
from .finance.schema import FINANCE_SCHEMA
from .finance.wallet_schema import FINANCE_WALLET_SCHEMA
from .finance.wallet_sync import WalletSyncOperations
from .management import ManagementOperations
from .monitoring import MonitoringOperations
from .republication import RepublicationOperations
from .sales_history import SalesHistoryOperations
from .security import Vault

TEAM_NOTIFICATION_PREFIXES = (
    "sale:",
    "buyer-message:",
    "order:",
    "processing-error:",
    "reply-help:",
    "reply-review:",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,
 enabled INTEGER NOT NULL DEFAULT 1, archived INTEGER NOT NULL DEFAULT 0,
 template TEXT NOT NULL, delivery_schema TEXT NOT NULL DEFAULT '{}',
 instructions TEXT NOT NULL DEFAULT '',
 republication_mode TEXT NOT NULL DEFAULT 'free',
 republication_max_cost INTEGER NOT NULL DEFAULT 0,
 link_cipher TEXT, low_stock INTEGER NOT NULL DEFAULT 2, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS listings (
 id INTEGER PRIMARY KEY, item_id TEXT NOT NULL UNIQUE,
 product_id INTEGER NOT NULL REFERENCES products(id), name TEXT NOT NULL,
 enabled INTEGER NOT NULL DEFAULT 1, bound_at TEXT NOT NULL,
 bump_enabled INTEGER NOT NULL DEFAULT 0, bump_minutes INTEGER NOT NULL DEFAULT 240,
 bump_max_cost INTEGER NOT NULL DEFAULT 0,
 bump_mode TEXT NOT NULL DEFAULT 'interval',
 bump_position_threshold INTEGER NOT NULL DEFAULT 5,
 bump_renewal_tariff_id TEXT NOT NULL DEFAULT '',
 next_bump_at TEXT NOT NULL, last_bump_result TEXT NOT NULL DEFAULT 'Ещё не запускалось'
);
CREATE TABLE IF NOT EXISTS stock (
 id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL REFERENCES products(id),
 cipher TEXT NOT NULL, fingerprint TEXT NOT NULL UNIQUE,
 state TEXT NOT NULL DEFAULT 'available', created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS stock_available ON stock(product_id, state, id);
CREATE TABLE IF NOT EXISTS orders (
 id TEXT PRIMARY KEY, item_id TEXT NOT NULL, product_id INTEGER REFERENCES products(id),
 chat_id TEXT NOT NULL, buyer TEXT NOT NULL, amount REAL NOT NULL,
 market_status TEXT NOT NULL, item_name TEXT NOT NULL DEFAULT '',
 state TEXT NOT NULL DEFAULT 'received',
 history_imported INTEGER NOT NULL DEFAULT 0 CHECK(history_imported IN (0,1)),
 stock_id INTEGER UNIQUE REFERENCES stock(id), delivery_cipher TEXT,
 delivery_checkpoint TEXT, delivery_message_id TEXT, delivery_attempted_at TEXT,
 reason TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS orders_pending ON orders(state);
CREATE TABLE IF NOT EXISTS outbox (
 id INTEGER PRIMARY KEY, event_key TEXT NOT NULL, admin_id INTEGER NOT NULL,
 text TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
 next_attempt_at TEXT NOT NULL, sent INTEGER NOT NULL DEFAULT 0,
 UNIQUE(event_key, admin_id)
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS promotions (
 id INTEGER PRIMARY KEY, listing_id INTEGER NOT NULL REFERENCES listings(id),
 purpose TEXT NOT NULL DEFAULT 'bump' CHECK(purpose IN ('bump','republication')),
 cost INTEGER NOT NULL, state TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit (
 id INTEGER PRIMARY KEY, actor INTEGER NOT NULL, action TEXT NOT NULL,
 reference TEXT NOT NULL, created_at TEXT NOT NULL
);
"""


SCHEMA += BONUS_SCHEMA
SCHEMA += AUTOREPLY_SCHEMA
SCHEMA += FINANCE_SCHEMA
SCHEMA += FINANCE_COST_SCHEMA
SCHEMA += FINANCE_WALLET_SCHEMA
SCHEMA += FINANCE_PROFIT_SCHEMA
SCHEMA += EXTRA_DELIVERY_SCHEMA


class Store(
    MonitoringOperations,
    DeliveryPartOperations,
    CatalogOperations,
    ManagementOperations,
    RepublicationOperations,
    BonusOperations,
    AutoReplyOperations,
    FinanceOperations,
    CostOperations,
    ExtraDeliveryOperations,
    WalletSyncOperations,
    ProfitOperations,
    SalesHistoryOperations,
):
    """Short synchronous transactions, no network I/O while holding a database lock."""

    def __init__(self, path: Path, vault: Vault, admins: tuple[int, ...]):
        path.parent.mkdir(parents=True, exist_ok=True)
        # SQLite is retained for migration source files and fast unit tests.
        self.db = sqlite3.connect(path, isolation_level=None, timeout=10, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute("PRAGMA synchronous = FULL")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version > 4:
            raise ValueError("База создана более новой версией приложения")
        self.db.executescript(SCHEMA)
        if "purpose" not in {
            row["name"] for row in self.db.execute("PRAGMA table_info(promotions)")
        }:
            self.db.execute(
                "ALTER TABLE promotions ADD COLUMN purpose TEXT NOT NULL DEFAULT 'bump' "
                "CHECK(purpose IN ('bump','republication'))"
            )
            for row in self.db.execute(
                "SELECT key,value FROM settings WHERE key LIKE 'republication:%'"
            ).fetchall():
                try:
                    checkpoint = json.loads(row["value"])
                    listing_id = int(row["key"].split(":", 1)[1])
                    promotion_id = checkpoint.get("promotion_id")
                except (ValueError, TypeError, AttributeError):
                    continue
                self.db.execute(
                    "UPDATE promotions SET purpose='republication' WHERE id=? AND listing_id=?",
                    (promotion_id, listing_id),
                )
        if "history_imported" not in {
            row["name"] for row in self.db.execute("PRAGMA table_info(orders)")
        }:
            self.db.execute(
                "ALTER TABLE orders ADD COLUMN history_imported INTEGER NOT NULL DEFAULT 0"
            )
        if "listing_item_id" not in {
            row["name"] for row in self.db.execute("PRAGMA table_info(finance_wallet_events)")
        }:
            self.db.execute("ALTER TABLE finance_wallet_events ADD COLUMN listing_item_id TEXT")
        match_columns = {
            row["name"] for row in self.db.execute("PRAGMA table_info(finance_wallet_matches)")
        }
        for name in ("deal_status", "deal_confirmed_at"):
            if name not in match_columns:
                self.db.execute(f"ALTER TABLE finance_wallet_matches ADD COLUMN {name} TEXT")
        if "review_checks" not in {
            row["name"] for row in self.db.execute("PRAGMA table_info(reply_history)")
        }:
            self.db.execute(
                "ALTER TABLE reply_history ADD COLUMN review_checks INTEGER NOT NULL DEFAULT 0"
            )
        listing_columns = {row["name"] for row in self.db.execute("PRAGMA table_info(listings)")}
        for name, definition in (
            ("bump_mode", "TEXT NOT NULL DEFAULT 'interval'"),
            ("bump_position_threshold", "INTEGER NOT NULL DEFAULT 5"),
            ("bump_renewal_tariff_id", "TEXT NOT NULL DEFAULT ''"),
        ):
            if name not in listing_columns:
                self.db.execute(f"ALTER TABLE listings ADD COLUMN {name} {definition}")
        product_columns = {row["name"] for row in self.db.execute("PRAGMA table_info(products)")}
        for name, definition in (
            ("republication_mode", "TEXT NOT NULL DEFAULT 'free'"),
            ("republication_max_cost", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if name not in product_columns:
                self.db.execute(f"ALTER TABLE products ADD COLUMN {name} {definition}")
        if "delivery_schema" not in {
            row["name"] for row in self.db.execute("PRAGMA table_info(products)")
        }:
            self.db.execute(
                "ALTER TABLE products ADD COLUMN delivery_schema TEXT NOT NULL DEFAULT '{}'"
            )
        if version < 2:
            for product in self.db.execute(
                "SELECT id,kind,template FROM products WHERE delivery_schema='{}'"
            ).fetchall():
                schema = legacy_schema(product["template"], product["kind"])
                if schema:
                    self.db.execute(
                        "UPDATE products SET delivery_schema=? WHERE id=?",
                        (json.dumps(schema), product["id"]),
                    )
        self.vault, self.admins = vault, admins
        # Fail immediately if the encryption key no longer matches the database.
        check = self.db.execute("SELECT value FROM settings WHERE key='key_check'").fetchone()
        if check:
            vault.decrypt(check[0])
        else:
            self.setting("key_check", vault.encrypt("playerok-shop"))
        if version < 3:
            self.cleanup_archived_inventory()
        order_columns = {row["name"] for row in self.db.execute("PRAGMA table_info(orders)")}
        if "item_name" not in order_columns:
            self.db.execute("ALTER TABLE orders ADD COLUMN item_name TEXT NOT NULL DEFAULT ''")
        for column in ("delivery_checkpoint", "delivery_message_id", "delivery_attempted_at"):
            if column not in order_columns:
                self.db.execute(f"ALTER TABLE orders ADD COLUMN {column} TEXT")
        self.db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS order_delivery_message "
            "ON orders(chat_id,delivery_message_id) WHERE delivery_message_id IS NOT NULL"
        )
        self.db.execute("PRAGMA user_version = 4")

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        else:
            self.db.execute("COMMIT")

    def one(self, sql: str, args=()) -> dict | None:
        row = self.db.execute(sql, args).fetchone()
        return dict(row) if row else None

    def all(self, sql: str, args=()) -> list[dict]:
        return [dict(row) for row in self.db.execute(sql, args).fetchall()]

    def setting(self, key: str, value: str | None = None) -> str | None:
        if value is not None:
            self.db.execute(
                "INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) "
                "DO UPDATE SET value=excluded.value",
                (key, value),
            )
        row = self.one("SELECT value FROM settings WHERE key=?", (key,))
        return row["value"] if row else None

    def audit(self, actor: int, action: str, reference: str):
        self.db.execute(
            "INSERT INTO audit(actor,action,reference,created_at) VALUES (?,?,?,?)",
            (actor, action, reference, utcnow()),
        )

    def notify(self, key: str, text: str):
        if getattr(self, "shop_label", None):
            text = f"{self.shop_label}\n{text}"
        for admin in self.notification_recipients(key):
            self.db.execute(
                "INSERT OR IGNORE INTO outbox(event_key,admin_id,text,next_attempt_at) "
                "VALUES (?,?,?,?)",
                (key, admin, text, utcnow()),
            )

    def notification_recipients(self, key: str) -> tuple[int, ...]:
        return self.admins

    def prepare_notification(self, row: dict) -> bool:
        # Revalidate after waiting for a Telegram slot, using the current queue row.
        with self.transaction():
            current = self.one(
                "SELECT id,event_key,admin_id FROM outbox WHERE id=? AND admin_id=? AND sent=0",
                (row["id"], row["admin_id"]),
            )
            if current is None:
                return False
            if current["admin_id"] not in self.notification_recipients(current["event_key"]):
                self.db.execute("DELETE FROM outbox WHERE id=? AND sent=0", (current["id"],))
                return False
            return True

    def buyer_messages_since(self) -> str:
        with self.transaction():
            started_at = self.setting("buyer_messages:started_at")
            if started_at is None:
                started_at = utcnow()
                self.setting("buyer_messages:started_at", started_at)
            return started_at

    def buyer_message_checkpoint(self, chat_id: str) -> dict | None:
        raw = self.setting(f"buyer_messages:chat:{chat_id}")
        return json.loads(raw) if raw else None

    def buyer_message_checkpoint_values(self, chat_ids):
        """Batch raw checkpoints; each chat validates its own value independently."""
        ids = list(dict.fromkeys(chat_ids))
        result = {}
        for offset in range(0, len(ids), 500):
            batch = ids[offset : offset + 500]
            prefix = "buyer_messages:chat:"
            placeholders = ",".join("?" for _ in batch)
            for row in self.all(
                f"SELECT key,value FROM settings WHERE key IN ({placeholders})",
                [prefix + target for target in batch],
            ):
                result[row["key"][len(prefix) :]] = row["value"]
        return result

    def record_buyer_messages(self, chat: BuyerChat, messages: list[BuyerMessage], since: str):
        # The queue and checkpoint commit together, so a crash cannot skip a notification.
        with self.transaction():
            for message in messages:
                if message.chat_id != chat.id:
                    raise ValueError("Сообщение относится к другому чату")
                titles = {
                    "message": "💬 Новое сообщение покупателя",
                    "problem": "⚠️ Открыт спор по сделке",
                    "refund": "↩️ Выполнен возврат покупателю",
                }
                if message.kind not in titles:
                    raise ValueError("Неизвестный вид уведомления покупателя")
                self.notify(
                    f"buyer-message:{chat.id}:{message.id}",
                    f"{titles[message.kind]}\n{message.buyer[:80]}\n\n"
                    f"{message.text[:1500]}\n\n"
                    f"Чат: https://playerok.com/chats/{quote(chat.id, safe='')}",
                )
            # Keep an inclusive time boundary: distinct messages may share a timestamp.
            # Use the list snapshot, not a later message fetched during pagination.
            boundary = max(
                datetime.fromisoformat(since), datetime.fromisoformat(chat.last_message_at)
            )
            self.setting(
                f"buyer_messages:chat:{chat.id}",
                json.dumps(
                    {"last_message_id": chat.last_message_id, "since": boundary.isoformat()}
                ),
            )

    def create_product(self, name: str, kind: str, actor: int = 0) -> int:
        if not 1 <= len(name.strip()) <= 100 or kind not in KINDS:
            raise ValueError("Название: 1–100 символов; выберите поддерживаемый тип товара")
        with self.transaction():
            cur = self.db.execute(
                "INSERT INTO products(name,kind,template,created_at) VALUES (?,?,?,?)",
                (name.strip(), kind, DEFAULT_TEMPLATE, utcnow()),
            )
            self.audit(actor, "product.create", str(cur.lastrowid))
        return cur.lastrowid

    def product(self, product_id: int) -> dict:
        product = self.one("SELECT * FROM products WHERE id=?", (product_id,))
        if not product or product["archived"]:
            raise ValueError("Товар удалён или не существует")
        return product

    def products(self) -> list[dict]:
        return self.all("SELECT * FROM products WHERE archived=0 ORDER BY id")

    def change_product(self, product_id: int, field: str, value, actor: int = 0):
        if field not in {"enabled", "template", "instructions", "link_cipher", "low_stock", "name"}:
            raise ValueError("Неподдерживаемое поле")
        with self.transaction():
            self.product(product_id)
            self.db.execute(f"UPDATE products SET {field}=? WHERE id=?", (value, product_id))
            self.audit(actor, f"product.{field}", str(product_id))

    def save_delivery_text(self, product_id: int, text: str, actor: int):
        with self.transaction():
            product = self.product(product_id)
            text = delivery_text({**product, "template": text})
            validate_template(text, product["kind"], delivery_schema(product))
            self.db.execute("UPDATE products SET template=? WHERE id=?", (text, product_id))
            # Retain legacy instructions for imports; the new text is self-contained.
            self.audit(actor, "product.template", str(product_id))

    def delivery_preview(self, product_id: int) -> dict:
        product = self.product(product_id)
        payload = None
        if KINDS[product["kind"]].unique_stock:
            stock = self.one(
                "SELECT cipher FROM stock WHERE product_id=? AND state='available' "
                "ORDER BY id LIMIT 1",
                (product_id,),
            )
            if stock:
                payload = self.vault.decrypt(stock["cipher"])
        elif product["link_cipher"]:
            payload = self.vault.decrypt(product["link_cipher"])
        return {"text": preview_delivery(product, payload), "real": payload is not None}

    def configure_delivery_schema(self, product_id: int, schema: dict, actor: int):
        schema = validate_schema(schema)
        with self.transaction():
            product = self.product(product_id)
            if delivery_schema(product) == schema:
                return
            validate_template(product["template"], product["kind"], schema)
            if product["kind"] == "account" and self.stock_count(product_id):
                raise ValueError(
                    "Сначала выдайте или удалите свободные единицы склада. "
                    "Изменение порядка полей может перепутать данные существующих аккаунтов."
                )
            if product["kind"] == "link" and product["link_cipher"]:
                raise ValueError("Сначала очистите ссылку: отправьте «-» в «Ссылка скачивания»")
            self.db.execute(
                "UPDATE products SET delivery_schema=? WHERE id=?",
                (json.dumps(schema, ensure_ascii=False), product_id),
            )
            self.audit(actor, "product.delivery_schema", str(product_id))

    def archive_product(self, product_id: int, actor: int):
        with self.transaction():
            self.product(product_id)
            self.db.execute(
                "UPDATE products SET archived=1,enabled=0,link_cipher=NULL WHERE id=?",
                (product_id,),
            )
            self.db.execute(
                "UPDATE listings SET enabled=0,bump_enabled=0 WHERE product_id=?", (product_id,)
            )
            deleted = self.db.execute(
                "DELETE FROM stock WHERE product_id=? AND state IN ('available','removed') "
                "AND NOT EXISTS(SELECT 1 FROM orders WHERE stock_id=stock.id)",
                (product_id,),
            ).rowcount
            self.audit(actor, "product.archive", str(product_id))
            self.audit(actor, "stock.purge", f"{product_id}:{deleted}")
            return deleted

    def cleanup_archived_inventory(self) -> int:
        with self.transaction():
            deleted = self.db.execute(
                "DELETE FROM stock WHERE product_id IN (SELECT id FROM products WHERE archived=1) "
                "AND state IN ('available','removed') "
                "AND NOT EXISTS(SELECT 1 FROM orders WHERE stock_id=stock.id)"
            ).rowcount
            self.db.execute("UPDATE products SET link_cipher=NULL WHERE archived=1")
            return deleted

    def bind(self, product_id: int, item_id: str, name: str, actor: int):
        with self.transaction():
            self.product(product_id)
            existing = self.one("SELECT * FROM listings WHERE item_id=?", (item_id,))
            if existing:
                if existing["product_id"] != product_id:
                    raise ValueError("Этот лот уже привязан к другому товару (включая архив)")
                self.db.execute("UPDATE listings SET enabled=1 WHERE id=?", (existing["id"],))
            else:
                self.db.execute(
                    "INSERT INTO listings(item_id,product_id,name,bound_at,next_bump_at) "
                    "VALUES (?,?,?,?,?)",
                    (item_id, product_id, name, utcnow(), utcnow()),
                )
            self.audit(actor, "listing.bind", item_id)

    def listings(self, product_id: int) -> list[dict]:
        return self.all("SELECT * FROM listings WHERE product_id=? ORDER BY id", (product_id,))

    def listing(self, listing_id: int) -> dict:
        listing = self.one("SELECT * FROM listings WHERE id=?", (listing_id,))
        if not listing:
            raise ValueError("Лот не найден")
        self.product(listing["product_id"])
        return listing

    def change_listing(
        self,
        listing_id: int,
        enabled: bool | None = None,
        bump_minutes: int | None = None,
        actor: int = 0,
    ):
        with self.transaction():
            self.listing(listing_id)
            if enabled is not None:
                self.db.execute(
                    "UPDATE listings SET enabled=?,bump_enabled=0 WHERE id=?",
                    (int(enabled), listing_id),
                )
            if bump_minutes is not None:
                if bump_minutes != 0 and not 30 <= bump_minutes <= 10080:
                    raise ValueError("Интервал: 30–10080 минут; 0 отключает поднятие")
                self.db.execute(
                    "UPDATE listings SET bump_enabled=?,bump_minutes=?,next_bump_at=? WHERE id=?",
                    (int(bump_minutes > 0), max(30, bump_minutes), utcnow(), listing_id),
                )
            self.audit(actor, "listing.configure", str(listing_id))

    def stock_count(self, product_id: int) -> int:
        return self.one(
            "SELECT COUNT(*) AS n FROM stock WHERE product_id=? AND state='available'",
            (product_id,),
        )["n"]

    def add_stock(self, product_id: int, values: list[str], actor: int) -> tuple[int, int]:
        result = self.import_stock(product_id, values, actor)
        return (result["added"] + result["restored"], result["duplicates"])

    def import_stock(
        self, product_id: int, values: list[str], actor: int, *, transfer_free: bool = False
    ) -> dict:
        """Import new stock and optionally move order-free units from another product.

        Diagnostics contain only row numbers and source metadata, never credentials.
        Bonus inventory is independent and is not consulted for regular stock dedup.
        """
        product = self.product(product_id)
        kind = KINDS[product["kind"]]
        if not kind.unique_stock:
            raise ValueError("Для программы настройте ссылку в карточке")
        if type(transfer_free) is not bool:
            raise ValueError("Неверный параметр переноса свободных единиц")
        if not 1 <= len(values) <= 1000:
            raise ValueError("Один импорт: 1–1000 строк")
        values = [kind.validate(v) for v in values]
        for value in values:
            validate_delivery_payload(product, value)
        result = dict.fromkeys(
            (
                "added",
                "restored",
                "transferred",
                "duplicates",
                "already_available",
                "other_product",
                "unavailable",
                "linked_to_order",
                "blocked_state",
            ),
            0,
        )
        result["diagnostics"] = []
        with self.transaction():
            for line, value in enumerate(values, 1):
                fingerprint = self.vault.fingerprint(value)
                existing = self.one(
                    "SELECT s.id,s.product_id,s.state,p.name AS source_product_name, "
                    "o.id AS linked_order_id,o.state AS linked_order_state,"
                    "o.market_status AS linked_order_market_status,"
                    "o.delivery_message_id AS linked_order_message_id,"
                    "o.delivery_attempted_at AS linked_order_delivery_attempted_at "
                    "FROM stock s JOIN products p ON p.id=s.product_id "
                    "LEFT JOIN orders o ON o.stock_id=s.id WHERE s.fingerprint=?",
                    (fingerprint,),
                )
                if existing is None:
                    self.db.execute(
                        "INSERT INTO stock(product_id,cipher,fingerprint,created_at) "
                        "VALUES (?,?,?,?)",
                        (product_id, self.vault.encrypt(value), fingerprint, utcnow()),
                    )
                    result["added"] += 1
                    continue
                has_order = existing["linked_order_id"] is not None
                reusable = existing["state"] in {"available", "removed"} and not has_order
                same_product = existing["product_id"] == product_id
                restore = same_product and existing["state"] == "removed" and reusable
                transfer = not same_product and reusable and transfer_free
                if restore or transfer:
                    cur = self.db.execute(
                        "UPDATE stock SET product_id=?,cipher=?,state='available' "
                        "WHERE id=? AND state IN ('available','removed') "
                        "AND NOT EXISTS(SELECT 1 FROM orders WHERE stock_id=stock.id)",
                        (product_id, self.vault.encrypt(value), existing["id"]),
                    )
                    if cur.rowcount == 1:
                        action = "stock.restore" if restore else "stock.transfer"
                        self.audit(
                            actor,
                            action,
                            f"{existing['id']}:{existing['product_id']}->{product_id}",
                        )
                        result["restored" if restore else "transferred"] += 1
                        continue
                result["duplicates"] += 1
                reason = (
                    "unavailable"
                    if not reusable
                    else "already_available"
                    if same_product
                    else "other_product"
                )
                result[reason] += 1
                if reason == "unavailable":
                    result["linked_to_order" if has_order else "blocked_state"] += 1
                result["diagnostics"].append(
                    {
                        "line": line,
                        "source_product_id": existing["product_id"],
                        "source_product_name": existing["source_product_name"],
                        "state": existing["state"],
                        "has_order": has_order,
                        "order_id": existing["linked_order_id"],
                        "order_state": existing["linked_order_state"],
                        "order_market_status": existing["linked_order_market_status"],
                        "delivery_attempted": bool(existing["linked_order_delivery_attempted_at"]),
                        "has_message_receipt": bool(existing["linked_order_message_id"]),
                        "reason": reason,
                        "can_transfer": not same_product and reusable,
                    }
                )
            self.audit(actor, "stock.import", str(product_id))
        return result

    def remove_stock(self, product_id: int, stock_id: int, actor: int):
        self.product(product_id)
        with self.transaction():
            cur = self.db.execute(
                "UPDATE stock SET state='removed' WHERE id=? AND product_id=? "
                "AND state='available'",
                (stock_id, product_id),
            )
            if cur.rowcount != 1:
                raise ValueError("Можно удалить только свободную единицу этого товара")
            self.audit(actor, "stock.remove", str(stock_id))

    def clear_stock(self, product_id: int, actor: int, *, revision: str | None = None) -> int:
        with self.transaction():
            product = self.product(product_id)
            if not KINDS[product["kind"]].unique_stock:
                raise ValueError("Для программы очистите ссылку в карточке товара")
            if (
                revision is not None
                and revision != self._catalog_stock_state(product_id)["revision"]
            ):
                raise CatalogConflict("Склад изменился. Обновите страницу и повторите очистку.")
            deleted = self.db.execute(
                "DELETE FROM stock WHERE product_id=? AND state IN ('available','removed') "
                "AND NOT EXISTS(SELECT 1 FROM orders WHERE stock_id=stock.id)",
                (product_id,),
            ).rowcount
            self.audit(actor, "stock.clear", f"{product_id}:{deleted}")
            return deleted

    def sync_market_statuses(self, sales):
        """Update known orders in bounded batches, without touching fulfillment state."""
        statuses = {sale.id: sale.status for sale in sales if sale.seller_owned}
        items = list(statuses.items())
        now = utcnow()
        with self.transaction():
            for offset in range(0, len(items), 250):
                batch = items[offset : offset + 250]
                values = ",".join("(?,?)" for _ in batch)
                self.db.execute(
                    "UPDATE orders SET market_status=changes.column2,updated_at=? "
                    f"FROM (VALUES {values}) AS changes WHERE orders.id=changes.column1 "
                    "AND orders.market_status<>changes.column2",
                    (now, *(value for item in batch for value in item)),
                )

    def observe(self, sale: Sale):
        with self.transaction():
            is_new = self.one("SELECT id FROM orders WHERE id=?", (sale.id,)) is None
            item_name = sale.item_name.strip()
            if not item_name:
                listing = self.one(
                    "SELECT l.name AS listing_name,p.name AS product_name FROM listings l "
                    "JOIN products p ON p.id=l.product_id WHERE l.item_id=?",
                    (sale.item_id,),
                )
                if listing:
                    item_name = listing["listing_name"].strip() or listing["product_name"].strip()
            self.db.execute(
                "INSERT INTO orders(id,item_id,chat_id,buyer,amount,market_status,item_name,"
                "created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "market_status=excluded.market_status,updated_at=excluded.updated_at,"
                "item_name=CASE WHEN orders.item_name='' "
                "THEN excluded.item_name ELSE orders.item_name END",
                (
                    sale.id,
                    sale.item_id,
                    sale.chat_id,
                    sale.buyer,
                    sale.amount,
                    sale.status,
                    item_name,
                    sale.created_at,
                    utcnow(),
                ),
            )
            if is_new:
                item_name = item_name or "Название недоступно"
                self.notify(
                    f"sale:{sale.id}",
                    f"🛒 Оплаченная покупка\n{sale.buyer}: {sale.amount:g} ₽\n"
                    f"Лот: {item_name}\nСделка: {sale.id}",
                )

    def order(self, deal_id: str) -> dict | None:
        return self.one("SELECT * FROM orders WHERE id=?", (deal_id,))

    def order_name(self, deal_id: str) -> str:
        order = self.one(
            "SELECT o.item_name,l.name AS listing_name,p.name AS product_name FROM orders o "
            "LEFT JOIN listings l ON l.item_id=o.item_id "
            "LEFT JOIN products p ON p.id=COALESCE(o.product_id,l.product_id) WHERE o.id=?",
            (deal_id,),
        )
        if order:
            for field in ("item_name", "listing_name", "product_name"):
                if order[field] and order[field].strip():
                    return order[field].strip()
        return "Название товара недоступно"

    def state(self, deal_id: str, state: str, reason: str = ""):
        with self.transaction():
            previous = self.order(deal_id)
            self.db.execute(
                "UPDATE orders SET state=?,reason=?,updated_at=? WHERE id=?",
                (state, reason, utcnow(), deal_id),
            )
            if state in {"waiting_stock", "unmapped", "uncertain", "held", "paused", "delivered"}:
                self.notify(
                    f"order:{deal_id}:{state}",
                    f"📦 Сделка: {self.order_name(deal_id)}\n"
                    f"Статус: {ORDER_STATES[state]}\n{reason}",
                )
            if (
                state == "delivered"
                and previous
                and previous["state"] != "delivered"
                and previous["delivery_message_id"]
                and previous["delivery_cipher"]
            ):
                self._reply_event(
                    dict(
                        key="delivered:" + deal_id,
                        kind="delivered",
                        chat_id=previous["chat_id"],
                        created_at=utcnow(),
                        buyer_name=previous["buyer"],
                        buyer_id="",
                        order_id=deal_id,
                        item_id=previous["item_id"],
                        product_name=previous["item_name"],
                        deal_status="SENT",
                    )
                )

    def reserve(self, sale: Sale) -> dict:
        """Allocate stock and persist the exact delivery before sending anything."""
        with self.transaction():
            order = self.order(sale.id)
            if order["history_imported"]:
                return order
            if order["delivery_cipher"]:
                return order
            listing = self.one("SELECT * FROM listings WHERE item_id=?", (sale.item_id,))
            if not listing:
                self._set_wait(sale.id, "unmapped", "Привяжите лот к товару")
                return self.order(sale.id)
            product = self.one("SELECT * FROM products WHERE id=?", (listing["product_id"],))
            self.db.execute("UPDATE orders SET product_id=? WHERE id=?", (product["id"], sale.id))
            if not listing["enabled"] or not product["enabled"] or product["archived"]:
                self._set_wait(sale.id, "paused", "Автовыдача товара или лота отключена")
                return self.order(sale.id)
            if not sale.created_at or datetime.fromisoformat(
                sale.created_at
            ) < datetime.fromisoformat(listing["bound_at"]):
                self._set_wait(
                    sale.id, "held", "Покупка сделана до привязки лота; проверьте вручную"
                )
                return self.order(sale.id)
            if self.setting("fulfillment_paused") == "1":
                self._set_wait(sale.id, "paused", "Глобальная пауза автовыдачи")
                return self.order(sale.id)
            kind = KINDS[product["kind"]]
            stock_id = None
            if kind.unique_stock:
                stock = self.one(
                    "SELECT * FROM stock WHERE product_id=? AND state='available' "
                    "ORDER BY id LIMIT 1",
                    (product["id"],),
                )
                if not stock:
                    self._set_wait(sale.id, "waiting_stock", "Склад пуст; добавьте аккаунты")
                    return self.order(sale.id)
                stock_id, payload = stock["id"], self.vault.decrypt(stock["cipher"])
            else:
                if not product["link_cipher"]:
                    self._set_wait(sale.id, "waiting_stock", "Укажите ссылку для скачивания")
                    return self.order(sale.id)
                payload = self.vault.decrypt(product["link_cipher"])
            text = render_delivery(product, payload, sale.buyer, sale.id)
            if stock_id:
                self.db.execute("UPDATE stock SET state='reserved' WHERE id=?", (stock_id,))
            self.db.execute(
                "UPDATE orders SET stock_id=?,delivery_cipher=?,state='queued',"
                "reason='',updated_at=? WHERE id=?",
                (stock_id, self.vault.encrypt(text), utcnow(), sale.id),
            )
            if kind.unique_stock and self.stock_count(product["id"]) <= product["low_stock"]:
                self.notify(
                    f"low:{sale.id}",
                    f"⚠️ Мало товара: {product['name']}\n"
                    f"Осталось: {self.stock_count(product['id'])}",
                )
            return self.order(sale.id)

    def _set_wait(self, deal_id: str, state: str, reason: str):
        self.db.execute(
            "UPDATE orders SET state=?,reason=?,updated_at=? WHERE id=?",
            (state, reason, utcnow(), deal_id),
        )
        self.notify(
            f"order:{deal_id}:{state}",
            f"⚠️ Сделка: {self.order_name(deal_id)}\n"
            f"Статус: {ORDER_STATES.get(state, 'Неизвестно')}\n{reason}",
        )

    def delivery_allowed(self, order: dict) -> bool:
        row = self.one(
            "SELECT l.enabled AS lot_enabled,p.enabled,p.archived FROM listings l "
            "JOIN products p ON p.id=l.product_id WHERE l.item_id=?",
            (order["item_id"],),
        )
        return bool(
            row
            and row["lot_enabled"]
            and row["enabled"]
            and not row["archived"]
            and self.setting("fulfillment_paused") != "1"
        )

    def _unresolved_chat_delivery(self, order: dict) -> dict | None:
        # Display states may change after a dispute, pause or refund. A durable
        # checkpoint without a receipt still makes later history matches unsafe.
        return self.one(
            "SELECT id FROM orders WHERE chat_id=? AND id<>? "
            "AND delivery_message_id IS NULL AND (state IN ('sending','uncertain') "
            "OR (delivery_checkpoint IS NOT NULL AND state NOT IN ('sent','delivered'))) LIMIT 1",
            (order["chat_id"], order["id"]),
        )

    def prepare_delivery_send(self, deal_id: str, previous_messages: list[str]) -> bool:
        """Persist the reconciliation baseline before making the network request."""
        with self.transaction():
            order = self.order(deal_id)
            if not order or not order["delivery_cipher"]:
                raise ValueError("У сделки нет сохранённой выдачи")
            if order["state"] in {"sending", "uncertain", "sent", "delivered", "cancelled"}:
                return False
            if self._unresolved_chat_delivery(order):
                self._set_wait(
                    deal_id,
                    "paused",
                    "В этом чате есть выдача с неизвестным результатом. Проверьте её.",
                )
                return False
            checkpoint = order["delivery_checkpoint"]
            if checkpoint is None:
                checkpoint = json.dumps(previous_messages)
            attempted_at = utcnow()
            self.db.execute(
                "UPDATE orders SET delivery_checkpoint=?,state='sending',reason='',"
                "delivery_attempted_at=?,updated_at=? "
                "WHERE id=?",
                (checkpoint, attempted_at, attempted_at, deal_id),
            )
            return True

    def commit_delivery(self, deal_id: str, message_id: str | None = None):
        with self.transaction():
            order = self.order(deal_id)
            if message_id:
                if self.one(
                    "SELECT id FROM orders WHERE chat_id=? AND delivery_message_id=? AND id<>?",
                    (order["chat_id"], message_id, deal_id),
                ):
                    raise ValueError("Это сообщение уже связано с другой сделкой; проверьте чат")
                self.db.execute(
                    "UPDATE orders SET delivery_message_id=? WHERE id=?", (message_id, deal_id)
                )
            if order["stock_id"]:
                self.db.execute("UPDATE stock SET state='sold' WHERE id=?", (order["stock_id"],))
            self.db.execute(
                "UPDATE orders SET state='sent',reason='',updated_at=? WHERE id=?",
                (utcnow(), deal_id),
            )
            # Freeze the actual fulfillment cost before the send transaction commits.
            # A retry after an uncertain network send will not create a second snapshot.
            self._finance_capture_sale_cost_locked(deal_id, "main")

    def recover(self):
        for order in self.all("SELECT id FROM orders WHERE state='sending'"):
            self.state(order["id"], "uncertain", "Процесс прерван во время отправки; проверяем чат")
        self.db.execute("UPDATE promotions SET state='uncertain' WHERE state='reserved'")
        self.bonus_recover()

    def pending(self) -> list[dict]:
        return self.all(
            "SELECT * FROM orders WHERE state NOT IN ('delivered','held','cancelled') "
            "OR (state='held' AND delivery_message_id IS NOT NULL) "
            "ORDER BY created_at"
        )

    def check_chat_change(self, target: str):
        if self.one(
            "SELECT id FROM orders WHERE chat_id=? AND delivery_cipher IS NOT NULL "
            "AND state NOT IN ('delivered','cancelled') LIMIT 1",
            (target,),
        ):
            raise ValueError(
                "В чате есть незавершённая выдача. Сначала проверьте её результат в сделках, "
                "чтобы не нарушить защиту от повторной отправки."
            )

    def bump_result(self, listing: dict, result: str):
        # Position mode polls periodically, independently of its payment cooldown.
        wait_minutes = 10 if listing.get("bump_mode") == "position" else listing["bump_minutes"]
        next_at = (datetime.now(UTC) + timedelta(minutes=wait_minutes)).isoformat()
        self.db.execute(
            "UPDATE listings SET next_bump_at=?,last_bump_result=? WHERE id=?",
            (next_at, result, listing["id"]),
        )

    def last_successful_promotion_at(self, listing_id: int) -> str | None:
        row = self.one(
            "SELECT created_at FROM promotions WHERE listing_id=? AND state='succeeded' "
            "ORDER BY id DESC LIMIT 1",
            (listing_id,),
        )
        return row["created_at"] if row else None

    def due_bumps(self) -> list[dict]:
        return self.all(
            "SELECT l.* FROM listings l JOIN products p ON p.id=l.product_id "
            "WHERE l.enabled=1 AND l.bump_enabled=1 AND p.enabled=1 AND p.archived=0 "
            "AND l.next_bump_at<=?",
            (utcnow(),),
        )

    def due_notifications(self) -> list[dict]:
        with self.transaction():
            # Drop connection alerts queued by earlier versions before delivering purchases.
            self.db.execute(
                "DELETE FROM outbox WHERE sent=0 AND "
                "(event_key LIKE 'worker:%' OR event_key LIKE 'worker-recovered:%')"
            )
            return self.all(
                "SELECT * FROM outbox WHERE sent=0 AND next_attempt_at<=? LIMIT 30", (utcnow(),)
            )

    def set_bump_cost(self, listing_id: int, cents: int, actor: int):
        self.listing(listing_id)
        if not 0 <= cents <= 100000:
            raise ValueError("Лимит поднятия: 0–1000 ₽")
        self.db.execute("UPDATE listings SET bump_max_cost=? WHERE id=?", (cents, listing_id))
        self.audit(actor, "listing.cost_limit", str(listing_id))

    def claim_promotion(
        self,
        listing_id: int,
        cost: int,
        *,
        position_tariff: str | None = None,
        position_threshold: int | None = None,
    ) -> int:
        with self.transaction():
            listing = self.listing(listing_id)
            product = self.product(listing["product_id"])
            if not listing["enabled"] or not product["enabled"]:
                raise ValueError("Лот или товар приостановлен")
            if position_tariff is not None:
                if (
                    not listing["bump_enabled"]
                    or listing["bump_mode"] != "position"
                    or listing["bump_renewal_tariff_id"] != position_tariff
                    or listing["bump_position_threshold"] != position_threshold
                ):
                    raise ValueError("Настройки позиционного поднятия изменились")
                recent_paid = self.last_successful_promotion_at(listing_id)
                if (
                    recent_paid
                    and (datetime.now(UTC) - datetime.fromisoformat(recent_paid)).total_seconds()
                    < listing["bump_minutes"] * 60
                ):
                    raise ValueError("Не прошёл минимальный интервал после поднятия")
            if cost < 0 or cost > listing["bump_max_cost"]:
                raise ValueError("Стоимость выше лимита лота")
            promotion_id = self._reserve_promotion(listing_id, cost)
            recent = self.one(
                "SELECT created_at FROM promotions WHERE listing_id=? AND state='succeeded' "
                "ORDER BY id DESC LIMIT 1",
                (listing_id,),
            )
            if recent:
                age = (
                    datetime.now(UTC) - datetime.fromisoformat(recent["created_at"])
                ).total_seconds()
                if age < 60:
                    raise ValueError("Лот уже поднят; повтор возможен через минуту")
            return promotion_id

    def _reserve_promotion(self, listing_id: int, cost: int, *, purpose: str = "bump") -> int:
        """Called inside the transaction that validates and claims the operation."""
        if purpose not in {"bump", "republication"}:
            raise ValueError("Некорректное назначение продвижения")
        # A newer fulfilled sale starts a new publication, not a retry of the old payment.
        # Keep the old charge uncertain; the per-deal checkpoint still prevents replay.
        if self.one(
            "SELECT id FROM promotions WHERE listing_id=? AND state IN ('reserved','uncertain') "
            "AND NOT (?='republication' AND purpose='republication' AND state='uncertain' "
            "AND EXISTS(SELECT 1 FROM orders o JOIN listings l ON l.item_id=o.item_id "
            "WHERE l.id=promotions.listing_id AND o.state='delivered' AND o.history_imported=0 "
            "AND o.created_at>promotions.created_at))",
            (listing_id, purpose),
        ):
            raise ValueError(
                "Результат прошлого продвижения неизвестен; сначала проверьте Playerok"
            )
        budget = int(self.setting("daily_bump_budget") or "0")
        today = datetime.now(UTC).date().isoformat()
        # Uncertain requests hold their budget even across date changes.
        spent = self.one(
            "SELECT COALESCE(SUM(cost),0) AS n FROM promotions WHERE "
            "purpose='bump' AND (state IN ('reserved','uncertain') "
            "OR (state='succeeded' AND created_at>=?))",
            (today,),
        )["n"]
        if purpose == "bump" and cost and spent + cost > budget:
            raise ValueError("Исчерпан дневной бюджет продвижения (сутки UTC)")
        cur = self.db.execute(
            "INSERT INTO promotions(listing_id,cost,state,created_at,purpose) "
            "VALUES (?,?,'reserved',?,?)",
            (listing_id, cost, utcnow(), purpose),
        )
        return cur.lastrowid

    def promotion_result(self, promotion_id: int, state: str):
        self.db.execute("UPDATE promotions SET state=? WHERE id=?", (state, promotion_id))

    def review_promotions(self, listing_id: int, charged: bool, actor: int):
        self.listing(listing_id)
        self.db.execute(
            "UPDATE promotions SET state=? WHERE listing_id=? AND state='uncertain'",
            ("succeeded" if charged else "failed", listing_id),
        )
        self.audit(actor, "promotion.review", str(listing_id))

    def notification_result(self, row: dict, success: bool, retry_after: int | None = None):
        delay = min(3600, 2 ** min(row["attempts"] + 1, 12))
        if retry_after is not None:
            delay = max(1, int(retry_after))
        next_at = (datetime.now(UTC) + timedelta(seconds=delay)).isoformat()
        self.db.execute(
            "UPDATE outbox SET sent=?,attempts=attempts+1,next_attempt_at=? WHERE id=?",
            (int(success), next_at, row["id"]),
        )

    def close(self):
        self.db.close()
