import asyncio
import logging
from contextlib import nullcontext
from dataclasses import replace

from ..async_store import AsyncStore
from ..config import Settings
from ..postgres import PostgresDatabase, PostgresStore
from ..registry import ShopRegistry
from ..security import Vault
from .jobs import periodic
from .login import PlayerokLogin
from .marketplace import PlayerokMarketplace
from .service import ShopService

log = logging.getLogger(__name__)


class ShopPlatform:
    def __init__(self, database: PostgresDatabase, settings: Settings):
        self.database, self.settings = database, settings
        self.vault = Vault(settings.inventory_key)
        self.registry = ShopRegistry(database, self.vault, settings.max_shops_per_user)
        self.login = PlayerokLogin()
        self.services: dict[int, ShopService] = {}
        self.jobs: dict[int, asyncio.Task] = {}
        self._session_versions: dict[int, str] = {}
        self._load_lock = asyncio.Lock()
        self.network_slots = asyncio.Semaphore(4)
        # Leave capacity for interactive commands while periodic jobs are busy.
        self.background_slots = asyncio.Semaphore(2)
        self.closed = False

    async def service_for(self, owner_id: int, shop_id: int | None = None) -> ShopService | None:
        row = (
            await self.registry.managed(owner_id, shop_id)
            if shop_id is not None
            else await self.registry.selected(owner_id)
        )
        return await self.load(row) if row else None

    async def load(self, row: dict) -> ShopService:
        if row["mode"] != "live":
            raise ValueError("Этот магазин больше не поддерживается. Подключите Playerok в панели.")
        async with self._load_lock:
            if self.closed:
                raise ValueError("Платформа остановлена")
            # A supervisor snapshot may predate disabling or deleting the shop.
            row = await self.registry.owned(row["owner_id"], row["id"])
            if row["id"] in self.services:
                service = self.services[row["id"]]
                service.shop_name = row["name"]
                service.store.backend.shop_label = f"🏪 {row['name']}"
                return service
            backend = await asyncio.to_thread(
                PostgresStore,
                self.database,
                row["id"],
                self.vault.scoped(row["id"]),
                (row["owner_id"],),
            )
            backend.shop_label = f"🏪 {row['name']}"
            store = AsyncStore(backend)
            credentials = self.registry.credentials(row)

            async def profile_updated(seller_id: str, username: str):
                await self.registry.sync_name(row["owner_id"], row["id"], seller_id, username)
                service.shop_name = username.strip()
                backend.shop_label = f"🏪 {service.shop_name}"

            market = PlayerokMarketplace(
                replace(
                    self.settings,
                    mode="live",
                    playerok_token=credentials["token"],
                    user_agent=credentials.get("user_agent", ""),
                    proxy=credentials.get("proxy", ""),
                ),
                store_id=row["id"],
                profile_updated=profile_updated,
            )
            service = ShopService(store, market)
            service.shop_name, service.owner_id, service.mode = (
                row["name"],
                row["owner_id"],
                row["mode"],
            )
            service.active = True
            service.last_poll = await store.setting("worker:last_poll") or "Ещё не было"
            service.last_error = await store.setting("worker:last_error") or ""
            await store.recover()
            self.services[row["id"]] = service
            self._session_versions[row["id"]] = row["credentials_cipher"]
            return service

    async def verify_credentials(
        self, token: str, user_agent: str = "", proxy: str = "", *, owner_id: int | None = None
    ) -> tuple[str, str]:
        if not token.strip() or len(token) > 8192 or len(user_agent) > 1000 or len(proxy) > 1000:
            raise ValueError("Проверьте сессию Playerok")
        market = PlayerokMarketplace(
            replace(
                self.settings,
                playerok_token=token.strip(),
                user_agent=user_agent,
                proxy=proxy,
                mode="live",
            )
        )
        try:
            username = await market.check_connection()
            return market.seller_id, username
        finally:
            await market.close()

    async def confirm_login(self, owner: int, email: str, code: str, **options):
        return await self.login.confirm_code(email, code, **options)

    async def confirm_second_factor(self, owner: int, session: str, code: str, **options):
        return await self.login.confirm_second_factor(session, code, **options)

    async def disable(self, owner_id: int, shop_id: int):
        await self.registry.managed(owner_id, shop_id)
        await self.registry.disable(owner_id, shop_id)
        await self.stop_shop(shop_id)

    async def delete(self, owner_id: int, shop_id: int) -> dict[str, int]:
        await self.registry.owned(owner_id, shop_id, include_disabled=True)
        # Prevent new jobs before waiting for in-flight delivery/promotion to stop.
        await self.registry.disable(owner_id, shop_id)
        async with self._load_lock:
            await self._stop_shop(shop_id)
            counts = await self.registry.delete(owner_id, shop_id)
        log.info(
            "Shop deleted shop_id=%s products=%s stock=%s orders=%s",
            shop_id,
            counts["products"],
            counts["stock"],
            counts["orders"],
        )
        return counts

    async def refresh(self, owner_id: int, shop_id: int):
        row = await self.registry.managed(owner_id, shop_id, include_disabled=True)
        await self.stop_shop(shop_id)
        if row["enabled"]:
            return await self.load(row)

    async def stop_shop(self, shop_id: int):
        async with self._load_lock:
            await self._stop_shop(shop_id)

    async def _stop_shop(self, shop_id: int):
        # Stop new manual operations first, then wait for in-flight operations to finish.
        service = self.services.get(shop_id)
        if service:
            service.active = False
        job = self.jobs.pop(shop_id, None)
        gate = service.control_lock if service else nullcontext()
        try:
            # Background process() calls hold lifecycle readers too. Drain them
            # before cancelling the parent poller, which would otherwise cancel
            # its TaskGroup and interrupt the HTTP send/receipt we are waiting for.
            async with gate:
                if job:
                    job.cancel()
                    await asyncio.gather(job, return_exceptions=True)
                if service:
                    async with service.lock, service.promotion_lock:
                        await service.marketplace.close()
        finally:
            try:
                # A cancelled stop must not orphan the background job while it
                # is waiting for the lifecycle writer to acquire its lock.
                if job and not job.done():
                    job.cancel()
                    await asyncio.gather(job, return_exceptions=True)
            finally:
                if service:
                    # Failed transport cleanup must not leave an inactive service cached.
                    self.services.pop(shop_id, None)
                    self._session_versions.pop(shop_id, None)

    async def bootstrap(self):
        if not self.settings.admin_ids:
            return
        owner = self.settings.admin_ids[0]
        if await self.registry.shops(owner) or await self.registry.registered(owner):
            return
        if self.settings.playerok_token:
            seller, username = await self.verify_credentials(
                self.settings.playerok_token,
                self.settings.user_agent,
                self.settings.proxy,
            )
            await self.registry.create(
                owner,
                username,
                "live",
                seller,
                {
                    "token": self.settings.playerok_token,
                    "user_agent": self.settings.user_agent,
                    "proxy": self.settings.proxy,
                },
            )

    async def _shop_job(self, service):
        async def bounded_tick():
            async with self.background_slots, self.network_slots:
                await service.tick()

        async def bounded_bumps():
            async with self.background_slots, self.network_slots:
                await service.bump_tick()

        async def bounded_messages():
            async with self.background_slots, self.network_slots:
                await service.message_tick()

        async def bounded_finance():
            # One wallet page per run, rate-limited with other Playerok reads.
            # The service and DB checkpoint prevent overlapping manual/periodic sync.
            async with self.background_slots, self.network_slots:
                await service.finance_maintenance_tick()

        async def monitor_tick():
            # Database-only: alerting works while Playerok networking is unavailable.
            await service.monitor_tick(self.settings.poll_interval)

        tasks = [
            asyncio.create_task(
                periodic("Playerok", bounded_tick, self.settings.poll_interval, service)
            ),
            asyncio.create_task(periodic("Мониторинг", monitor_tick, 60, service)),
            asyncio.create_task(
                periodic("Поднятие", bounded_bumps, self.settings.bump_interval, service)
            ),
            asyncio.create_task(
                periodic("Сообщения", bounded_messages, self.settings.poll_interval, service)
            ),
            asyncio.create_task(periodic("Финансовая сверка", bounded_finance, 60, service)),
        ]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def sync_jobs(self):
        rows = await self.registry.enabled()
        enabled = {row["id"] for row in rows}
        for shop_id, job in list(self.jobs.items()):
            if job.done():
                if not job.cancelled():
                    error = job.exception()
                    log.warning(
                        "Shop %s worker exited: %s; restarting",
                        shop_id,
                        type(error).__name__ if error else "completed",
                    )
                await self.stop_shop(shop_id)
            elif shop_id not in enabled:
                await self.stop_shop(shop_id)
        for row in rows:
            if (
                row["id"] in self.services
                and self._session_versions[row["id"]] != row["credentials_cipher"]
            ):
                await self.stop_shop(row["id"])
            if row["id"] not in self.jobs:
                try:
                    service = await self.load(row)
                    self.jobs[row["id"]] = asyncio.create_task(self._shop_job(service))
                except Exception as exc:
                    log.warning("Shop %s startup: %s", row["id"], type(exc).__name__)

    async def supervise(self):
        while True:
            try:
                await self.sync_jobs()
            except Exception as exc:
                log.warning("Shop supervisor: %s", type(exc).__name__)
            await asyncio.sleep(5)

    async def close(self):
        self.closed = True
        for shop_id in list(set(self.jobs) | set(self.services)):
            await self.stop_shop(shop_id)
