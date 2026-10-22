"""Recovery for goods sold before the owner configured a cost policy."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from tests.conftest import stocked
from tests.test_finance_profit import sale


async def test_product_partial_result_tracks_sales_with_complete_cost_including_zero(shop):
    from tests.test_finance_profit import transaction

    store, market, service = shop
    product, first, _ = await sale(shop, cost=None)
    store.finance_set_product_cost(product, "main", "fixed", 0, 1, 123)
    store.add_stock(product, ["second:account"], 123)
    second = await market.create_sale(first.item_id)
    store.observe(second)
    await service.process(second.id)
    tx = transaction("second")
    store.finance_wallet_ingest_page([tx], "", None)
    store.finance_wallet_match(second.id, tx["id"])
    dashboard = store.finance_dashboard(7)
    assert dashboard["profit"]["settled_sales_count"] == 2
    assert sum(day["settled_sales_count"] for day in dashboard["daily"]) == 2
    assert sum(day["calculated_sales_count"] for day in dashboard["daily"]) == 1
    row = dashboard["profit"]["products"][0]
    assert row["settled_sales_count"] == 2
    assert row["calculated_sales_count"] == row["missing_cost_count"] == 1
    assert row["known_profit_cents"] == 7200
    store.finance_set_delivery_cost(first.id, "main", 2000, 0, 123)
    row = store.finance_dashboard(7)["profit"]["products"][0]
    assert row["calculated_sales_count"] == 2
    assert row["missing_cost_count"] == 0
    assert row["known_profit_cents"] == 12400


@pytest.mark.parametrize("mode", ["fixed", "combined"])
@pytest.mark.parametrize("price", [0, 2000])
@pytest.mark.parametrize("legacy", [False, True])
async def test_product_price_completes_unknown_past_sales(shop, mode, price, legacy):
    store, _, _ = shop
    product, order, _ = await sale(shop, cost=None)
    if legacy:
        store.db.execute("DELETE FROM finance_sale_costs WHERE deal_id=?", (order.id,))
    assert store.finance_dashboard(7)["profit_cents"] is None
    saved = store.finance_set_product_cost(
        product, "main", mode, price, 1, 123, apply_to_unpriced=True
    )
    assert saved["updated_deliveries"] == 1
    report = store.finance_dashboard(7)
    assert report["profit_cents"] == 7200 - price
    assert report["unpriced_count"] == 0
    snapshot = store.finance_snapshot_sale_cost(order.id)
    assert snapshot["cost_cents"] is None
    input_row = store.one(
        "SELECT * FROM finance_sale_cost_inputs WHERE sale_cost_id=?", (snapshot["id"],)
    )
    assert input_row["cost_cents"] == price and input_row["actor_id"] == 123
    saved = store.finance_set_product_cost(
        product, "main", mode, 9999, 2, 123, apply_to_unpriced=True
    )
    assert saved["updated_deliveries"] == 0
    assert store.finance_dashboard(7)["profit_cents"] == 7200 - price
    assert store.finance_snapshot_sale_cost(order.id) == snapshot


async def test_product_price_preserves_other_products_bonus_and_manual_costs(shop):
    store, market, service = shop
    product, first, _ = await sale(shop, cost=None)
    store.add_stock(product, ["second-account:password"], 123)
    second = await market.create_sale(first.item_id)
    store.observe(second)
    await service.process(second.id)
    store.finance_set_delivery_cost(second.id, "main", 900, 0, 123)
    _, other, _ = await sale(shop, cost=None, identifier="other")
    store.db.execute(
        "INSERT INTO finance_sale_costs(deal_id,product_id,stock_kind,cost_cents,source,"
        "captured_at) VALUES (?,?,'bonus',NULL,'unknown',?)",
        (first.id, product, first.created_at),
    )
    saved = store.finance_set_product_cost(
        product, "main", "fixed", 2000, 1, 123, apply_to_unpriced=True
    )
    assert saved["updated_deliveries"] == 1
    entries = {
        (row["deal_id"], row["stock_kind"]): row
        for row in store.finance_delivery_costs()["entries"]
    }
    assert entries[(first.id, "main")]["cost_cents"] == 2000
    assert entries[(second.id, "main")]["cost_cents"] == 900
    assert entries[(first.id, "bonus")]["cost_cents"] is None
    assert entries[(other.id, "main")]["cost_cents"] is None


@pytest.mark.parametrize(("mode", "price"), [("batch", 2000), ("combined", None)])
async def test_product_cost_without_effective_price_keeps_history_unknown(shop, mode, price):
    store, _, _ = shop
    product, _, _ = await sale(shop, cost=None)
    saved = store.finance_set_product_cost(
        product, "main", mode, price, 1, 123, apply_to_unpriced=True
    )
    assert saved["updated_deliveries"] == 0
    assert store.finance_dashboard(7)["profit_cents"] is None
    assert store.all("SELECT * FROM finance_sale_cost_inputs") == []


async def test_product_price_and_historical_inputs_roll_back_together(shop, monkeypatch):
    store, _, _ = shop
    product, _, _ = await sale(shop, cost=None)
    before = store.finance_product_cost(product)

    def unavailable(*args):
        raise ValueError("Failed historical input")

    monkeypatch.setattr(store, "_finance_set_delivery_cost_locked", unavailable)
    with pytest.raises(ValueError, match="Failed historical input"):
        store.finance_set_product_cost(
            product, "main", "fixed", 2000, 1, 123, apply_to_unpriced=True
        )
    assert store.finance_product_cost(product) == before
    assert store.all("SELECT * FROM finance_sale_cost_inputs") == []


async def test_three_sales_without_costs_can_be_completed_after_delivery(shop):
    store, _, _ = shop
    sales = [await sale(shop, cost=None, identifier=f"sale-{i}") for i in range(3)]
    before = store.finance_dashboard(7)
    assert before["profit_cents"] is None
    assert before["unpriced_count"] == 3
    assert before["profit"]["sales_count"] == 3
    assert before["profit"]["net_receipts_cents"] == 21600
    snapshots = store.all("SELECT * FROM finance_sale_costs ORDER BY id")
    # A new policy never guesses the price of previously sold goods.
    for product, _, _ in sales:
        store.finance_set_product_cost(product, "main", "fixed", 999, 1, 123)
    assert store.finance_dashboard(7)["profit_cents"] is None
    for index, (_, order, _) in enumerate(sales):
        store.finance_set_delivery_cost(order.id, "main", 2000, 0, 123)
        assert store.finance_dashboard(7)["unpriced_count"] == 2 - index
    after = store.finance_dashboard(7)
    assert after["profit_cents"] == 15600
    assert after["profit"]["calculated_sales_count"] == 3
    assert after["daily"][-1]["profit_cents"] == 15600
    assert after["cost_cents"] == after["profit"]["sale_cost_cents"] == 6000
    assert sum(row["known_profit_cents"] for row in after["profit"]["products"]) == 15600
    assert store.all("SELECT * FROM finance_sale_costs ORDER BY id") == snapshots
    report = store.finance_delivery_costs()
    assert report["by_source"]["owner_confirmed"] == {"count": 3, "cents": 6000}
    assert all(row["cost_revision"] == 1 for row in report["entries"])


async def test_cost_input_is_audited_versioned_and_safe_to_retry(shop):
    store, _, _ = shop
    _, order, _ = await sale(shop, cost=None)
    first = store.finance_set_delivery_cost(order.id, "main", 2000, 0, 123)
    assert store.finance_set_delivery_cost(order.id, "main", 2000, 0, 123) == first
    with pytest.raises(ValueError, match="уже изменена"):
        store.finance_set_delivery_cost(order.id, "main", 2500, 0, 123)
    updated = store.finance_set_delivery_cost(order.id, "main", 2500, 1, 123)
    assert updated["revision"] == 2
    assert store.finance_dashboard(7)["profit_cents"] == 4700
    audit = store.all("SELECT * FROM audit WHERE action='finance.delivery.cost' ORDER BY id")
    assert len(audit) == 2
    assert json.loads(audit[1]["reference"])["previous_cents"] == 2000
    assert audit[1]["actor"] == 123
    # An explicitly entered zero is a known cost.
    store.finance_set_delivery_cost(order.id, "main", 0, 2, 123)
    assert store.finance_dashboard(7)["profit_cents"] == 7200
    assert store.finance_dashboard(7)["unpriced_count"] == 0


async def test_cost_input_keeps_known_snapshots_and_missing_wallet_evidence_distinct(shop):
    store, _, service = shop
    _, known, _ = await sale(shop)
    with pytest.raises(ValueError, match="при продаже"):
        store.finance_set_delivery_cost(known.id, "main", 0, 0, 123)
    product, order = await stocked(shop)
    store.finance_set_product_cost(product, "main", "batch", None, 0, 123)
    await service.process(order.id)
    store.finance_set_delivery_cost(order.id, "main", 1500, 0, 123)
    report = store.finance_dashboard(7)
    assert report["profit_cents"] is None
    assert report["profit"]["issues"]["unmatched_orders"] == 1
    assert report["profit"]["known_profit_cents"] == 5200


@pytest.mark.parametrize("cost", [True, None, -1, 1.1, "2000", 2**63])
async def test_invalid_cost_input_cannot_change_reports(shop, cost):
    store, _, _ = shop
    _, order, _ = await sale(shop, cost=None)
    with pytest.raises(ValueError):
        store.finance_set_delivery_cost(order.id, "main", cost, 0, 123)
    assert store.all("SELECT * FROM finance_sale_cost_inputs") == []


async def test_late_cost_uses_original_receipt_day_and_keeps_bonus_separate(shop):
    store, market, service = shop
    product, order = await stocked(shop)
    for stock_kind in ("main", "bonus"):
        store.finance_set_product_cost(product, stock_kind, "batch", None, 0, 123)
    settings = store.bonus_details(product)
    store.bonus_configure(
        product,
        {
            "enabled": True,
            "trigger": "purchase",
            "kind": "unique",
            "template": "Подарок: {bonus}",
            "payload": "",
        },
        settings["revision"],
        123,
    )
    store.bonus_import(product, ["gift"], 123)
    order = await market.create_sale(order.item_id)
    store.observe(order)
    await service.process(order.id)
    await service.bonus_tick()
    from tests.test_finance_profit import transaction

    old_day = (datetime.now(UTC).date() - timedelta(days=2)).isoformat()
    tx = transaction("late-cost")
    tx["completed_at"] = old_day + "T12:00:00Z"
    store.finance_wallet_ingest_page([tx], "", None)
    store.finance_wallet_match(order.id, tx["id"])
    store.finance_set_delivery_cost(order.id, "main", 2000, 0, 123)
    assert store.finance_dashboard(7)["profit_cents"] is None
    store.finance_set_delivery_cost(order.id, "bonus", 100, 0, 123)
    report = store.finance_dashboard(7)
    assert report["profit_cents"] == 5100
    assert report["daily"][-3]["profit_cents"] == 5100
    assert report["daily"][-1]["profit_cents"] == 0


async def test_legacy_delivered_orders_are_unknown_costs_and_can_be_completed_manually(shop):
    store, market, service = shop
    product, order = await stocked(shop)
    # A delivery made before capture was introduced has no cost snapshot.
    store.db.execute(
        "UPDATE orders SET state='delivered',product_id=? WHERE id=?", (product, order.id)
    )
    store.finance_set_product_cost(product, "main", "fixed", 9999, 0, 123)
    report = store.finance_dashboard(7)
    assert report["unpriced_count"] == 1 and report["delivery_count"] == 1
    assert report["unrecorded_delivery_count"] == 1
    assert report["profit"]["sales_count"] == 1
    assert report["profit"]["net_receipts_cents"] is None
    entries = store.finance_delivery_costs()["entries"]
    assert entries[0]["deal_id"] == order.id
    assert entries[0]["snapshot_missing"] is True
    assert entries[0]["cost_cents"] is None
    assert store.all("SELECT * FROM finance_sale_costs") == []  # reads never create evidence
    first = store.finance_set_delivery_cost(order.id, "main", 2000, 0, 123)
    assert store.finance_set_delivery_cost(order.id, "main", 2000, 0, 123) == first
    raw = store.one("SELECT * FROM finance_sale_costs WHERE deal_id=?", (order.id,))
    assert raw["source"] == "unknown" and raw["cost_cents"] is None
    assert store.finance_dashboard(7)["cost_cents"] == 2000
    assert store.finance_dashboard(7)["unpriced_count"] == 0
    assert store.finance_dashboard(7)["profit_cents"] is None  # receipts are still unverified


async def test_legacy_price_cannot_be_added_to_unfulfilled_order(shop):
    store, _, _ = shop
    _, order = await stocked(shop)
    with pytest.raises(ValueError):
        store.finance_set_delivery_cost(order.id, "main", 2000, 0, 123)
    assert store.all("SELECT * FROM finance_sale_costs") == []
