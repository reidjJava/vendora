from unittest.mock import AsyncMock

import pytest

from tests.manual.seed_macroson_ui import IDS, MARKER, PAYLOAD, SeedRefused, seed_cards


def apply_cards(store, *, apply=True):
    with store.transaction():
        return seed_cards(store.db, store.vault, apply=apply)


def snapshot(store):
    return {
        table: store.all(f"SELECT * FROM {table}")
        for table in ("orders", "products", "stock", "listings", "audit", "settings", "outbox")
    }


async def test_seeded_cards_have_real_db_projection_but_no_background_or_retry_work(shop):
    store, market, service = shop
    before = snapshot(store)
    assert apply_cards(store, apply=False)["planned_orders"] == 2
    assert snapshot(store) == before
    assert apply_cards(store)["created_orders"] == 2
    empty, reserved = (store.management_order(deal) for deal in IDS)
    assert not empty["has_reserve"] and not empty["has_saved_delivery"]
    assert empty["delivery_attempted_at"] is None
    assert reserved["has_reserve"] and reserved["has_saved_delivery"]
    assert reserved["delivery_text"] == PAYLOAD and reserved["delivery_attempted_at"]
    assert all(
        row["state"] == "held"
        and row["market_status"] == "PENDING"
        and not row["can_retry"]
        and not row["unresolved_send"]
        and row["reason"].startswith(MARKER)
        and not row["chat_id"]
        for row in (empty, reserved)
    )
    assert store.pending() == []
    assert store.finance_wallet_pending_count() == 0
    assert store.bonus_candidates() == []
    assert store.republication_candidates() == []
    market.sale = AsyncMock(side_effect=AssertionError("No remote test deal reads"))
    market.send_delivery = AsyncMock(side_effect=AssertionError("No test deliveries"))
    await service._process_pending()
    for deal in IDS:
        await service.process(deal)
    market.sale.assert_not_awaited()
    market.send_delivery.assert_not_awaited()
    assert store.all("SELECT * FROM outbox") == []
    assert store.all("SELECT * FROM finance_operations") == []
    gauges = store.monitor_check()
    assert gauges["uncertain_count"] == 0
    assert gauges["pending_paid_count"] == 0


def test_seed_is_idempotent_without_rotating_ciphertext_timestamps_or_settings(shop):
    store, *_ = shop
    apply_cards(store)
    first = snapshot(store)
    assert apply_cards(store)["existing_test_orders"] == 2
    assert apply_cards(store, apply=False)["existing_test_orders"] == 2
    assert snapshot(store) == first


@pytest.mark.parametrize("table", ["product", "order", "modified_fixture"])
def test_nonempty_or_modified_shop_is_never_overwritten(shop, table):
    store, *_ = shop
    if table == "modified_fixture":
        apply_cards(store)
        store.db.execute("UPDATE orders SET market_status='PAID' WHERE id=?", (IDS[0],))
    elif table == "product":
        store.create_product("Existing real product", "account")
    else:
        store.db.execute(
            "INSERT INTO orders(id,item_id,chat_id,buyer,amount,market_status,"
            "created_at,updated_at) VALUES "
            "('existing','real-item','real-chat','Buyer',10,'PAID','now','now')"
        )
    before = snapshot(store)
    with pytest.raises(SeedRefused, match="nothing overwritten"):
        apply_cards(store)
    assert snapshot(store) == before


def test_failure_after_product_and_stock_inserts_rolls_back_every_fixture(shop, monkeypatch):
    store, *_ = shop
    before = snapshot(store)
    encrypt = store.vault.encrypt
    attempts = 0

    def interrupted(value):
        nonlocal attempts
        attempts += 1
        if attempts == 2:
            raise RuntimeError("Synthetic encryption interruption")
        return encrypt(value)

    monkeypatch.setattr(store.vault, "encrypt", interrupted)
    with pytest.raises(RuntimeError, match="Synthetic encryption"):
        apply_cards(store)
    assert attempts == 2
    assert snapshot(store) == before
