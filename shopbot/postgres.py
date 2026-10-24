import hashlib
import inspect
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .autoreplies import EDIT_METHODS
from .notification_categories import category_for_event
from .permissions import managed_shop, require_permission
from .security import Vault
from .store import Store


def lock_key(value: str) -> int:
    return int.from_bytes(hashlib.sha256(value.encode()).digest()[:8], "big", signed=True)


class PostgresDatabase:
    def __init__(self, url: str, max_connections: int = 16):
        self.url = url
        self.pool = ConnectionPool(
            url,
            min_size=1,
            max_size=max_connections,
            timeout=15,
            kwargs={
                "autocommit": True,
                "row_factory": dict_row,
                "connect_timeout": 10,
                "options": "-c statement_timeout=15000",
            },
            open=True,
        )
        try:
            self.pool.wait(timeout=15)
            with self.pool.connection() as conn:
                role = conn.execute(
                    "SELECT rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user"
                ).fetchone()
                if role["rolsuper"] or role["rolbypassrls"]:
                    raise ValueError(
                        "DATABASE_URL: приложению нужна роль без SUPERUSER и BYPASSRLS"
                    )
        except BaseException:
            self.pool.close()
            raise

    def migrate(self):
        scripts = sorted((Path(__file__).parent / "migrations").glob("*.sql"))
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (lock_key("shopbot:migrations"),))
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations "
                "(version INTEGER PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
            )
            existing = {r["version"] for r in conn.execute("SELECT version FROM schema_migrations")}
            known = {int(p.name.split("_")[0]) for p in scripts}
            if existing - known:
                raise ValueError("База создана более новой версией приложения")
            if (
                known - existing
                and conn.execute("SELECT to_regclass('shops') AS table_name").fetchone()[
                    "table_name"
                ]
            ):
                # Coordinate data migrations with stock reservations made by a running worker.
                for shop in conn.execute("SELECT id FROM shops ORDER BY id").fetchall():
                    conn.execute(
                        "SELECT pg_advisory_xact_lock(%s)", (lock_key(f"store:{shop['id']}"),)
                    )
            for script in scripts:
                version = int(script.name.split("_")[0])
                if version not in existing:
                    conn.execute(script.read_text(encoding="utf-8"), prepare=False)
                    conn.execute("INSERT INTO schema_migrations(version) VALUES (%s)", (version,))

    @contextmanager
    def platform(self):
        with self.pool.connection() as conn, conn.transaction():
            yield conn

    def lease(self, name: str):
        return PostgresLease(self.url, name)

    def close(self):
        self.pool.close()


class PostgresLease:
    """Dedicated session-level advisory lock, without an open transaction."""

    def __init__(self, url: str, name: str, *, required: bool = True):
        self.connection = psycopg.connect(
            url,
            autocommit=True,
            connect_timeout=10,
            options="-c statement_timeout=15000",
        )
        try:
            self.acquired = self.connection.execute(
                "SELECT pg_try_advisory_lock(%s)", (lock_key(name),)
            ).fetchone()[0]
            if not self.acquired:
                self.connection.close()
                if required:
                    raise ValueError("Другой экземпляр этого модуля уже запущен")
        except BaseException:
            self.connection.close()
            raise

    def alive(self):
        self.connection.execute("SELECT 1")

    def close(self):
        self.connection.close()


@dataclass
class Result:
    rows: list[dict]
    rowcount: int
    lastrowid: int | None = None

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class TenantConnection:
    """DB-API compatibility for the existing repository, with forced database RLS.

    Only trusted repository SQL passes here. Placeholder conversion is not used on
    user-provided SQL, and all values remain bound parameters.
    """

    def __init__(self, database: PostgresDatabase, store_id: int):
        self.database, self.store_id = database, store_id
        self._connection = ContextVar(f"postgres-store-{store_id}", default=None)

    @contextmanager
    def operation(self):
        if self._connection.get() is not None:
            yield
            return
        with self.database.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT set_config('shopbot.store_id',%s,true)", (str(self.store_id),))
            # Serialize SQL changes for one store, including stock and daily budget reservations.
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (lock_key(f"store:{self.store_id}"),))
            token = self._connection.set(conn)
            try:
                yield
            finally:
                self._connection.reset(token)

    def execute(self, sql: str, args=()) -> Result:
        conn = self._connection.get()
        if conn is None:
            raise ValueError("Запрос без контекста магазина запрещён")
        if sql in {"BEGIN IMMEDIATE", "COMMIT", "ROLLBACK"}:
            # The outer operation controls the actual PostgreSQL transaction.
            return Result([], 0)
        ignore = sql.startswith("INSERT OR IGNORE INTO ")
        sql = sql.replace("INSERT OR IGNORE INTO ", "INSERT INTO ")
        sql = sql.replace("ON CONFLICT(key)", "ON CONFLICT(store_id,key)")
        sql = sql.replace("ON CONFLICT(id)", "ON CONFLICT(store_id,id)")
        # psycopg treats '%' as a placeholder even inside string literals when args are supplied.
        sql = sql.replace("%", "%%").replace("?", "%s")
        if ignore:
            sql += " ON CONFLICT DO NOTHING"
        insert = re.match(r"INSERT INTO (\w+)", sql)
        generated = bool(insert and insert[1] not in {"settings", "orders"})
        if generated and " RETURNING " not in sql.upper():
            sql += " RETURNING id"
        cursor = conn.execute(sql, args)
        rows = cursor.fetchall() if cursor.description else []
        return Result(rows, cursor.rowcount, rows[0]["id"] if generated and rows else None)

    def close(self):
        pass  # the shared pool belongs to the platform


class PostgresStore(Store):
    """Production repository; access through AsyncStore or call()."""

    def delivery_lease(self, chat_id: str) -> PostgresLease:
        # Use a dedicated autocommit session, not a pooled transaction across
        # Playerok HTTP. Scope by tenant and chat to protect matching receipts
        # for identical text across orders, including explicit manual retries.
        return PostgresLease(
            self.db.database.url, f"delivery:{self.store_id}:{chat_id}", required=False
        )

    def __init__(
        self,
        database: PostgresDatabase,
        store_id: int,
        vault: Vault,
        admins: tuple[int, ...],
        *,
        actor_id: int | None = None,
    ):
        self.db = TenantConnection(database, store_id)
        self.store_id, self.vault, self.admins = store_id, vault, admins
        self.actor_id = actor_id
        with self.db.operation():
            check = self.setting("key_check")
            if check:
                vault.decrypt(check)
            else:
                self.setting("key_check", vault.encrypt("playerok-shop"))

    def notification_recipients(self, key: str) -> tuple[int, ...]:
        rows = self.all(
            "SELECT recipients.admin_id,pref.disabled_categories FROM ("
            " SELECT owner_id AS admin_id FROM shops WHERE id=?"
            " UNION SELECT user_id AS admin_id FROM shop_members "
            " WHERE store_id=? AND role='manager' "
            " AND permissions @> '[\"notifications\"]'::jsonb"
            ") recipients LEFT JOIN shop_notification_preferences pref "
            " ON pref.store_id=? AND pref.user_id=recipients.admin_id "
            " WHERE COALESCE(pref.enabled,true)=true",
            (self.store_id, self.store_id, self.store_id),
        )
        category = category_for_event(key)
        return tuple(
            sorted(
                row["admin_id"]
                for row in rows
                if category not in (row["disabled_categories"] or [])
            )
        )

    def notify(self, key: str, text: str):
        # Preserve the recipient snapshot: a later join must not replay an old event.
        # PostgresStore.call() holds the store lock and commits all recipients together.
        if self.one("SELECT id FROM outbox WHERE event_key=? LIMIT 1", (key,)):
            return
        super().notify(key, text)

    def catalog_save(self, product_id: int, changes: dict, revision: str, actor: int):
        if self.actor_id is not None:
            product = self.product(product_id)
            if any(
                key in changes and changes[key] != product[key]
                for key in ("republication_mode", "republication_max_cost")
            ):
                require_permission(
                    self.db._connection.get(), self.actor_id, self.store_id, "promotions"
                )
        return super().catalog_save(product_id, changes, revision, actor)

    def call(self, name: str, *args, **kwargs):
        if name.startswith("_") or name in {"db", "transaction", "call"}:
            raise AttributeError(name)
        with self.db.operation():
            function = getattr(self, name)
            if self.actor_id is not None:
                managed_shop(
                    self.db._connection.get(),
                    self.actor_id,
                    self.store_id,
                    owner_only=name in EDIT_METHODS or name.startswith("finance_"),
                )
                category = (
                    "stock"
                    if "stock" in name or name.startswith("bonus_")
                    else "automation"
                    if name.startswith(("reply_", "autoreply_"))
                    else "promotions"
                    if name.startswith(("bump_", "promotion_"))
                    else "orders"
                    if name.startswith(("order_", "management_order"))
                    else "settings"
                    if name.startswith(("catalog_pause", "setting"))
                    else "catalog"
                    if name.startswith(
                        (
                            "catalog_",
                            "create_product",
                            "change_product",
                            "archive_product",
                            "save_delivery",
                            "configure_delivery",
                        )
                    )
                    else None
                )
                if category:
                    require_permission(
                        self.db._connection.get(), self.actor_id, self.store_id, category
                    )
                if "actor" in inspect.signature(function).parameters:
                    bound = inspect.signature(function).bind(*args, **kwargs)
                    bound.arguments["actor"] = self.actor_id
                    args, kwargs = bound.args, bound.kwargs
            return function(*args, **kwargs)
