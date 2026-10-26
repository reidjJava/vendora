import asyncio
import json
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from shopbot.delivery import delivery_parts
from shopbot.playerok.service import ShopService
from tests.conftest import stocked


def test_parts_fit_message_limit_and_preserve_credentials_and_paragraphs():
    secret = "unique-account@example.invalid:PrivatePassword"
    text = "😀" * 400 + "\n" + secret + "\n\n" + "инструкция " * 200
    parts = delivery_parts(text)
    assert len(parts) > 1
    assert all(0 < len(part.encode("utf-16-le")) // 2 <= 1000 for part in parts)
    assert secret in "\n".join(parts)
    assert "".join("".join(parts).split()) == "".join(text.split())
    assert delivery_parts("x" * 1000) == ["x" * 1000]


async def prepared(shop, monkeypatch, *, repeat=False):
    store, market, service = shop
    product, sale = await stocked(shop)
    template = (
        "A" * 1000 + "\n" + "A" * 1000 + "\n{payload}"
        if repeat
        else "Start\n" + "x" * 700 + "\n{payload}\n" + "z" * 480
    )
    store.change_product(product, "template", template)
    messages, attempts = [], []
    failures = {}

    async def send(current, text):
        assert len(text.encode("utf-16-le")) // 2 <= 1000
        attempts.append(text)
        failure = failures.pop(len(attempts), None)
        if failure == "before":
            raise TimeoutError
        message_id = "part-" + str(len(messages) + 1)
        messages.append((message_id, text))
        if failure == "after":
            raise TimeoutError
        return message_id

    async def receipts(current, text):
        return [message_id for message_id, body in messages if body == text]

    monkeypatch.setattr(market, "send_delivery", send)
    monkeypatch.setattr(market, "delivery_message_ids", receipts)
    market.mark_sent = AsyncMock(wraps=market.mark_sent)
    return product, sale, messages, attempts, failures


async def test_long_delivery_sends_every_part_and_charges_one_inventory_unit(shop, monkeypatch):
    store, market, service = shop
    product, sale, messages, attempts, _ = await prepared(shop, monkeypatch)
    await service.process(sale.id)
    await service.process(sale.id)
    order = store.order(sale.id)
    plan = json.loads(order["delivery_checkpoint"])
    assert order["state"] == "delivered"
    assert len(messages) == len(attempts) == len(plan["parts"]) == 2
    assert all(part["message_id"] for part in plan["parts"])
    assert "login-1:secret-1" not in order["delivery_checkpoint"]
    assert store.stock_count(product) == 1
    assert len(store.all("SELECT id FROM finance_sale_costs WHERE deal_id=?", (sale.id,))) == 1
    market.mark_sent.assert_awaited_once()


@pytest.mark.parametrize("part", [1, 2])
async def test_restart_recovers_lost_part_response_without_replaying_it(shop, monkeypatch, part):
    store, market, service = shop
    product, sale, messages, attempts, failures = await prepared(shop, monkeypatch)
    failures[part] = "after"
    with pytest.raises(TimeoutError):
        await service.process(sale.id)
    store.recover()
    await ShopService(service.store, market).process(sale.id)
    assert len(messages) == len(attempts) == 2
    assert store.order(sale.id)["state"] == "delivered"
    assert store.stock_count(product) == 1


async def test_unknown_unsent_part_waits_for_explicit_retry_of_same_account(shop, monkeypatch):
    store, market, service = shop
    product, sale, messages, attempts, failures = await prepared(shop, monkeypatch)
    failures[2] = "before"
    with pytest.raises(TimeoutError):
        await service.process(sale.id)
    original = store.order(sale.id)
    await ShopService(service.store, market).process(sale.id)
    assert len(attempts) == 2
    assert len(messages) == 1
    assert store.order(sale.id)["state"] == "uncertain"
    store.change_product(product, "template", "Changed template: {payload}")
    await service.process(sale.id, manual_retry=True, actor=123)
    updated = store.order(sale.id)
    assert updated["state"] == "delivered"
    assert updated["stock_id"] == original["stock_id"]
    assert updated["delivery_cipher"] == original["delivery_cipher"]
    assert len(messages) == 2 and len(attempts) == 3
    assert attempts[1] == attempts[2]
    assert store.stock_count(product) == 1


async def test_repeated_part_text_uses_its_own_baseline(shop, monkeypatch):
    store, market, service = shop
    _, sale, messages, attempts, failures = await prepared(shop, monkeypatch, repeat=True)
    messages.append(("old-identical-message", "A" * 1000))
    failures[2] = "after"
    with pytest.raises(TimeoutError):
        await service.process(sale.id)
    await ShopService(service.store, market).process(sale.id)
    plan = store.delivery_part_plan(sale.id)
    assert len(attempts) == 3
    assert store.order(sale.id)["state"] == "delivered"
    assert [part["message_id"] for part in plan["parts"]] == ["part-2", "part-3", "part-4"]


@pytest.mark.parametrize("status", ["SENT", "CONFIRMED"])
async def test_external_sent_status_keeps_partial_delivery_under_review(shop, monkeypatch, status):
    store, market, service = shop
    product, sale, messages, attempts, failures = await prepared(shop, monkeypatch)
    failures[2] = "before"
    with pytest.raises(TimeoutError):
        await service.process(sale.id)
    reserved = store.order(sale.id)
    await market._save(replace(sale, status=status))

    restarted = ShopService(service.store, market)
    await restarted.process(sale.id)
    assert store.order(sale.id)["state"] == "uncertain"
    assert store.order(sale.id)["stock_id"] == reserved["stock_id"]
    assert len(messages) == 1 and len(attempts) == 2
    assert store.stock_count(product) == 1
    market.mark_sent.assert_not_awaited()

    if status == "SENT":
        await restarted.process(sale.id, manual_retry=True, actor=123)
        assert store.order(sale.id)["state"] == "delivered"
        assert store.order(sale.id)["stock_id"] == reserved["stock_id"]
        assert len(messages) == 2 and len(attempts) == 3
        assert attempts[1] == attempts[2]


async def test_sent_partial_delivery_reconciles_when_missing_part_appears(shop, monkeypatch):
    store, market, service = shop
    _, sale, messages, attempts, failures = await prepared(shop, monkeypatch)
    failures[2] = "before"
    with pytest.raises(TimeoutError):
        await service.process(sale.id)
    await market._save(replace(sale, status="SENT"))

    restarted = ShopService(service.store, market)
    await restarted.process(sale.id)
    messages.append(("late-part-2", attempts[1]))
    await restarted.process(sale.id)

    assert store.order(sale.id)["state"] == "delivered"
    assert store.order(sale.id)["delivery_message_id"] == "late-part-2"
    assert len(attempts) == 2
    market.mark_sent.assert_not_awaited()


@pytest.mark.parametrize("status", ["PAID", "SENT"])
async def test_owner_can_retry_legacy_rejected_long_delivery_without_new_account(
    shop, monkeypatch, status
):
    store, market, service = shop
    product, sale, messages, attempts, _ = await prepared(shop, monkeypatch)
    reserved = store.reserve(sale)
    store.prepare_delivery_send(sale.id, [])
    store.state(sale.id, "uncertain", "Previous overlong message was rejected")
    await market._save(replace(sale, status=status))
    await service.process(sale.id)
    assert attempts == []
    await service.process(sale.id, manual_retry=True, actor=123)
    assert store.order(sale.id)["state"] == "delivered"
    assert store.order(sale.id)["stock_id"] == reserved["stock_id"]
    assert len(messages) == len(attempts) == 2
    assert store.stock_count(product) == 1


async def test_shutdown_after_claim_leaves_multipart_for_reconciliation(shop, monkeypatch):
    store, market, service = shop
    product, sale, messages, attempts, _ = await prepared(shop, monkeypatch)
    original_claim = service.store.claim_delivery_part

    async def disable_after_claim(*args, **kwargs):
        result = await original_claim(*args, **kwargs)
        service.active = False
        return result

    monkeypatch.setattr(service.store, "claim_delivery_part", disable_after_claim)
    await service.process(sale.id)
    order = store.order(sale.id)
    assert attempts == []
    assert messages == []
    assert order["state"] == "uncertain"
    assert store.delivery_part_plan(sale.id)["parts"][0]["state"] == "sending"
    assert store.stock_count(product) == 1

    # A second worker may reconcile, but must not automatically send parts.
    restarted = ShopService(service.store, market)
    await restarted.process(sale.id)
    assert attempts == []
    monkeypatch.setattr(service.store, "claim_delivery_part", original_claim)
    await restarted.process(sale.id, manual_retry=True, actor=123)
    assert store.order(sale.id)["state"] == "delivered"
    assert len(messages) == len(attempts) == 2
    assert store.stock_count(product) == 1


async def test_shutdown_during_multipart_history_read_does_not_send(shop, monkeypatch):
    store, market, service = shop
    _, sale, messages, attempts, _ = await prepared(shop, monkeypatch)
    started, release = asyncio.Event(), asyncio.Event()
    original_ids = market.delivery_message_ids

    async def held_history(current, text):
        started.set()
        await release.wait()
        return await original_ids(current, text)

    monkeypatch.setattr(market, "delivery_message_ids", held_history)
    delivering = asyncio.create_task(service.process(sale.id))
    try:
        await asyncio.wait_for(started.wait(), 3)
        service.active = False
    finally:
        release.set()
        await asyncio.wait_for(delivering, 3)
    assert attempts == []
    assert messages == []
    assert store.order(sale.id)["state"] == "paused"
    assert store.delivery_part_plan(sale.id)["parts"][0]["state"] == "queued"


async def test_independent_processors_cannot_send_the_same_part_twice(shop, monkeypatch):
    store, market, service = shop
    _, sale, messages, attempts, _ = await prepared(shop, monkeypatch)
    other = ShopService(service.store, market)
    await asyncio.gather(service.process(sale.id), other.process(sale.id))
    await service.process(sale.id)
    assert len(messages) == len(attempts) == 2
    assert store.order(sale.id)["state"] == "delivered"
