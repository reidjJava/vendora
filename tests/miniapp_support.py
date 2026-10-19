"""Isolated fixtures for HTTP tests and local visual QA; never shipped in the app."""

import asyncio
import hashlib
import hmac
import json
import time
from types import SimpleNamespace
from urllib.parse import urlencode

from cryptography.fernet import Fernet

from shopbot.async_store import AsyncStore
from shopbot.config import Settings
from shopbot.contracts import LoginResult
from shopbot.playerok.service import ShopService
from shopbot.security import Vault
from shopbot.store import Store
from tests.fakes import MockMarketplace

TOKEN = "98765:local-test-token"
_DEFAULT = object()


def signed(actor=123, *, token=TOKEN, timestamp=None, user=_DEFAULT, **extra):
    values = {
        "auth_date": str(int(time.time()) if timestamp is None else timestamp),
        "user": json.dumps(
            user if user is not _DEFAULT else {"id": actor, "first_name": "Алексей"}
        ),
        **extra,
    }
    data = "\n".join(f"{key}={values[key]}" for key in sorted(values))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    values["hash"] = hmac.new(secret, data.encode(), hashlib.sha256).hexdigest()
    return urlencode(values)


class LocalPlatform:
    """One synthetic store with an explicitly bounded test owner."""

    def __init__(self, path):
        self.settings = Settings(TOKEN, (123,), "", Fernet.generate_key().decode())
        self.backend = Store(path, Vault(self.settings.inventory_key), (123,))
        self.store = AsyncStore(self.backend)
        self.store.store_id = 1
        self.registry = self
        self.vault = self.backend.vault
        self.network_slots = asyncio.Semaphore(4)
        self.login = SimpleNamespace(send_code=self.send_code)
        self.client = SimpleNamespace(call=self.auth_transport)
        self.worker = ShopService(self.store, MockMarketplace(self.store))
        self.member_rows = []
        self.invite_token = None
        self.row = {
            "id": 1,
            "name": "Elysium Store",
            "enabled": True,
            "role": "owner",
            "seller_id": "preview-seller",
        }
        self.service = SimpleNamespace(
            store=self.store,
            shop_name=self.row["name"],
            role="owner",
            last_poll="15.10.2026 17:40 UTC",
            last_error="",
        )
        for name in (
            "bind",
            "bump",
            "process",
            "discontinue",
            "promotion_diagnostics",
            "finance_sync_wallet_page",
            "finance_reconcile_deal",
        ):
            setattr(self.service, name, getattr(self.worker, name))
        self.service.check_connection = self.check_connection

    async def selected(self, actor):
        return self.row if actor == 123 else None

    async def shops(self, actor):
        return [self.row] if actor == 123 else []

    async def select(self, actor, shop):
        await self.service_for(actor, shop)

    async def service_for(self, actor, shop):
        if actor != 123 or shop != 1 or not self.row["enabled"]:
            raise ValueError("Магазин недоступен")
        return self.service

    async def managed(self, actor, shop, include_disabled=False):
        if actor != 123 or shop != 1 or (not include_disabled and not self.row["enabled"]):
            raise ValueError("Магазин недоступен")
        return {**self.row, "owner_id": 123, "actor_id": actor}

    async def owned(self, actor, shop, include_disabled=False):
        return await self.managed(actor, shop, include_disabled)

    async def members(self, actor, shop):
        await self.owned(actor, shop, True)
        return self.member_rows

    async def revoke_member(self, actor, shop, member):
        await self.owned(actor, shop, True)
        self.member_rows = [row for row in self.member_rows if row["user_id"] != member]

    async def revoke_invites(self, actor, shop):
        await self.owned(actor, shop, True)
        self.invite_token = None

    async def bot_username(self, bot_id):
        return "test_shop_bot"

    async def invite(self, actor, shop):
        await self.owned(actor, shop)
        self.invite_token = "a" * 43
        return self.invite_token

    async def accept_invite(self, actor, token, name):
        raise ValueError("В этом просмотре используются только синтетические данные.")

    async def disable(self, actor, shop):
        await self.managed(actor, shop)
        self.row["enabled"] = False

    async def restore(self, actor, shop):
        await self.managed(actor, shop, True)
        self.row["enabled"] = True

    async def delete(self, actor, shop):
        raise ValueError("Удаление магазина проверяется на отдельной тестовой PostgreSQL.")

    async def check_connection(self):
        return self.row["name"]

    async def auth_transport(self, *args, **kwargs):
        return "bff"

    async def send_code(self, *args, **kwargs):
        return "bff"

    async def confirm_login(self, *args, **kwargs):
        return LoginResult(token="preview-session")

    async def verify_credentials(self, *args, **kwargs):
        return self.row["seller_id"], self.row["name"]

    def credentials(self, row):
        return {"user_agent": "", "proxy": ""}

    async def replace_credentials(self, *args, **kwargs):
        return None

    async def refresh(self, *args):
        return None

    def close(self):
        self.backend.close()
