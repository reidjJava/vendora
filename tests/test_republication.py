from dataclasses import replace
from unittest.mock import AsyncMock

import httpx
import pytest

from shopbot.playerok.republication import republish_after_sales
from shopbot.playerok.service import ShopService
from tests.conftest import stocked
from tests.test_playerok_adapter import adapter as adapter
from tests.test_playerok_adapter import wire


async def delivered_listing(shop, values=None):
    store, market, service = shop
    product, sale = await stocked(shop, values=values)
    await service.process(sale.id)
    store.setting(f"mock:lot:{sale.item_id}", "SOLD")
    return product, sale


async def test_tick_republishes_sold_listing_once_per_fulfilled_purchase_without_bump_schedule(
    shop,
):
    store, market, service = shop
    product, first = await delivered_listing(shop, ["one:secret", "two:secret", "three:secret"])
    market.republish = AsyncMock(wraps=market.republish)
    market.send_delivery = AsyncMock(wraps=market.send_delivery)
    assert store.due_bumps() == []
    await service.tick()
    market.republish.assert_awaited_once_with(first.item_id)
    assert store.stock_count(product) == 2
    assert (await market.resolve_lot(first.item_id)).status == "APPROVED"
    await service.tick()
    market.republish.assert_awaited_once()
    market.send_delivery.assert_not_awaited()
    second = await market.create_sale(first.item_id)
    store.setting(f"mock:lot:{first.item_id}", "SOLD")
    await service.tick()
    assert market.republish.await_count == 2
    assert store.order(second.id)["state"] == "delivered"
    assert store.stock_count(product) == 1


@pytest.mark.parametrize(
    "guard", ["empty", "paused", "listing", "product", "pending", "foreign", "stopped", "active"]
)
async def test_republication_respects_inventory_pauses_ownership_and_manual_discontinuation(
    shop, guard
):
    store, market, service = shop
    product, sale = await delivered_listing(shop)
    if guard == "empty":
        store.clear_stock(product, 123)
    elif guard == "paused":
        store.setting("fulfillment_paused", "1")
    elif guard == "listing":
        store.change_listing(store.listings(product)[0]["id"], enabled=False)
    elif guard == "product":
        store.change_product(product, "enabled", False)
    elif guard == "pending":
        store.observe(await market.create_sale(sale.item_id))
    elif guard == "foreign":
        lot = await market.resolve_lot(sale.item_id)
        market.resolve_lot = AsyncMock(return_value=replace(lot, owned=False))
    elif guard in {"stopped", "active"}:
        store.setting(
            f"mock:lot:{sale.item_id}", "DISCONTINUED" if guard == "stopped" else "APPROVED"
        )
    market.republish = AsyncMock()
    await republish_after_sales(service)
    market.republish.assert_not_awaited()


@pytest.mark.parametrize("applied", [False, True])
async def test_lost_republication_response_is_reconciled_after_restart_without_resending(
    shop, applied
):
    store, market, service = shop
    product, sale = await delivered_listing(shop)
    listing = store.listings(product)[0]
    original = market.republish

    async def lost_response(item_id):
        if applied:
            await original(item_id)
        raise TimeoutError("private transport error")

    market.republish = AsyncMock(side_effect=lost_response)
    await republish_after_sales(service)
    assert store.republication_checkpoint(listing["id"])["state"] == "uncertain"
    restarted = ShopService(store, market)
    await republish_after_sales(restarted)
    await republish_after_sales(restarted)
    market.republish.assert_awaited_once_with(sale.item_id)
    assert store.republication_checkpoint(listing["id"])["state"] == (
        "confirmed" if applied else "uncertain"
    )
    assert store.order(sale.id)["state"] == "delivered"


@pytest.mark.parametrize("change", ["stock", "stop"])
async def test_republication_rechecks_conditions_after_remote_listing_read(shop, change):
    store, market, service = shop
    product, _ = await delivered_listing(shop)
    original = market.resolve_lot

    async def changed(reference):
        lot = await original(reference)
        if change == "stock":
            store.clear_stock(product, 123)
        else:
            service.active = False
        return lot

    market.resolve_lot = changed
    market.republish = AsyncMock()
    await republish_after_sales(service)
    market.republish.assert_not_awaited()


async def test_link_product_can_be_republished_without_unique_stock(shop):
    store, market, service = shop
    product, sale = await stocked(shop, kind="link")
    await service.process(sale.id)
    store.setting(f"mock:lot:{sale.item_id}", "SOLD")
    market.republish = AsyncMock(wraps=market.republish)
    assert store.stock_count(product) == 0
    await service.tick()
    market.republish.assert_awaited_once_with(sale.item_id)


async def test_interrupted_republication_claim_is_not_repeated_after_restart(shop):
    store, market, _ = shop
    product, sale = await delivered_listing(shop)
    listing_id = store.listings(product)[0]["id"]
    assert store.claim_republication(listing_id, sale.id)
    market.republish = AsyncMock()
    await republish_after_sales(ShopService(store, market))
    market.republish.assert_not_awaited()
    assert store.republication_checkpoint(listing_id)["state"] == "uncertain"
    notices = store.all(
        "SELECT text FROM outbox WHERE event_key=?", (f"order:{sale.id}:republication",)
    )
    assert len(notices) == 2


@pytest.mark.parametrize(
    "status,owned,writes",
    [("SOLD", True, 1), ("APPROVED", True, 0), ("SOLD", False, 0), ("DISCONTINUED", True, 0)],
)
async def test_adapter_publishes_own_sold_item_with_verified_free_tariff(
    adapter, status, owned, writes
):
    import json

    item_id = "11111111-1111-4111-8111-111111111111"
    mutations = []

    def handler(request):
        assert request.url.path == "/graphql"
        body = json.loads(request.content)
        operation = body["operationName"]
        if operation == "Item":
            assert body["variables"]["id"] == item_id
            return httpx.Response(
                200,
                json={
                    "data": {
                        "item": {
                            "id": item_id,
                            "price": 90,
                            "status": status,
                            "user": {"id": "seller" if owned else "foreign"},
                        }
                    }
                },
            )
        if operation == "ItemPriorityStatuses":
            assert body["variables"] == {"itemId": item_id, "price": 90}
            return httpx.Response(
                200,
                json={
                    "data": {
                        "itemPriorityStatuses": [
                            {"id": "premium", "type": "PREMIUM", "price": 25},
                            {"id": "missing-price", "type": "DEFAULT"},
                            {"id": "free", "type": "DEFAULT", "price": 0},
                        ]
                    }
                },
            )
        assert operation == "PublishItem"
        assert body["variables"]["input"] == {
            "itemId": item_id,
            "priorityStatuses": ["free"],
            "transactionProviderId": "LOCAL",
        }
        mutations.append(request)
        return httpx.Response(200, json={"data": {"publishItem": {"id": item_id}}})

    client, original = wire(adapter, handler)
    try:
        if not owned or status not in {"SOLD", "APPROVED"}:
            with pytest.raises(ValueError):
                await adapter.republish(item_id)
        else:
            await adapter.republish(item_id)
        assert len(mutations) == writes
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


@pytest.mark.parametrize(
    "tariffs",
    [
        [],
        [{"id": "premium", "type": "PREMIUM", "price": 25}],
        [{"id": "premium-free", "type": "PREMIUM", "price": 0}],
        [{"id": "default-paid", "type": "DEFAULT", "price": 25}],
        [{"id": "missing-price", "type": "DEFAULT"}],
        [{"id": "null-price", "type": "DEFAULT", "price": None}],
        [{"type": "DEFAULT", "price": 0}],
        [{"id": "fractional-price", "type": "DEFAULT", "price": 0.001}],
    ],
)
async def test_adapter_does_not_publish_without_verified_free_default_tariff(adapter, tariffs):
    import json

    item_id = "11111111-1111-4111-8111-111111111111"
    operations = []

    def handler(request):
        assert request.url.path == "/graphql"
        body = json.loads(request.content)
        operation = body["operationName"]
        operations.append(operation)
        if operation == "Item":
            data = {
                "item": {
                    "id": item_id,
                    "price": 90,
                    "status": "SOLD",
                    "user": {"id": "seller"},
                }
            }
        else:
            assert operation == "ItemPriorityStatuses"
            data = {"itemPriorityStatuses": tariffs}
        return httpx.Response(200, json={"data": data})

    client, original = wire(adapter, handler)
    try:
        with pytest.raises(ValueError):
            await adapter.republish(item_id)
        assert operations == ["Item", "ItemPriorityStatuses"]
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()
