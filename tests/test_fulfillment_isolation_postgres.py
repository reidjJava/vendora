"""Fulfillment RLS and refund reserve safety in a disposable PostgreSQL database."""

import asyncio
from dataclasses import replace
from uuid import uuid4

import psycopg
import pytest
from cryptography.fernet import InvalidToken
from psycopg import sql

from tests.test_fulfillment_crash_postgres import DurableCrashMarketplace
from tests.test_postgres import URL, setup_sale
from tests.test_postgres import database as database
from tests.test_postgres import tenants as tenants

pytestmark = pytest.mark.skipif(not URL, reason="Set TEST_DATABASE_URL to disposable PostgreSQL")


@pytest.mark.parametrize(
    "phase", ["unreserved", "reserved", "unknown_before", "unknown_after", "delivered"]
)
@pytest.mark.parametrize("status", ["ROLLED_BACK", "FAILED"])
async def test_refund_never_releases_reserved_or_potentially_exposed_inventory(
    tenants, phase, status
):
    _, store, _ = tenants
    product, _, service, sale = await setup_sale(store)
    market = DurableCrashMarketplace(store)
    service.marketplace = market
    if phase == "delivered":
        await service.process(sale.id)
    elif phase != "unreserved":
        reserved = await store.reserve(sale)
        if phase.startswith("unknown"):
            assert await store.prepare_delivery_send(sale.id, [])
            if phase == "unknown_after":
                await market.send_delivery(sale, store.vault.decrypt(reserved["delivery_cipher"]))
            await store.state(sale.id, "uncertain", "Synthetic lost acknowledgement")
    before = await store.order(sale.id)
    messages = await market.receipts(sale)
    refunded = replace(sale, status=status)
    await market._save(refunded)
    await store.observe(refunded)
    await service.process(sale.id)
    after = await store.order(sale.id)
    assert after["state"] == ("delivered" if phase == "delivered" else "cancelled")
    assert after["market_status"] == status
    assert after["stock_id"] == before["stock_id"]
    assert after["delivery_cipher"] == before["delivery_cipher"]
    assert after["delivery_checkpoint"] == before["delivery_checkpoint"]
    if before["stock_id"] is not None:
        stock = await store.one("SELECT state FROM stock WHERE id=?", (before["stock_id"],))
        assert stock["state"] in {"reserved", "sold"}
    assert await store.stock_count(product) == (2 if phase == "unreserved" else 1)
    imported = await store.import_stock(product, ["same-login:same-password"], store.admins[0])
    assert imported["added"] == imported["restored"] == 0
    if phase != "unreserved":
        assert imported["unavailable"] == 1
    # A later PAID event, including an explicit retry, cannot revive a terminal
    # order or allocate the credentials to another buyer.
    await market._save(sale)
    await service.process(sale.id)
    await service.process(sale.id, manual_retry=True, actor=store.admins[0])
    assert await market.receipts(sale) == messages
    assert (await store.order(sale.id))["stock_id"] == before["stock_id"]


async def test_refund_while_http_waits_preserves_receipt_and_sold_stock(tenants, monkeypatch):
    _, store, _ = tenants
    product, _, service, sale = await setup_sale(store)
    market = DurableCrashMarketplace(store)
    service.marketplace = market
    entered, release = asyncio.Event(), asyncio.Event()
    original_send = market.send_delivery
    original_mark = market.mark_sent

    async def pending_response(current, text):
        receipt = await original_send(current, text)
        entered.set()
        await release.wait()
        return receipt

    async def reject_status_after_refund(current):
        if (await market.sale(current.id)).status == "ROLLED_BACK":
            raise ValueError("Synthetic status conflict after refund")
        await original_mark(current)

    monkeypatch.setattr(market, "send_delivery", pending_response)
    monkeypatch.setattr(market, "mark_sent", reject_status_after_refund)
    task = asyncio.create_task(service.process(sale.id))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        await market._save(replace(sale, status="ROLLED_BACK"))
    finally:
        release.set()
        with pytest.raises(ValueError, match="status conflict"):
            await asyncio.wait_for(task, 5)
    receipt = (await store.order(sale.id))["delivery_message_id"]
    assert receipt
    await service.process(sale.id)
    order = await store.order(sale.id)
    assert order["state"] == "cancelled" and order["delivery_message_id"] == receipt
    assert (await store.one("SELECT state FROM stock WHERE id=?", (order["stock_id"],)))[
        "state"
    ] == "sold"
    assert len(await market.receipts(sale)) == 1
    assert await store.stock_count(product) == 1


@pytest.mark.parametrize("phase", ["partial_unknown", "delivered"])
async def test_forced_rls_isolates_delivery_plans_receipts_stock_and_financial_rows(
    database, tenants, phase
):
    _, alice, bob = tenants
    shared_id = str(uuid4())
    orders = []
    for store in (alice, bob):
        product, _, service, original = await setup_sale(store)
        sale = replace(original, id=shared_id, chat_id="same-chat-in-two-shops")
        market = DurableCrashMarketplace(store)
        service.marketplace = market
        await market._save(sale)
        await store.observe(sale)
        await store.change_product(product, "template", "A" * 1000 + "\n{payload}")
        if phase == "delivered":
            await service.process(sale.id)
        else:
            await store.reserve(sale)
            await store.prepare_delivery_parts(sale.id)
            assert await store.claim_delivery_part(sale.id, 0, [])
            receipt = await market.send_delivery(sale, "A" * 1000)
            await store.confirm_delivery_part(sale.id, 0, receipt)
            assert await store.claim_delivery_part(sale.id, 1, [])
            await store.state(sale.id, "uncertain", "Synthetic missing second receipt")
        await store.finance_add_expense(101, "other", "Synthetic expense", "cash", str(uuid4()))
        orders.append(await store.order(sale.id))
    assert orders[0]["delivery_cipher"] != orders[1]["delivery_cipher"]
    assert orders[0]["delivery_checkpoint"] != orders[1]["delivery_checkpoint"]
    with pytest.raises(InvalidToken):
        bob.vault.decrypt(orders[0]["delivery_cipher"])

    tables = ("orders", "stock", "finance_sale_costs", "finance_operations", "finance_postings")
    for store, foreign in ((alice, bob), (bob, alice)):
        with database.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT set_config('shopbot.store_id',%s,true)", (str(store.store_id),))
            for table in tables:
                rows = conn.execute(
                    sql.SQL("SELECT * FROM {}").format(sql.Identifier(table))
                ).fetchall()
                assert rows and {row["store_id"] for row in rows} == {store.store_id}
                assert not conn.execute(
                    sql.SQL("SELECT * FROM {} WHERE store_id=%s").format(sql.Identifier(table)),
                    (foreign.store_id,),
                ).fetchall()
                changed = conn.execute(
                    sql.SQL(
                        "UPDATE {} SET store_id=store_id WHERE store_id=%s RETURNING id"
                    ).format(sql.Identifier(table)),
                    (foreign.store_id,),
                ).fetchall()
                assert changed == []
    with database.platform() as conn:
        for table in tables:
            assert (
                conn.execute(sql.SQL("SELECT * FROM {}").format(sql.Identifier(table))).fetchall()
                == []
            )
            policy = conn.execute(
                "SELECT relrowsecurity,relforcerowsecurity FROM pg_class WHERE relname=%s",
                (table,),
            ).fetchone()
            assert policy["relrowsecurity"] and policy["relforcerowsecurity"]
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with database.platform() as conn:
            conn.execute("SELECT set_config('shopbot.store_id',%s,true)", (str(bob.store_id),))
            conn.execute(
                "INSERT INTO stock(store_id,product_id,cipher,fingerprint,created_at) "
                "VALUES (%s,%s,%s,%s,%s)",
                (alice.store_id, orders[0]["product_id"], "synthetic", str(uuid4()), "now"),
            )
    assert await alice.order(shared_id) == orders[0]
    assert await bob.order(shared_id) == orders[1]
