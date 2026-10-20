"""Per-shop profile cache: bounded freshness, single refresh and no invented balances."""

import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest


@pytest.fixture
def snapshot():
    return {
        "username": "Shop",
        "rating": 4.9,
        "reviews_count": 10,
        "balance": {"total": 12000, "available": 10000, "on_hold": 2000},
        "checked_at": "2026-10-20T12:00:00+00:00",
    }


@pytest.fixture
def clock(monkeypatch):
    now = [100.0]
    monkeypatch.setattr("shopbot.playerok.service.monotonic", lambda: now[0])
    return now


async def test_concurrent_requests_share_one_fetch_and_cannot_mutate_cache(shop, snapshot):
    _, market, service = shop
    started, release = asyncio.Event(), asyncio.Event()

    async def fetch(**kwargs):
        started.set()
        await release.wait()
        return deepcopy(snapshot)

    market.seller_account_snapshot = AsyncMock(side_effect=fetch)
    tasks = [asyncio.create_task(service.account_snapshot("balance")) for _ in range(8)]
    await asyncio.wait_for(started.wait(), 1)
    release.set()
    results = await asyncio.wait_for(asyncio.gather(*tasks), 1)
    market.seller_account_snapshot.assert_awaited_once_with(section="balance")
    assert sum(not result["cached"] for result in results) == 1
    results[0]["balance"]["available"] = 999
    assert (await service.account_snapshot("balance"))["balance"]["available"] == 10000


async def test_components_are_independent_and_have_separate_cache(shop, snapshot):
    _, market, service = shop
    rating_started, release = asyncio.Event(), asyncio.Event()

    async def fetch(*, section):
        if section == "rating":
            rating_started.set()
            await release.wait()
        return deepcopy(snapshot)

    market.seller_account_snapshot = AsyncMock(side_effect=fetch)
    task = asyncio.create_task(service.account_snapshot("rating"))
    try:
        await asyncio.wait_for(rating_started.wait(), 1)
        result = await asyncio.wait_for(service.account_snapshot("balance"), 1)
        assert result["balance"]["available"] == 10000
        assert not task.done()
    finally:
        release.set()
        await task


async def test_failed_refresh_is_stale_with_original_time_and_expires(shop, snapshot, clock):
    _, market, service = shop
    market.seller_account_snapshot = AsyncMock(return_value=snapshot)
    await service.account_snapshot("balance")
    clock[0] += 31
    market.seller_account_snapshot.side_effect = TimeoutError
    stale = await service.account_snapshot("balance")
    assert stale["stale"] is True and stale["checked_at"] == snapshot["checked_at"]
    await service.account_snapshot("balance")
    assert market.seller_account_snapshot.await_count == 2  # cooldown avoids retry storms
    clock[0] += 300
    with pytest.raises(TimeoutError):
        await service.account_snapshot("balance")


async def test_missing_source_does_not_replace_good_balance_with_unknown_or_zero(
    shop, snapshot, clock
):
    _, market, service = shop
    market.seller_account_snapshot = AsyncMock(return_value=snapshot)
    await service.account_snapshot("balance")
    clock[0] += 31
    market.seller_account_snapshot.return_value = {**snapshot, "balance": {}}
    result = await service.account_snapshot("balance")
    assert result["stale"] is True
    assert result["balance"] == snapshot["balance"]


async def test_partial_result_retries_soon_and_real_zero_is_complete(shop, snapshot, clock):
    _, market, service = shop
    market.seller_account_snapshot = AsyncMock(return_value={**snapshot, "rating": None})
    await service.account_snapshot("rating")
    clock[0] += 6
    market.seller_account_snapshot.return_value = {**snapshot, "rating": 0}
    assert (await service.account_snapshot("rating"))["rating"] == 0
    clock[0] += 6
    assert (await service.account_snapshot("rating"))["cached"] is True
    assert market.seller_account_snapshot.await_count == 2


async def test_identity_error_invalidates_cache_and_is_never_hidden(shop, snapshot, clock):
    _, market, service = shop
    market.seller_account_snapshot = AsyncMock(return_value=snapshot)
    await service.account_snapshot("balance")
    clock[0] += 31
    market.seller_account_snapshot.side_effect = ValueError("Account changed")
    with pytest.raises(ValueError, match="Account changed"):
        await service.account_snapshot("balance")
    assert "balance" not in service._snapshots


async def test_cancelled_refresh_releases_lock_without_creating_cache(shop, snapshot):
    _, market, service = shop
    started = asyncio.Event()

    async def fetch(**kwargs):
        started.set()
        await asyncio.Event().wait()

    market.seller_account_snapshot = AsyncMock(side_effect=fetch)
    task = asyncio.create_task(service.account_snapshot("balance"))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    market.seller_account_snapshot = AsyncMock(return_value=snapshot)
    result = await asyncio.wait_for(service.account_snapshot("balance"), 1)
    assert result["stale"] is False


async def test_cache_is_isolated_between_shops(shop, snapshot):
    from shopbot.playerok.service import ShopService

    store, market, service = shop
    market.seller_account_snapshot = AsyncMock(return_value=snapshot)
    await service.account_snapshot("balance")
    second = ShopService(store, market)
    await second.account_snapshot("balance")
    assert market.seller_account_snapshot.await_count == 2


async def test_failed_initial_requests_are_coalesced_during_cooldown(shop, clock):
    from shopbot.contracts import WorkerUnavailable

    _, market, service = shop
    market.seller_account_snapshot = AsyncMock(side_effect=TimeoutError)
    with pytest.raises(TimeoutError):
        await service.account_snapshot("balance")
    with pytest.raises(WorkerUnavailable):
        await service.account_snapshot("balance")
    assert market.seller_account_snapshot.await_count == 1
    clock[0] += 6
    with pytest.raises(TimeoutError):
        await service.account_snapshot("balance")
    assert market.seller_account_snapshot.await_count == 2


async def test_auth_errors_clear_all_cached_sections(shop, snapshot, clock):
    from PlayerokAPI.exceptions import UnauthorizedError

    _, market, service = shop
    market.seller_account_snapshot = AsyncMock(return_value=snapshot)
    await service.account_snapshot("balance")
    await service.account_snapshot("rating")
    clock[0] += 31
    market.seller_account_snapshot.side_effect = UnauthorizedError(401, "redacted")
    with pytest.raises(UnauthorizedError):
        await service.account_snapshot("balance")
    assert service._snapshots == {}
