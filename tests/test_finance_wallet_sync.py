"""Wallet sync checkpoints, append-only status history and verified links."""

import sqlite3
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from tests.conftest import stocked


def wallet_tx(identifier="txn-1", status="CONFIRMED", value=1234, fee=34):
    return {
        "id": identifier,
        "operation": "SELL",
        "direction": "IN",
        "status": status,
        "value_cents": value,
        "fee_cents": fee,
        "created_at": "2026-10-20T00:01:00+00:00",
        "completed_at": "2026-10-20T00:02:00+00:00",
        "settlement_verified": False,
    }


def recent_wallet_tx(identifier="txn-1", status="CONFIRMED", value=1234, fee=34):
    """Use the current UTC day for rolling-dashboard tests, not historical fixtures."""
    timestamp = datetime.now(UTC).replace(microsecond=0).isoformat()
    return {
        **wallet_tx(identifier, status, value, fee),
        "created_at": timestamp,
        "completed_at": timestamp,
    }


def test_wallet_import_replays_without_duplicate_and_tracks_status_changes(shop):
    store, _, _ = shop
    original = wallet_tx()
    first = store.finance_wallet_ingest_page([original], "", "opaque-2")
    assert first["new_observations"] == 1
    assert first["has_more"] is True
    assert store.finance_wallet_state()["checkpoint"] == "opaque-2"
    with pytest.raises(ValueError, match="Курсор синхронизации"):
        store.finance_wallet_ingest_page([original], "", "opaque-2")
    second = store.finance_wallet_ingest_page([original], "opaque-2", None)
    assert second["new_observations"] == 0
    assert second["has_more"] is False
    assert store.finance_wallet_state()["checkpoint"] == ""

    changed = wallet_tx(status="ROLLED_BACK", value=1234, fee=None)
    third = store.finance_wallet_ingest_page([changed], "", None)
    assert third["new_observations"] == 1
    # A historical replay cannot erase newer evidence.
    replay = store.finance_wallet_ingest_page([original], "", None)
    assert replay["new_observations"] == 0
    records = store.finance_wallet_observations()
    assert records["total"] == 1
    assert records["entries"][0]["status"] == "ROLLED_BACK"
    assert len(store.all("SELECT id FROM finance_wallet_events")) == 2
    assert store.finance_list_operations() == []
    assert store.finance_overview()["revenue_cents"] is None
    assert store.finance_overview()["profit_cents"] is None


def test_wallet_invalid_page_is_atomic_and_cannot_advance_checkpoint(shop):
    store, _, _ = shop
    for items, cursor, next_cursor in (
        ([wallet_tx(), wallet_tx("txn-2", value=True)], "", None),
        ([wallet_tx()] * 21, "", None),
        ([wallet_tx("same"), wallet_tx("same", status="FAILED")], "", None),
        ([wallet_tx()], "", ""),
        ([wallet_tx()], "", "x" * 513),
    ):
        with pytest.raises(ValueError):
            store.finance_wallet_ingest_page(items, cursor, next_cursor)
    assert store.all("SELECT id FROM finance_wallet_events") == []
    assert store.finance_wallet_state()["last_checked_at"] is None


@pytest.mark.asyncio
async def test_wallet_match_requires_local_order_observation_and_no_conflicts(shop):
    store, _, service = shop
    _, sale = await stocked(shop)
    other, different = await stocked(shop, values=["other:secret"])
    assert other
    with pytest.raises(ValueError, match="Сначала загрузите транзакцию"):
        store.finance_wallet_match(sale.id, "tx-1")
    store.finance_wallet_ingest_page([wallet_tx("tx-1"), wallet_tx("tx-2")], "", None)
    assert store.finance_wallet_match(sale.id, "tx-1")["verified"] is True
    assert store.finance_wallet_match(sale.id, "tx-1")["verified"] is True
    with pytest.raises(ValueError, match="другой сделкой"):
        store.finance_wallet_match(different.id, "tx-1")
    with pytest.raises(ValueError, match="другой транзакцией"):
        store.finance_wallet_match(sale.id, "tx-2")
    report = store.finance_wallet_observations()
    assert report["entries"][0]["matched_deal_id"] is None
    assert report["entries"][1]["matched_deal_id"] == sale.id
    assert "buyer" not in str(report)
    assert "secret" not in str(report)


async def test_late_buyer_confirmation_appends_once_without_changing_original_match(shop):
    from tests.test_finance_profit import sale

    store, _, _ = shop
    _, order, tx = await sale(shop)
    store.finance_wallet_refresh_transaction({**tx, "status": "PROCESSING", "completed_at": None})
    original = store.one("SELECT * FROM finance_wallet_matches WHERE deal_id=?", (order.id,))
    assert original["deal_confirmed_at"] is None
    assert store.finance_wallet_pending_count() == 1
    for confirmation in ("2026-10-20T13:00:00Z", "2026-10-21T14:00:00Z"):
        store.finance_wallet_match(
            order.id, tx["id"], deal_status="CONFIRMED", deal_completed_at=confirmation
        )
        # Older readers/retries may omit metadata. Neither call rewrites history.
        store.finance_wallet_match(order.id, tx["id"])
        assert (
            store.one("SELECT * FROM finance_wallet_matches WHERE deal_id=?", (order.id,))
            == original
        )
    confirmations = store.all("SELECT * FROM finance_deal_confirmations")
    assert len(confirmations) == 1
    assert confirmations[0]["confirmed_at"] == "2026-10-20T13:00:00Z"
    assert store.finance_wallet_pending_count() == 0
    entry = store.finance_wallet_observations()["entries"][0]
    assert entry["deal_status"] == "CONFIRMED"
    assert entry["deal_confirmed_at"] == "2026-10-20T13:00:00Z"
    assert entry["status"] == "PROCESSING"
    report = store.finance_profit_period("2026-10-20", "2026-10-22", {})
    assert report["profit_cents"] == 5200
    assert report["daily"]["2026-10-20"]["profit_cents"] == 5200
    assert report["daily"]["2026-10-21"]["profit_cents"] == 0
    for sql in (
        "UPDATE finance_wallet_matches SET deal_status='CONFIRMED'",
        "UPDATE finance_deal_confirmations SET confirmed_at='2026-10-22T00:00:00Z'",
        "DELETE FROM finance_deal_confirmations",
    ):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            store.db.execute(sql)


async def test_confirmation_record_is_not_added_for_conflicting_wallet_link(shop):
    store, _, _ = shop
    _, order = await stocked(shop)
    _, other = await stocked(shop)
    store.finance_wallet_ingest_page([wallet_tx("conflict")], "", None)
    store.finance_wallet_match(order.id, "conflict")
    with pytest.raises(ValueError, match="другой сделкой"):
        store.finance_wallet_match(
            other.id,
            "conflict",
            deal_status="CONFIRMED",
            deal_completed_at="2026-10-20T13:00:00Z",
        )
    assert store.all("SELECT * FROM finance_deal_confirmations") == []


async def test_existing_confirmation_from_schema_028_survives_upgrade(shop):
    from pathlib import Path

    from shopbot.store import Store

    store, _, service = shop
    product, order = await stocked(shop)
    store.finance_set_product_cost(product, "main", "fixed", 2000, 0, 123)
    await service.process(order.id)
    pending = {
        **wallet_tx("upgrade-confirmed", status="PROCESSING", value=7200),
        "completed_at": None,
    }
    store.finance_wallet_ingest_page([pending], "", None)
    # Migration 028 could store confirmation at the time the link was first inserted.
    store.db.execute(
        "INSERT INTO finance_wallet_matches "
        "(transaction_id,deal_id,matched_at,deal_status,deal_confirmed_at) VALUES (?,?,?,?,?)",
        (pending["id"], order.id, "2026-10-20T13:01:00Z", "CONFIRMED", "2026-10-20T13:00:00Z"),
    )
    original = store.all("SELECT * FROM finance_wallet_matches")
    store.db.execute("DROP TABLE finance_deal_confirmations")
    path = Path(store.db.execute("PRAGMA database_list").fetchone()["file"])
    upgraded = Store(path, store.vault, store.admins)
    try:
        assert upgraded.all("SELECT * FROM finance_wallet_matches") == original
        assert (
            upgraded.finance_wallet_observations()["entries"][0]["deal_confirmed_at"]
            == "2026-10-20T13:00:00Z"
        )
        assert upgraded.finance_wallet_pending_count() == 0
        upgraded.finance_wallet_match(order.id, pending["id"])
        report = upgraded.finance_profit_period("2026-10-20", "2026-10-22", {})
        assert report["daily"]["2026-10-20"]["profit_cents"] == 5200
    finally:
        upgraded.close()


@pytest.mark.asyncio
async def test_wallet_service_network_failure_preserves_checkpoint(shop, monkeypatch):
    store, market, service = shop
    calls = []

    async def wallet(cursor):
        calls.append(cursor)
        if cursor == "next":
            raise TimeoutError("wallet unavailable")
        return {"transactions": [wallet_tx()], "next_cursor": "next"}

    monkeypatch.setattr(market, "finance_transactions", wallet, raising=False)
    first = await service.finance_sync_wallet_page()
    assert first["new_observations"] == 1
    with pytest.raises(TimeoutError):
        await service.finance_sync_wallet_page()
    assert store.finance_wallet_state()["checkpoint"] == "next"
    assert calls == [None, "next"]
    assert len(store.all("SELECT id FROM finance_wallet_events")) == 1


async def test_owner_wallet_history_load_deducts_200_from_eight_sale_profit_464(shop, monkeypatch):
    from shopbot.playerok.marketplace import PlayerokMarketplace
    from tests.test_finance_profit import sale

    store, market, service = shop
    for index in range(8):
        await sale(shop, cost=1400, identifier=f"sale-{index}")
    assert store.finance_dashboard(7)["profit_cents"] == 46400
    charges = []
    from datetime import datetime, timedelta

    for index in range(8):
        purchase = store.one(
            "SELECT e.created_at,o.item_id FROM finance_wallet_events e "
            "JOIN finance_wallet_matches m ON m.transaction_id=e.transaction_id "
            "JOIN orders o ON o.id=m.deal_id WHERE e.transaction_id=?",
            (f"sale-{index}",),
        )
        stamp = (datetime.fromisoformat(purchase["created_at"]) - timedelta(minutes=1)).isoformat()
        charges.append(
            {
                "id": f"premium-{index}",
                "itemId": purchase["item_id"],
                "operation": "ITEM_PREMIUM_PRIORITY",
                "direction": "OUT",
                "status": "CONFIRMED",
                "value": 25,
                "fee": 0,
                "createdAt": stamp,
                "completedAt": stamp,
            }
        )
    calls = []

    async def execute(query, variables, *, operation_name, auth):
        assert variables["filter"] == {"userId": "seller-owner"}
        assert "itemId" in query and auth is True
        calls.append(variables)
        return {
            "transactions": {
                "edges": [{"node": item} for item in charges],
                "pageInfo": {"hasNextPage": False},
            }
        }

    client = object.__new__(PlayerokMarketplace)
    client.seller_id = "seller-owner"
    client.account = SimpleNamespace(graphql=SimpleNamespace(execute=execute))
    monkeypatch.setattr(market, "finance_transactions", client.finance_transactions, raising=False)
    for _ in range(2):
        await service.finance_sync_wallet_page()
        report = store.finance_dashboard(7)
        assert report["profit"]["net_sales_cents"] == 57600
        assert report["profit"]["sale_cost_cents"] == 11200
        assert report["profit"]["promotion_cents"] == 20000
        assert report["profit_cents"] == 26400
    assert len(calls) == 2
    assert len(store.all("SELECT * FROM finance_wallet_events")) == 16


@pytest.mark.asyncio
async def test_wallet_service_matches_only_verified_marketplace_reference(shop, monkeypatch):
    store, market, service = shop
    _, sale = await stocked(shop)
    store.finance_wallet_ingest_page([wallet_tx("verified-tx")], "", None)

    async def verified(deal_id):
        return {
            "deal_id": deal_id,
            "transaction_id": "verified-tx",
            "item_id": sale.item_id,
        }

    monkeypatch.setattr(market, "finance_verified_deal_transaction", verified, raising=False)
    result = await service.finance_reconcile_deal(sale.id)
    assert result["transaction_id"] == "verified-tx"
    assert (await service.finance_reconcile_deal(sale.id)) == result
    assert store.finance_overview()["revenue_cents"] is None

    async def mismatched(deal_id):
        return {
            "deal_id": deal_id,
            "transaction_id": "verified-tx",
            "item_id": "another-listing",
        }

    monkeypatch.setattr(market, "finance_verified_deal_transaction", mismatched, raising=False)
    with pytest.raises(ValueError, match="отличается"):
        await service.finance_reconcile_deal(sale.id)


@pytest.mark.asyncio
async def test_wallet_service_rejects_unavailable_local_order_without_playerok_call(
    shop, monkeypatch
):
    _, market, service = shop
    calls = []

    async def bad(deal_id):
        calls.append(deal_id)
        return SimpleNamespace()

    monkeypatch.setattr(market, "finance_verified_deal_transaction", bad, raising=False)
    with pytest.raises(ValueError, match="не найдена"):
        await service.finance_reconcile_deal("someone-elses-order")
    assert calls == []


def test_wallet_report_uses_only_latest_states_and_separates_refunds(shop):
    store, _, _ = shop
    empty = store.finance_wallet_report()
    assert empty["observed_count"] == 0
    assert empty["history_complete"] is False
    assert empty["revenue_cents"] is None
    assert empty["profit_cents"] is None

    sale = wallet_tx("sale-1", value=15000)
    refund = {**wallet_tx("refund-1", value=2500), "operation": "REFUND", "direction": "OUT"}
    other = wallet_tx("sale-2", value=999)
    pending = wallet_tx("sale-3", status="PENDING", value=None)
    store.finance_wallet_ingest_page([sale, refund, other, pending], "", None)

    # A local matched sale contributes to the observed wallet amount, not to revenue.
    product = store.create_product("One", "link", 123)
    store.bind(product, "demo:one", "One", 123)
    from shopbot.domain import Sale, utcnow

    store.observe(Sale("deal-one", "demo:one", "chat", "Buyer", 100, "PAID", utcnow(), True))
    store.finance_wallet_match("deal-one", "sale-1")

    report = store.finance_wallet_report()
    assert report["observed_count"] == 4
    assert report["confirmed_count"] == 3
    assert report["pending_count"] == 1
    assert report["matched_count"] == 1
    assert report["confirmed_matched_sale_count"] == 1
    assert report["confirmed_matched_wallet_value_cents"] == 15000
    assert report["confirmed_refund_event_count"] == 1
    assert report["observed_refund_value_cents"] == 2500
    assert report["refunds_matched_to_deals"] is False

    # A later rollback removes that sale from current confirmed turnover.
    store.finance_wallet_ingest_page(
        [wallet_tx("sale-1", status="ROLLED_BACK", value=15000)], "", None
    )
    report = store.finance_wallet_report()
    assert report["rolled_back_count"] == 1
    assert report["confirmed_matched_sale_count"] == 0
    assert report["confirmed_matched_wallet_value_cents"] == 0
    assert report["confirmed_count"] == 2
    assert report["revenue_cents"] is None
    assert store.finance_list_operations() == []


def test_wallet_report_never_coerces_unknown_amount_to_zero(shop):
    store, _, _ = shop
    from shopbot.domain import Sale, utcnow

    product = store.create_product("Unknown", "link", 123)
    store.bind(product, "demo:unknown", "Unknown", 123)
    store.observe(Sale("deal-unknown", "demo:unknown", "chat", "Buyer", 10, "PAID", utcnow(), True))
    refund = {**wallet_tx("refund-unknown", value=None), "operation": "REFUND"}
    store.finance_wallet_ingest_page([wallet_tx("sale-unknown", value=None), refund], "", None)
    store.finance_wallet_match("deal-unknown", "sale-unknown")
    report = store.finance_wallet_report()
    assert report["confirmed_matched_sale_count"] == 1
    assert report["confirmed_matched_wallet_value_cents"] is None
    assert report["confirmed_refund_event_count"] == 1
    assert report["observed_refund_value_cents"] is None
    assert report["needs_amount_review"] == 2
    assert report["profit_cents"] is None


@pytest.mark.asyncio
async def test_wallet_automatch_queue_is_durable_fair_and_skips_linked_orders(shop):
    store, _, service = shop
    assert store.finance_wallet_next_match_candidate() is None
    sales = []
    for index in range(3):
        _, sale = await stocked(shop, values=[f"unique-account-{index}:password"])
        sales.append(sale)
        await service.process(sale.id)
    store.finance_wallet_ingest_page([wallet_tx("auto-wallet-1")], "", None)
    ids = sorted(sale.id for sale in sales)
    assert [store.finance_wallet_next_match_candidate() for _ in range(4)] == [
        *ids,
        ids[0],
    ]
    assert (
        store.finance_wallet_match(
            ids[0],
            "auto-wallet-1",
            deal_status="CONFIRMED",
            deal_completed_at=wallet_tx()["completed_at"],
        )["verified"]
        is True
    )
    # The fully verified order disappears from future sweeps.
    assert [store.finance_wallet_next_match_candidate() for _ in range(3)] == [
        ids[1],
        ids[2],
        ids[1],
    ]


@pytest.mark.asyncio
async def test_periodic_wallet_matching_requires_direct_marketplace_confirmation(shop, monkeypatch):
    store, market, service = shop
    _, sale = await stocked(shop)
    await service.process(sale.id)
    calls = []

    async def wallet(cursor):
        calls.append(("wallet", cursor))
        return {"transactions": [wallet_tx("auto-wallet-txn")], "next_cursor": None}

    async def verified(deal_id):
        calls.append(("verify", deal_id))
        return {
            "deal_id": deal_id,
            "item_id": sale.item_id,
            "transaction_id": "auto-wallet-txn",
            "deal_status": "CONFIRMED",
            "deal_completed_at": wallet_tx()["completed_at"],
        }

    monkeypatch.setattr(market, "finance_transactions", wallet, raising=False)
    monkeypatch.setattr(market, "finance_verified_deal_transaction", verified, raising=False)
    await service.finance_maintenance_tick()
    report = store.finance_wallet_report()
    assert report["matched_count"] == 1
    assert report["confirmed_matched_sale_count"] == 1
    assert calls == [("wallet", None), ("verify", sale.id)]
    await service.finance_maintenance_tick()
    assert calls[-1] == ("wallet", None)
    assert store.finance_wallet_report()["matched_count"] == 1
    assert store.finance_overview()["profit_cents"] is None


@pytest.mark.asyncio
async def test_automatch_failure_does_not_block_subsequent_orders(shop, monkeypatch):
    store, market, service = shop
    sales = []
    for index in range(2):
        _, sale = await stocked(shop, values=[f"failure-{index}:pw"])
        sales.append(sale)
        await service.process(sale.id)
    store.finance_wallet_ingest_page([wallet_tx("real-wallet-reference")], "", None)
    calls = []

    async def wallet(cursor):
        return {"transactions": [], "next_cursor": None}

    async def unavailable(deal_id):
        calls.append(deal_id)
        raise TimeoutError("Playerok unavailable")

    monkeypatch.setattr(market, "finance_transactions", wallet, raising=False)
    monkeypatch.setattr(market, "finance_verified_deal_transaction", unavailable, raising=False)
    await service.finance_maintenance_tick()
    await service.finance_maintenance_tick()
    assert sorted(calls) == sorted([sale.id for sale in sales] * 2)
    assert store.finance_wallet_report()["matched_count"] == 0


async def test_manual_reconciliation_uses_direct_transaction_without_waiting_for_history(shop):
    from unittest.mock import AsyncMock

    store, market, service = shop
    orders = []
    for index in range(3):
        product, order = await stocked(shop, values=[f"manual-{index}:secret"])
        store.finance_set_product_cost(product, "main", "fixed", 2000, 0, 123)
        await service.process(order.id)
        orders.append(order)
    by_id = {order.id: order for order in orders}
    receipt = recent_wallet_tx(value=7200)

    async def reference(deal_id):
        return {
            "deal_id": deal_id,
            "item_id": by_id[deal_id].item_id,
            "transaction_id": f"receipt-{deal_id}",
            "deal_status": "CONFIRMED",
            "deal_completed_at": receipt["completed_at"],
        }

    market.finance_verified_deal_transaction = AsyncMock(side_effect=reference)
    market.finance_transaction = AsyncMock(
        side_effect=lambda identifier: {**receipt, "id": identifier}
    )
    result = await service.finance_reconcile_pending()
    assert result == {"checked": 3, "matched": 3, "failed": 0, "remaining": 0}
    assert store.finance_dashboard(7)["profit_cents"] == 15600
    assert len(store.all("SELECT id FROM finance_wallet_events")) == 3


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize(
    "incomplete",
    [
        {"status": "PENDING", "completed_at": None},
        {"status": "PROCESSING", "completed_at": None},
        {"value_cents": None},
        {"completed_at": None},
    ],
    ids=["pending", "processing", "missing-amount", "missing-date"],
)
async def test_confirmation_refreshes_an_already_linked_pending_receipt(shop, batch, incomplete):
    from dataclasses import replace
    from unittest.mock import AsyncMock

    from tests.test_finance_profit import sale

    store, market, service = shop
    _, order, receipt = await sale(shop)
    store.finance_wallet_refresh_transaction({**receipt, **incomplete})
    store.sync_market_statuses([replace(order, status="CONFIRMED")])
    assert store.order(order.id)["market_status"] == "CONFIRMED"
    assert store.finance_dashboard(7)["profit_cents"] is None
    market.finance_verified_deal_transaction = AsyncMock(
        return_value={
            "deal_id": order.id,
            "item_id": order.item_id,
            "transaction_id": receipt["id"],
        }
    )
    market.finance_transaction = AsyncMock(return_value=receipt)
    market.finance_verified_deal_transaction.return_value.update(
        deal_status="CONFIRMED", deal_completed_at=receipt["completed_at"]
    )
    if batch:
        result = await service.finance_reconcile_pending()
        assert result == {"checked": 1, "matched": 1, "failed": 0, "remaining": 0}
    else:
        await service.finance_reconcile_deal(order.id)
    assert store.finance_dashboard(7)["profit_cents"] == 5200
    market.finance_transaction.assert_awaited_once_with(receipt["id"])
    assert len(store.all("SELECT id FROM finance_wallet_events")) == 2


@pytest.mark.parametrize("local_status", ["PAID", "SENT", "CONFIRMED"])
async def test_old_released_wallet_payment_is_rechecked_for_buyer_completion_date(
    shop, local_status
):
    from dataclasses import replace
    from unittest.mock import AsyncMock

    from tests.test_finance_profit import sale

    store, market, service = shop
    _, order, tx = await sale(shop)
    store.sync_market_statuses([replace(order, status=local_status)])
    settled = {**tx, "completed_at": "2026-10-20T16:36:58.044Z"}
    store.finance_wallet_refresh_transaction(settled)
    market.finance_verified_deal_transaction = AsyncMock(
        return_value={
            "deal_id": order.id,
            "item_id": order.item_id,
            "transaction_id": tx["id"],
            "deal_status": "CONFIRMED",
            "deal_completed_at": "2026-10-18T16:36:30.327Z",
        }
    )
    market.finance_transaction = AsyncMock(return_value=settled)
    result = await service.finance_reconcile_pending()
    assert result == {"checked": 1, "matched": 1, "failed": 0, "remaining": 0}
    report = store.finance_profit_period("2026-10-18", "2026-10-22", {})
    assert report["daily"]["2026-10-18"]["profit_cents"] == 5200
    assert report["daily"]["2026-10-20"]["profit_cents"] == 0
    market.finance_transaction.assert_awaited_once_with(tx["id"])


async def test_background_settles_linked_pending_receipt_without_scanning_old_history(shop):
    from unittest.mock import AsyncMock

    from tests.test_finance_profit import sale

    store, market, service = shop
    _, order, receipt = await sale(shop, identifier="zz-pending")
    store.finance_wallet_refresh_transaction({**receipt, "status": "PENDING", "completed_at": None})
    for start in range(0, 100, 20):
        store.finance_wallet_ingest_page(
            [wallet_tx(f"old-{index:03d}") for index in range(start, start + 20)], "", None
        )
    before = store.order(order.id)
    market.finance_transactions = AsyncMock(side_effect=TimeoutError)
    market.finance_verified_deal_transaction = AsyncMock(
        return_value={
            "deal_id": order.id,
            "item_id": order.item_id,
            "transaction_id": receipt["id"],
            "deal_status": "CONFIRMED",
            "deal_completed_at": receipt["completed_at"],
        }
    )
    market.finance_transaction = AsyncMock(
        side_effect=lambda identifier: (
            receipt if identifier == receipt["id"] else wallet_tx(identifier)
        )
    )
    await service.finance_maintenance_tick()
    report = store.finance_dashboard(7)["profit"]
    assert report["known_profit_cents"] == 5200
    assert report["calculated_sales_count"] == 1
    assert report["issues"].get("unconfirmed_receipts", 0) == 0
    assert store.finance_wallet_pending_count() == 0
    assert store.order(order.id) == before
    assert market.finance_transaction.await_count == 2


async def test_still_pending_receipt_stays_in_reconciliation_queue(shop):
    from unittest.mock import AsyncMock

    from tests.test_finance_profit import sale

    store, market, service = shop
    _, order, receipt = await sale(shop)
    pending = {**receipt, "status": "PROCESSING", "completed_at": None}
    store.finance_wallet_refresh_transaction(pending)
    market.finance_verified_deal_transaction = AsyncMock(
        return_value={
            "deal_id": order.id,
            "item_id": order.item_id,
            "transaction_id": receipt["id"],
        }
    )
    market.finance_transaction = AsyncMock(return_value=pending)
    for _ in range(2):
        result = await service.finance_reconcile_pending()
        assert result == {"checked": 1, "matched": 1, "failed": 0, "remaining": 1}
        assert store.finance_dashboard(7)["profit_cents"] is None
    assert len(store.all("SELECT id FROM finance_wallet_events")) == 2


async def test_manual_reconciliation_rejects_wrong_transaction_and_preserves_order(shop):
    from unittest.mock import AsyncMock

    store, market, service = shop
    _, order = await stocked(shop)
    await service.process(order.id)
    market.finance_verified_deal_transaction = AsyncMock(
        return_value={
            "deal_id": order.id,
            "item_id": order.item_id,
            "transaction_id": "right",
        }
    )
    market.finance_transaction = AsyncMock(return_value=wallet_tx("wrong"))
    result = await service.finance_reconcile_pending()
    assert result == {"checked": 1, "matched": 0, "failed": 1, "remaining": 1}
    assert store.order(order.id)["state"] == "delivered"
    assert store.all("SELECT id FROM finance_wallet_events") == []
    assert store.all("SELECT id FROM finance_wallet_matches") == []


async def test_reconciliation_batch_has_ten_deal_limit(shop):
    from unittest.mock import AsyncMock

    store, market, service = shop
    orders = []
    for index in range(12):
        _, order = await stocked(shop, values=[f"bounded-{index}:secret"])
        await service.process(order.id)
        orders.append(order)
    await service.store.finance_wallet_ingest_page(
        [wallet_tx(order.id) for order in orders], "", None
    )
    by_id = {order.id: order for order in orders}
    market.finance_verified_deal_transaction = AsyncMock(
        side_effect=lambda deal: {
            "deal_id": deal,
            "item_id": by_id[deal].item_id,
            "transaction_id": deal,
            "deal_status": "CONFIRMED",
            "deal_completed_at": wallet_tx()["completed_at"],
        }
    )
    result = await service.finance_reconcile_pending()
    assert result == {"checked": 10, "matched": 10, "failed": 0, "remaining": 2}
    assert market.finance_verified_deal_transaction.await_count == 10


async def test_reconciliation_timeout_does_not_hold_finance_lock(shop, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock

    store, market, service = shop
    _, order = await stocked(shop)
    await service.process(order.id)
    monkeypatch.setattr("shopbot.playerok.service.FINANCE_DEAL_TIMEOUT", 0.01)

    async def stalled(deal_id):
        await asyncio.Event().wait()

    market.finance_verified_deal_transaction = AsyncMock(side_effect=stalled)
    async with asyncio.timeout(1):
        result = await service.finance_reconcile_pending()
    assert result == {"checked": 1, "matched": 0, "failed": 1, "remaining": 1}
    assert not service.finance_lock.locked()
    assert not service.finance_reconcile_lock.locked()


async def test_automatic_profit_survives_unavailable_wallet_history(shop):
    from unittest.mock import AsyncMock

    store, market, service = shop
    product, order = await stocked(shop)
    store.finance_set_product_cost(product, "main", "fixed", 2000, 0, 123)
    await service.process(order.id)
    before = store.order(order.id)
    receipt = recent_wallet_tx("automatic-receipt", value=7200)
    market.finance_transactions = AsyncMock(side_effect=TimeoutError)
    market.finance_verified_deal_transaction = AsyncMock(
        return_value={
            "deal_id": order.id,
            "item_id": order.item_id,
            "transaction_id": "automatic-receipt",
            "deal_status": "CONFIRMED",
            "deal_completed_at": receipt["completed_at"],
        }
    )
    market.finance_transaction = AsyncMock(return_value=receipt)

    await service.finance_maintenance_tick()
    assert store.finance_dashboard(7)["profit_cents"] == 5200
    assert store.order(order.id) == before
    await service.finance_maintenance_tick()
    assert store.finance_dashboard(7)["profit_cents"] == 5200
    assert store.finance_wallet_report()["matched_count"] == 1
    market.finance_verified_deal_transaction.assert_awaited_once_with(order.id)
