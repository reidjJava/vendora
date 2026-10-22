from dataclasses import replace
from uuid import uuid4

from tests.conftest import stocked
from tests.test_finance_profit import sale, transaction


async def purchase(shop, product, stamp, *, completed=None, order=None):
    store, market, service = shop
    if order is None:
        order = await market.create_sale(store.listings(product)[0]["item_id"])
        store.observe(order)
    await service.process(order.id)
    store.db.execute("UPDATE orders SET created_at=? WHERE id=?", (stamp, order.id))
    tx = {
        **transaction(order.id, status="PROCESSING"),
        "item_id": order.item_id,
        "created_at": stamp,
        "completed_at": None,
    }
    store.finance_wallet_ingest_page([tx], "", None)
    status = "CONFIRMED" if completed else "SENT"
    store.sync_market_statuses([replace(order, status=status)])
    store.finance_wallet_match(order.id, tx["id"], deal_status=status, deal_completed_at=completed)
    return order, tx


def premium(store, listing, identifier, stamp, amount=2500, **changes):
    tx = {
        **transaction(identifier, value=amount, fee=0, operation="ITEM_PREMIUM_PRIORITY"),
        "item_id": listing,
        "created_at": stamp,
        "completed_at": stamp,
        **changes,
    }
    store.finance_wallet_ingest_page([tx], "", None)
    return tx


def report(store):
    return store.finance_profit_period(
        "2026-10-18", "2026-10-21", {}, timezone_name="Europe/Moscow"
    )


async def test_imported_unpriced_sales_do_not_charge_promotion_against_other_sales(shop):
    store, _, _ = shop
    for index in range(16):
        _, order, tx = await sale(
            shop, cost=600 if index < 6 else 0 if index == 6 else None, identifier=f"sale-{index}"
        )
        if index == 0:
            store.finance_add_extra_delivery(order.id, "replacement", 6, 400, "", str(uuid4()), 123)
        stamp = "2026-10-18T10:00:00+03:00"
        store.db.execute("UPDATE orders SET created_at=? WHERE id=?", (stamp, order.id))
        store.finance_wallet_refresh_transaction({**tx, "created_at": stamp, "completed_at": stamp})
        premium(
            store,
            order.item_id,
            f"premium-{index}",
            "2026-10-18T09:00:00+03:00",
            5100 if index == 0 else 2500 if index < 7 else 2800,
        )
    unpriced_order = order
    # Two cancelled purchases retain their known promotion loss; seven pending
    # purchases contribute neither receipts nor inventory costs to this period.
    for index in range(9):
        product, first = await stocked(shop)
        store.finance_set_product_cost(product, "main", "batch", None, 0, 123)
        cancelled = index < 2
        if cancelled:
            premium(store, first.item_id, f"cancelled-{index}", "2026-10-19T09:00:00+03:00")
        _, pending_tx = await purchase(shop, product, "2026-10-19T10:00:00+03:00", order=first)
        if cancelled:
            store.finance_wallet_refresh_transaction({**pending_tx, "status": "ROLLED_BACK"})
    data = report(store)
    assert data["profit_cents"] is None
    assert data["net_sales_cents"] == 115200
    assert data["completed_promotion_cents"] == 45300
    assert data["sale_cost_cents"] == 6000
    assert data["replacement_cost_cents"] == 2400
    assert data["calculated_sales_count"] == 7
    assert data["sales_count"] == 23
    assert data["issues"]["missing_costs"] == 11
    assert data["issues"]["unconfirmed_receipts"] == 7
    assert data["calculated_net_sales_cents"] == 50400
    assert data["cancelled_promotion_cents"] == 5000
    assert data["calculated_promotion_cents"] == 25100
    assert data["calculated_refunds_cents"] == 0
    assert data["known_profit_cents"] == 50400 - 6000 - 25100 == 19300
    assert data["deferred_promotion_cents"] == 0
    assert sum(row["known_profit_cents"] for row in data["products"]) == data["known_profit_cents"]
    # Historical cost is confirmed explicitly; the receipt and promotion enter together.
    store.finance_set_delivery_cost(unpriced_order.id, "main", 400, 0, 123)
    updated = report(store)
    assert updated["known_profit_cents"] == data["known_profit_cents"] + 7200 - 2800 - 400
    assert updated["calculated_sales_count"] == 8
    assert updated["completed_promotion_cents"] == data["completed_promotion_cents"]


async def test_five_completed_sales_match_125_base_plus_13_additional_promotion(shop):
    store, _, _ = shop
    product, first = await stocked(shop, values=[f"account-{i}:pw" for i in range(10)])
    listing = first.item_id
    for identifier, stamp, amount in [
        ("initial", "2026-10-15T22:51:55+03:00", 2500),
        ("extra", "2026-10-17T22:15:02+03:00", 1300),
        ("p1", "2026-10-18T15:28:28+03:00", 2500),
        ("p2", "2026-10-18T18:35:01+03:00", 2500),
        ("p3", "2026-10-18T18:59:57+03:00", 2500),
        ("p4", "2026-10-20T15:17:51+03:00", 2500),
        ("p5", "2026-10-20T15:45:39+03:00", 2500),
        ("p6", "2026-10-21T11:50:21+03:00", 2500),
        ("p7", "2026-10-21T13:21:07+03:00", 2500),
        ("p8", "2026-10-21T13:32:35+03:00", 2500),
        ("p9", "2026-10-21T13:48:01+03:00", 2500),
    ]:
        premium(store, listing, identifier, stamp, amount)
    premium(store, listing, "reversed", "2026-10-21T13:42:05+03:00", status="ROLLED_BACK")
    for index, (paid, completed) in enumerate(
        [
            ("18T12:31:50", "18T12:37:47"),
            ("18T18:25:20", None),
            ("18T18:59:03", "18T19:36:30"),
            ("20T15:15:49", "20T17:35:03"),
            ("20T15:32:56", "20T16:29:35"),
            ("21T01:43:27", None),
            ("21T13:19:02", "21T13:32:57"),
            ("21T13:26:57", None),
        ]
    ):
        await purchase(
            shop,
            product,
            "2026-10-" + paid + "+03:00",
            completed="2026-10-" + completed + "+03:00" if completed else None,
            order=first if index == 0 else None,
        )
    data = report(store)
    assert data["profit_cents"] == 22200
    assert data["net_sales_cents"] == 36000
    assert data["promotion_cents"] == 13800
    assert data["deferred_promotion_cents"] == 12500
    assert data["unallocated_promotion_cents"] == 0
    assert data["calculated_sales_count"] == 5
    assert data["products"][0]["known_profit_cents"] == 22200
    assert data["products"][0]["promotion_cents"] == 13800
    assert data["daily"]["2026-10-18"]["known_profit_cents"] == 8100
    assert data["daily"]["2026-10-20"]["known_profit_cents"] == 9400
    assert data["daily"]["2026-10-21"]["known_profit_cents"] == 4700


async def test_procurement_and_replacements_are_charged_once_only_for_completed_sales(shop):
    store, _, _ = shop
    product, first = await stocked(shop, values=[f"batch-{i}:pw" for i in range(10)])
    units = [row["id"] for row in store.all("SELECT id FROM stock ORDER BY id")]
    batch = store.finance_create_batch(product, "main", "Ten accounts", 10, 4000, "2026-10-17")
    store.finance_assign_batch(batch["id"], units, 123)
    premium(store, first.item_id, "initial", "2026-10-17T22:00:00+03:00")
    done, _ = await purchase(
        shop,
        product,
        "2026-10-18T12:00:00+03:00",
        completed="2026-10-18T12:05:00+03:00",
        order=first,
    )
    premium(store, first.item_id, "next", "2026-10-18T12:06:00+03:00")
    pending, tx = await purchase(shop, product, "2026-10-18T13:00:00+03:00")
    key = str(uuid4())
    for _ in range(2):
        store.finance_add_extra_delivery(done.id, "replacement", 3, 400, "", key, 123)
    store.finance_add_extra_delivery(pending.id, "replacement", 1, 900, "", str(uuid4()), 123)
    data = report(store)
    # Only one 4 RUB account and its three 4 RUB replacements; no second batch purchase charge.
    assert data["profit_cents"] == 7200 - 2500 - 400 - 1200
    assert data["sale_cost_cents"] == 1600
    assert data["replacement_cost_cents"] == 1200
    assert data["deferred_promotion_cents"] == 2500
    entry = store.finance_order_deliveries(done.id)["entries"][0]
    store.finance_return_extra_delivery(done.id, entry["id"], 1, entry["revision"], 123)
    assert report(store)["profit_cents"] == data["profit_cents"] + 400
    store.finance_wallet_match(
        pending.id,
        tx["id"],
        deal_status="CONFIRMED",
        deal_completed_at="2026-10-20T10:00:00+03:00",
    )
    data = report(store)
    assert data["profit_cents"] == 14400 - 5000 - 800 - 800 - 900
    assert data["replacement_cost_cents"] == 1700
    assert data["deferred_promotion_cents"] == 0
    for _ in range(2):
        store.finance_wallet_refresh_transaction(
            {**tx, "status": "CONFIRMED", "completed_at": "2026-10-22T10:00:00+03:00"}
        )
        assert report(store)["profit_cents"] == data["profit_cents"]
    assert store.stock_count(product) == 8


async def test_unmatched_purchase_stops_promotion_from_leaking_to_a_later_sale(shop):
    store, _, _ = shop
    product, first = await stocked(shop)
    premium(store, first.item_id, "before-unmatched", "2026-10-18T10:00:00+03:00")
    unlinked = {
        **transaction("unlinked", status="PENDING"),
        "item_id": first.item_id,
        "created_at": "2026-10-18T11:00:00+03:00",
        "completed_at": None,
    }
    store.finance_wallet_ingest_page([unlinked], "", None)
    await purchase(
        shop,
        product,
        "2026-10-18T12:00:00+03:00",
        completed="2026-10-18T12:05:00+03:00",
        order=first,
    )
    data = report(store)
    assert data["known_profit_cents"] == 7200
    assert data["promotion_cents"] == 0
    assert data["unallocated_promotion_cents"] == 2500
    assert data["issues"]["unallocated_promotions"] == 1


async def test_missing_listing_is_not_guessed_and_enriched_refresh_restores_attribution(shop):
    store, _, _ = shop
    product, first = await stocked(shop)
    charge = premium(store, None, "unknown-listing", "2026-10-18T10:00:00+03:00")
    await purchase(
        shop,
        product,
        "2026-10-18T12:00:00+03:00",
        completed="2026-10-18T12:05:00+03:00",
        order=first,
    )
    assert report(store)["promotion_cents"] == 0
    assert report(store)["unallocated_promotion_cents"] == 2500
    enriched = {**charge, "item_id": first.item_id}
    for _ in range(2):
        store.finance_wallet_refresh_transaction(enriched)
        assert report(store)["profit_cents"] == 4700
    # A legacy authoritative response without itemId cannot erase the known reference.
    store.finance_wallet_refresh_transaction(charge)
    assert report(store)["profit_cents"] == 4700
    # Preserve the old observation rather than updating append-only journal rows.
    assert (
        len(
            store.all(
                "SELECT id FROM finance_wallet_events WHERE transaction_id=?", (charge["id"],)
            )
        )
        == 2
    )


async def test_other_listings_and_later_completion_do_not_affect_selected_completed_sales(shop):
    store, _, _ = shop
    product, first = await stocked(shop)
    premium(store, "other-listing", "other", "2026-10-18T10:00:00+03:00", 99900)
    premium(store, first.item_id, "before", "2026-10-17T22:00:00+03:00")
    await purchase(
        shop,
        product,
        "2026-10-18T12:00:00+03:00",
        completed="2026-10-22T12:05:00+03:00",
        order=first,
    )
    data = report(store)
    assert data["promotion_cents"] == data["net_sales_cents"] == 0
    assert data["deferred_promotion_cents"] == 102400
    next_period = store.finance_profit_period("2026-10-22", "2026-10-22", {})
    assert next_period["profit_cents"] == 4700
    assert next_period["promotion_cents"] == 2500


async def test_equal_time_purchase_cannot_redirect_charge_to_a_later_buyer(shop):
    store, _, _ = shop
    product, first = await stocked(shop)
    premium(store, first.item_id, "same-time", "2026-10-18T10:00:00+03:00")
    await purchase(shop, product, "2026-10-18T10:00:00+03:00", order=first)
    await purchase(
        shop, product, "2026-10-18T12:00:00+03:00", completed="2026-10-18T12:05:00+03:00"
    )
    data = report(store)
    assert data["promotion_cents"] == 0
    assert data["known_profit_cents"] == 7200
    assert data["unallocated_promotion_cents"] == 2500


async def test_cancelled_promotion_loss_is_visible_and_product_totals_match_218(shop):
    store, market, service = shop
    car, first = await stocked(shop, values=[f"car-{i}:pw" for i in range(5)])
    store.finance_set_product_cost(car, "main", "fixed", 400, 0, 123)
    car_orders = []
    for index in range(5):
        premium(
            store,
            first.item_id,
            f"car-promo-{index}",
            f"2026-10-18T{index + 10:02d}:00:00+03:00",
            3800 if index == 0 else 2500,
        )
        order, _ = await purchase(
            shop,
            car,
            f"2026-10-18T{index + 10:02d}:10:00+03:00",
            completed=f"2026-10-18T{index + 10:02d}:15:00+03:00",
            order=first if index == 0 else None,
        )
        car_orders.append(order)
    store.finance_add_extra_delivery(car_orders[0].id, "replacement", 6, 400, "", str(uuid4()), 123)
    store.finance_add_extra_delivery(car_orders[0].id, "bonus", 4, 400, "", str(uuid4()), 123)
    adobe, first_adobe = await stocked(shop, kind="link")
    premium(store, first_adobe.item_id, "adobe-first", "2026-10-19T00:31:00+03:00")
    await purchase(
        shop,
        adobe,
        "2026-10-19T00:50:00+03:00",
        completed="2026-10-19T01:25:00+03:00",
        order=first_adobe,
    )
    charge = premium(
        store, first_adobe.item_id, "adobe-cancelled-promo", "2026-10-19T11:40:00+03:00"
    )
    cancelled = await market.create_sale(first_adobe.item_id)
    store.observe(cancelled)
    await service.process(cancelled.id)
    store.db.execute(
        "UPDATE orders SET created_at=? WHERE id=?",
        ("2026-10-19T12:23:00+03:00", cancelled.id),
    )
    store.sync_market_statuses([replace(cancelled, status="ROLLED_BACK")])
    cancelled_tx = {
        **transaction(cancelled.id, status="ROLLED_BACK"),
        "item_id": first_adobe.item_id,
        "created_at": "2026-10-19T12:23:00+03:00",
        "completed_at": "2026-10-20T11:47:00+03:00",
    }
    store.finance_wallet_ingest_page([cancelled_tx], "", None)
    store.finance_wallet_match(cancelled.id, cancelled_tx["id"], deal_status="ROLLED_BACK")
    premium(store, first_adobe.item_id, "adobe-second", "2026-10-19T12:24:00+03:00", 3800)
    await purchase(shop, adobe, "2026-10-20T14:12:00+03:00", completed="2026-10-20T19:01:00+03:00")
    data = report(store)
    assert data["net_sales_cents"] == 50400
    assert data["sale_cost_cents"] == 6000
    assert data["replacement_cost_cents"] == 2400
    assert data["promotion_cents"] == 22600
    assert data["completed_promotion_cents"] == 20100
    assert data["cancelled_promotion_cents"] == 2500
    assert data["profit_cents"] == 21800
    rows = {row["product_id"]: row for row in data["products"]}
    assert rows[car]["known_profit_cents"] == 16200
    assert rows[adobe]["known_profit_cents"] == 5600
    assert rows[adobe]["promotion_cents"] == 8800
    assert rows[adobe]["cancelled_sales_count"] == 1
    assert sum(row["known_profit_cents"] for row in rows.values()) == 21800
    assert sum(row["promotion_cents"] for row in rows.values()) == 22600
    # Refunding the cancelled deal's promotion removes the loss, not another sale's cost.
    store.finance_wallet_refresh_transaction({**charge, "status": "ROLLED_BACK"})
    updated = report(store)
    assert updated["profit_cents"] == 24300
    assert updated["cancelled_promotion_cents"] == 0
    assert updated["completed_promotion_cents"] == 20100
