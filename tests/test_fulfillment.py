import asyncio
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from PlayerokAPI.exceptions import NotFoundError

from shopbot.domain import Sale, utcnow
from shopbot.store import SCHEMA, Store

from .conftest import stocked


async def test_order_notification_keeps_purchase_name_after_lot_rename_and_reopen(shop):
    store, _, _ = shop
    product, original = await stocked(shop)
    sale = replace(original, id="purchase-snapshot", item_name="Купленный товар")
    store.observe(sale)
    store.change_product(product, "name", "Новое название каталога")
    store.db.execute("UPDATE listings SET name='Новое название лота'")
    store.observe(replace(sale, item_name="Другое название на площадке"))
    store.state(sale.id, "delivered", "Товар передан покупателю")
    rows = store.all("SELECT text FROM outbox WHERE event_key=?", (f"order:{sale.id}:delivered",))
    assert len(rows) == 2
    assert all(row["text"].startswith("📦 Сделка: Купленный товар\n") for row in rows)
    assert all(sale.id not in row["text"] for row in rows)
    database_path = store.db.execute("PRAGMA database_list").fetchone()[2]
    reopened = Store(Path(database_path), store.vault, store.admins)
    try:
        assert reopened.order_name(sale.id) == "Купленный товар"
    finally:
        reopened.close()


def test_existing_sqlite_orders_gain_purchase_name_without_losing_data(shop, tmp_path):
    store, _, _ = shop
    path = tmp_path / "old-names.sqlite"
    with sqlite3.connect(path) as old:
        old.executescript(SCHEMA.replace(" item_name TEXT NOT NULL DEFAULT '',", ""))
        old.execute("PRAGMA user_version=4")
        old.execute(
            "INSERT INTO orders(id,item_id,chat_id,buyer,amount,market_status,"
            "created_at,updated_at) "
            "VALUES ('old-order','item','chat','Buyer',100,'PAID',?,?)",
            (utcnow(), utcnow()),
        )
    reopened = Store(path, store.vault, store.admins)
    try:
        assert reopened.order("old-order")["buyer"] == "Buyer"
        assert reopened.order_name("old-order") == "Название товара недоступно"
        sale = Sale(
            "old-order",
            "item",
            "chat",
            "Buyer",
            100,
            "PAID",
            utcnow(),
            True,
            item_name="Название из покупки",
        )
        reopened.observe(sale)
        reopened.reserve(sale)
        assert reopened.order_name(sale.id) == "Название из покупки"
        rows = reopened.all("SELECT text FROM outbox WHERE event_key='order:old-order:unmapped'")
        assert len(rows) == 2
        assert all(row["text"].startswith("⚠️ Сделка: Название из покупки\n") for row in rows)
    finally:
        reopened.close()


async def test_unique_stock_under_concurrent_duplicate_events(shop):
    store, market, service = shop
    product, sale = await stocked(shop)
    await asyncio.gather(*(service.process(sale.id) for _ in range(10)))
    assert store.order(sale.id)["state"] == "delivered"
    assert store.stock_count(product) == 1
    assert len(store.all("SELECT * FROM stock WHERE state='sold'")) == 1
    assert (await market.sale(sale.id)).status == "SENT"
    assert len(store.all("SELECT * FROM outbox WHERE event_key=?", (f"sale:{sale.id}",))) == 2


async def test_parallel_purchases_receive_distinct_accounts(shop):
    store, market, service = shop
    product, first = await stocked(shop)
    second = await market.create_sale(first.item_id)
    store.observe(second)
    await asyncio.gather(service.process(first.id), service.process(second.id))
    assert store.order(first.id)["stock_id"] != store.order(second.id)["stock_id"]
    assert store.stock_count(product) == 0


async def test_empty_stock_recovers_after_restock(shop):
    store, market, service = shop
    product = store.create_product("CCD", "account")
    await service.bind(product, "demo:ccd", 123)
    sale = await market.create_sale("demo:ccd")
    store.observe(sale)
    await service.process(sale.id)
    assert store.order(sale.id)["state"] == "waiting_stock"
    assert store.order(sale.id)["delivery_cipher"] is None
    store.add_stock(product, ["ccd:secret"], 123)
    await service.tick()
    assert store.order(sale.id)["state"] == "delivered"


async def test_purchase_made_while_worker_is_off_is_delivered_once_after_restart(shop):
    from unittest.mock import AsyncMock

    from shopbot.playerok.service import ShopService

    store, market, service = shop
    product = store.create_product("Offline purchase", "account")
    await service.bind(product, "demo:offline-purchase", 123)
    store.add_stock(product, ["first:secret", "second:secret"], 123)
    service.active = False
    sale = await market.create_sale("demo:offline-purchase")
    assert store.order(sale.id) is None
    store.recover()
    market.send_delivery = AsyncMock(wraps=market.send_delivery)
    restarted = ShopService(store, market)
    await restarted.tick()
    await restarted.tick()
    order = store.order(sale.id)
    assert order["state"] == "delivered"
    assert order["history_imported"] == 0
    assert order["delivery_message_id"]
    assert store.stock_count(product) == 1
    market.send_delivery.assert_awaited_once()


async def test_successful_poll_clears_previous_connection_error(shop):
    store, market, service = shop
    service.last_error = "RequestTimeoutError"
    await service.tick()
    assert service.last_error == ""
    assert service.last_poll != "Ещё не было"


async def test_reusable_link_is_delivered_to_multiple_buyers(shop):
    store, market, service = shop
    product, first = await stocked(shop, "link")
    second = await market.create_sale(first.item_id)
    store.observe(second)
    await service.tick()
    for sale in (first, second):
        assert store.order(sale.id)["state"] == "delivered"
        text = store.vault.decrypt(store.order(sale.id)["delivery_cipher"])
        assert "https://example.com/app" in text
    assert store.stock_count(product) == 0


async def test_timeout_after_successful_send_reconciles_without_resending(shop, monkeypatch):
    store, market, service = shop
    product, sale = await stocked(shop)
    original = market.send_delivery
    sends = 0

    async def timeout_after_send(sale, text):
        nonlocal sends
        sends += 1
        await original(sale, text)
        raise TimeoutError("private account data must never be logged")

    monkeypatch.setattr(market, "send_delivery", timeout_after_send)
    with pytest.raises(TimeoutError):
        await service.process(sale.id)
    assert store.order(sale.id)["state"] == "uncertain"
    await service.process(sale.id)
    assert store.order(sale.id)["state"] == "delivered"
    assert sends == 1
    assert store.stock_count(product) == 1


async def test_timeout_before_send_requires_explicit_retry_same_account(shop, monkeypatch):
    store, market, service = shop
    product, sale = await stocked(shop)
    original = market.send_delivery

    async def timeout(sale, text):
        raise TimeoutError

    monkeypatch.setattr(market, "send_delivery", timeout)
    with pytest.raises(TimeoutError):
        await service.process(sale.id)
    reserved = store.order(sale.id)["stock_id"]
    await service.process(sale.id)
    assert store.order(sale.id)["state"] == "uncertain"
    assert store.stock_count(product) == 1
    monkeypatch.setattr(market, "send_delivery", original)
    await service.process(sale.id, manual_retry=True, actor=123)
    assert store.order(sale.id)["state"] == "delivered"
    assert store.order(sale.id)["stock_id"] == reserved
    assert store.stock_count(product) == 1


@pytest.mark.parametrize("interruption", ["pending", "dispute", "pause"])
@pytest.mark.parametrize("remote_sent", [False, True])
async def test_unknown_send_checkpoint_survives_order_state_changes(
    shop, monkeypatch, interruption, remote_sent
):
    store, market, service = shop
    product, sale = await stocked(shop)
    original_send = market.send_delivery
    attempts = 0

    async def lost_response(current, text):
        nonlocal attempts
        attempts += 1
        if remote_sent:
            await original_send(current, text)
        raise TimeoutError

    monkeypatch.setattr(market, "send_delivery", lost_response)
    with pytest.raises(TimeoutError):
        await service.process(sale.id)
    reserved = store.order(sale.id)
    assert reserved["delivery_checkpoint"] is not None
    assert reserved["delivery_message_id"] is None

    if interruption == "pause":
        store.state(sale.id, "paused", "Operator paused an unresolved send")
    else:
        changed = (
            replace(sale, status="PENDING")
            if interruption == "pending"
            else replace(sale, has_problem=True)
        )
        await market._save(changed)
        await service.process(sale.id)
        assert store.order(sale.id)["state"] == "held"
        await market._save(sale)

    async def counted_send(current, text):
        nonlocal attempts
        attempts += 1
        return await original_send(current, text)

    monkeypatch.setattr(market, "send_delivery", counted_send)
    # Paused orders are retried by the background worker. Held orders need an
    # explicit operator action, which must still reconcile the durable checkpoint.
    await service.process(sale.id, manual_retry=interruption != "pause", actor=123)
    current = store.order(sale.id)
    assert attempts == (2 if not remote_sent and interruption != "pause" else 1)
    assert current["stock_id"] == reserved["stock_id"]
    assert current["delivery_cipher"] == reserved["delivery_cipher"]
    assert current["delivery_checkpoint"] == reserved["delivery_checkpoint"]
    assert store.stock_count(product) == 1
    if remote_sent or interruption != "pause":
        assert current["state"] == "delivered"
        assert current["delivery_message_id"]
    else:
        assert current["delivery_message_id"] is None
        assert await market.store.setting(f"mock:message:{sale.id}") is None


async def test_database_restart_reconciles_interrupted_delivery(shop, tmp_path):
    store, market, service = shop
    product, sale = await stocked(shop)
    reserved = store.reserve(sale)
    text = store.vault.decrypt(reserved["delivery_cipher"])
    store.prepare_delivery_send(sale.id, await market.delivery_message_ids(sale, text))
    await market.send_delivery(sale, text)
    second = Store(tmp_path / "shop.sqlite3", store.vault, (123, 456))
    try:
        second.recover()
        assert second.order(sale.id)["state"] == "uncertain"
        from shopbot.playerok.service import ShopService

        await ShopService(second, market).process(sale.id)
        assert second.order(sale.id)["state"] == "delivered"
        assert second.stock_count(product) == 1
    finally:
        second.close()


async def test_mark_sent_failure_never_resends_credentials(shop, monkeypatch):
    store, market, service = shop
    product, sale = await stocked(shop)
    original = market.mark_sent
    sends = []
    original_send = market.send_delivery

    async def send(sale, text):
        sends.append(text)
        return await original_send(sale, text)

    async def fail(sale):
        raise TimeoutError

    monkeypatch.setattr(market, "send_delivery", send)
    monkeypatch.setattr(market, "mark_sent", fail)
    with pytest.raises(TimeoutError):
        await service.process(sale.id)
    assert store.order(sale.id)["state"] == "sent"
    monkeypatch.setattr(market, "mark_sent", original)
    await service.process(sale.id)
    assert len(sends) == 1
    assert store.order(sale.id)["state"] == "delivered"
    assert store.stock_count(product) == 1


@pytest.mark.parametrize("interruption", ["pending", "dispute", "pause"])
async def test_confirmed_message_is_never_resent_after_order_state_changes(
    shop, monkeypatch, interruption
):
    store, market, service = shop
    product, sale = await stocked(shop)
    send_count = 0
    original_send = market.send_delivery
    original_mark = market.mark_sent

    async def counted_send(current, text):
        nonlocal send_count
        send_count += 1
        return await original_send(current, text)

    async def fail_mark(current):
        raise TimeoutError("The send completed, but Playerok status update failed")

    monkeypatch.setattr(market, "send_delivery", counted_send)
    monkeypatch.setattr(market, "mark_sent", fail_mark)
    with pytest.raises(TimeoutError):
        await service.process(sale.id)

    receipt = store.order(sale.id)["delivery_message_id"]
    assert receipt and store.order(sale.id)["state"] == "sent"
    assert send_count == 1

    if interruption == "pending":
        await market._save(replace(sale, status="PENDING"))
        await service.process(sale.id)
        assert store.order(sale.id)["state"] == "held"
        await market._save(sale)
    elif interruption == "dispute":
        await market._save(replace(sale, has_problem=True))
        await service.process(sale.id)
        assert store.order(sale.id)["state"] == "held"
        await market._save(sale)
    else:
        store.state(sale.id, "paused", "Paused after sending")

    monkeypatch.setattr(market, "mark_sent", original_mark)
    # Explicit retries must never replay credentials with a confirmed receipt.
    await service.process(sale.id, manual_retry=True, actor=123)
    assert store.order(sale.id)["state"] == "delivered"
    assert store.order(sale.id)["delivery_message_id"] == receipt
    assert send_count == 1
    assert store.stock_count(product) == 1
    assert (await market.sale(sale.id)).status == "SENT"


@pytest.mark.parametrize("interruption", ["pending", "dispute"])
async def test_held_confirmed_delivery_recovers_on_background_poll(shop, monkeypatch, interruption):
    store, market, service = shop
    product, sale = await stocked(shop)
    original_send = market.send_delivery
    original_mark = market.mark_sent
    messages_sent = 0

    async def counted_send(current, text):
        nonlocal messages_sent
        messages_sent += 1
        return await original_send(current, text)

    async def status_update_failed(current):
        raise TimeoutError("Playerok status update failed after delivery")

    monkeypatch.setattr(market, "send_delivery", counted_send)
    monkeypatch.setattr(market, "mark_sent", status_update_failed)
    with pytest.raises(TimeoutError):
        await service.process(sale.id)
    receipt = store.order(sale.id)["delivery_message_id"]
    assert receipt and messages_sent == 1

    if interruption == "pending":
        await market._save(replace(sale, status="PENDING"))
    else:
        await market._save(replace(sale, has_problem=True))
    await service.tick()
    assert store.order(sale.id)["state"] == "held"
    assert store.order(sale.id)["delivery_message_id"] == receipt

    await market._save(sale)
    monkeypatch.setattr(market, "mark_sent", original_mark)
    await service.tick()
    assert store.order(sale.id)["state"] == "delivered"
    assert store.order(sale.id)["delivery_message_id"] == receipt
    assert messages_sent == 1
    assert store.stock_count(product) == 1
    assert (await market.sale(sale.id)).status == "SENT"


async def test_unconfirmed_held_order_remains_manual_only_after_payment_resumes(shop):
    store, market, service = shop
    product, sale = await stocked(shop)
    await market._save(replace(sale, status="PENDING"))
    await service.process(sale.id)
    assert store.order(sale.id)["state"] == "held"
    assert store.order(sale.id)["delivery_message_id"] is None

    await market._save(sale)
    await service.tick()
    assert store.order(sale.id)["state"] == "held"
    assert store.stock_count(product) == 2
    assert await market.store.setting(f"mock:message:{sale.id}") is None


async def test_repeated_link_in_same_chat_does_not_use_previous_delivery_as_receipt(
    shop, monkeypatch
):
    store, market, service = shop
    _, first = await stocked(shop, "link")
    await service.process(first.id)
    second = replace(await market.create_sale(first.item_id), chat_id=first.chat_id)
    await market._save(second)
    store.observe(second)
    original = market.send_delivery

    async def fail_before_send(sale, text):
        raise TimeoutError

    monkeypatch.setattr(market, "send_delivery", fail_before_send)
    with pytest.raises(TimeoutError):
        await service.process(second.id)
    await service.process(second.id)
    assert store.order(second.id)["state"] == "uncertain"
    assert store.order(second.id)["delivery_message_id"] is None
    monkeypatch.setattr(market, "send_delivery", original)
    await service.process(second.id, manual_retry=True, actor=123)
    first_order, second_order = store.order(first.id), store.order(second.id)
    assert second_order["state"] == "delivered"
    assert first_order["delivery_message_id"] != second_order["delivery_message_id"]
    first_text = store.vault.decrypt(first_order["delivery_cipher"])
    assert first_text == store.vault.decrypt(second_order["delivery_cipher"])
    assert "[Выдача:" not in first_text


async def test_unknown_delivery_blocks_next_purchase_in_same_chat_until_reconciled(
    shop, monkeypatch
):
    store, market, service = shop
    _, first = await stocked(shop, "link")
    second = replace(await market.create_sale(first.item_id), chat_id=first.chat_id)
    await market._save(second)
    store.observe(second)
    original = market.send_delivery
    sends = []

    async def timeout_after_send(sale, text):
        sends.append(sale.id)
        await original(sale, text)
        raise TimeoutError

    monkeypatch.setattr(market, "send_delivery", timeout_after_send)
    with pytest.raises(TimeoutError):
        await service.process(first.id)
    await service.process(second.id)
    assert store.order(second.id)["state"] == "paused"
    assert sends == [first.id]
    await service.process(first.id)
    assert store.order(first.id)["state"] == "delivered"
    monkeypatch.setattr(market, "send_delivery", original)
    await service.process(second.id)
    assert store.order(second.id)["state"] == "delivered"


@pytest.mark.parametrize("state", ["paused", "held", "cancelled"])
@pytest.mark.parametrize("multipart", [False, True])
async def test_unresolved_checkpoint_blocks_other_chat_orders_after_state_change(
    shop, monkeypatch, state, multipart
):
    store, market, service = shop
    product, first = await stocked(shop, "link")
    second = replace(await market.create_sale(first.item_id), chat_id=first.chat_id)
    await market._save(second)
    store.observe(second)
    attempts = []

    async def timeout_before_send(current, text):
        attempts.append(current.id)
        raise TimeoutError

    monkeypatch.setattr(market, "send_delivery", timeout_before_send)
    with pytest.raises(TimeoutError):
        await service.process(first.id)
    checkpoint = store.order(first.id)["delivery_checkpoint"]
    store.state(first.id, state, "Unresolved send changed display state")
    if multipart:
        store.change_product(product, "template", "x" * 1000 + "\n{payload}")

    # A separate service has no shared per-chat asyncio lock.
    await type(service)(service.store, market).process(second.id)
    assert attempts == [first.id]
    assert store.order(first.id)["delivery_checkpoint"] == checkpoint
    assert store.order(second.id)["delivery_message_id"] is None


async def test_recovery_preserves_previously_prepared_marker_delivery(shop):
    store, market, service = shop
    _, sale = await stocked(shop)
    reserved = store.reserve(sale)
    original = store.vault.decrypt(reserved["delivery_cipher"]) + f"\n\n[Выдача: {sale.id}]"
    store.db.execute(
        "UPDATE orders SET delivery_cipher=?,state='sending' WHERE id=?",
        (store.vault.encrypt(original), sale.id),
    )
    await market.send_delivery(sale, original)
    await service.process(sale.id)
    order = store.order(sale.id)
    assert order["state"] == "delivered"
    assert store.vault.decrypt(order["delivery_cipher"]) == original
    assert order["delivery_message_id"] == f"message-{sale.id}"


async def test_checkpoint_failure_never_sends_or_changes_reserved_data(shop, monkeypatch):
    store, market, service = shop
    product, sale = await stocked(shop)

    async def fail(sale, text):
        raise TimeoutError

    monkeypatch.setattr(market, "delivery_message_ids", fail)
    with pytest.raises(TimeoutError):
        await service.process(sale.id)
    order = store.order(sale.id)
    assert order["state"] == "queued" and order["delivery_checkpoint"] is None
    assert store.stock_count(product) == 1
    assert await market.store.setting(f"mock:message:{sale.id}") is None


async def test_ambiguous_messages_do_not_confirm_delivery_or_trigger_resend(shop, monkeypatch):
    store, market, service = shop
    _, sale = await stocked(shop)
    store.reserve(sale)
    store.prepare_delivery_send(sale.id, [])

    async def ambiguous(sale, text):
        return ["message-one", "message-two"]

    monkeypatch.setattr(market, "delivery_message_ids", ambiguous)
    with pytest.raises(ValueError, match="несколько одинаковых"):
        await service.process(sale.id)
    assert store.order(sale.id)["state"] == "sending"
    assert await market.store.setting(f"mock:message:{sale.id}") is None


async def test_shutdown_waits_for_inflight_delivery_receipt(shop, monkeypatch):
    store, market, service = shop
    _, sale = await stocked(shop)
    started = asyncio.Event()
    release = asyncio.Event()
    exclusive_entered = asyncio.Event()
    original_send = market.send_delivery

    async def held_send(current, text):
        started.set()
        await release.wait()
        return await original_send(current, text)

    monkeypatch.setattr(market, "send_delivery", held_send)
    delivering = asyncio.create_task(service.process(sale.id))
    await asyncio.wait_for(started.wait(), 3)

    async def exclusive_shutdown():
        async with service.control_lock:
            exclusive_entered.set()

    service.active = False
    shutdown = asyncio.create_task(exclusive_shutdown())
    try:
        await asyncio.sleep(0.02)
        assert not shutdown.done()
        assert not exclusive_entered.is_set()
        assert store.order(sale.id)["state"] == "sending"
    finally:
        release.set()
        await asyncio.wait_for(delivering, 3)
        await asyncio.wait_for(shutdown, 3)
    assert exclusive_entered.is_set()
    assert store.order(sale.id)["state"] == "delivered"
    assert store.order(sale.id)["delivery_message_id"]


async def test_shutdown_during_history_read_never_starts_delivery(shop, monkeypatch):
    store, market, service = shop
    product, sale = await stocked(shop)
    started = asyncio.Event()
    release = asyncio.Event()
    original_ids = market.delivery_message_ids
    original_send = market.send_delivery
    sends = []

    async def held_history(current, text):
        started.set()
        await release.wait()
        return await original_ids(current, text)

    async def counted_send(current, text):
        sends.append(current.id)
        return await original_send(current, text)

    monkeypatch.setattr(market, "delivery_message_ids", held_history)
    monkeypatch.setattr(market, "send_delivery", counted_send)
    delivering = asyncio.create_task(service.process(sale.id))
    try:
        await asyncio.wait_for(started.wait(), 3)
        service.active = False
    finally:
        release.set()
        await asyncio.wait_for(delivering, 3)
    order = store.order(sale.id)
    assert order["state"] == "paused"
    assert order["delivery_checkpoint"] is None
    assert order["delivery_message_id"] is None
    assert sends == []
    assert store.stock_count(product) == 1

    from shopbot.playerok.service import ShopService

    restarted = ShopService(service.store, market)
    await restarted.process(sale.id)
    assert sends == [sale.id]
    assert store.order(sale.id)["stock_id"] == order["stock_id"]
    assert store.order(sale.id)["state"] == "delivered"


async def test_delivery_send_can_only_be_prepared_once_until_explicit_retry(shop):
    store, _, _ = shop
    _, sale = await stocked(shop)
    store.reserve(sale)
    assert store.prepare_delivery_send(sale.id, ["old-message"])
    before = store.order(sale.id)
    assert not store.prepare_delivery_send(sale.id, ["different-message"])
    assert store.order(sale.id) == before


@pytest.mark.parametrize(
    "change",
    [
        {"status": "PENDING"},
        {"status": "SENT"},
        {"status": "CONFIRMED"},
        {"seller_owned": False},
        {"has_problem": True},
        {"automated": True},
        {"chat_id": ""},
        {"item_id": "different-item"},
    ],
)
async def test_ineligible_sale_never_allocates_stock(shop, change):
    store, market, service = shop
    product, sale = await stocked(shop)
    await market._save(replace(sale, **change))
    await service.process(sale.id)
    assert store.order(sale.id)["state"] == "held"
    assert store.stock_count(product) == 2
    assert store.order(sale.id)["delivery_cipher"] is None


async def test_old_purchase_is_held_after_new_binding(shop):
    store, market, service = shop
    product, sale = await stocked(shop)
    old = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    await market._save(replace(sale, created_at=old))
    await service.process(sale.id)
    assert store.order(sale.id)["state"] == "held"
    assert store.stock_count(product) == 2


async def test_cancellation_preserves_allocated_account(shop):
    store, market, service = shop
    product, sale = await stocked(shop)
    store.reserve(sale)
    await market._save(replace(sale, status="ROLLED_BACK"))
    await service.process(sale.id)
    assert store.order(sale.id)["state"] == "cancelled"
    assert store.stock_count(product) == 1
    assert len(store.all("SELECT * FROM stock WHERE state='reserved'")) == 1


async def test_paused_reserved_order_resumes_with_original_payload(shop):
    store, market, service = shop
    product, sale = await stocked(shop)
    original = store.reserve(sale)["delivery_cipher"]
    store.change_product(product, "enabled", 0)
    await service.process(sale.id)
    assert store.order(sale.id)["state"] == "paused"
    store.change_product(product, "enabled", 1)
    store.change_product(product, "instructions", "new instruction")
    await service.process(sale.id)
    assert store.order(sale.id)["delivery_cipher"] == original
    assert store.order(sale.id)["state"] == "delivered"


async def test_global_pause_and_archive_block_delivery(shop):
    store, market, service = shop
    product, sale = await stocked(shop)
    store.setting("fulfillment_paused", "1")
    await service.process(sale.id)
    assert store.stock_count(product) == 2
    assert store.order(sale.id)["state"] == "paused"
    store.setting("fulfillment_paused", "0")
    store.archive_product(product, 123)
    await service.process(sale.id)
    assert store.stock_count(product) == 0
    assert not store.due_bumps()


async def test_bad_order_does_not_block_next_purchase(shop):
    store, market, service = shop
    product, first = await stocked(shop)
    store.change_product(product, "template", "x" * 3490 + "{payload}")
    other, second = await stocked(shop, values=["healthy:secret"])
    await service.tick()
    assert store.order(first.id)["state"] != "delivered"
    assert store.order(second.id)["state"] == "delivered"
    assert store.stock_count(other) == 0


async def test_pending_orders_still_deliver_when_bulk_sales_scan_times_out(shop, monkeypatch):
    store, market, service = shop
    product, sale = await stocked(shop)

    async def fail_sales_scan():
        raise TimeoutError("Transient Playerok bulk listing timeout")

    monkeypatch.setattr(market, "sales", fail_sales_scan)
    with pytest.raises(TimeoutError):
        await service.tick()
    assert store.order(sale.id)["state"] == "delivered"
    assert store.stock_count(product) == 1
    assert (await market.sale(sale.id)).status == "SENT"


async def test_new_paid_deal_not_found_recovers_on_poll_without_false_alarm(shop, monkeypatch):
    """A just-paid deal may appear in sales before its detail query is available."""
    store, market, service = shop
    product, sale = await stocked(shop)
    original_sale = market.sale
    attempts = 0

    async def eventual_sale(deal_id):
        nonlocal attempts
        if deal_id == sale.id:
            attempts += 1
            if attempts == 1:
                raise NotFoundError("Deal detail is not indexed yet")
        return await original_sale(deal_id)

    monkeypatch.setattr(market, "sale", eventual_sale)
    await service.tick()

    # No inventory is consumed until the authenticated detail can be verified;
    # a temporary 404 should not generate a seller-facing processing alert.
    first = store.order(sale.id)
    assert first["state"] != "delivered"
    assert first["stock_id"] is None
    assert store.stock_count(product) == 2
    assert store.all(
        "SELECT event_key FROM outbox WHERE event_key=?",
        (f"processing-error:{sale.id}",),
    ) == []

    await service.tick()
    assert attempts == 2
    assert store.order(sale.id)["state"] == "delivered"
    assert store.stock_count(product) == 1
    assert len(store.all("SELECT id FROM stock WHERE state='sold'")) == 1

    # Repeated listings/events must remain idempotent after recovery.
    await service.tick()
    assert store.stock_count(product) == 1
    assert len(store.all("SELECT id FROM stock WHERE state='sold'")) == 1


async def test_slow_playerok_deal_does_not_delay_another_buyers_delivery(shop, monkeypatch):
    store, market, service = shop
    _, slow = await stocked(shop)
    _, healthy = await stocked(shop, values=["healthy-login:secret-1", "healthy-login-2:secret-2"])
    slow_started, release, healthy_sent = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )
    original_sale = market.sale
    original_send = market.send_delivery

    async def delayed_sale(deal_id):
        if deal_id == slow.id:
            slow_started.set()
            await release.wait()
        return await original_sale(deal_id)

    async def record_send(sale, text):
        if sale.id == healthy.id:
            healthy_sent.set()
        return await original_send(sale, text)

    monkeypatch.setattr(market, "sale", delayed_sale)
    monkeypatch.setattr(market, "send_delivery", record_send)
    tick = asyncio.create_task(service.tick())
    try:
        await asyncio.wait_for(slow_started.wait(), 2)
        await asyncio.wait_for(healthy_sent.wait(), 2)

        async def confirmed():
            while (await service.store.order(healthy.id))["state"] != "delivered":
                await asyncio.sleep(0.005)

        await asyncio.wait_for(confirmed(), 2)
        assert (await service.store.order(slow.id))["state"] != "delivered"
    finally:
        release.set()
        await asyncio.wait_for(tick, 3)
    assert store.order(slow.id)["state"] == "delivered"


async def test_same_chat_deliveries_remain_serial_with_parallel_workers(shop, monkeypatch):
    store, market, service = shop
    _, first = await stocked(shop)
    second = replace(await market.create_sale(first.item_id), chat_id=first.chat_id)
    await market._save(second)
    store.observe(second)
    first_sending, release = asyncio.Event(), asyncio.Event()
    attempts = []
    original_send = market.send_delivery

    async def blocked_send(sale, text):
        attempts.append(sale.id)
        if sale.id == first.id:
            first_sending.set()
            await release.wait()
        return await original_send(sale, text)

    monkeypatch.setattr(market, "send_delivery", blocked_send)
    tick = asyncio.create_task(service.tick())
    try:
        await asyncio.wait_for(first_sending.wait(), 2)
        await asyncio.sleep(0)
        assert attempts == [first.id]
        assert (await service.store.order(second.id))["delivery_message_id"] is None
    finally:
        release.set()
        await asyncio.wait_for(tick, 3)
    assert attempts == [first.id, second.id]
    assert store.order(first.id)["state"] == "delivered"
    assert store.order(second.id)["state"] == "delivered"


async def test_one_timed_out_order_does_not_stall_poll_or_consume_stock(shop, monkeypatch):
    store, market, service = shop
    product, blocked = await stocked(shop)
    _, healthy = await stocked(shop, values=["healthy-login:secret-1", "healthy-login-2:secret-2"])
    original_sale = market.sale

    async def stalled_sale(deal_id):
        if deal_id == blocked.id:
            await asyncio.Event().wait()
        return await original_sale(deal_id)

    monkeypatch.setattr(market, "sale", stalled_sale)
    # Keep the stalled request bounded without imposing a 20 ms disk/thread
    # scheduling deadline on the healthy order on a loaded CI VM.
    monkeypatch.setattr("shopbot.playerok.service.ORDER_PROCESS_TIMEOUT_SECONDS", 0.5)
    await asyncio.wait_for(service.tick(), 5)
    assert store.order(healthy.id)["state"] == "delivered"
    assert store.order(blocked.id)["state"] != "delivered"
    assert store.order(blocked.id)["delivery_message_id"] is None
    assert store.stock_count(product) == 2
    monkeypatch.setattr(market, "sale", original_sale)
    await service.tick()
    assert store.order(blocked.id)["state"] == "delivered"
    assert store.stock_count(product) == 1


async def test_refund_after_delivery_refreshes_market_status_without_reissuing(shop):
    store, market, service = shop
    product, sale = await stocked(shop)
    await service.process(sale.id)
    assert store.order(sale.id)["state"] == "delivered"
    remaining = store.stock_count(product)
    await market._save(replace(sale, status="ROLLED_BACK"))
    await service.tick()
    order = store.order(sale.id)
    assert order["market_status"] == "ROLLED_BACK"
    assert order["state"] == "delivered"
    assert store.stock_count(product) == remaining
    refunded = store.management_orders(state="ROLLED_BACK")["orders"]
    assert [row["id"] for row in refunded] == [sale.id]
    assert store.management_orders(state="CONFIRMED")["orders"] == []


def test_status_sync_does_not_import_historical_or_foreign_sales(shop):
    store, _, _ = shop
    old = Sale("old", "item", "chat", "buyer", 90, "ROLLED_BACK", utcnow(), True)
    store.sync_market_statuses([old])
    assert store.order(old.id) is None
    store.observe(replace(old, status="PAID"))
    store.sync_market_statuses([replace(old, seller_owned=False)])
    assert store.order(old.id)["market_status"] == "PAID"
