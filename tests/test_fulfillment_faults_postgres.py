"""Concurrent synthetic sends and real connection failures in disposable PostgreSQL."""

import asyncio
from collections import Counter

import psycopg
import pytest
from PlayerokAPI.exceptions import RateLimitError, ServerError

from shopbot.async_store import AsyncStore
from shopbot.playerok.service import ShopService
from shopbot.postgres import PostgresDatabase, PostgresStore, lock_key
from tests.test_fulfillment_crash_postgres import DurableCrashMarketplace
from tests.test_postgres import URL, setup_sale
from tests.test_postgres import database as database
from tests.test_postgres import tenants as tenants

pytestmark = pytest.mark.skipif(not URL, reason="Set TEST_DATABASE_URL to disposable PostgreSQL")


async def test_two_shops_48_orders_preserve_reserves_across_mixed_send_failures(
    tenants, monkeypatch
):
    _, alice, bob = tenants
    attempts, accepted = Counter(), Counter()
    batches = []
    faults = ["ok", "429", "500", "502", "503", "disconnect", "lost_ack", "partial"] * 3
    for store in (alice, bob):
        product, _, service, first = await setup_sale(store)
        await store.add_stock(
            product, [f"load-{index}:synthetic" for index in range(22)], store.admins[0]
        )
        market = DurableCrashMarketplace(store)
        service.marketplace = market
        sales = [first]
        for _ in range(23):
            sale = await market.create_sale(first.item_id)
            await store.observe(sale)
            sales.append(sale)
        modes = dict(zip((sale.id for sale in sales), faults, strict=True))
        original_send = market.send_delivery

        async def send(current, text, *, modes=modes, original_send=original_send):
            attempts[current.id] += 1
            mode = modes[current.id] if attempts[current.id] == 1 else "ok"
            if mode == "429":
                raise RateLimitError(429, "https://synthetic.invalid/graphql", retry_after=60)
            if mode in {"500", "502", "503"}:
                raise ServerError(int(mode), "https://synthetic.invalid/graphql")
            if mode == "disconnect":
                raise ConnectionError("Synthetic connection loss before acceptance")
            receipt = await original_send(current, text)
            accepted[current.id] += 1
            if mode == "lost_ack":
                raise TimeoutError("Synthetic acknowledgement lost after acceptance")
            return None if mode == "partial" else receipt

        monkeypatch.setattr(market, "send_delivery", send)
        batches.append((store, product, service, sales, modes))

    await asyncio.wait_for(
        asyncio.gather(*(service._process_pending() for _, _, service, _, _ in batches)), 45
    )
    reserves = {}
    for store, product, _, sales, modes in batches:
        for sale in sales:
            order = await store.order(sale.id)
            reserves[sale.id] = (order["stock_id"], order["delivery_cipher"])
            assert order["state"] == ("delivered" if modes[sale.id] == "ok" else "uncertain")
        assert await store.stock_count(product) == 0

    # Repeated events reconcile accepted messages, but never replay unknown sends.
    await asyncio.wait_for(
        asyncio.gather(*(service._process_pending() for _, _, service, _, _ in batches)), 45
    )
    assert len(attempts) == 48 and set(attempts.values()) == {1}
    for store, _, service, sales, modes in batches:
        for sale in sales:
            order = await store.order(sale.id)
            if modes[sale.id] in {"ok", "lost_ack", "partial"}:
                assert order["state"] == "delivered"
            else:
                assert order["state"] == "uncertain"
                # The test knows the synthetic ledger has no message; only an
                # explicit operator retry may resume these original reserves.
                await service.process(sale.id, manual_retry=True, actor=store.admins[0])
            order = await store.order(sale.id)
            assert order["state"] == "delivered"
            assert (order["stock_id"], order["delivery_cipher"]) == reserves[sale.id]
        assert len({reserves[sale.id][0] for sale in sales}) == 24
    assert len(accepted) == 48 and set(accepted.values()) == {1}


async def test_slow_store_transaction_does_not_block_event_loop_or_another_shop(database, tenants):
    _, alice, bob = tenants
    _, _, first, sale = await setup_sale(alice)
    _, _, second, other_sale = await setup_sale(bob)
    # An independent transaction models a slow writer holding this shop's lock.
    blocker = await psycopg.AsyncConnection.connect(URL, autocommit=True)
    task = None
    try:
        await blocker.execute("BEGIN")
        await blocker.execute(
            "SELECT pg_advisory_xact_lock(%s)", (lock_key(f"store:{alice.store_id}"),)
        )
        task = asyncio.create_task(first.process(sale.id))

        # Wait for the actual database lock wait, rather than a scheduling delay.
        async def waiting():
            async with await psycopg.AsyncConnection.connect(URL, autocommit=True) as conn:
                while True:
                    cursor = await conn.execute(
                        "SELECT 1 FROM pg_stat_activity WHERE datname=current_database() "
                        "AND wait_event_type='Lock' AND query LIKE 'SELECT pg_advisory_xact_lock%'"
                    )
                    if await cursor.fetchone():
                        return
                    await asyncio.sleep(0.01)

        await asyncio.wait_for(waiting(), 5)
        assert not task.done()
        await asyncio.wait_for(second.process(other_sale.id), 5)
        assert (await bob.order(other_sale.id))["state"] == "delivered"
        assert not task.done()
    finally:
        await blocker.execute("ROLLBACK")
        await blocker.close()
        if task is not None:
            await asyncio.wait_for(task, 10)
    assert (await alice.order(sale.id))["state"] == "delivered"


async def test_terminated_receipt_connection_recovers_without_resending(tenants, monkeypatch):
    _, store, _ = tenants
    product, _, service, sale = await setup_sale(store)
    market = DurableCrashMarketplace(store)
    service.marketplace = market
    execute = store.backend.db.execute
    terminated = False

    def lose_connection(sql, args=()):
        nonlocal terminated
        if not terminated and sql.startswith("UPDATE orders SET delivery_message_id="):
            terminated = True
            victim = store.backend.db._connection.get()
            # Kill only this test's current receipt transaction, using the same
            # disposable database role. This is a real backend disconnect.
            with psycopg.connect(URL, autocommit=True) as killer:
                assert killer.execute(
                    "SELECT pg_terminate_backend(%s)", (victim.info.backend_pid,)
                ).fetchone()[0]
        return execute(sql, args)

    monkeypatch.setattr(store.backend.db, "execute", lose_connection)
    with pytest.raises(psycopg.OperationalError):
        await service.process(sale.id)
    assert terminated
    monkeypatch.setattr(store.backend.db, "execute", execute)
    before = await store.order(sale.id)
    messages = await market.receipts(sale)
    assert before["state"] == "sending" and before["delivery_message_id"] is None
    assert len(messages) == 1
    independent = PostgresDatabase(URL)
    try:
        reopened = AsyncStore(PostgresStore(independent, store.store_id, store.vault, store.admins))
        restarted_market = DurableCrashMarketplace(reopened)
        await reopened.recover()
        await asyncio.wait_for(ShopService(reopened, restarted_market).process(sale.id), 10)
        after = await reopened.order(sale.id)
        assert after["state"] == "delivered"
        assert after["delivery_message_id"] == messages[0][0]
        assert (after["stock_id"], after["delivery_cipher"]) == (
            before["stock_id"],
            before["delivery_cipher"],
        )
        assert await restarted_market.receipts(sale) == messages
        assert await reopened.stock_count(product) == 1
    finally:
        independent.close()
