import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from shopbot.concurrency import ReadWriteLock
from shopbot.playerok.commands import CommandWorker


@pytest.mark.parametrize(
    "operation,method",
    [
        ("shop.seller_reviews", "seller_reviews"),
        ("shop.chats", "chats"),
        ("shop.chat", "chat_history"),
    ],
)
async def test_independent_reads_run_concurrently_with_access_checks(operation, method):
    account_started, reviews_started = asyncio.Event(), asyncio.Event()

    async def account():
        account_started.set()
        await reviews_started.wait()
        return {"balance": 100}

    async def reviews():
        reviews_started.set()
        await account_started.wait()
        return {"reviews": []}

    service = SimpleNamespace(
        active=True,
        control_lock=ReadWriteLock(),
        account_snapshot=account,
        seller_reviews=reviews,
    )
    setattr(service, method, reviews)
    registry = SimpleNamespace(managed=AsyncMock())
    platform = SimpleNamespace(service_for=AsyncMock(return_value=service), registry=registry)
    begun = []
    worker = CommandWorker(
        platform,
        SimpleNamespace(payload=lambda row: {}, begin=lambda key: begun.append(key) or True),
    )
    rows = [
        {"id": op, "owner_id": 1, "store_id": 2, "operation": op}
        for op in ("shop.account_snapshot", operation)
    ]
    results = await asyncio.wait_for(
        asyncio.gather(*(worker.execute(row) for row in rows)), timeout=1
    )
    assert results == [{"balance": 100}, {"reviews": []}]
    assert registry.managed.await_count == 2 and len(begun) == 2
    assert not service.control_lock.locked()


async def test_writer_waits_for_readers_and_takes_priority_over_new_reads():
    lock = ReadWriteLock()
    order = []

    async def writer():
        async with lock:
            order.append("write")
            await asyncio.sleep(0)

    async def reader():
        async with lock.read():
            order.append("read")

    async with lock.read():
        task = asyncio.create_task(writer())
        await asyncio.sleep(0)
        later = asyncio.create_task(reader())
        await asyncio.sleep(0)
        assert order == []
    await asyncio.wait_for(asyncio.gather(task, later), timeout=1)
    assert order == ["write", "read"]
    assert not lock.locked()


async def test_cancelled_writer_does_not_block_other_readers():
    lock = ReadWriteLock()
    async with lock.read():
        writer = asyncio.create_task(lock.acquire())
        await asyncio.sleep(0)
        writer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await writer
        async with asyncio.timeout(1), lock.read():
            assert lock.locked()
    async with asyncio.timeout(1), lock:
        assert lock.locked()


async def test_cancelled_read_releases_lock_for_shutdown():
    lock, entered = ReadWriteLock(), asyncio.Event()

    async def read():
        async with lock.read():
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(read())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    async with asyncio.timeout(1), lock:
        assert lock.locked()


async def test_profile_section_reaches_worker_service():
    service = SimpleNamespace(
        active=True,
        control_lock=ReadWriteLock(),
        account_snapshot=AsyncMock(return_value={"rating": 4.9}),
    )
    platform = SimpleNamespace(
        service_for=AsyncMock(return_value=service), registry=SimpleNamespace(managed=AsyncMock())
    )
    worker = CommandWorker(
        platform,
        SimpleNamespace(
            payload=lambda row: {"section": "rating"},
            begin=lambda key: True,
        ),
    )
    result = await worker.execute(
        {"id": "one", "owner_id": 1, "store_id": 2, "operation": "shop.account_snapshot"}
    )
    assert result == {"rating": 4.9}
    service.account_snapshot.assert_awaited_once_with(section="rating")
