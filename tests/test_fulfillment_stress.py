"""Offline burst and failure-injection tests. Never call the live Playerok API."""

import asyncio
from collections import Counter

from PlayerokAPI.exceptions import RateLimitError

from .conftest import stocked


async def _index_receipts(market, sale, text):
    # These synthetic sales use different buyer chats. Lookup by sale ID avoids
    # repeatedly scanning every fake sale when generating a large burst.
    saved = await market.store.setting(f"mock:message:{sale.id}")
    if saved and market.store.vault.decrypt(saved) == text:
        return [f"message-{sale.id}"]
    return []


async def _burst(shop, count):
    store, market, _ = shop
    values = [f"load-login-{index}:load-secret-{index}" for index in range(count)]
    product, first = await stocked(shop, values=values)
    sales = [first]
    for _ in range(count - 1):
        sale = await market.create_sale(first.item_id)
        store.observe(sale)
        sales.append(sale)
    return product, sales


async def test_120_simulated_purchases_respect_worker_cap_and_deliver_once(shop, monkeypatch):
    store, market, service = shop
    product, sales = await _burst(shop, 120)
    original_send = market.send_delivery
    attempts = Counter()
    in_flight = 0
    highest_in_flight = 0

    async def send_with_latency(sale, text):
        nonlocal in_flight, highest_in_flight
        attempts[sale.id] += 1
        in_flight += 1
        highest_in_flight = max(highest_in_flight, in_flight)
        try:
            await asyncio.sleep(0.002)
            return await original_send(sale, text)
        finally:
            in_flight -= 1

    monkeypatch.setattr(market, "send_delivery", send_with_latency)
    monkeypatch.setattr(
        market, "delivery_message_ids", lambda sale, text: _index_receipts(market, sale, text)
    )

    await asyncio.wait_for(service.tick(), timeout=40)
    orders = [store.order(sale.id) for sale in sales]
    assert all(order["state"] == "delivered" for order in orders)
    assert len({order["stock_id"] for order in orders}) == len(sales)
    assert len({order["delivery_message_id"] for order in orders}) == len(sales)
    assert store.stock_count(product) == 0
    assert len(attempts) == len(sales)
    assert all(attempts[sale.id] == 1 for sale in sales)
    assert 1 < highest_in_flight <= 4

    # A repeated Playerok poll must not reissue already delivered credentials.
    await asyncio.wait_for(service.tick(), timeout=20)
    assert sum(attempts.values()) == len(sales)
    assert store.stock_count(product) == 0


async def test_simulated_429_and_uncertain_sends_recover_without_duplicate_stock(
    shop, monkeypatch
):
    store, market, service = shop
    product, sales = await _burst(shop, 36)
    original_sale = market.sale
    original_send = market.send_delivery
    rate_limited = {sale.id for i, sale in enumerate(sales) if i % 9 == 0}
    ack_lost = {sale.id for i, sale in enumerate(sales) if i % 9 == 1}
    read_errors = {sale.id for i, sale in enumerate(sales) if i % 9 == 2}
    remaining_read_errors = read_errors.copy()
    attempts = Counter()
    real_sends = Counter()

    async def flaky_sale(deal_id):
        if deal_id in remaining_read_errors:
            remaining_read_errors.remove(deal_id)
            raise TimeoutError("Synthetic temporary network outage")
        return await original_sale(deal_id)

    async def flaky_send(sale, text):
        attempts[sale.id] += 1
        if sale.id in rate_limited and attempts[sale.id] == 1:
            raise RateLimitError(429, "https://playerok.com/graphql", retry_after=60)
        receipt = await original_send(sale, text)
        real_sends[sale.id] += 1
        if sale.id in ack_lost and attempts[sale.id] == 1:
            raise TimeoutError("Synthetic lost acknowledgement after successful send")
        return receipt

    monkeypatch.setattr(market, "sale", flaky_sale)
    monkeypatch.setattr(market, "send_delivery", flaky_send)
    monkeypatch.setattr(
        market, "delivery_message_ids", lambda sale, text: _index_receipts(market, sale, text)
    )

    await asyncio.wait_for(service.tick(), timeout=30)
    assert all(store.order(deal_id)["state"] == "uncertain" for deal_id in ack_lost)
    assert all(store.order(deal_id)["state"] == "uncertain" for deal_id in rate_limited)
    assert all(
        store.order(deal_id)["delivery_message_id"] is None for deal_id in rate_limited
    )

    # Reconcile sends whose acknowledgements were lost and retry read errors.
    # A 429 left a send in an unknown state: it must not be retried blindly.
    await asyncio.wait_for(service.tick(), timeout=30)
    assert all(store.order(deal_id)["state"] == "delivered" for deal_id in ack_lost)
    assert all(store.order(deal_id)["state"] == "delivered" for deal_id in read_errors)
    assert all(store.order(deal_id)["state"] == "uncertain" for deal_id in rate_limited)
    assert all(attempts[deal_id] == 1 for deal_id in rate_limited)

    # A human-initiated retry is allowed only after reconciliation has found no
    # existing delivery, and it must use the same already-reserved stock unit.
    for deal_id in rate_limited:
        previous = store.order(deal_id)["stock_id"]
        await service.process(deal_id, manual_retry=True)
        assert store.order(deal_id)["stock_id"] == previous

    await asyncio.wait_for(service.tick(), timeout=30)
    orders = [store.order(sale.id) for sale in sales]
    assert all(order["state"] == "delivered" for order in orders)
    assert len({order["stock_id"] for order in orders}) == len(sales)
    assert all(real_sends[sale.id] == 1 for sale in sales)
    assert store.stock_count(product) == 0
