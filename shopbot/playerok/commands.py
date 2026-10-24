import asyncio
import logging
from dataclasses import asdict
from time import monotonic

from ..commands import FINANCE_OPERATIONS, OPERATIONS, CommandQueue
from ..contracts import CommandNotStarted, error_payload
from ..lifecycle import run_sync
from .platform import ShopPlatform

log = logging.getLogger(__name__)


class CommandWorker:
    def __init__(self, platform: ShopPlatform, queue: CommandQueue):
        self.platform, self.queue = platform, queue

    async def execute(self, row: dict):
        owner, shop, operation = row["owner_id"], row["store_id"], row["operation"]
        if operation not in OPERATIONS:
            raise ValueError("Недопустимая команда")
        payload = self.queue.payload(row)

        async def start():
            if not await run_sync(self.queue.begin, str(row["id"])):
                raise CommandNotStarted
            log.info(
                "Command started id=%s operation=%s shop_id=%s actor=%s",
                row["id"],
                row["operation"],
                row["store_id"],
                owner,
            )

        if not operation.startswith("shop.") or operation in {
            "shop.disable",
            "shop.delete",
            "shop.refresh",
        }:
            if operation.startswith("shop."):
                authorize = (
                    self.platform.registry.owned
                    if operation == "shop.delete"
                    else self.platform.registry.managed
                )
                await authorize(owner, shop, include_disabled=operation != "shop.disable")
            await start()
        if operation == "auth.transport":
            return await self.platform.login.select_transport(**payload)
        if operation == "auth.send":
            return await self.platform.login.send_code(owner, **payload)
        if operation == "auth.confirm":
            return asdict(await self.platform.login.confirm_code(**payload))
        if operation == "auth.second_factor":
            return asdict(await self.platform.login.confirm_second_factor(**payload))
        if operation == "account.verify":
            return await self.platform.verify_credentials(**payload)
        if operation == "shop.disable":
            await self.platform.disable(owner, shop)
            return None
        if operation == "shop.delete":
            return await self.platform.delete(owner, shop)
        if operation == "shop.refresh":
            await self.platform.refresh(owner, shop)
            return None
        service = await self.platform.service_for(owner, shop)
        # Only these independent reads may overlap. All mutations and shutdown
        # retain exclusive access and wait for active readers to finish.
        gate = (
            service.control_lock.read()
            if operation
            in (
                {"shop.account_snapshot", "shop.seller_reviews", "shop.chats", "shop.chat"}
                | FINANCE_OPERATIONS
            )
            else service.control_lock
        )
        async with gate:
            # A command waiting behind another operation must not act on a removed tenant.
            authorize = (
                self.platform.registry.owned
                if operation in FINANCE_OPERATIONS
                else self.platform.registry.managed
            )
            await authorize(owner, shop)
            if not service.active:
                raise ValueError("Магазин отключён")
            # Writes with their own delivery/promotion locks start only after those locks too.
            if operation not in {"shop.bump", "shop.process", "shop.discontinue"}:
                await start()
            if operation == "shop.promotion_diagnostics":
                return await service.promotion_diagnostics(**payload)
            if operation == "shop.account_snapshot":
                return await service.account_snapshot(**payload)
            if operation == "shop.seller_reviews":
                return await service.seller_reviews(**payload)
            if operation == "shop.finance_transactions":
                return await service.finance_transactions(**payload)
            if operation == "shop.finance_sync_wallet_page":
                return await service.finance_sync_wallet_page()
            if operation == "shop.finance_reconcile_deal":
                return await service.finance_reconcile_deal(**payload)
            if operation == "shop.finance_reconcile_pending":
                return await service.finance_reconcile_pending()
            if operation == "shop.check":
                return await service.check_connection()
            if operation == "shop.chats":
                return await service.chats(**payload)
            if operation == "shop.chat":
                return await service.chat_history(**payload)
            if operation == "shop.reply":
                return await service.reply(**payload)
            if operation == "shop.chat_read":
                return await service.read_chat(**payload)
            if operation == "shop.chat_deal":
                return await service.chat_deal(**payload)
            if operation == "shop.chat_deal_action":
                return await service.chat_deal_action(actor=owner, **payload)
            if operation == "shop.bind":
                return asdict(await service.bind(actor=owner, **payload))
            if operation == "shop.bump":
                return await service.bump(start=start, **payload)
            if operation == "shop.process":
                # CommandWorker already holds the exclusive lifecycle lock.
                # Calling process() would try to nest its read lock and deadlock.
                # Background processing instead enters via process(), which
                # acquires the read lock to protect the delivery during shutdown.
                await service._process_with_lifecycle(actor=owner, start=start, **payload)
                return None
            if operation == "shop.discontinue":
                await service.discontinue(actor=owner, start=start, **payload)
                return None
            raise ValueError("Недопустимая команда")

    async def handle(self, row: dict):
        log.info(
            "Command claimed id=%s operation=%s shop_id=%s",
            row["id"],
            row["operation"],
            row["store_id"],
        )
        claimed_at = monotonic()
        network_wait = 0.0
        try:
            async with self.platform.network_slots:
                network_wait = monotonic() - claimed_at
                result = await self.execute(row)
        except CommandNotStarted:
            log.info("Command skipped id=%s: cancelled or expired before execution", row["id"])
        except asyncio.CancelledError:
            await run_sync(self.queue.abort, str(row["id"]))
            raise
        except Exception as exc:
            log.warning(
                "Command failed id=%s operation=%s error=%s stage=%s",
                row["id"],
                row["operation"],
                type(exc).__name__,
                getattr(exc, "shopbot_operation", "-"),
            )
            await run_sync(self.queue.finish, row, error_payload(exc), failed=True)
        else:
            await run_sync(self.queue.finish, row, result)
            log.info(
                "Command completed id=%s operation=%s network_wait_ms=%.0f total_ms=%.0f",
                row["id"],
                row["operation"],
                network_wait * 1000,
                (monotonic() - claimed_at) * 1000,
            )

    async def run(self):
        await run_sync(self.queue.recover)
        tasks = set()
        try:
            while True:
                for task in list(tasks):
                    if task.done():
                        tasks.remove(task)
                        task.result()
                if len(tasks) < 4:
                    row = await run_sync(self.queue.claim)
                    if row:
                        tasks.add(asyncio.create_task(self.handle(row)))
                        continue
                await asyncio.sleep(0.2)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
