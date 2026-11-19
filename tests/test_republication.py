import json
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest

from shopbot.domain import Promotion
from shopbot.playerok.republication import republish_after_sales
from shopbot.playerok.service import ShopService
from shopbot.republication import REPUBLICATION_CONFIRMATION_GRACE_SECONDS
from shopbot.store import Store
from tests.conftest import stocked
from tests.test_playerok_adapter import adapter as adapter
from tests.test_playerok_adapter import wire


async def delivered_listing(shop, values=None):
    store, market, service = shop
    product, sale = await stocked(shop, values=values)
    await service.process(sale.id)
    store.setting(f"mock:lot:{sale.item_id}", "SOLD")
    return product, sale


def enable_premium(store, product, *, limit=2500, budget=10000):
    current = store.catalog_product(product)
    store.catalog_save(
        product,
        {"republication_mode": "premium", "republication_max_cost": limit},
        current["revision"],
        123,
    )
    store.setting("daily_bump_budget", str(budget))


def age_republication(store, listing_id):
    checkpoint = store.republication_checkpoint(listing_id)
    past = (
        datetime.now(UTC) - timedelta(seconds=REPUBLICATION_CONFIRMATION_GRACE_SECONDS + 1)
    ).isoformat()
    for key in ("attempted_at", "published_at", "updated_at"):
        if key in checkpoint:
            checkpoint[key] = past
    store.setting(f"republication:{listing_id}", json.dumps(checkpoint))


@pytest.mark.parametrize("budget,legacy_limit", [(0, 0), (0, 50), (10000, 2500)])
async def test_premium_republication_ignores_bump_budget_and_legacy_limit_once(
    shop, budget, legacy_limit
):
    store, market, service = shop
    product, sale = await delivered_listing(shop)
    enable_premium(store, product, budget=budget, limit=legacy_limit)
    market.republish = AsyncMock(wraps=market.republish)
    await republish_after_sales(service)
    await republish_after_sales(service)
    market.republish.assert_awaited_once_with(
        sale.item_id, premium=Promotion("demo-publish-premium", 100)
    )
    operations = store.all("SELECT * FROM promotions")
    assert len(operations) == 1
    assert operations[0]["cost"] == 100 and operations[0]["state"] == "succeeded"
    assert operations[0]["purpose"] == "republication"
    assert store.management_budget()["spent"] == 0


async def test_missing_free_tariff_does_not_claim_publish_or_block_later_premium(shop):
    store, market, service = shop
    product, sale = await delivered_listing(shop)
    listing_id = store.listings(product)[0]["id"]
    original_offer = market.republication_offer
    market.republication_offer = AsyncMock(
        side_effect=ValueError("Playerok не предложил бесплатный тариф повторной публикации")
    )
    market.republish = AsyncMock(wraps=market.republish)
    await republish_after_sales(service)
    await republish_after_sales(service)
    market.republish.assert_not_awaited()
    assert store.republication_checkpoint(listing_id) is None
    assert store.all("SELECT id FROM promotions") == []
    notices = store.all(
        "SELECT text FROM outbox WHERE event_key=?",
        (f"order:{sale.id}:republication-unavailable",),
    )
    assert len(notices) == 2  # One notice per administrator, including repeated ticks.
    assert all("бесплатный тариф" in row["text"] for row in notices)
    assert not store.all(
        "SELECT id FROM outbox WHERE event_key=?", (f"order:{sale.id}:republication",)
    )
    enable_premium(store, product)
    market.republication_offer = original_offer
    await republish_after_sales(service)
    market.republish.assert_awaited_once_with(
        sale.item_id, premium=Promotion("demo-publish-premium", 100)
    )
    assert store.republication_checkpoint(listing_id)["state"] == "confirmed"


async def test_republication_does_not_use_bump_allowance_and_bumps_keep_their_limit(shop):
    store, _, service = shop
    product, _ = await delivered_listing(shop)
    enable_premium(store, product, budget=100)
    await republish_after_sales(service)
    other, _ = await stocked(shop)
    listing = store.listings(other)[0]["id"]
    store.set_bump_cost(listing, 100, 123)
    bump = store.claim_promotion(listing, 100)
    store.promotion_result(bump, "succeeded")
    assert store.management_budget()["spent"] == 100
    assert sum(row["cost"] for row in store.all("SELECT cost FROM promotions")) == 200
    third, _ = await stocked(shop)
    third_listing = store.listings(third)[0]["id"]
    store.set_bump_cost(third_listing, 100, 123)
    with pytest.raises(ValueError, match="бюджет"):
        store.claim_promotion(third_listing, 100)


async def test_legacy_republication_payment_is_retained_outside_bump_budget(shop, tmp_path):
    store, _, service = shop
    product, _ = await delivered_listing(shop)
    enable_premium(store, product)
    await republish_after_sales(service)
    path = tmp_path / "old-promotions.sqlite3"
    with sqlite3.connect(path) as legacy:
        store.db.backup(legacy)
        legacy.execute("ALTER TABLE promotions DROP COLUMN purpose")
    upgraded = Store(path, store.vault, store.admins)
    try:
        assert upgraded.all("SELECT cost,state,purpose FROM promotions") == [
            {"cost": 100, "state": "succeeded", "purpose": "republication"}
        ]
        assert upgraded.management_budget()["spent"] == 0
    finally:
        upgraded.close()


@pytest.mark.parametrize("guard", ["policy", "pending", "stopped"])
async def test_premium_republication_rechecks_policy_and_pending_operations_before_sending(
    shop, guard
):
    store, market, service = shop
    product, sale = await delivered_listing(shop)
    enable_premium(store, product)
    original = market.republication_offer

    async def changed(*args):
        offer = await original(*args)
        if guard == "policy":
            current = store.catalog_product(product)
            store.catalog_save(
                product,
                {"republication_mode": "free"},
                current["revision"],
                123,
            )
        elif guard == "pending":
            listing_id = store.listings(product)[0]["id"]
            with store.transaction():
                store._reserve_promotion(listing_id, 100)
        elif guard == "stopped":
            service.active = False
        return offer

    market.republication_offer = changed
    market.republish = AsyncMock()
    await republish_after_sales(service)
    market.republish.assert_not_awaited()
    assert store.republication_checkpoint(store.listings(product)[0]["id"]) is None


@pytest.mark.parametrize("applied", [False, True])
async def test_lost_premium_response_keeps_pending_payment_and_never_repeats_it(shop, applied):
    store, market, service = shop
    product, sale = await delivered_listing(shop)
    enable_premium(store, product)
    original = market.republish

    async def lost_response(*args, **kwargs):
        if applied:
            await original(*args, **kwargs)
        raise TimeoutError("lost publish response")

    market.republish = AsyncMock(side_effect=lost_response)
    await republish_after_sales(service)
    await republish_after_sales(ShopService(store, market))
    market.republish.assert_awaited_once()
    assert store.all("SELECT state FROM promotions") == [{"state": "uncertain"}]
    assert store.management_budget()["reserved"] == 0
    checkpoint = store.republication_checkpoint(store.listings(product)[0]["id"])
    assert checkpoint["state"] == ("confirmed" if applied else "uncertain")


async def test_successful_premium_publish_is_accounted_when_status_recheck_fails(shop):
    store, market, service = shop
    product, _ = await delivered_listing(shop)
    enable_premium(store, product)
    original = market.republish

    async def published(*args, **kwargs):
        await original(*args, **kwargs)
        market.resolve_lot = AsyncMock(side_effect=TimeoutError)

    market.republish = AsyncMock(side_effect=published)
    await republish_after_sales(service)
    assert store.all("SELECT state FROM promotions") == [{"state": "succeeded"}]
    assert store.management_budget()["spent"] == 0


@pytest.mark.parametrize("applied", [False, True])
async def test_new_sales_republish_without_replaying_an_older_uncertain_payment(shop, applied):
    store, market, service = shop
    product, first = await delivered_listing(
        shop, ["one:secret", "two:secret", "three:secret", "four:secret"]
    )
    enable_premium(store, product)
    publish = market.republish

    async def lost_response(*args, **kwargs):
        if applied:
            await publish(*args, **kwargs)
        raise TimeoutError("lost publish response")

    market.republish = AsyncMock(side_effect=lost_response)
    await republish_after_sales(service)
    old = store.one("SELECT * FROM promotions")
    assert old["state"] == "uncertain"
    # The seller may have published manually after the lost response.
    store.setting(f"mock:lot:{first.item_id}", "APPROVED")
    await republish_after_sales(service)
    market.republish.assert_awaited_once()
    market.republish = AsyncMock(wraps=publish)
    for count in (1, 2):
        sale = await market.create_sale(first.item_id)
        store.observe(sale)
        await service.process(sale.id)
        store.setting(f"mock:lot:{sale.item_id}", "SOLD")
        await republish_after_sales(service)
        await republish_after_sales(service)
        assert market.republish.await_count == count
        assert (
            store.republication_checkpoint(store.listings(product)[0]["id"])["deal_id"] == sale.id
        )
    assert store.one("SELECT * FROM promotions WHERE id=?", (old["id"],)) == old
    assert store.all("SELECT state FROM promotions ORDER BY id") == [
        {"state": "uncertain"},
        {"state": "succeeded"},
        {"state": "succeeded"},
    ]


@pytest.mark.parametrize(
    "purpose,state,created_at,allowed",
    [
        ("republication", "uncertain", "2000-01-01T00:00:00+00:00", True),
        ("republication", "reserved", "2000-01-01T00:00:00+00:00", False),
        ("bump", "uncertain", "2000-01-01T00:00:00+00:00", False),
        ("republication", "uncertain", "2999-01-01T00:00:00+00:00", False),
    ],
)
async def test_new_republication_keeps_current_and_bump_payment_guards(
    shop, purpose, state, created_at, allowed
):
    store, market, service = shop
    product, sale = await delivered_listing(shop)
    enable_premium(store, product)
    listing = store.listings(product)[0]
    store.db.execute(
        "INSERT INTO promotions(listing_id,cost,state,created_at,purpose) VALUES (?,?,?,?,?)",
        (listing["id"], 100, state, created_at, purpose),
    )
    market.republish = AsyncMock(wraps=market.republish)
    await republish_after_sales(service)
    assert market.republish.await_count == int(allowed)
    assert store.one("SELECT state FROM promotions ORDER BY id LIMIT 1")["state"] == state
    if not allowed:
        assert store.republication_checkpoint(listing["id"]) is None
    store.set_bump_cost(listing["id"], 100, 123)
    with pytest.raises(ValueError, match="неизвестен"):
        store.claim_promotion(listing["id"], 100)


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


@pytest.mark.parametrize(
    "state,status,newer,allowed",
    [
        ("held", "SENT", False, True),
        ("held", "CONFIRMED", False, True),
        ("held", "PAID", False, True),
        ("uncertain", "SENT", False, True),
        ("uncertain", "CONFIRMED", False, True),
        ("uncertain", "PAID", False, False),
        ("sending", "SENT", False, False),
        ("queued", "PAID", False, False),
        ("held", "SENT", True, False),
        ("held", "CONFIRMED", True, False),
        ("held", "PAID", True, False),
        ("uncertain", "CONFIRMED", True, False),
    ],
)
async def test_old_manual_handover_does_not_block_a_newer_fulfilled_purchase(
    shop, state, status, newer, allowed
):
    store, market, service = shop
    product, old = await stocked(shop, values=["old:secret", "new:secret", "next:secret"])
    reserved = store.reserve(old)
    store.state(old.id, state, "Owner review remains pending")
    store.observe(replace(old, status=status))
    latest = await market.create_sale(old.item_id)
    store.observe(latest)
    await service.process(latest.id)
    store.db.execute(
        "UPDATE orders SET created_at=? WHERE id=?",
        ("2002-01-01T00:00:00+00:00" if newer else "2000-01-01T00:00:00+00:00", old.id),
    )
    store.db.execute(
        "UPDATE orders SET created_at=? WHERE id=?", ("2001-01-01T00:00:00+00:00", latest.id)
    )
    before = store.order(old.id)
    listing = store.listings(product)[0]
    store.setting(f"mock:lot:{old.item_id}", "SOLD")
    market.republish = AsyncMock(wraps=market.republish)
    assert bool(store.republication_candidates()) is allowed
    await republish_after_sales(service)
    await republish_after_sales(service)
    if allowed:
        market.republish.assert_awaited_once_with(old.item_id)
        assert store.republication_checkpoint(listing["id"])["deal_id"] == latest.id
    else:
        market.republish.assert_not_awaited()
        assert not store.claim_republication(listing["id"], latest.id)
    assert store.order(old.id) == before
    assert store.one("SELECT state FROM stock WHERE id=?", (reserved["stock_id"],)) == {
        "state": "reserved"
    }
    assert store.stock_count(product) == 1


@pytest.mark.parametrize("state,status", [("held", "PAID"), ("uncertain", "CONFIRMED")])
async def test_historical_handover_is_rechecked_before_claiming_publication(shop, state, status):
    store, market, service = shop
    product, sale = await delivered_listing(shop)
    old = replace(await market.create_sale(sale.item_id), status=status)
    store.observe(old)
    store.state(old.id, state, "Review")
    store.db.execute(
        "UPDATE orders SET created_at=? WHERE id=?", ("2000-01-01T00:00:00+00:00", old.id)
    )
    resolve = market.resolve_lot

    async def changed(reference):
        lot = await resolve(reference)
        if state == "held":
            store.state(old.id, "sending")
        else:
            store.observe(replace(old, status="PAID"))
        return lot

    assert len(store.republication_candidates()) == 1
    market.resolve_lot = changed
    market.republish = AsyncMock()
    await republish_after_sales(service)
    market.republish.assert_not_awaited()
    assert store.republication_checkpoint(store.listings(product)[0]["id"]) is None


async def test_old_held_paid_order_without_reservation_does_not_block_link_republication(shop):
    store, market, service = shop
    product, old = await stocked(shop, kind="link")
    store.state(old.id, "held", "Реквизиты сделки изменились")
    latest = await market.create_sale(old.item_id)
    store.observe(latest)
    await service.process(latest.id)
    store.db.execute(
        "UPDATE orders SET created_at=? WHERE id=?", ("2000-01-01T00:00:00+00:00", old.id)
    )
    before = store.order(old.id)
    assert before["delivery_cipher"] is None and before["stock_id"] is None
    store.setting(f"mock:lot:{old.item_id}", "SOLD")
    market.republish = AsyncMock(wraps=market.republish)
    await republish_after_sales(service)
    await republish_after_sales(service)
    market.republish.assert_awaited_once_with(old.item_id)
    assert store.republication_checkpoint(store.listings(product)[0]["id"])["deal_id"] == latest.id
    assert store.order(old.id) == before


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
    assert not store.all(
        "SELECT text FROM outbox WHERE event_key=?", (f"order:{sale.id}:republication",)
    )
    age_republication(store, listing_id)
    await republish_after_sales(ShopService(store, market))
    market.republish.assert_not_awaited()
    notices = store.all(
        "SELECT text FROM outbox WHERE event_key=?", (f"order:{sale.id}:republication",)
    )
    assert len(notices) == 2


@pytest.mark.parametrize("premium", [False, True])
async def test_delayed_listing_status_does_not_send_false_warning_or_repay(shop, premium):
    store, market, service = shop
    product, sale = await delivered_listing(shop)
    if premium:
        enable_premium(store, product)
    listing_id = store.listings(product)[0]["id"]
    market.republish = AsyncMock()
    await republish_after_sales(service)
    await republish_after_sales(ShopService(store, market))
    checkpoint = store.republication_checkpoint(listing_id)
    assert checkpoint["state"] == "uncertain" and checkpoint["published"]
    event = f"order:{sale.id}:republication"
    assert store.all("SELECT id FROM outbox WHERE event_key=?", (event,)) == []
    store.setting(f"mock:lot:{sale.item_id}", "APPROVED")
    await republish_after_sales(service)
    assert store.republication_checkpoint(listing_id)["state"] == "confirmed"
    assert store.all("SELECT id FROM outbox WHERE event_key=?", (event,)) == []
    market.republish.assert_awaited_once()
    assert store.all("SELECT state FROM promotions") == (
        [{"state": "succeeded"}] if premium else []
    )


async def test_unconfirmed_publication_warns_once_after_grace_without_retry(shop):
    store, market, service = shop
    product, sale = await delivered_listing(shop)
    listing_id = store.listings(product)[0]["id"]
    market.republish = AsyncMock(side_effect=TimeoutError)
    event = f"order:{sale.id}:republication"
    await republish_after_sales(service)
    assert store.all("SELECT id FROM outbox WHERE event_key=?", (event,)) == []
    age_republication(store, listing_id)
    await republish_after_sales(ShopService(store, market))
    await republish_after_sales(service)
    assert len(store.all("SELECT id FROM outbox WHERE event_key=?", (event,))) == len(store.admins)
    market.republish.assert_awaited_once()
    assert store.republication_checkpoint(listing_id)["state"] == "uncertain"


async def test_confirmation_cancels_only_unsent_warning_and_rejects_stale_queue_row(shop):
    store, market, service = shop
    product, sale = await delivered_listing(shop)
    listing_id = store.listings(product)[0]["id"]
    market.republish = AsyncMock()
    await republish_after_sales(service)
    age_republication(store, listing_id)
    await republish_after_sales(service)
    event = f"order:{sale.id}:republication"
    rows = store.all("SELECT * FROM outbox WHERE event_key=?", (event,))
    assert len(rows) == 2
    store.notification_result(rows[0], True)
    store.notify("other-warning", "Other warning")
    store.setting(f"mock:lot:{sale.item_id}", "APPROVED")
    await republish_after_sales(service)
    assert store.all("SELECT sent FROM outbox WHERE event_key=?", (event,)) == [{"sent": 1}]
    assert not store.prepare_notification(rows[1])
    assert store.all("SELECT id FROM outbox WHERE event_key='other-warning'")
    assert not store.republication_notify_uncertain(listing_id, sale.id)
    assert not store.republication_notify_uncertain(listing_id, "old-sale")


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


@pytest.mark.parametrize("change", [None, "price", "type", "booster", "missing", "id", "status"])
async def test_adapter_publishes_only_selected_premium_and_rechecks_before_payment(adapter, change):
    item_id = "11111111-1111-4111-8111-111111111111"
    reads, writes = 0, []

    def handler(request):
        nonlocal reads
        body = json.loads(request.content)
        operation = body["operationName"]
        if operation == "Item":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "item": {
                            "id": item_id,
                            "price": 90,
                            "status": "APPROVED" if change == "status" and reads else "SOLD",
                            "user": {"id": "seller"},
                        }
                    }
                },
            )
        if operation == "ItemPriorityStatuses":
            reads += 1
            tariff = {"id": "premium", "type": "PREMIUM", "price": 25}
            if reads > 1:
                if change == "price":
                    tariff["price"] = 26
                elif change == "type":
                    tariff["type"] = "VIP"
                elif change == "booster":
                    tariff["boosterType"] = "POSITION"
                elif change == "missing":
                    del tariff["price"]
                elif change == "id":
                    tariff["id"] = "other-premium"
            return httpx.Response(
                200,
                json={
                    "data": {
                        "itemPriorityStatuses": [
                            {"id": "default", "type": "DEFAULT", "price": 0},
                            {"id": "vip", "type": "VIP", "price": 10},
                            {
                                "id": "renewal",
                                "type": "PREMIUM",
                                "price": 1,
                                "boosterType": "POSITION",
                            },
                            {"id": "expensive", "type": "PREMIUM", "price": 40},
                            tariff,
                        ]
                    }
                },
            )
        assert operation == "PublishItem"
        writes.append(body["variables"]["input"])
        return httpx.Response(200, json={"data": {"publishItem": {"id": item_id}}})

    client, original = wire(adapter, handler)
    try:
        offer = await adapter.republication_offer(item_id, "premium", 3000)
        assert offer == Promotion("premium", 2500)
        if change:
            with pytest.raises(ValueError):
                await adapter.republish(item_id, premium=offer)
            assert writes == []
        else:
            await adapter.republish(item_id, premium=offer)
            assert writes == [
                {
                    "itemId": item_id,
                    "priorityStatuses": ["premium"],
                    "transactionProviderId": "LOCAL",
                }
            ]
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()
