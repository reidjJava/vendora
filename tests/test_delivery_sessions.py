import asyncio
import threading
from types import SimpleNamespace

import pytest

from shopbot.async_store import AsyncStore


async def test_cancellation_during_lease_acquisition_closes_acquired_connection():
    entered, release = threading.Event(), threading.Event()
    closed = threading.Event()

    def factory(chat_id):
        entered.set()
        assert release.wait(5)
        return SimpleNamespace(acquired=True, close=closed.set)

    store = AsyncStore(SimpleNamespace(vault=None, admins=(), delivery_lease=factory))

    async def operation():
        async with store.delivery_session("chat"):
            pytest.fail("A cancelled operation must never start sending")

    task = asyncio.create_task(operation())
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 3)
    assert closed.is_set()


async def test_lease_is_released_after_cancelled_network_operation():
    entered, closed = asyncio.Event(), threading.Event()
    store = AsyncStore(
        SimpleNamespace(
            vault=None,
            admins=(),
            delivery_lease=lambda chat: SimpleNamespace(acquired=True, close=closed.set),
        )
    )

    async def operation():
        async with store.delivery_session("chat") as acquired:
            assert acquired
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(operation())
    await asyncio.wait_for(entered.wait(), 3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 3)
    assert closed.is_set()


async def test_busy_lease_is_fail_fast_and_closes_its_connection():
    closed = threading.Event()
    store = AsyncStore(
        SimpleNamespace(
            vault=None,
            admins=(),
            delivery_lease=lambda chat: SimpleNamespace(acquired=False, close=closed.set),
        )
    )
    async with asyncio.timeout(3), store.delivery_session("chat") as acquired:
        assert not acquired
    assert closed.is_set()
