"""Seller-facing recovery facts must reflect durable delivery evidence."""

import json
from pathlib import Path

import pytest

from shopbot.store import Store
from tests.conftest import stocked
from tests.test_delivery_parts import prepared


@pytest.mark.parametrize("state", ["queued", "sending", "uncertain", "held", "paused", "cancelled"])
async def test_projection_keeps_unknown_evidence_visible_when_display_state_changes(shop, state):
    store, _, _ = shop
    _, sale = await stocked(shop)
    store.reserve(sale)
    assert store.prepare_delivery_send(sale.id, [])
    attempted_at = store.order(sale.id)["delivery_attempted_at"]
    store.state(sale.id, state, "Synthetic display change")
    store.observe(sale)
    result = store.management_order(sale.id)
    assert result["has_reserve"] and result["has_saved_delivery"]
    assert result["unresolved_send"]
    assert result["confirmed_messages"] == 0 and result["total_messages"] == 1
    assert result["delivery_attempted_at"] == attempted_at
    assert result["can_retry"] == (state in {"uncertain", "held"})
    assert "delivery_checkpoint" not in result and "delivery_message_id" not in result


async def test_confirmed_receipt_disables_retry_even_after_manual_hold(shop):
    store, _, _ = shop
    _, sale = await stocked(shop)
    store.reserve(sale)
    store.prepare_delivery_send(sale.id, [])
    store.commit_delivery(sale.id, "synthetic-message")
    store.state(sale.id, "held", "Synthetic status conflict")
    result = store.management_order(sale.id)
    assert result["confirmed_messages"] == result["total_messages"] == 1
    assert not result["unresolved_send"] and not result["can_retry"]


async def test_multipart_projection_counts_confirmed_and_unknown_parts(shop, monkeypatch):
    store, _, service = shop
    _, sale, _, _, faults = await prepared(shop, monkeypatch)
    faults[2] = "after"
    with pytest.raises(TimeoutError):
        await service.process(sale.id)
    result = store.management_order(sale.id)
    assert result["confirmed_messages"] == 1 and result["total_messages"] == 2
    assert result["unresolved_send"] and result["can_retry"]
    attempt = result["delivery_attempted_at"]
    await service.process(sale.id)
    after = store.management_order(sale.id)
    assert after["confirmed_messages"] == after["total_messages"] == 2
    assert not after["unresolved_send"] and not after["can_retry"]
    assert after["delivery_attempted_at"] == attempt


async def test_old_orders_get_no_invented_attempt_time_when_sqlite_schema_upgrades(shop):
    store, _, _ = shop
    _, sale = await stocked(shop)
    store.reserve(sale)
    store.prepare_delivery_send(sale.id, ["old-message"])
    before = store.order(sale.id)
    path = store.db.execute("PRAGMA database_list").fetchone()["file"]
    store.db.execute("ALTER TABLE orders DROP COLUMN delivery_attempted_at")
    reopened = Store(Path(path), store.vault, store.admins)
    try:
        row = reopened.order(sale.id)
        assert row["delivery_attempted_at"] is None
        assert row["stock_id"] == before["stock_id"]
        assert row["delivery_cipher"] == before["delivery_cipher"]
        assert json.loads(row["delivery_checkpoint"]) == ["old-message"]
        assert reopened.management_order(sale.id)["unresolved_send"]
    finally:
        reopened.close()
