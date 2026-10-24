import asyncio
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet, InvalidToken

from shopbot.async_store import AsyncStore
from shopbot.postgres import PostgresStore
from tests.manual.seed_macroson_ui import IDS, SeedRefused, seed_named_shop
from tests.test_macroson_test_data import snapshot
from tests.test_postgres import URL
from tests.test_postgres import database as database
from tests.test_postgres import tenants as tenants

pytestmark = pytest.mark.skipif(not URL, reason="Use disposable PostgreSQL")


async def test_pg_seed_targets_one_shop_under_rls_and_preserves_other_tenants(database, tenants):
    registry, alice, bob = tenants
    product = await bob.create_product("Existing real catalog", "account")
    await bob.add_stock(product, ["existing:synthetic"], bob.admins[0])
    before = await asyncio.to_thread(bob.backend.call, "all", "SELECT * FROM stock")
    name = "macroson-test-" + uuid4().hex
    shop = await registry.create(alice.admins[0], name, "live", str(uuid4()), {"token": "fake"})
    store = AsyncStore(
        PostgresStore(database, shop, registry.vault.scoped(shop), (alice.admins[0],))
    )
    key = registry.vault._key.decode()
    preview = await asyncio.to_thread(seed_named_shop, database, key, name=name)
    assert preview["planned_orders"] == 2
    assert await store.all("SELECT * FROM products") == []
    result = await asyncio.to_thread(seed_named_shop, database, key, name=name, apply=True)
    assert result["created_orders"] == 2 and result["shop_id"] == shop
    assert {row["id"] for row in await store.all("SELECT * FROM orders")} == set(IDS)
    assert await store.pending() == []
    assert await store.finance_wallet_pending_count() == 0
    assert await store.all("SELECT * FROM finance_operations") == []
    first = await asyncio.to_thread(store.backend.call, "all", "SELECT * FROM orders ORDER BY id")
    assert (await asyncio.to_thread(seed_named_shop, database, key, name=name, apply=True))[
        "created_orders"
    ] == 0
    assert await store.all("SELECT * FROM orders ORDER BY id") == first
    assert await bob.all("SELECT * FROM stock") == before
    assert await alice.all("SELECT * FROM orders") == []
    assert await store.all("SELECT * FROM outbox") == []


async def test_pg_seed_refuses_bad_key_and_ambiguous_shop_names_without_writes(database, tenants):
    registry, alice, _ = tenants
    name = "macroson-test-" + uuid4().hex
    shop = await registry.create(alice.admins[0], name, "live", str(uuid4()), {"token": "fake"})
    backend = PostgresStore(database, shop, registry.vault.scoped(shop), (alice.admins[0],))
    with backend.db.operation():
        before = snapshot(backend)
    with pytest.raises(InvalidToken):
        await asyncio.to_thread(
            seed_named_shop, database, Fernet.generate_key().decode(), name=name, apply=True
        )
    await registry.create(alice.admins[0], name, "live", str(uuid4()), {"token": "fake"})
    with pytest.raises(SeedRefused, match="exactly one"):
        await asyncio.to_thread(
            seed_named_shop, database, registry.vault._key.decode(), name=name, apply=True
        )
    with backend.db.operation():
        assert snapshot(backend) == before
