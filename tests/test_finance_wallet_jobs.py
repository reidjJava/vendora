"""The wallet poll is bounded, automatic and independent from fulfillment."""

import asyncio
from types import SimpleNamespace

import pytest

from shopbot.playerok.platform import ShopPlatform


@pytest.mark.asyncio
async def test_wallet_worker_is_scheduled_every_minute(monkeypatch):
    triggered = []
    intervals = {}
    platform = object.__new__(ShopPlatform)
    platform.network_slots = asyncio.Semaphore(1)
    platform.background_slots = asyncio.Semaphore(2)
    platform.settings = SimpleNamespace(poll_interval=45, bump_interval=70)

    async def finance_maintenance_tick():
        triggered.append("wallet-and-match")

    service = SimpleNamespace(finance_maintenance_tick=finance_maintenance_tick)

    async def fake_periodic(name, callback, interval, given_service):
        assert given_service is service
        intervals[name] = interval
        if name == "Финансовая сверка":
            await callback()
            raise RuntimeError("stop after one safe page")
        await asyncio.Event().wait()

    monkeypatch.setattr("shopbot.playerok.platform.periodic", fake_periodic)
    with pytest.raises(RuntimeError, match="one safe page"):
        await platform._shop_job(service)

    assert triggered == ["wallet-and-match"]
    assert intervals == {
        "Playerok": 45,
        "Мониторинг": 60,
        "Поднятие": 70,
        "Сообщения": 45,
        "Финансовая сверка": 60,
    }


async def test_background_jobs_leave_network_capacity_for_chat_requests(monkeypatch):
    from cryptography.fernet import Fernet

    from shopbot.config import Settings

    platform = ShopPlatform(None, Settings("", (), "", Fernet.generate_key().decode()))
    two_started = asyncio.Event()
    active = maximum = 0

    async def blocked():
        nonlocal active, maximum
        active += 1
        maximum = max(active, maximum)
        if active == 2:
            two_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            active -= 1

    async def once(name, callback, interval, service):
        await callback()

    monkeypatch.setattr("shopbot.playerok.platform.periodic", once)

    async def monitor_tick(poll_interval):
        assert poll_interval == platform.settings.poll_interval

    service = SimpleNamespace(
        tick=blocked,
        bump_tick=blocked,
        message_tick=blocked,
        finance_maintenance_tick=blocked,
        monitor_tick=monitor_tick,
    )
    task = asyncio.create_task(platform._shop_job(service))
    try:
        await asyncio.wait_for(two_started.wait(), 1)
        # Both reserved slots remain usable even while all periodic jobs are pending.
        async with asyncio.timeout(1), platform.network_slots, platform.network_slots:
            assert active == maximum == 2
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert active == 0
