"""Encrypted PostgreSQL command transport shared by two independent processes."""

import asyncio
import json
import time
from contextlib import contextmanager
from uuid import uuid4

from .contracts import ResultUnknown, WorkerUnavailable, raise_remote_error
from .permissions import managed_shop, require_permission
from .postgres import PostgresDatabase, lock_key
from .security import Vault

FINANCE_OPERATIONS = frozenset(
    {
        "shop.finance_transactions",
        "shop.finance_sync_wallet_page",
        "shop.finance_reconcile_deal",
        "shop.finance_reconcile_pending",
    }
)
OWNER_OPERATIONS = FINANCE_OPERATIONS | {"shop.delete"}

OPERATIONS = FINANCE_OPERATIONS | frozenset(
    {
        "auth.send",
        "auth.transport",
        "auth.confirm",
        "auth.second_factor",
        "account.verify",
        "shop.check",
        "shop.account_snapshot",
        "shop.seller_reviews",
        "shop.bind",
        "shop.bump",
        "shop.promotion_diagnostics",
        "shop.process",
        "shop.discontinue",
        "shop.disable",
        "shop.delete",
        "shop.refresh",
        "shop.chats",
        "shop.chat",
        "shop.reply",
        "shop.chat_read",
        "shop.chat_deal",
        "shop.chat_deal_action",
    }
)
SHOP_OPERATIONS = {op for op in OPERATIONS if op.startswith("shop.")}
COMMAND_CAPABILITIES = {
    "shop.bind": "catalog",
    "shop.bump": "promotions",
    "shop.promotion_diagnostics": "promotions",
    "shop.discontinue": "promotions",
    "shop.process": "orders",
    "shop.chats": "chats",
    "shop.chat": "chats",
    "shop.reply": "chats",
    "shop.chat_read": "chats",
    "shop.chat_deal": "orders",
    "shop.chat_deal_action": "orders",
    "shop.check": "settings",
    "shop.disable": "settings",
    "shop.refresh": "settings",
    "shop.seller_reviews": "settings",
    "shop.account_snapshot": "settings",
}


class CommandQueue:
    def __init__(self, database: PostgresDatabase, vault: Vault):
        self.database, self.vault = database, vault
        self.instance_id = str(uuid4())

    @contextmanager
    def context(self, owner: int | None = None):
        with self.database.platform() as conn:
            if owner is None:
                conn.execute("SELECT set_config('shopbot.command_worker','1',true)")
            else:
                conn.execute("SELECT set_config('shopbot.command_owner',%s,true)", (str(owner),))
            yield conn

    def submit(
        self,
        owner: int,
        store: int | None,
        operation: str,
        payload: dict,
        timeout: int,
        *,
        request_id: str | None = None,
    ):
        if operation not in OPERATIONS or owner <= 0 or timeout <= 0:
            raise ValueError("Недопустимая команда")
        if operation in SHOP_OPERATIONS and store is None:
            raise ValueError("Не выбран магазин")
        request_id = request_id or str(uuid4())
        cipher = self.vault.scoped(owner).encrypt(json.dumps(payload, ensure_ascii=False))
        with self.context(owner) as conn:
            if store is not None:
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (lock_key(f"store:{store}"),))
                managed_shop(
                    conn,
                    owner,
                    store,
                    include_disabled=operation in {"shop.delete", "shop.refresh"},
                    owner_only=operation in OWNER_OPERATIONS,
                )
                if operation in COMMAND_CAPABILITIES:
                    require_permission(conn, owner, store, COMMAND_CAPABILITIES[operation])
            conn.execute(
                "INSERT INTO worker_commands "
                "(id,owner_id,store_id,operation,payload_cipher,expires_at) "
                "VALUES (%s,%s,%s,%s,%s,now() + %s * interval '1 second')",
                (request_id, owner, store, operation, cipher, timeout),
            )
        return request_id

    def read(self, owner: int, request_id: str):
        with self.context(owner) as conn:
            return conn.execute(
                "SELECT status,result_cipher FROM worker_commands WHERE id=%s AND owner_id=%s",
                (request_id, owner),
            ).fetchone()

    def forget(self, owner: int, request_id: str):
        with self.context(owner) as conn:
            conn.execute(
                "DELETE FROM worker_commands WHERE id=%s AND owner_id=%s "
                "AND status NOT IN ('pending','claimed','running')",
                (request_id, owner),
            )

    def cancel_pending(self, owner: int, request_id: str) -> bool:
        with self.context(owner) as conn:
            return bool(
                conn.execute(
                    "UPDATE worker_commands SET status='cancelled',payload_cipher=NULL,"
                    "completed_at=now() "
                    "WHERE id=%s AND owner_id=%s AND status IN ('pending','claimed')",
                    (request_id, owner),
                ).rowcount
            )

    def claim(self):
        with self.context() as conn:
            conn.execute(
                "UPDATE worker_commands SET status='cancelled',payload_cipher=NULL,"
                "completed_at=now() "
                "WHERE status IN ('pending','claimed') AND expires_at <= clock_timestamp()"
            )
            row = conn.execute(
                "SELECT * FROM worker_commands WHERE status='pending' AND expires_at > now() "
                "ORDER BY created_at,id FOR UPDATE SKIP LOCKED LIMIT 1"
            ).fetchone()
            if row:
                conn.execute(
                    "UPDATE worker_commands SET status='claimed' WHERE id=%s", (row["id"],)
                )
            return row

    def begin(self, request_id: str) -> bool:
        """Start only after local waits; serialize with cancellation using the database clock."""
        with self.context() as conn:
            command = conn.execute(
                "SELECT owner_id,store_id,operation FROM worker_commands WHERE id=%s", (request_id,)
            ).fetchone()
            if command and command["store_id"] is not None:
                # Use the same lock order as revocation: tenant first, then command row.
                conn.execute(
                    "SELECT pg_advisory_xact_lock(%s)", (lock_key(f"store:{command['store_id']}"),)
                )
                try:
                    managed_shop(
                        conn,
                        command["owner_id"],
                        command["store_id"],
                        include_disabled=command["operation"] in {"shop.delete", "shop.refresh"},
                        owner_only=command["operation"] in OWNER_OPERATIONS,
                    )
                    if command["operation"] in COMMAND_CAPABILITIES:
                        require_permission(
                            conn,
                            command["owner_id"],
                            command["store_id"],
                            COMMAND_CAPABILITIES[command["operation"]],
                        )
                except ValueError:
                    conn.execute(
                        "UPDATE worker_commands SET status='cancelled',payload_cipher=NULL,"
                        "completed_at=now() WHERE id=%s AND status='claimed'",
                        (request_id,),
                    )
                    return False
            # Acquire the row lock first: a lock wait must not freeze the expiry check's clock.
            conn.execute("SELECT id FROM worker_commands WHERE id=%s FOR UPDATE", (request_id,))
            started = conn.execute(
                "UPDATE worker_commands SET status='running' WHERE id=%s AND status='claimed' "
                "AND expires_at > clock_timestamp()",
                (request_id,),
            ).rowcount
            if not started:
                conn.execute(
                    "UPDATE worker_commands SET status='cancelled',payload_cipher=NULL,"
                    "completed_at=now() WHERE id=%s AND status='claimed' "
                    "AND expires_at <= clock_timestamp()",
                    (request_id,),
                )
            elif command and command["store_id"] is not None:
                conn.execute(
                    "SELECT set_config('shopbot.store_id',%s,true)", (str(command["store_id"]),)
                )
                conn.execute(
                    "INSERT INTO audit(actor,action,reference,created_at) "
                    "VALUES (%s,%s,%s,now()::text)",
                    (command["owner_id"], f"command.{command['operation']}", str(request_id)),
                )
            return bool(started)

    def abort(self, request_id: str):
        with self.context() as conn:
            conn.execute(
                "UPDATE worker_commands SET status=CASE WHEN status='running' THEN 'unknown' "
                "ELSE 'cancelled' END,payload_cipher=NULL,result_cipher=NULL,completed_at=now() "
                "WHERE id=%s AND status IN ('claimed','running')",
                (request_id,),
            )

    def payload(self, row: dict) -> dict:
        return json.loads(self.vault.scoped(row["owner_id"]).decrypt(row["payload_cipher"]))

    def finish(self, row: dict, result, *, failed=False):
        cipher = self.vault.scoped(row["owner_id"]).encrypt(json.dumps(result, ensure_ascii=False))
        with self.context() as conn:
            conn.execute(
                "UPDATE worker_commands SET status=%s,result_cipher=%s,payload_cipher=NULL,"
                "completed_at=now() WHERE id=%s "
                "AND (status='running' OR (%s AND status='claimed'))",
                ("failed" if failed else "done", cipher, row["id"], failed),
            )

    def unknown(self, request_id: str):
        with self.context() as conn:
            conn.execute(
                "UPDATE worker_commands SET status='unknown',payload_cipher=NULL,"
                "result_cipher=NULL,"
                "completed_at=now() WHERE id=%s AND status='running'",
                (request_id,),
            )

    def recover(self):
        # Waiting claims are safe to resume; only running commands may have reached Playerok.
        with self.context() as conn:
            conn.execute(
                "UPDATE worker_commands SET status='pending' WHERE status='claimed' "
                "AND expires_at > clock_timestamp()"
            )
            conn.execute(
                "UPDATE worker_commands SET status='cancelled',payload_cipher=NULL,"
                "completed_at=now() "
                "WHERE status IN ('pending','claimed') AND expires_at <= clock_timestamp()"
            )
            conn.execute(
                "UPDATE worker_commands SET status='unknown',payload_cipher=NULL,"
                "result_cipher=NULL,"
                "completed_at=now() WHERE status='running'"
            )

    def heartbeat(self):
        with self.context() as conn:
            conn.execute(
                "INSERT INTO worker_status(name,instance_id) VALUES ('playerok',%s) "
                "ON CONFLICT(name) DO UPDATE SET heartbeat_at=now(),"
                "instance_id=excluded.instance_id",
                (self.instance_id,),
            )
            conn.execute(
                "DELETE FROM worker_commands WHERE completed_at < now() - interval '10 minutes'"
            )

    def offline(self):
        with self.context() as conn:
            conn.execute(
                "DELETE FROM worker_status WHERE name='playerok' AND instance_id=%s",
                (self.instance_id,),
            )

    def available(self) -> bool:
        with self.database.platform() as conn:
            return conn.execute(
                "SELECT EXISTS(SELECT 1 FROM worker_status WHERE name='playerok' "
                "AND heartbeat_at > now() - interval '20 seconds') AS ready"
            ).fetchone()["ready"]


class CommandClient:
    def __init__(self, queue: CommandQueue, timeout: int = 240):
        self.queue, self.timeout = queue, timeout

    async def call(self, owner: int, store: int | None, operation: str, **payload):
        if not await asyncio.to_thread(self.queue.available):
            raise WorkerUnavailable(
                "Модуль Playerok не запущен или недоступен. Запустите его и повторите действие."
            )
        request_id = str(uuid4())
        submission = asyncio.create_task(
            asyncio.to_thread(
                self.queue.submit,
                owner,
                store,
                operation,
                payload,
                self.timeout,
                request_id=request_id,
            )
        )
        try:
            await asyncio.shield(submission)
            deadline = time.monotonic() + self.timeout
            while time.monotonic() < deadline:
                row = await asyncio.to_thread(self.queue.read, owner, request_id)
                if not row or row["status"] == "cancelled":
                    raise WorkerUnavailable("Время ожидания истекло; команда не выполнена")
                if row["status"] == "unknown":
                    await asyncio.to_thread(self.queue.forget, owner, request_id)
                    raise ResultUnknown(
                        "Результат операции неизвестен. "
                        "Проверьте карточку и Playerok перед повтором."
                    )
                if row["status"] in {"done", "failed"}:
                    result = json.loads(
                        self.queue.vault.scoped(owner).decrypt(row["result_cipher"])
                    )
                    await asyncio.to_thread(self.queue.forget, owner, request_id)
                    if row["status"] == "failed":
                        raise_remote_error(result)
                    return result
                await asyncio.sleep(0.2)
            cancelled = await asyncio.to_thread(self.queue.cancel_pending, owner, request_id)
            if cancelled:
                raise WorkerUnavailable(
                    "Модуль Playerok не ответил; команда отменена до выполнения"
                )
            raise ResultUnknown(
                "Модуль Playerok не ответил вовремя. "
                "Операция могла выполниться; проверьте результат."
            )
        except asyncio.CancelledError:

            async def cancel_after_submission():
                await asyncio.gather(submission, return_exceptions=True)
                await asyncio.to_thread(self.queue.cancel_pending, owner, request_id)

            cleanup = asyncio.create_task(cancel_after_submission())
            # Repeated shutdown cancellation must not orphan a still-committing SQL operation.
            while not cleanup.done():
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    continue
            cleanup.result()
            raise
