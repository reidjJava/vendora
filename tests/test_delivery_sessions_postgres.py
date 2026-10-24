"""Real advisory sessions and independent worker pools; never call Playerok."""

import asyncio

import pytest

from shopbot.async_store import AsyncStore
from shopbot.playerok.service import ShopService
from shopbot.postgres import PostgresDatabase, PostgresStore
from tests.test_postgres import URL, setup_sale
from tests.test_postgres import database as database
from tests.test_postgres import tenants as tenants

pytestmark = pytest.mark.skipif(not URL, reason="Set TEST_DATABASE_URL to disposable PostgreSQL")


@pytest.mark.parametrize("manual_retry", [False, True])
@pytest.mark.parametrize("multipart", [False, True])
async def test_independent_pools_cannot_retry_inflight_send_or_block_other_chats(
    database, tenants, monkeypatch, manual_retry, multipart
):
    _, store, _ = tenants
    product, market, first, sale = await setup_sale(store)
    if multipart:
        await store.change_product(product, "template", "x" * 1000 + "\n{payload}")
    other_sale = await market.create_sale(sale.item_id)
    await store.observe(other_sale)
    independent_db = PostgresDatabase(URL)
    other_store = AsyncStore(
        PostgresStore(independent_db, store.store_id, store.vault, store.admins)
    )
    second = ShopService(other_store, market)
    entered, release = asyncio.Event(), asyncio.Event()
    attempts = []
    messages = []

    async def receipts(current, text):
        return [
            message_id
            for deal_id, message_id, body in messages
            if deal_id == current.id and body == text
        ]

    async def blocked_send(current, text):
        attempts.append(current.id)
        if current.id == sale.id and attempts.count(sale.id) == 1:
            entered.set()
            await release.wait()
        # Each remote part has its own ID, including repeated text. The basic
        # single-message fake intentionally uses only one ID per deal.
        message_id = f"part-{len(messages)}"
        messages.append((current.id, message_id, text))
        return message_id

    monkeypatch.setattr(market, "send_delivery", blocked_send)
    monkeypatch.setattr(market, "delivery_message_ids", receipts)
    running = asyncio.create_task(first.process(sale.id))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        before = await store.order(sale.id)
        await asyncio.wait_for(
            second.process(sale.id, manual_retry=manual_retry, actor=store.admins[0]), 5
        )
        assert attempts == [sale.id]
        assert await other_store.order(sale.id) == before
        # A separate chat remains available while the first HTTP request waits.
        await asyncio.wait_for(second.process(other_sale.id), 5)
        assert (await other_store.order(other_sale.id))["state"] == "delivered"
        assert attempts.count(sale.id) == 1
    finally:
        release.set()
        try:
            await asyncio.wait_for(running, 5)
        finally:
            independent_db.close()
    assert (await store.order(sale.id))["state"] == "delivered"
    assert attempts.count(sale.id) == (2 if multipart else 1)
    assert await store.stock_count(product) == 0


async def test_advisory_delivery_session_is_tenant_scoped_and_holds_no_transaction(
    database, tenants
):
    _, alice, bob = tenants
    async with alice.delivery_session("shared-chat") as first:
        assert first
        async with alice.delivery_session("shared-chat") as duplicate:
            assert not duplicate
        async with alice.delivery_session("another-chat") as another:
            assert another
        async with bob.delivery_session("shared-chat") as other_tenant:
            assert other_tenant

    # Inspect the actual dedicated session while it owns the advisory lock.
    lease = await asyncio.to_thread(alice.backend.delivery_lease, "check-transaction")
    try:
        assert lease.acquired
        with database.platform() as conn:
            row = conn.execute(
                "SELECT state,xact_start FROM pg_stat_activity WHERE pid=%s",
                (lease.connection.info.backend_pid,),
            ).fetchone()
        assert row["state"] == "idle"
        assert row["xact_start"] is None
    finally:
        await asyncio.to_thread(lease.close)
    async with alice.delivery_session("shared-chat") as reacquired:
        assert reacquired


@pytest.mark.parametrize("remote_sent", [False, True])
async def test_cancelled_session_releases_lock_and_recovers_without_second_send(
    database, tenants, monkeypatch, remote_sent
):
    _, store, _ = tenants
    product, market, first, sale = await setup_sale(store)
    entered = asyncio.Event()
    attempts = 0
    original_send = market.send_delivery

    async def interrupted_send(current, text):
        nonlocal attempts
        attempts += 1
        if remote_sent:
            await original_send(current, text)
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(market, "send_delivery", interrupted_send)
    task = asyncio.create_task(first.process(sale.id))
    try:
        await asyncio.wait_for(entered.wait(), 5)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 5)
    reserved = await store.order(sale.id)
    assert reserved["state"] == "uncertain"
    independent_db = PostgresDatabase(URL)
    try:
        reopened = AsyncStore(
            PostgresStore(independent_db, store.store_id, store.vault, store.admins)
        )
        await reopened.recover()
        await asyncio.wait_for(ShopService(reopened, market).process(sale.id), 5)
        current = await reopened.order(sale.id)
        assert current["state"] == ("delivered" if remote_sent else "uncertain")
        assert current["stock_id"] == reserved["stock_id"]
        assert attempts == 1
        assert await reopened.stock_count(product) == 1
    finally:
        independent_db.close()
