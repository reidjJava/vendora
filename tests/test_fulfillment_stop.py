"""Stop the actual background task, rather than an isolated lifecycle writer."""

import asyncio
from unittest.mock import AsyncMock

from shopbot.playerok.platform import ShopPlatform
from tests.conftest import stocked
from tests.test_delivery_parts import prepared


def background_platform(service):
    platform = object.__new__(ShopPlatform)
    platform.services = {1: service}
    platform._session_versions = {1: "synthetic-session"}
    platform.jobs = {1: asyncio.create_task(service.tick())}
    return platform


def observe_stop_writer(service, monkeypatch):
    entered = asyncio.Event()
    acquire = service.control_lock.acquire

    async def observed_acquire():
        entered.set()
        return await acquire()

    monkeypatch.setattr(service.control_lock, "acquire", observed_acquire)
    return entered


async def test_shop_stop_drains_background_http_and_receipt_before_cancelling_job(
    shop, monkeypatch
):
    store, market, service = shop
    product, sale = await stocked(shop)
    entered, release, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original_send = market.send_delivery

    async def pending_response(current, text):
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return await original_send(current, text)

    monkeypatch.setattr(market, "send_delivery", pending_response)
    market.close = AsyncMock()
    platform = background_platform(service)
    job = platform.jobs[1]
    await asyncio.wait_for(entered.wait(), 3)
    writer_entered = observe_stop_writer(service, monkeypatch)
    stopping = asyncio.create_task(platform._stop_shop(1))
    try:
        await asyncio.wait_for(writer_entered.wait(), 3)
        assert not service.active
        assert not cancelled.is_set()
        assert not stopping.done()
        market.close.assert_not_awaited()
    finally:
        release.set()
        await asyncio.wait_for(stopping, 3)
        await asyncio.gather(job, return_exceptions=True)
    order = store.order(sale.id)
    assert order["state"] == "delivered"
    assert order["delivery_message_id"]
    assert store.stock_count(product) == 1
    market.close.assert_awaited_once()
    assert 1 not in platform.services


async def test_shop_stop_preserves_confirmed_background_part_before_cancelling_job(
    shop, monkeypatch
):
    store, market, service = shop
    product, sale, messages, attempts, _ = await prepared(shop, monkeypatch)
    entered, release, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original_send = market.send_delivery

    async def pending_response(current, text):
        receipt = await original_send(current, text)
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return receipt

    monkeypatch.setattr(market, "send_delivery", pending_response)
    market.close = AsyncMock()
    platform = background_platform(service)
    job = platform.jobs[1]
    await asyncio.wait_for(entered.wait(), 3)
    writer_entered = observe_stop_writer(service, monkeypatch)
    stopping = asyncio.create_task(platform._stop_shop(1))
    try:
        await asyncio.wait_for(writer_entered.wait(), 3)
        assert not service.active
        assert not cancelled.is_set()
        market.close.assert_not_awaited()
    finally:
        release.set()
        await asyncio.wait_for(stopping, 3)
        await asyncio.gather(job, return_exceptions=True)
    plan = store.delivery_part_plan(sale.id)
    assert store.order(sale.id)["state"] == "paused"
    assert plan["parts"][0]["message_id"] == messages[0][0]
    assert plan["parts"][1]["state"] == "queued"
    assert len(messages) == len(attempts) == 1
    assert store.stock_count(product) == 1
    market.close.assert_awaited_once()
