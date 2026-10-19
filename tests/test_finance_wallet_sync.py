"""Wallet sync checkpoints, append-only status history and verified links."""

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

    monkeypatch.setattr(
        market, "finance_verified_deal_transaction", verified, raising=False
    )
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

    monkeypatch.setattr(
        market, "finance_verified_deal_transaction", mismatched, raising=False
    )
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

    monkeypatch.setattr(
        market, "finance_verified_deal_transaction", bad, raising=False
    )
    with pytest.raises(ValueError, match="не найдена"):
        await service.finance_reconcile_deal("someone-elses-order")
    assert calls == []
