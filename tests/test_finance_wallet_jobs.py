"""The wallet poll is bounded, automatic and independent from fulfillment."""

import asyncio
from types import SimpleNamespace

import pytest

from shopbot.playerok.platform import ShopPlatform


@pytest.mark.asyncio
async def test_wallet_worker_is_scheduled_every_ten_minutes(monkeypatch):
    triggered = []
    intervals = {}
    platform = object.__new__(ShopPlatform)
    platform.network_slots = asyncio.Semaphore(1)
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
        "Поднятие": 70,
        "Сообщения": 45,
        "Финансовая сверка": 600,
    }
