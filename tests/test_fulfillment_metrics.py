"""Observability cannot trigger another send, hide cancellation or leak a payload."""

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from shopbot.playerok.fulfillment_metrics import observe_fulfillment
from tests.conftest import stocked
from tests.test_delivery_parts import prepared

LOGGER = "shopbot.playerok.fulfillment_metrics"


def events(caplog, name):
    return [record.message for record in caplog.records if record.message.startswith(name + " ")]


async def test_completed_order_is_one_successful_attempt_not_a_new_purchase_on_repoll(shop, caplog):
    store, _, service = shop
    _, sale = await stocked(shop, values=["private-login:private-password"])
    with caplog.at_level(logging.INFO, logger=LOGGER):
        await service.process(sale.id)
        await service.process(sale.id)
    lines = events(caplog, "vendora_fulfillment")
    assert len(lines) == 1 and "outcome=success state=delivered" in lines[0]
    assert float(lines[0].split("duration_seconds=")[1]) >= 0
    assert "private-login" not in lines[0] and "private-password" not in lines[0]
    assert sale.id not in lines[0] and sale.chat_id not in lines[0]
    assert events(caplog, "vendora_reconcile") == []  # Baseline reads are not rechecks.
    assert store.monitor_check()["unfulfilled_paid_count"] == 0


@pytest.mark.parametrize("accepted", [False, True])
async def test_reconciliation_attempts_are_separate_from_send_attempts(
    shop, monkeypatch, caplog, accepted
):
    store, market, service = shop
    _, sale = await stocked(shop)
    original = market.send_delivery
    sends = 0

    async def unknown(current, text):
        nonlocal sends
        sends += 1
        if accepted:
            await original(current, text)
        raise TimeoutError("private error text")

    monkeypatch.setattr(market, "send_delivery", unknown)
    with caplog.at_level(logging.INFO, logger=LOGGER):
        with pytest.raises(TimeoutError):
            await service.process(sale.id)
        await service.process(sale.id)
    attempts = events(caplog, "vendora_fulfillment")
    checks = events(caplog, "vendora_reconcile")
    assert len(attempts) == 2 and "outcome=failed" in attempts[0]
    assert ("outcome=success" if accepted else "outcome=deferred") in attempts[1]
    assert len(checks) == 1
    assert ("outcome=found" if accepted else "outcome=missing") in checks[0]
    assert sends == 1
    assert "private error text" not in "\n".join(attempts + checks)
    assert store.order(sale.id)["state"] == ("delivered" if accepted else "uncertain")


async def test_multipart_reconciliation_counts_unknown_part_only(shop, monkeypatch, caplog):
    _, _, service = shop
    _, sale, _, _, faults = await prepared(shop, monkeypatch)
    faults[2] = "after"
    with caplog.at_level(logging.INFO, logger=LOGGER):
        with pytest.raises(TimeoutError):
            await service.process(sale.id)
        await service.process(sale.id)
    checks = events(caplog, "vendora_reconcile")
    assert len(checks) == 1 and "outcome=found" in checks[0]


async def test_failed_observation_preserves_successful_operation(caplog):
    store = SimpleNamespace(store_id=1, order=AsyncMock(side_effect=ConnectionError("private")))
    with caplog.at_level(logging.INFO, logger=LOGGER):
        async with observe_fulfillment(store, "private-deal"):
            result = "success"
    assert result == "success"
    line = events(caplog, "vendora_fulfillment")[0]
    assert "outcome=unknown" in line and "private" not in line


async def test_original_failure_is_not_replaced_by_metric_read(caplog):
    store = SimpleNamespace(store_id=1, order=AsyncMock())
    with caplog.at_level(logging.INFO, logger=LOGGER):
        with pytest.raises(ValueError, match="original"):
            async with observe_fulfillment(store, "private-deal"):
                raise ValueError("original private exception")
    store.order.assert_not_awaited()
    assert "outcome=failed" in events(caplog, "vendora_fulfillment")[0]
    assert "private" not in events(caplog, "vendora_fulfillment")[0]


async def test_cancelled_send_remains_unknown_and_reports_cancellation(shop, monkeypatch, caplog):
    store, market, service = shop
    _, sale = await stocked(shop)
    entered = asyncio.Event()

    async def waiting(current, text):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(market, "send_delivery", waiting)
    with caplog.at_level(logging.INFO, logger=LOGGER):
        task = asyncio.create_task(service.process(sale.id))
        await asyncio.wait_for(entered.wait(), 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 3)
    assert store.order(sale.id)["state"] == "uncertain"
    assert "outcome=cancelled" in events(caplog, "vendora_fulfillment")[0]
