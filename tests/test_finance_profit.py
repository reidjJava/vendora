from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from tests.conftest import stocked


def transaction(identifier="sale", *, value=7200, fee=1800, status="CONFIRMED", operation="SELL"):
    now = datetime.now(UTC).isoformat()
    return {
        "id": identifier,
        "value_cents": value,
        "fee_cents": fee,
        "status": status,
        "operation": operation,
        "direction": "IN" if operation == "SELL" else "OUT",
        "created_at": now,
        "completed_at": now if status == "CONFIRMED" else None,
    }


async def sale(shop, *, cost=2000, identifier="sale", value=7200, fee=1800):
    store, _, service = shop
    product, order = await stocked(shop, values=[f"{uuid4()}:secret"])
    if cost is not None:
        store.finance_set_product_cost(product, "main", "fixed", cost, 0, 123)
    else:
        store.finance_set_product_cost(product, "main", "batch", None, 0, 123)
    await service.process(order.id)
    tx = transaction(identifier, value=value, fee=fee)
    tx["item_id"] = order.item_id
    store.finance_wallet_ingest_page([tx], "", None)
    store.finance_wallet_match(order.id, identifier)
    return product, order, tx


def promotion(store, identifier="promotion", **kwargs):
    purchase = store.one(
        "SELECT e.created_at,o.item_id FROM finance_wallet_events e "
        "JOIN finance_wallet_matches m ON m.transaction_id=e.transaction_id "
        "JOIN orders o ON o.id=m.deal_id WHERE e.operation='SELL' ORDER BY e.id LIMIT 1"
    )
    tx = transaction(identifier, **kwargs)
    tx["item_id"] = purchase["item_id"] if purchase else "unsold-listing"
    if purchase:
        stamp = datetime.fromisoformat(purchase["created_at"]) - timedelta(minutes=1)
        tx["created_at"] = stamp.isoformat()
        tx["completed_at"] = stamp.isoformat() if tx["status"] == "CONFIRMED" else None
    return tx


async def test_net_receipt_72_from_buyer_90_does_not_deduct_18_twice(shop):
    store, _, _ = shop
    await sale(shop)
    data = store.finance_dashboard(7)
    assert data["profit_cents"] == 5200
    assert data["profit"]["net_receipts_cents"] == 7200
    assert data["profit"]["commission_cents"] == 1800
    assert data["profit"]["sale_cost_cents"] == 2000
    assert data["profit"]["history_complete"] is False
    assert data["profit"]["status"] == "preliminary"
    assert data["profit"]["amount_basis"] == "seller_net_receipt"
    assert sum(row["profit_cents"] for row in data["daily"]) == 5200
    assert store.finance_list_operations() == []


@pytest.mark.parametrize("wallet_status", ["PENDING", "PROCESSING", "CONFIRMED"])
@pytest.mark.parametrize("batch", [False, True])
async def test_completed_sale_is_recognised_before_wallet_release_on_buyer_date(
    shop, wallet_status, batch
):
    from dataclasses import replace
    from unittest.mock import AsyncMock

    store, market, service = shop
    _, order, tx = await sale(shop)
    buyer_date = "2026-10-20T13:29:35.792Z"
    wallet_date = "2026-10-22T13:30:00Z"
    current = {
        **tx,
        "status": wallet_status,
        "completed_at": wallet_date if wallet_status == "CONFIRMED" else None,
    }
    store.finance_wallet_refresh_transaction(current)
    store.sync_market_statuses([replace(order, status="CONFIRMED")])
    market.finance_verified_deal_transaction = AsyncMock(
        return_value={
            "deal_id": order.id,
            "item_id": order.item_id,
            "transaction_id": tx["id"],
            "deal_status": "CONFIRMED",
            "deal_completed_at": buyer_date,
        }
    )
    market.finance_transaction = AsyncMock(return_value=current)
    if batch:
        result = await service.finance_reconcile_pending()
        assert result == {"checked": 1, "matched": 1, "failed": 0, "remaining": 0}
    else:
        await service.finance_reconcile_deal(order.id)
    report = store.finance_profit_period("2026-10-18", "2026-10-22", {})
    assert report["profit_cents"] == 5200
    assert report["calculated_sales_count"] == 1
    assert report["daily"]["2026-10-20"]["profit_cents"] == 5200
    assert report["daily"]["2026-10-22"]["profit_cents"] == 0
    assert report["pending_receipts_cents"] == (0 if wallet_status == "CONFIRMED" else 7200)
    assert report["amount_basis"] == "seller_net_sale"
    assert store.finance_wallet_observations()["entries"][0]["status"] == wallet_status
    # Releasing the same 72 RUB later must not book the sale a second time.
    store.finance_wallet_refresh_transaction({**tx, "completed_at": wallet_date})
    released = store.finance_profit_period("2026-10-18", "2026-10-22", {})
    assert released["profit_cents"] == 5200
    assert released["daily"]["2026-10-20"]["profit_cents"] == 5200
    assert released["daily"]["2026-10-22"]["profit_cents"] == 0
    assert released["pending_receipts_cents"] == 0


async def test_sent_sale_without_buyer_confirmation_is_not_profit(shop):
    store, _, _ = shop
    _, order, tx = await sale(shop)
    store.finance_wallet_refresh_transaction({**tx, "status": "PROCESSING", "completed_at": None})
    store.finance_wallet_match(order.id, tx["id"], deal_status="SENT")
    assert store.finance_dashboard(7)["profit_cents"] is None
    assert store.finance_dashboard(7)["profit"]["pending_receipts_cents"] == 0


async def test_completed_sales_on_two_days_are_visible_while_both_wallet_payments_are_held(shop):
    store, _, _ = shop
    for day in ("2026-10-20", "2026-10-21"):
        _, order, tx = await sale(shop, identifier=day)
        store.finance_wallet_refresh_transaction(
            {**tx, "status": "PROCESSING", "completed_at": None}
        )
        store.finance_wallet_match(
            order.id, tx["id"], deal_status="CONFIRMED", deal_completed_at=day + "T13:00:00Z"
        )
    report = store.finance_profit_period("2026-10-18", "2026-10-22", {})
    assert report["profit_cents"] == 10400
    assert report["pending_receipts_cents"] == 14400
    assert report["daily"]["2026-10-20"]["profit_cents"] == 5200
    assert report["daily"]["2026-10-21"]["profit_cents"] == 5200
    assert report["daily"]["2026-10-22"]["profit_cents"] == 0
    assert report["issues"] == {}


async def test_old_sales_are_reported_on_18_and_19_moscow_after_wallet_release_on_20(shop):
    store, _, _ = shop
    buyer_dates = [
        "2026-10-18T09:37:47.273Z",
        "2026-10-18T16:36:30.327Z",
        "2026-10-18T22:25:03.500Z",
    ]
    for index, stamp in enumerate(buyer_dates):
        _, order, tx = await sale(shop, cost=0, identifier=f"old-{index}")
        store.finance_wallet_refresh_transaction(
            {**tx, "completed_at": stamp.replace("2026-10-18", "2026-10-20")}
        )
        store.finance_wallet_match(
            order.id, tx["id"], deal_status="CONFIRMED", deal_completed_at=stamp
        )
    report = store.finance_profit_period(
        "2026-10-18", "2026-10-22", {}, timezone_name="Europe/Moscow"
    )
    assert report["profit_cents"] == 21600
    assert report["daily"]["2026-10-18"]["profit_cents"] == 14400
    assert report["daily"]["2026-10-19"]["profit_cents"] == 7200
    assert report["daily"]["2026-10-20"]["profit_cents"] == 0
    assert report["daily"]["2026-10-21"]["profit_cents"] == 0


async def test_return_before_wallet_release_reverses_recognised_sale_once(shop, monkeypatch):
    store, _, _ = shop
    _, order, tx = await sale(shop)
    store.finance_wallet_refresh_transaction({**tx, "status": "PROCESSING", "completed_at": None})
    store.finance_wallet_match(
        order.id, tx["id"], deal_status="CONFIRMED", deal_completed_at="2026-10-20T13:29:35Z"
    )
    monkeypatch.setattr("shopbot.finance.wallet_sync.utcnow", lambda: "2026-10-22T12:00:00Z")
    store.finance_wallet_refresh_transaction({**tx, "status": "ROLLED_BACK"})
    store.finance_wallet_match(order.id, tx["id"], deal_status="ROLLED_BACK")
    report = store.finance_profit_period("2026-10-18", "2026-10-22", {})
    assert report["profit_cents"] == -2000
    assert report["daily"]["2026-10-20"]["known_profit_cents"] == 5200
    assert report["daily"]["2026-10-22"]["known_profit_cents"] == -7200


async def test_net_receipt_profit_does_not_need_a_guessed_fee(shop):
    await sale(shop, fee=None)
    data = shop[0].finance_dashboard(7)
    assert data["profit_cents"] == 5200
    assert data["profit"]["commission_cents"] is None


async def test_pending_receipts_keep_known_profit_for_three_of_fourteen_sales(shop):
    store, _, _ = shop
    for index in range(14):
        value = (7000, 7000, 6800)[index] if index < 3 else 99999
        _, _, tx = await sale(shop, cost=0, identifier=f"sale-{index}", value=value)
        if index >= 3:
            store.finance_wallet_refresh_transaction(
                {**tx, "status": "PENDING", "completed_at": None}
            )
    report = store.finance_dashboard(7)
    assert report["profit_cents"] == 20800
    assert report["profit"]["known_profit_cents"] == 20800
    assert report["profit"]["calculated_sales_count"] == 3
    assert report["profit"]["sales_count"] == 14
    assert report["profit"]["issues"] == {"unconfirmed_receipts": 11}
    assert sum(point["known_profit_cents"] for point in report["daily"]) == 20800


async def test_missing_cost_is_not_zero_and_known_part_has_explicit_coverage(shop):
    store, _, _ = shop
    await sale(shop)
    await sale(shop, cost=None, identifier="unknown")
    data = store.finance_dashboard(7)
    assert data["profit_cents"] is None
    assert data["profit"]["known_profit_cents"] == 5200
    assert data["profit"]["calculated_sales_count"] == 1
    assert data["profit"]["sales_count"] == 2
    assert data["profit"]["issues"]["missing_costs"] == 1
    assert data["daily"][-1]["profit_cents"] is None


async def test_refund_of_excluded_unpriced_sale_does_not_reduce_known_sales_profit(shop):
    store, _, _ = shop
    await sale(shop)
    _, order, _ = await sale(shop, cost=None, identifier="unpriced-sale")
    refund = transaction("unpriced-refund", value=1200, fee=0, operation="REFUND")
    store.finance_wallet_ingest_page([refund], "", None)
    store.finance_match_wallet_cost("refund", order.id, refund["id"], True, 123)
    data = store.finance_dashboard(7)["profit"]
    assert data["refunds_cents"] == 1200
    assert data["calculated_refunds_cents"] == 0
    assert data["known_profit_cents"] == 5200
    store.finance_set_delivery_cost(order.id, "main", 400, 0, 123)
    updated = store.finance_dashboard(7)["profit"]
    assert updated["calculated_refunds_cents"] == 1200
    assert updated["profit_cents"] == 5200 + 7200 - 400 - 1200


async def test_purchase_is_not_expensed_twice_and_manual_reversal_changes_profit(shop):
    store, _, _ = shop
    product, _, _ = await sale(shop)
    store.finance_create_batch(
        product, "main", "Inventory", 10, 20_000, datetime.now(UTC).date().isoformat()
    )
    expense = store.finance_add_expense(500, "other", "Expense", "cash", str(uuid4()))
    assert store.finance_dashboard(7)["profit_cents"] == 4700
    store.finance_reverse_expense(expense["id"])
    assert store.finance_dashboard(7)["profit_cents"] == 5200


async def test_deleting_manual_expense_recalculates_daily_and_total_profit(shop):
    store, _, _ = shop
    await sale(shop)
    expense = store.finance_add_expense(500, "other", "Error", "cash", str(uuid4()))
    assert store.finance_dashboard(7)["profit_cents"] == 4700
    store.finance_delete_expense(expense["id"], 123)
    report = store.finance_dashboard(7)
    assert report["profit_cents"] == report["profit"]["known_profit_cents"] == 5200
    assert report["daily"][-1]["profit_cents"] == 5200
    assert report["expenses_cents"] == 0


async def test_pending_is_not_income_and_exact_refresh_can_restore_prior_status(shop):
    store, _, _ = shop
    _, _, tx = await sale(shop)
    store.finance_wallet_ingest_page([{**tx, "status": "ROLLED_BACK"}], "", None)
    assert store.finance_dashboard(7)["profit_cents"] == -2000
    # Historical pages cannot undo a later cancellation.
    store.finance_wallet_ingest_page([tx], "", None)
    assert store.finance_dashboard(7)["profit_cents"] == -2000
    # An explicit current get(id) can confirm A -> B -> A, without duplicate evidence.
    store.finance_wallet_refresh_transaction(tx)
    assert store.finance_dashboard(7)["profit_cents"] == 5200
    assert len(store.all("SELECT id FROM finance_wallet_events")) == 2
    store.finance_wallet_refresh_transaction({**tx, "status": "PENDING"})
    assert store.finance_dashboard(7)["profit_cents"] is None


async def test_explicit_partial_refund_is_idempotent_and_never_restocks_goods(shop):
    store, _, _ = shop
    product, order, _ = await sale(shop)
    refund = transaction("refund", value=1200, fee=0, operation="REFUND")
    store.finance_wallet_ingest_page([refund], "", None)
    assert store.finance_dashboard(7)["profit_cents"] is None
    result = store.finance_match_wallet_cost("refund", order.id, "refund", True, 123)
    assert store.finance_match_wallet_cost("refund", order.id, "refund", True, 123) == result
    data = store.finance_dashboard(7)
    assert data["profit_cents"] == 4000
    assert data["profit"]["refunds_cents"] == 1200
    assert store.stock_count(product) == 0
    assert store.finance_dashboard(7)["profit"]["sale_cost_cents"] == 2000
    assert len(store.all("SELECT id FROM finance_refund_matches")) == 1


async def test_rollback_plus_refund_is_not_deducted_twice(shop):
    store, _, _ = shop
    _, order, tx = await sale(shop)
    store.finance_wallet_ingest_page(
        [transaction("refund", value=7200, fee=0, operation="REFUND")], "", None
    )
    store.finance_match_wallet_cost("refund", order.id, "refund", True, 123)
    store.finance_wallet_refresh_transaction({**tx, "status": "ROLLED_BACK"})
    data = store.finance_dashboard(7)
    assert data["profit_cents"] is None
    assert data["profit"]["known_profit_cents"] == -2000
    assert data["profit"]["issues"]["ambiguous_refunds"] == 1


async def test_withdrawal_and_deposit_do_not_change_profit(shop):
    store, _, _ = shop
    await sale(shop)
    store.finance_wallet_ingest_page(
        [
            transaction("withdraw", value=50000, operation="WITHDRAW"),
            transaction("deposit", value=99999, operation="DEPOSIT"),
        ],
        "",
        None,
    )
    assert store.finance_dashboard(7)["profit_cents"] == 5200


async def test_promotion_link_resolves_local_attempt_review_without_charging_twice(shop):
    store, _, _ = shop
    product, _, _ = await sale(shop)
    listing = store.listings(product)[0]
    promo = store.db.execute(
        "INSERT INTO promotions(listing_id,cost,state,created_at) VALUES (?,?,?,?)",
        (listing["id"], 350, "succeeded", datetime.now(UTC).isoformat()),
    ).lastrowid
    store.finance_wallet_ingest_page(
        [promotion(store, "premium", value=350, fee=0, operation="ITEM_PREMIUM_PRIORITY")], "", None
    )
    before = store.finance_dashboard(7)
    assert before["profit_cents"] == 4850
    assert before["profit"]["known_profit_cents"] == 4850
    store.finance_match_wallet_cost("promotion", str(promo), "premium", True, 123)
    data = store.finance_dashboard(7)
    assert data["profit_cents"] == 4850
    assert data["profit"]["promotion_cents"] == 350
    store.finance_unmatch_wallet_cost("promotion", "premium", str(promo), True, 123)
    assert store.finance_dashboard(7)["profit"]["known_profit_cents"] == 4850


async def test_profit_90_less_20_percent_fee_account_cost_premium_and_top(shop):
    store, _, _ = shop
    _, order, tx = await sale(shop, cost=2000)
    store.db.execute("UPDATE orders SET amount=90 WHERE id=?", (order.id,))
    charges = [
        promotion(store, "premium-charge", value=1000, fee=0, operation="ITEM_PREMIUM_PRIORITY"),
        promotion(store, "top-charge", value=500, fee=0, operation="ITEM_CUSTOM_PRIORITY"),
    ]
    for _ in range(2):
        store.finance_wallet_ingest_page(charges, "", None)
        report = store.finance_dashboard(7)
        # 90 - 18 (20%) - 20 account - 10 Premium - 5 top = 37 RUB.
        assert report["profit_cents"] == 3700
        assert report["profit"]["known_profit_cents"] == 3700
        assert report["profit"]["net_sales_cents"] == tx["value_cents"] == 7200
        assert report["profit"]["commission_cents"] == 1800
        assert report["profit"]["sale_cost_cents"] == 2000
        assert report["profit"]["promotion_cents"] == 1500
    assert store.all("SELECT * FROM finance_promotion_matches") == []
    assert len(store.all("SELECT * FROM finance_wallet_events")) == 3


@pytest.mark.parametrize(
    "operation",
    ["ITEM_DEFAULT_PRIORITY", "ITEM_PREMIUM_PRIORITY", "ITEM_CUSTOM_PRIORITY", "ITEM_VIP_PRIORITY"],
)
async def test_verified_promotion_charge_is_an_expense_without_a_local_bot_attempt(shop, operation):
    store, _, _ = shop
    await sale(shop)
    store.finance_wallet_ingest_page(
        [promotion(store, "manual-promotion", value=350, fee=0, operation=operation)], "", None
    )
    report = store.finance_dashboard(7)
    assert report["profit_cents"] == 4850
    assert report["profit"]["promotion_cents"] == 350
    assert store.all("SELECT * FROM promotions") == []


@pytest.mark.parametrize("status", ["PENDING", "PROCESSING", "FAILED", "ROLLED_BACK"])
async def test_unpaid_or_reversed_promotion_is_not_an_expense(shop, status):
    store, _, _ = shop
    await sale(shop)
    store.finance_wallet_ingest_page(
        [
            promotion(
                store,
                "not-paid",
                value=350,
                fee=0,
                operation="ITEM_PREMIUM_PRIORITY",
                status=status,
            )
        ],
        "",
        None,
    )
    report = store.finance_dashboard(7)
    assert report["profit_cents"] == 5200
    assert report["profit"]["promotion_cents"] == 0


async def test_premium_waits_for_a_completed_sale_in_a_period_without_sales(shop):
    store, _, _ = shop
    store.finance_wallet_ingest_page(
        [promotion(store, "premium-only", value=350, fee=0, operation="ITEM_PREMIUM_PRIORITY")],
        "",
        None,
    )
    report = store.finance_dashboard(7)
    assert report["profit_cents"] is None
    assert report["profit"]["promotion_cents"] == 0
    assert report["profit"]["deferred_promotion_cents"] == 350


async def test_promotion_refund_and_history_replay_do_not_double_charge_profit(shop):
    store, _, _ = shop
    await sale(shop)
    charge = promotion(store, "premium", value=350, fee=0, operation="ITEM_PREMIUM_PRIORITY")
    store.finance_wallet_ingest_page([charge], "", None)
    assert store.finance_dashboard(7)["profit_cents"] == 4850
    store.finance_wallet_refresh_transaction({**charge, "status": "ROLLED_BACK"})
    assert store.finance_dashboard(7)["profit_cents"] == 5200
    store.finance_wallet_ingest_page([charge], "", None)
    assert store.finance_dashboard(7)["profit_cents"] == 5200
    store.finance_wallet_refresh_transaction(charge)
    assert store.finance_dashboard(7)["profit_cents"] == 4850


@pytest.mark.parametrize(
    "missing,reason",
    [
        ({"value_cents": None}, "unknown_promotion_amounts"),
        ({"fee_cents": None}, "unknown_promotion_fees"),
        ({"fee_cents": 50}, "unknown_promotion_fees"),
    ],
)
async def test_unclear_promotion_cost_keeps_profit_preliminary(shop, missing, reason):
    store, _, _ = shop
    await sale(shop)
    tx = promotion(store, "unclear-charge", value=350, fee=0, operation="ITEM_PREMIUM_PRIORITY")
    store.finance_wallet_ingest_page([{**tx, **missing}], "", None)
    report = store.finance_dashboard(7)
    assert report["profit_cents"] is None
    assert report["profit"]["known_profit_cents"] == 5200
    assert report["profit"]["issues"][reason] == 1


async def test_refund_link_requires_owner_confirmation_and_rejects_over_refund(shop):
    store, _, _ = shop
    _, order, _ = await sale(shop)
    store.finance_wallet_ingest_page(
        [transaction("refund", value=7300, fee=0, operation="REFUND")], "", None
    )
    for confirmed in (False, 1, "yes"):
        with pytest.raises(ValueError):
            store.finance_match_wallet_cost("refund", order.id, "refund", confirmed, 123)
    with pytest.raises(ValueError, match="превышают"):
        store.finance_match_wallet_cost("refund", order.id, "refund", True, 123)
    assert store.all("SELECT id FROM finance_refund_matches") == []


async def test_late_receipt_uses_frozen_cost_once_on_receipt_date(shop):
    store, _, _ = shop
    _, order, tx = await sale(shop)
    old = (datetime.now(UTC) - timedelta(days=45)).isoformat()
    store.db.execute("UPDATE finance_sale_costs SET captured_at=? WHERE deal_id=?", (old, order.id))
    assert store.finance_dashboard(7)["cost_cents"] == 0
    assert store.finance_dashboard(7)["profit_cents"] == 5200


async def test_unknown_sale_amount_and_date_reduce_coverage(shop):
    store, _, _ = shop
    await sale(shop)
    _, _, tx = await sale(shop, identifier="no-amount", value=None)
    result = store.finance_dashboard(7)["profit"]
    assert result["profit_cents"] is None
    assert result["calculated_sales_count"] == 1
    assert result["sales_count"] == 2
    store.finance_wallet_refresh_transaction({**tx, "value_cents": 7200, "completed_at": None})
    assert store.finance_dashboard(7)["profit"]["issues"]["unknown_sale_dates"] == 1


async def test_refund_rechecks_cumulative_amounts_after_transaction_correction(shop):
    store, _, _ = shop
    _, order, _ = await sale(shop)
    tx = transaction("refund", value=1000, fee=0, operation="REFUND")
    store.finance_wallet_ingest_page([tx], "", None)
    store.finance_match_wallet_cost("refund", order.id, tx["id"], True, 123)
    assert store.finance_dashboard(7)["profit_cents"] == 4200
    store.finance_wallet_refresh_transaction({**tx, "value_cents": 8000})
    report = store.finance_dashboard(7)["profit"]
    assert report["profit_cents"] is None
    assert report["issues"]["ambiguous_refunds"] == 1


async def test_exact_refresh_does_not_advance_history_cursor_or_move_rollback_date(
    shop, monkeypatch
):
    store, _, _ = shop
    _, _, tx = await sale(shop)
    store.finance_wallet_ingest_page([], "", "opaque-next")
    rollback = {**tx, "status": "ROLLED_BACK"}
    store.finance_wallet_refresh_transaction(rollback)
    head = store.one(
        "SELECT checked_at FROM finance_wallet_heads WHERE transaction_id=?", (tx["id"],)
    )
    monkeypatch.setattr("shopbot.finance.wallet_sync.utcnow", lambda: "2099-01-01T00:00:00+00:00")
    store.finance_wallet_refresh_transaction(rollback)
    assert store.finance_wallet_state()["checkpoint"] == "opaque-next"
    assert (
        store.one("SELECT checked_at FROM finance_wallet_heads WHERE transaction_id=?", (tx["id"],))
        == head
    )


async def test_runtime_refresh_is_bounded_and_rejects_other_transaction_id(shop, monkeypatch):
    store, market, service = shop
    _, _, tx = await sale(shop)
    calls = []

    async def page(cursor):
        return {"transactions": [], "next_cursor": None}

    async def refresh(identifier):
        calls.append(identifier)
        return tx

    monkeypatch.setattr(market, "finance_transactions", page, raising=False)
    monkeypatch.setattr(market, "finance_transaction", refresh, raising=False)
    await service.finance_maintenance_tick()
    assert calls == [tx["id"]]
    assert store.finance_dashboard(7)["profit_cents"] == 5200

    async def wrong(identifier):
        return {**tx, "id": "other-transaction"}

    monkeypatch.setattr(market, "finance_transaction", wrong, raising=False)
    await service.finance_maintenance_tick()
    assert (
        store.one("SELECT id FROM finance_wallet_events WHERE transaction_id='other-transaction'")
        is None
    )


async def test_owner_can_correct_and_remove_manual_link_with_audit_and_stale_write_protection(shop):
    store, _, _ = shop
    _, first, _ = await sale(shop)
    _, second, _ = await sale(shop, identifier="second")
    refund = transaction("refund-edit", value=1200, fee=0, operation="REFUND")
    store.finance_wallet_ingest_page([refund], "", None)
    store.finance_match_wallet_cost("refund", first.id, refund["id"], True, 123)
    with pytest.raises(ValueError, match="изменена"):
        store.finance_match_wallet_cost("refund", second.id, refund["id"], True, 123)
    store.finance_match_wallet_cost(
        "refund", second.id, refund["id"], True, 123, expected_target=first.id
    )
    with pytest.raises(ValueError, match="изменена"):
        store.finance_unmatch_wallet_cost("refund", refund["id"], first.id, True, 123)
    assert store.finance_unmatch_wallet_cost("refund", refund["id"], second.id, True, 123)[
        "removed"
    ]
    assert store.finance_dashboard(7)["profit"]["issues"]["unmatched_refunds"] == 1
    assert store.one("SELECT id FROM audit WHERE action='finance.refund.rematch' AND actor=123")
    assert store.one("SELECT id FROM audit WHERE action='finance.refund.unmatch' AND actor=123")
    assert len(store.all("SELECT id FROM finance_wallet_events")) == 3


async def test_dashboard_query_count_does_not_grow_with_product_count(shop):
    store, _, _ = shop
    await sale(shop, identifier="first")

    def measured():
        queries = []
        store.db.set_trace_callback(queries.append)
        try:
            report = store.finance_dashboard(7)
        finally:
            store.db.set_trace_callback(None)
        return report, [query for query in queries if query.lstrip().upper().startswith("SELECT")]

    first, first_queries = measured()
    for index in range(12):
        await sale(shop, identifier=f"extra-{index}")
    report, queries = measured()
    assert len(queries) == len(first_queries)
    assert report["profit_cents"] == first["profit_cents"] * 13
    assert len(report["profit"]["products"]) == 13
    assert all(row["name"] == "Rockstar" for row in report["profit"]["products"])
    assert not any("MAX(" in query and "finance_wallet_events" in query for query in queries)


async def test_linked_pending_receipt_is_counted_as_a_gap_instead_of_zero_sales(shop):
    store, _, _ = shop
    _, order, tx = await sale(shop)
    store.finance_wallet_refresh_transaction({**tx, "status": "PENDING", "completed_at": None})
    result = store.finance_dashboard(7)
    assert result["profit"]["sales_count"] == 1
    assert result["profit"]["issues"]["unconfirmed_receipts"] == 1
    assert result["profit_cents"] is None
    assert result["cost_cents"] == 2000


async def test_product_report_keeps_pending_and_unmatched_sales_visible(shop):
    store, _, service = shop
    confirmed_product, _, _ = await sale(shop, identifier="confirmed")
    pending_products = []
    for status in ("PENDING", "PROCESSING"):
        product, order = await stocked(shop, values=[f"{uuid4()}:secret"])
        store.finance_set_product_cost(product, "main", "fixed", 1000, 0, 123)
        await service.process(order.id)
        tx = transaction(status, status=status)
        store.finance_wallet_ingest_page([tx], "", None)
        store.finance_wallet_match(order.id, tx["id"])
        pending_products.append(product)
    unmatched_product, order = await stocked(shop, values=[f"{uuid4()}:secret"])
    await service.process(order.id)

    report = store.finance_dashboard(7)
    rows = {row["product_id"]: row for row in report["profit"]["products"]}
    assert set(rows) == {confirmed_product, *pending_products, unmatched_product}
    assert rows[confirmed_product]["settled_sales_count"] == 1
    for product in pending_products:
        assert rows[product]["sales_count"] == rows[product]["pending_sales_count"] == 1
        assert rows[product]["settled_sales_count"] == 0
        assert rows[product]["net_receipts_cents"] == 0
    assert rows[unmatched_product]["unmatched_sales_count"] == 1
    assert report["profit"]["sales_count"] == 4
    assert report["profit"]["known_profit_cents"] == 5200
    assert report["profit_cents"] is None

    store.finance_wallet_ingest_page([transaction("PENDING")], "", None)
    rows = {row["product_id"]: row for row in store.finance_dashboard(7)["profit"]["products"]}
    assert rows[pending_products[0]]["pending_sales_count"] == 0
    assert rows[pending_products[0]]["settled_sales_count"] == 1
    assert rows[pending_products[0]]["known_profit_cents"] == 6200
    assert rows[pending_products[0]]["sales_count"] == 1


async def test_product_table_excludes_reversed_sales_without_changing_accounting(shop):
    store, _, service = shop
    kept, _, _ = await sale(shop, identifier="kept")
    removed, order, tx = await sale(shop, identifier="returned")
    store.finance_wallet_refresh_transaction({**tx, "status": "ROLLED_BACK"})
    pending, cancelled = await stocked(shop, values=[f"{uuid4()}:secret"])
    await service.process(cancelled.id)
    store.db.execute("UPDATE orders SET market_status='ROLLED_BACK' WHERE id=?", (cancelled.id,))

    store.finance_return_base_delivery(order.id, "main", True, 0, 123)
    store.finance_return_base_delivery(cancelled.id, "main", True, 0, 123)
    report = store.finance_dashboard(7)
    assert {row["product_id"] for row in report["profit"]["products"]} == {kept}
    assert removed != pending != kept
    assert report["profit"]["products"][0]["sales_count"] == 1
    # Hiding a row does not erase the original receipt, its reversal or inventory costs.
    assert report["profit"]["refunds_cents"] == 7200
    assert store.order(order.id) is not None
