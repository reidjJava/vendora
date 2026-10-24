"""Actual periodic scheduler, 32 isolated shops and a large synthetic stock pool."""

import asyncio
from collections import Counter
from time import monotonic
from uuid import uuid4

import pytest

from shopbot.async_store import AsyncStore
from shopbot.config import Settings
from shopbot.playerok.platform import ShopPlatform
from shopbot.playerok.service import ORDER_PROCESS_WORKERS
from shopbot.postgres import PostgresStore
from tests.test_fulfillment_crash_postgres import DurableCrashMarketplace
from tests.test_postgres import URL, setup_sale
from tests.test_postgres import database as database
from tests.test_postgres import tenants as tenants

pytestmark = pytest.mark.skipif(not URL, reason="Set TEST_DATABASE_URL to disposable PostgreSQL")


async def test_32_periodic_shops_share_capacity_and_never_reissue_from_10000_unit_stock(
    database, tenants, monkeypatch
):
    registry, alice, _ = tenants
    platform = ShopPlatform(
        database,
        Settings("synthetic-token", (), "", registry.vault._key.decode(), poll_interval=600),
    )
    finished = asyncio.Event()
    completed, batches = set(), []
    attempts = Counter()
    in_flight = peak = 0

    async def no_unrelated_work(*args):
        pass

    try:
        for index in range(32):
            owner = alice.admins[0] + 100 + index
            shop_id = await registry.create(
                owner, f"Synthetic shop {index}", "live", str(uuid4()), {"token": "fake"}
            )
            store = AsyncStore(
                PostgresStore(database, shop_id, registry.vault.scoped(shop_id), (owner,))
            )
            product, _, service, first = await setup_sale(store)
            if index == 0:
                # Exercise real encryption/fingerprints/import, not raw SQL stock fabrication.
                for offset in range(0, 10000, 1000):
                    await store.add_stock(
                        product,
                        [
                            f"large-stock-{unit}:synthetic-secret"
                            for unit in range(offset, offset + 1000)
                        ],
                        owner,
                    )
            market = DurableCrashMarketplace(store)
            service.marketplace = market
            second = await market.create_sale(first.item_id)
            await store.observe(second)
            original_send, original_tick = market.send_delivery, service.tick

            async def send(sale, text, *, original_send=original_send):
                nonlocal in_flight, peak
                attempts[sale.id] += 1
                in_flight += 1
                peak = max(peak, in_flight)
                try:
                    return await original_send(sale, text)
                finally:
                    in_flight -= 1

            async def tick(*, original_tick=original_tick, shop_id=shop_id):
                await original_tick()
                completed.add(shop_id)
                if len(completed) == 32:
                    finished.set()

            monkeypatch.setattr(market, "send_delivery", send)
            monkeypatch.setattr(service, "tick", tick)
            # Focus on the real fulfillment scheduler/caps, not promotion or wallet APIs.
            for name in ("bump_tick", "message_tick", "finance_maintenance_tick", "monitor_tick"):
                monkeypatch.setattr(service, name, no_unrelated_work)
            platform.services[shop_id] = service
            platform._session_versions[shop_id] = "synthetic"
            batches.append((store, product, service, [first, second]))

        started = monotonic()
        for shop_id, service in platform.services.items():
            platform.jobs[shop_id] = asyncio.create_task(platform._shop_job(service))
        await asyncio.wait_for(finished.wait(), 60)
        elapsed = monotonic() - started
        assert len(attempts) == 64 and set(attempts.values()) == {1}
        assert 1 < peak <= 2 * ORDER_PROCESS_WORKERS  # Real background_slots=2.

        for index, (store, product, service, sales) in enumerate(batches):
            rows = await store.all("SELECT * FROM orders")
            assert {row["id"] for row in rows} == {sale.id for sale in sales}
            assert all(row["state"] == "delivered" for row in rows)
            assert len({row["stock_id"] for row in rows}) == 2
            assert len({row["delivery_message_id"] for row in rows}) == 2
            assert await store.stock_count(product) == (10000 if index == 0 else 0)
            assert len(await store.all("SELECT id FROM finance_sale_costs")) == 2
            # Duplicate marketplace events are read-only for already delivered orders.
            await service.tick()
        assert len(attempts) == 64 and set(attempts.values()) == {1}
        print(f"Synthetic load: shops=32 orders=64 extra_stock=10000 seconds={elapsed:.3f}")
    finally:
        await asyncio.wait_for(platform.close(), 30)
    assert not platform.jobs and not platform.services
