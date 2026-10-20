"""Read-path regressions: query counts stay bounded as visible pages grow."""

from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

from shopbot.domain import Sale, utcnow
from tests.conftest import stocked
from tests.test_finance_wallet_sync import wallet_tx


def measured(store, callback):
    queries = []
    store.db.set_trace_callback(queries.append)
    try:
        value = callback()
    finally:
        store.db.set_trace_callback(None)
    return value, [query for query in queries if query.lstrip().upper().startswith("SELECT")]


def test_journal_page_loads_operations_and_postings_in_two_queries(shop):
    store, _, _ = shop
    for index in range(30):
        store.finance_add_expense(index + 1, "other", "Expense", "cash", str(uuid4()))
    ids = store.all("SELECT id FROM finance_operations ORDER BY id DESC LIMIT 20 OFFSET 3")
    expected = [store.finance_operation(row["id"]) for row in ids]
    actual, queries = measured(store, lambda: store.finance_list_operations(20, 3))
    assert actual == expected
    assert len(queries) == 2


def test_wallet_page_uses_latest_heads_in_three_queries(shop):
    store, _, _ = shop
    for page in range(3):
        store.finance_wallet_ingest_page(
            [wallet_tx(f"tx-{index}") for index in range(page * 20, (page + 1) * 20)],
            "" if not page else f"page-{page}",
            f"page-{page + 1}" if page < 2 else None,
        )
    store.finance_wallet_refresh_transaction(wallet_tx("tx-59", status="ROLLED_BACK"))
    result, queries = measured(store, lambda: store.finance_wallet_observations(50))
    assert len(queries) == 3
    assert result["total"] == 60
    assert len(result["entries"]) == 50
    assert result["entries"][0]["transaction_id"] == "tx-59"
    assert result["entries"][0]["status"] == "ROLLED_BACK"
    assert len({row["transaction_id"] for row in result["entries"]}) == 50


def test_purchase_batches_do_not_fetch_each_batch_again(shop):
    store, _, _ = shop
    product = store.create_product("Product", "account")
    for index in range(20):
        store.finance_create_batch(
            product, "main", f"Batch {index}", 3, 900, datetime.now(UTC).date().isoformat()
        )
    ids = store.all("SELECT id FROM finance_batches ORDER BY id DESC")
    expected = [store.finance_batch(row["id"]) for row in ids]
    actual, queries = measured(store, lambda: store.finance_batches(product))
    assert actual == expected
    assert len(queries) == 2


async def test_listing_batch_keeps_revisions_and_uses_three_queries(shop):
    store, _, _ = shop
    for _ in range(12):
        await stocked(shop)
    expected = [
        store.management_listing(row["id"])
        for row in store.all("SELECT id FROM listings ORDER BY id DESC")
    ]
    result, queries = measured(store, store.management_listings)
    assert result == expected
    assert len(result) == 12
    assert len(queries) == 3


async def test_republication_projection_matches_authoritative_candidate_checks(shop):
    store, _, _ = shop
    for index in range(12):
        product, sale = await stocked(shop, values=[f"unit-{index}:secret"])
        store.state(sale.id, "delivered")
        if index == 1:
            store.change_product(product, "enabled", False)
        if index == 2:
            store.clear_stock(product, 123)
        if index == 3:
            store.observe(replace(sale, id="pending"))
    expected = [
        candidate
        for row in store.all("SELECT id FROM listings ORDER BY id")
        if (candidate := store._republication_candidate(row["id"]))
    ]
    result, queries = measured(store, store.republication_candidates)
    assert result == expected
    assert len(result) == 9
    assert len(queries) == 2


def test_status_poll_updates_251_orders_in_two_batches_without_reissuing(shop):
    store, _, _ = shop
    sales = [
        Sale(str(index), "item", "chat", "Buyer", 90, "PAID", utcnow(), True)
        for index in range(251)
    ]
    for sale in sales:
        store.observe(sale)
    changes = [replace(sale, status="CONFIRMED") for sale in sales]
    changes.append(replace(sales[0], status="ROLLED_BACK"))  # latest duplicate wins
    queries = []
    store.db.set_trace_callback(queries.append)
    try:
        store.sync_market_statuses(changes)
    finally:
        store.db.set_trace_callback(None)
    assert len([query for query in queries if query.startswith("UPDATE orders")]) == 2
    assert store.order("0")["market_status"] == "ROLLED_BACK"
    assert store.order("250")["market_status"] == "CONFIRMED"
    assert {row["state"] for row in store.all("SELECT state FROM orders")} == {"received"}


def test_checkpoint_batch_is_bounded_and_keeps_missing_chats_distinct(shop):
    store, _, _ = shop
    import json

    for index in range(501):
        store.setting(
            f"buyer_messages:chat:{index}",
            json.dumps({"last_message_id": str(index), "since": utcnow()}),
        )
    expected = {str(index): store.setting(f"buyer_messages:chat:{index}") for index in range(501)}
    result, queries = measured(
        store, lambda: store.buyer_message_checkpoint_values([str(index) for index in range(502)])
    )
    assert result == expected
    assert len(queries) == 2
