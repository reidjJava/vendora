from uuid import uuid4

import pytest

from tests.test_finance_profit import sale


async def test_four_accounts_and_bonus_are_costs_of_one_sale(shop):
    store, _, _ = shop
    _, order, _ = await sale(shop, cost=400)
    before = store.order(order.id)
    key = str(uuid4())
    store.finance_add_extra_delivery(order.id, "replacement", 3, 400, "Три замены", key, 123)
    store.finance_add_extra_delivery(order.id, "replacement", 3, 400, "Три замены", key, 123)
    store.finance_add_extra_delivery(order.id, "bonus", 1, 200, "", str(uuid4()), 123)
    report = store.finance_order_deliveries(order.id)
    assert len(report["entries"]) == 2
    assert report["total_cost_cents"] == 1800
    assert store.finance_dashboard(7)["profit_cents"] == 5400
    assert store.finance_dashboard(7)["cost_cents"] == 1800
    assert store.finance_dashboard(7)["delivery_count"] == 5
    assert store.order(order.id) == before

    row = report["entries"][0]
    store.finance_return_extra_delivery(order.id, row["id"], 2, row["revision"], 123)
    assert store.finance_dashboard(7)["profit_cents"] == 6200
    with pytest.raises(ValueError, match="уже изменена"):
        store.finance_return_extra_delivery(order.id, row["id"], 1, row["revision"], 123)
    with pytest.raises(ValueError, match="количество"):
        store.finance_return_extra_delivery(order.id, row["id"], 4, 2, 123)
    with pytest.raises(ValueError, match="другие данные"):
        store.finance_add_extra_delivery(order.id, "bonus", 1, 400, "", key, 123)


async def test_additional_cost_is_frozen_and_unknown_main_cost_remains_unknown(shop):
    store, _, _ = shop
    product, order, _ = await sale(shop, cost=None)
    store.finance_add_extra_delivery(order.id, "replacement", 1, 400, "", str(uuid4()), 123)
    store.finance_set_product_cost(product, "main", "fixed", 9900, 0, 123)
    assert store.finance_order_deliveries(order.id)["total_cost_cents"] is None
    assert store.finance_dashboard(7)["profit_cents"] is None
    assert store.finance_order_deliveries(order.id)["extra_cost_cents"] == 400


async def test_returned_base_can_be_corrected_without_changing_frozen_price(shop):
    store, _, _ = shop
    _, order, _ = await sale(shop, cost=400)
    result = store.finance_return_base_delivery(order.id, "main", True, 0, 123)
    assert result["total_cost_cents"] == 0
    assert result["base"][0]["cost_cents"] == 400
    assert store.finance_dashboard(7)["profit_cents"] == 7200
    store.finance_return_base_delivery(order.id, "main", False, 1, 123)
    assert store.finance_dashboard(7)["profit_cents"] == 6800
    with pytest.raises(ValueError, match="уже изменена"):
        store.finance_return_base_delivery(order.id, "main", True, 0, 123)


async def test_cancelled_sale_retains_all_unreturned_costs_even_without_confirmed_receipt(shop):
    store, _, _ = shop
    from tests.conftest import stocked
    from tests.test_finance_profit import transaction

    _, _, service = shop
    product, order = await stocked(shop)
    store.finance_set_product_cost(product, "main", "fixed", 400, 0, 123)
    await service.process(order.id)
    tx = transaction("cancelled", status="ROLLED_BACK")
    store.finance_wallet_ingest_page([tx], "", None)
    store.finance_wallet_match(order.id, tx["id"])
    store.finance_add_extra_delivery(order.id, "replacement", 3, 400, "", str(uuid4()), 123)
    store.finance_add_extra_delivery(order.id, "bonus", 1, 200, "", str(uuid4()), 123)
    report = store.finance_dashboard(7)
    assert report["profit_cents"] == -1800
    row = report["profit"]["products"][0]
    assert row["product_id"] == product
    assert row["known_profit_cents"] == -1800
    assert row["cancelled_sales_count"] == 1
