"""Per-shop alert deduplication, recovery and metric durability."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PlayerokAPI.exceptions import RateLimitError

from shopbot.notification_categories import category_for_event

from .conftest import stocked

BASE = datetime(2026, 10, 23, 10, tzinfo=UTC)


def alerts(store, prefix):
    return store.all(
        "SELECT DISTINCT event_key,text FROM outbox WHERE event_key LIKE ? ORDER BY event_key",
        (f"monitor:{prefix}:%",),
    )


async def test_old_paid_order_alert_is_deduplicated_and_recovers(shop):
    store, _, service = shop
    product, sale = await stocked(shop)
    store.db.execute(
        "UPDATE orders SET created_at=? WHERE id=?",
        ((BASE - timedelta(minutes=20)).isoformat(), sale.id),
    )
    now = BASE.isoformat()
    snapshot = await service.store.monitor_check(at=now)
    assert snapshot["pending_paid_count"] == 1
    assert snapshot["oldest_pending_paid_seconds"] == 1200
    assert snapshot["active_alerts"] == ["pending"]
    assert len(alerts(store, "pending")) == 1
    assert "login-" not in alerts(store, "pending")[0]["text"]
    assert store.stock_count(product) == 2

    await service.store.monitor_check(at=(BASE + timedelta(minutes=5)).isoformat())
    assert len(alerts(store, "pending")) == 1
    await service.store.monitor_check(at=(BASE + timedelta(hours=7)).isoformat())
    assert {row["event_key"] for row in alerts(store, "pending")} == {
        "monitor:pending:1",
        "monitor:pending:2",
    }

    await service.process(sale.id)
    await service.store.monitor_check(at=(BASE + timedelta(hours=7, minutes=1)).isoformat())
    assert len(alerts(store, "pending")) == 3
    assert alerts(store, "pending")[-1]["event_key"] == "monitor:pending:recovered:2"
    await service.store.monitor_check(at=(BASE + timedelta(hours=7, minutes=2)).isoformat())
    assert len(alerts(store, "pending")) == 3


async def test_stale_poll_alert_and_recovery_are_persistent(shop):
    store, _, service = shop
    await service.store.monitor_check(at=BASE.isoformat())
    assert alerts(store, "poll") == []
    snapshot = await service.store.monitor_check(at=(BASE + timedelta(minutes=11)).isoformat())
    assert snapshot["seconds_since_successful_poll"] == 660
    assert "poll" in snapshot["active_alerts"]
    assert len(alerts(store, "poll")) == 1
    # Restart-like new service instance does not reset the DB incident.
    from shopbot.playerok.service import ShopService

    restarted = ShopService(store, service.marketplace)
    await restarted.store.monitor_check(at=(BASE + timedelta(minutes=11, seconds=10)).isoformat())
    assert len(alerts(store, "poll")) == 1
    await service.store.setting(
        "worker:last_success_at", (BASE + timedelta(minutes=12)).isoformat()
    )
    await service.store.monitor_check(at=(BASE + timedelta(minutes=13)).isoformat())
    assert {row["event_key"] for row in alerts(store, "poll")} == {
        "monitor:poll:1",
        "monitor:poll:recovered:1",
    }


async def test_uncertain_send_and_playerok_rate_limits_emit_aggregate_alert(shop):
    store, market, service = shop
    _, sale = await stocked(shop)
    store.db.execute(
        "UPDATE orders SET created_at=?,state='uncertain' WHERE id=?",
        ((BASE - timedelta(minutes=20)).isoformat(), sale.id),
    )
    await service.store.monitor_record_error("rate_limit", at=BASE.isoformat())
    await service.store.monitor_record_error("rate_limit", at=BASE.isoformat())
    no_alert = await service.store.monitor_check(at=BASE.isoformat())
    assert no_alert["uncertain_count"] == 1
    assert no_alert["rate_limit_errors_10m"] == 2
    assert alerts(store, "rate_limit") == []
    await service.store.monitor_record_error("rate_limit", at=BASE.isoformat())
    snapshot = await service.store.monitor_check(at=BASE.isoformat())
    assert snapshot["rate_limit_errors_10m"] == 3
    assert {"rate_limit", "uncertain"}.issubset(snapshot["active_alerts"])
    assert len(alerts(store, "rate_limit")) == 1
    assert len(alerts(store, "uncertain")) == 1

    await service.store.monitor_check(at=(BASE + timedelta(minutes=11)).isoformat())
    assert {row["event_key"] for row in alerts(store, "rate_limit")} == {
        "monitor:rate_limit:1",
        "monitor:rate_limit:recovered:1",
    }
    assert category_for_event("monitor:rate_limit:1") == "errors"
    stored = json.loads(store.setting("monitor:snapshot"))
    assert stored["rate_limit_errors_10m"] == 0


async def test_network_error_counter_expires_after_ten_minutes(shop):
    store, _, service = shop
    for _ in range(5):
        await service.store.monitor_record_error("network", at=BASE.isoformat())
    snapshot = await service.store.monitor_check(at=BASE.isoformat())
    assert snapshot["network_errors_10m"] == 5
    assert "network" in snapshot["active_alerts"]
    await service.store.monitor_check(at=(BASE + timedelta(minutes=10)).isoformat())
    assert len(alerts(store, "network")) == 2
    assert alerts(store, "network")[-1]["event_key"] == "monitor:network:recovered:1"


@pytest.mark.parametrize("kind", ["secret", "", "other"])
async def test_unknown_error_classification_rejected(shop, kind):
    _, _, service = shop
    with pytest.raises(ValueError):
        await service.store.monitor_record_error(kind)


async def test_telegram_side_watchdog_checks_health_without_playerok_worker(monkeypatch):
    from shopbot.telegram.notifications import NotificationSupervisor

    store = SimpleNamespace(monitor_check=AsyncMock())
    platform = SimpleNamespace(
        load=AsyncMock(return_value=SimpleNamespace(store=store)),
        settings=SimpleNamespace(poll_interval=15),
    )
    sent = AsyncMock()

    async def stop_after_first_cycle(delay):
        raise asyncio.CancelledError

    monkeypatch.setattr("shopbot.telegram.notifications.flush_notifications", sent)
    monkeypatch.setattr("shopbot.telegram.notifications.asyncio.sleep", stop_after_first_cycle)
    supervisor = NotificationSupervisor(platform, None, interval=5)
    with pytest.raises(asyncio.CancelledError):
        await supervisor._shop({"id": 42})
    store.monitor_check.assert_awaited_once_with(poll_interval=15)
    sent.assert_awaited_once()


async def test_rate_limited_orders_generate_one_aggregate_error_alert(shop, monkeypatch):
    store, market, service = shop
    _, first = await stocked(shop, values=["acct-a:pass-a", "acct-b:pass-b", "acct-c:pass-c"])
    sales = [first]
    for _ in range(2):
        sale = await market.create_sale(first.item_id)
        store.observe(sale)
        sales.append(sale)

    async def limited_send(sale, text):
        raise RateLimitError(429, "https://playerok.com/graphql", retry_after=120)

    monkeypatch.setattr(market, "send_delivery", limited_send)
    await service.tick()
    result = await service.monitor_tick()
    assert result["rate_limit_errors_10m"] == 3
    assert "rate_limit" in result["active_alerts"]
    assert len(alerts(store, "rate_limit")) == 1
    assert store.all("SELECT * FROM outbox WHERE event_key LIKE 'processing-error:%'") == []
    for sale in sales:
        order = store.order(sale.id)
        assert order["state"] == "uncertain"
        assert order["stock_id"] is not None
        assert order["delivery_message_id"] is None
    await service.monitor_tick()
    assert len(alerts(store, "rate_limit")) == 1
