"""Validate bulk read/update paths under PostgreSQL RLS and real query plans."""

from dataclasses import replace
from uuid import uuid4

import pytest

from tests.test_finance_wallet_sync import wallet_tx
from tests.test_postgres import URL, setup_sale
from tests.test_postgres import database as database
from tests.test_postgres import tenants as tenants

pytestmark = pytest.mark.skipif(not URL, reason="Use disposable PostgreSQL")


async def test_bulk_finance_listing_and_status_paths_preserve_tenant_isolation(tenants):
    _, first, second = tenants
    expected = []
    for index, store in enumerate((first, second), 1):
        product, _, _, sale = await setup_sale(store)
        await store.finance_add_expense(
            index * 100, "other", f"private-{index}", "cash", str(uuid4())
        )
        await store.finance_create_batch(
            product, "main", f"batch-{index}", 1, index * 100, "2026-10-20"
        )
        await store.finance_wallet_ingest_page(
            [wallet_tx("shared-tx", value=index * 100)], "", None
        )
        await store.finance_wallet_match(sale.id, "shared-tx")
        await store.state(sale.id, "delivered")
        await store.sync_market_statuses([replace(sale, status="ROLLED_BACK")])
        assert (await store.order(sale.id))["market_status"] == "ROLLED_BACK"
        assert (await store.order(sale.id))["state"] == "delivered"
        expected.append((product, sale.id))
    for index, store in enumerate((first, second), 1):
        product, deal = expected[index - 1]
        other_product, other_deal = expected[2 - index]
        operations = await store.finance_list_operations()
        assert all(row["memo"] != f"private-{3 - index}" for row in operations)
        assert all(row["postings"] for row in operations)
        wallet = await store.finance_wallet_observations()
        assert wallet["total"] == 1
        assert wallet["entries"][0]["value_cents"] == index * 100
        assert wallet["entries"][0]["matched_deal_id"] == deal
        assert (await store.finance_batches(product))[0]["title"] == f"batch-{index}"
        assert {row["product_id"] for row in await store.management_listings()} == {product}
        assert {row["deal_id"] for row in await store.republication_candidates()} == {deal}
        assert await store.order(other_deal) is None
        with pytest.raises(ValueError):
            await store.finance_batches(other_product)


async def test_order_page_indexes_avoid_sorting_large_tenant_history(tenants):
    _, store, _ = tenants
    backend = store.backend
    with backend.db.operation():
        conn = backend.db._connection.get()
        conn.execute("""
            INSERT INTO orders(id,item_id,chat_id,buyer,amount,market_status,state,
                               created_at,updated_at)
            SELECT 'plan-'||n,CASE WHEN n%100=0 THEN 'plan-item' ELSE 'other-'||(n%100) END,
                       'plan-chat','Buyer',90,
                   CASE WHEN n%2=0 THEN 'CONFIRMED' ELSE 'ROLLED_BACK' END,'delivered',
                   to_char('2026-10-20T00:00:00Z'::timestamptz-n*interval '1 second',
                           'YYYY-MM-DD"T"HH24:MI:SS')||'+00:00','2026-10-20T00:00:00+00:00'
            FROM generate_series(1,6000) n
        """)
        conn.execute("ANALYZE orders")
        for where, index in (
            ("", "orders_created_page"),
            ("WHERE market_status='CONFIRMED'", "orders_market_page"),
            ("WHERE item_id='plan-item' AND state='delivered'", "orders_listing_state_date"),
        ):
            plan = conn.execute(
                f"EXPLAIN (FORMAT JSON) SELECT id FROM orders {where} "
                "ORDER BY created_at DESC,id DESC LIMIT 21"
            ).fetchone()["QUERY PLAN"][0]["Plan"]
            nodes, pending = [], [plan]
            while pending:
                node = pending.pop()
                nodes.append(node)
                pending.extend(node.get("Plans", []))
            assert index in {node.get("Index Name") for node in nodes}, plan
            assert not any(node["Node Type"] == "Sort" for node in nodes), plan
