from dataclasses import replace
from unittest.mock import AsyncMock

import httpx
import pytest

from shopbot.playerok.service import ShopService
from tests.test_bonuses import configure
from tests.test_finance_profit import transaction
from tests.test_playerok_adapter import adapter as adapter
from tests.test_playerok_adapter import wire
from tests.test_republication import enable_premium


async def historical_sale(shop, status="CONFIRMED", **changes):
    store, market, service = shop
    product = store.create_product("History", "account")
    await service.bind(product, "demo:history", 123)
    store.add_stock(product, ["unused:password", "another:password"], 123)
    sale = await market.create_sale("demo:history")
    wallet = {
        **transaction("historical-payment", status="PROCESSING"),
        "created_at": "2026-10-15T23:22:25Z",
        "completed_at": None,
        "item_id": sale.item_id,
    }
    sale = replace(
        sale,
        status=status,
        created_at="2026-10-15T23:22:25Z",
        completed_at="2026-10-17T10:47:13Z" if status == "CONFIRMED" else "",
        wallet_transaction=wallet,
        **changes,
    )
    await market._save(sale)
    return product, sale


@pytest.mark.parametrize("status", ["SENT", "CONFIRMED", "ROLLED_BACK", "FAILED"])
async def test_tick_imports_history_without_reissuing_stock_bonuses_or_premium(shop, status):
    store, market, service = shop
    product, sale = await historical_sale(shop, status)
    configure(store, product)
    store.bonus_import(product, ["unused-gift"], 123)
    enable_premium(store, product)
    market.send_delivery = AsyncMock(
        side_effect=AssertionError("Historical goods must not be sent")
    )
    market.republish = AsyncMock(side_effect=AssertionError("History must not buy Premium"))
    notifications = store.all("SELECT * FROM outbox")
    # Even a recent history record after rule activation must not qualify for a bonus.
    store.db.execute(
        "UPDATE bonus_rules SET activated_at='2026-01-01' WHERE product_id=?", (product,)
    )
    for _ in range(2):
        await service.tick()
        await service.process(sale.id, manual_retry=True, actor=123)
        row = store.order(sale.id)
        assert row["history_imported"] == 1
        assert row["product_id"] == product
        assert row["market_status"] == status
        assert row["stock_id"] is row["delivery_cipher"] is None
        assert store.management_orders()["orders"][0]["id"] == sale.id
        assert store.management_order(sale.id)["history_imported"] == 1
        assert store.stock_count(product) == 2
        assert store.bonus_details(product)["available"] == 1
        assert store.bonus_candidates() == []
        assert store.republication_candidates() == []
        assert store.bonus_prepare(sale.id, store.bonus_details(product)["revision"]) is None
        assert store.reserve(sale)["stock_id"] is None
        assert store.all("SELECT * FROM outbox") == notifications
    assert len(store.all("SELECT * FROM orders")) == 1
    assert len(store.all("SELECT * FROM finance_sale_costs")) == 1
    assert store.finance_snapshot_sale_cost(sale.id)["cost_cents"] is None
    market.send_delivery.assert_not_awaited()
    market.republish.assert_not_awaited()


async def test_history_appears_on_buyer_day_and_uses_owner_confirmed_historical_cost(shop):
    store, _, service = shop
    product, sale = await historical_sale(shop)
    store.finance_set_product_cost(product, "main", "fixed", 9900, 0, 123)
    await service.tick()
    report = store.finance_profit_period("2026-10-16", "2026-10-18", {})
    assert report["net_sales_cents"] == 7200
    assert report["profit_cents"] is None
    assert report["issues"]["missing_costs"] == 1
    store.finance_set_delivery_cost(sale.id, "main", 400, 0, 123)
    await service.tick()
    report = store.finance_profit_period("2026-10-16", "2026-10-18", {})
    assert report["profit_cents"] == 6800
    assert report["daily"]["2026-10-17"]["profit_cents"] == 6800
    assert report["daily"]["2026-10-16"]["profit_cents"] == 0
    assert store.stock_count(product) == 2


async def test_sent_history_waits_for_buyer_even_if_wallet_has_released_funds(shop):
    store, market, service = shop
    _, sale = await historical_sale(shop, "SENT")
    sale = replace(
        sale,
        wallet_transaction={
            **sale.wallet_transaction,
            "status": "CONFIRMED",
            "completed_at": "2026-10-18T12:00:00Z",
        },
    )
    await market._save(sale)
    await service.tick()
    store.finance_set_delivery_cost(sale.id, "main", 400, 0, 123)
    data = store.finance_profit_period("2026-10-15", "2026-10-20", {})
    assert data["net_sales_cents"] == 0
    assert data["profit_cents"] is None
    await market._save(replace(sale, status="CONFIRMED", completed_at="2026-10-19T12:00:00Z"))
    await service.tick()
    data = store.finance_profit_period("2026-10-15", "2026-10-20", {})
    assert data["profit_cents"] == 6800
    assert data["daily"]["2026-10-19"]["net_receipts_cents"] == 7200


async def test_newer_external_history_does_not_republish_an_older_bot_order(shop):
    store, _, _ = shop
    _, history = await historical_sale(shop)
    old = replace(history, id="old-bot-order", status="PAID", created_at="2026-10-01T12:00:00Z")
    store.observe(old)
    store.db.execute("UPDATE orders SET state='delivered' WHERE id=?", (old.id,))
    store.import_sales_history([history])
    listing = store.listings(store.order(history.id)["product_id"])[0]
    assert store.republication_candidates() == []
    assert store._republication_candidate(listing["id"]) is None


async def test_existing_bot_fulfillment_and_foreign_history_are_preserved(shop):
    store, market, service = shop
    product, sale = await historical_sale(shop)
    normal = replace(sale, status="PAID", wallet_transaction=None, completed_at="")
    store.observe(normal)
    before = store.order(sale.id)
    await market._save(replace(sale, seller_owned=False))
    assert store.import_sales_history([replace(sale, id="foreign", seller_owned=False)]) == []
    assert store.order("foreign") is None
    assert store.import_sales_history([sale]) == []
    assert store.order(sale.id) == before
    assert store.finance_delivery_costs()["total"] == 0
    assert store.stock_count(product) == 2


async def test_paginated_playerok_history_keeps_original_listing_without_snapshot_lookup(
    adapter, shop
):
    import json

    store, _, previous = shop
    product = store.create_product("Past sale", "account")
    await previous.bind(product, "demo:original", 123)
    operations = []

    def handler(request):
        body = json.loads(request.content)
        operations.append(body["operationName"])
        assert body["operationName"] == "Deals"
        assert "completedAt" in body["query"] and "itemId" in body["query"]
        after = body["variables"]["pagination"].get("after")
        index = 2 if after else 1
        return httpx.Response(
            200,
            json={
                "data": {
                    "deals": {
                        "edges": [
                            {
                                "node": {
                                    "id": f"historical-{index}",
                                    "direction": "OUT",
                                    "status": "CONFIRMED",
                                    "createdAt": f"2026-10-1{index}T12:00:00Z",
                                    "completedAt": f"2026-10-1{index + 5}T12:05:00Z",
                                    "item": {
                                        "id": f"snapshot-{index}",
                                        "slug": "unavailable-copy",
                                        "price": 90,
                                        "name": "Historical purchase",
                                        "user": {"id": "seller"},
                                    },
                                    "user": {"username": "Buyer"},
                                    "chat": {"id": f"chat-{index}"},
                                    "transaction": {
                                        "id": f"payment-{index}",
                                        "itemId": "demo:original",
                                        "operation": "SELL",
                                        "direction": "IN",
                                        "status": "CONFIRMED",
                                        "value": 72,
                                        "fee": 18,
                                        "createdAt": f"2026-10-1{index}T12:00:00Z",
                                        "completedAt": "2026-10-20T12:00:00Z",
                                    },
                                }
                            }
                        ],
                        "pageInfo": {"hasNextPage": not after, "endCursor": "second"},
                    }
                }
            },
        )

    client, original = wire(adapter, handler)
    try:
        service = ShopService(store, adapter)
        for _ in range(2):
            await service.tick()
        assert operations == ["Deals"] * 4
        assert store.management_orders()["next_offset"] is None
        assert len(store.management_orders()["orders"]) == 2
        for row in store.all("SELECT * FROM orders"):
            assert row["item_id"] == "demo:original"
            assert row["product_id"] == product
        report = store.finance_profit_period("2026-10-16", "2026-10-20", {})
        assert report["net_sales_cents"] == 14400
        assert report["daily"]["2026-10-16"]["net_receipts_cents"] == 7200
        assert report["daily"]["2026-10-17"]["net_receipts_cents"] == 7200
        assert report["daily"]["2026-10-20"]["net_receipts_cents"] == 0
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()
