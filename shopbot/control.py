"""Management facade: local catalog reads/writes, remote Playerok operations only."""

import asyncio

from .async_store import AsyncStore
from .commands import CommandClient, CommandQueue
from .config import Settings
from .contracts import (
    LoginResult,
    ResultUnknown,
    WorkerUnavailable,
    validate_code,
    validate_email,
)
from .domain import Lot
from .lifecycle import run_sync
from .postgres import PostgresDatabase, PostgresStore
from .registry import ShopRegistry
from .security import Vault


class LoginClient:
    validate_email = staticmethod(validate_email)
    validate_code = staticmethod(validate_code)

    def __init__(self, client: CommandClient):
        self.client = client

    async def send_code(self, owner_id: int, email: str, **options):
        if not options.get("transport"):
            try:
                options["transport"] = await self.client.call(
                    owner_id,
                    None,
                    "auth.transport",
                    user_agent=options.get("user_agent", ""),
                    proxy=options.get("proxy", ""),
                )
            except ResultUnknown as exc:
                raise WorkerUnavailable(
                    "Не удалось выбрать способ входа; повторите подключение"
                ) from exc
        try:
            return await self.client.call(owner_id, None, "auth.send", email=email, **options)
        except ResultUnknown as exc:
            exc.login_transport = options["transport"]
            raise


class ControlService:
    def __init__(self, store: AsyncStore, client: CommandClient, row: dict):
        self.store, self.client = store, client
        self.owner_id, self.shop_name, self.mode = row["owner_id"], row["name"], row["mode"]
        self.actor_id = row.get("actor_id", self.owner_id)
        self.role = row.get("role", "owner")
        self.active = row["enabled"]
        self.last_poll, self.last_error = "Ещё не было", ""

    async def health(self):
        values = {
            row["key"]: row["value"]
            for row in await self.store.all(
                "SELECT key,value FROM settings "
                "WHERE key IN ('worker:last_poll','worker:last_error')"
            )
        }
        self.last_poll = values.get("worker:last_poll") or "Ещё не было"
        self.last_error = values.get("worker:last_error") or ""

    async def request(self, operation: str, **payload):
        return await self.client.call(self.actor_id, self.store.store_id, operation, **payload)

    async def bind(self, product_id: int, reference: str, actor: int):
        return Lot(**await self.request("shop.bind", product_id=product_id, reference=reference))

    async def promotion_diagnostics(self, listing_id: int) -> dict:
        return await self.request("shop.promotion_diagnostics", listing_id=listing_id)

    async def bump(
        self, listing_id: int, manual: bool = False, *, max_cost: int | None = None
    ) -> str:
        options = {"max_cost": max_cost} if max_cost is not None else {}
        return await self.request("shop.bump", listing_id=listing_id, manual=manual, **options)

    async def process(self, deal_id: str, manual_retry: bool = False, actor: int = 0):
        await self.request("shop.process", deal_id=deal_id, manual_retry=manual_retry)

    async def account_snapshot(self, section="all") -> dict:
        return await self.request(
            "shop.account_snapshot", **({"section": section} if section != "all" else {})
        )

    async def seller_reviews(self, cursor: str | None = None) -> dict:
        return await self.request("shop.seller_reviews", cursor=cursor)

    async def finance_transactions(self, cursor=None):
        return await self.request("shop.finance_transactions", cursor=cursor)

    async def finance_sync_wallet_page(self):
        return await self.request("shop.finance_sync_wallet_page")

    async def finance_reconcile_deal(self, deal_id):
        return await self.request("shop.finance_reconcile_deal", deal_id=deal_id)

    async def finance_reconcile_pending(self):
        return await self.request("shop.finance_reconcile_pending")

    async def check_connection(self) -> str:
        name = await self.request("shop.check")
        self.shop_name = name
        self.store.backend.shop_label = f"🏪 {name}"
        await self.health()
        return name

    async def discontinue(self, listing_id: int, actor: int):
        await self.request("shop.discontinue", listing_id=listing_id)

    async def chats(self, cursor=None):
        return await self.request("shop.chats", cursor=cursor)

    async def chat_history(self, target, cursor=None):
        return await self.request("shop.chat", target=target, cursor=cursor)

    async def reply(self, target, text, images=None):
        options = {"images": images} if images is not None else {}
        return await self.request("shop.reply", target=target, text=text, **options)

    async def chat_deal(self, target, deal_id):
        return await self.request("shop.chat_deal", target=target, deal_id=deal_id)

    async def chat_deal_action(self, target, deal_id, action, **options):
        return await self.request(
            "shop.chat_deal_action", target=target, deal_id=deal_id, action=action, **options
        )

    async def read_chat(self, target):
        return await self.request("shop.chat_read", target=target)


class ControlPlatform:
    def __init__(self, database: PostgresDatabase, settings: Settings):
        self.database, self.settings = database, settings
        self.vault = Vault(settings.inventory_key)
        self.registry = ShopRegistry(database, self.vault, settings.max_shops_per_user)
        self.queue = CommandQueue(database, self.vault)
        self.client = CommandClient(self.queue, settings.command_timeout)
        self.login = LoginClient(self.client)
        self.network_slots = asyncio.Semaphore(4)

    async def load(self, row: dict) -> ControlService:
        row = await self.registry.accessible(row.get("actor_id", row["owner_id"]), row["id"])
        backend = await run_sync(
            PostgresStore,
            self.database,
            row["id"],
            self.vault.scoped(row["id"]),
            (row["owner_id"],),
            actor_id=row["actor_id"],
        )
        backend.shop_label = f"🏪 {row['name']}"
        service = ControlService(AsyncStore(backend), self.client, row)
        # Recovery belongs exclusively to Playerok; opening a Telegram panel must not reset orders.
        await service.health()
        return service

    async def service_for(self, owner_id: int, shop_id: int | None = None):
        row = (
            await self.registry.accessible(owner_id, shop_id)
            if shop_id is not None
            else await self.registry.selected(owner_id)
        )
        return await self.load(row) if row else None

    async def verify_credentials(
        self, token: str, user_agent: str = "", proxy: str = "", *, owner_id: int
    ):
        return await self.client.call(
            owner_id, None, "account.verify", token=token, user_agent=user_agent, proxy=proxy
        )

    async def confirm_login(self, owner: int, email: str, code: str, **options):
        return LoginResult(
            **await self.client.call(owner, None, "auth.confirm", email=email, code=code, **options)
        )

    async def confirm_second_factor(self, owner: int, session: str, code: str, **options):
        return LoginResult(
            **await self.client.call(
                owner, None, "auth.second_factor", session=session, code=code, **options
            )
        )

    async def disable(self, owner_id: int, shop_id: int):
        await self.client.call(owner_id, shop_id, "shop.disable")

    async def delete(self, owner_id: int, shop_id: int):
        await self.registry.owned(owner_id, shop_id, include_disabled=True)
        return await self.client.call(owner_id, shop_id, "shop.delete")

    async def refresh(self, owner_id: int, shop_id: int):
        await self.client.call(owner_id, shop_id, "shop.refresh")

    async def close(self):
        pass  # No Playerok clients or background delivery tasks exist in this process.
