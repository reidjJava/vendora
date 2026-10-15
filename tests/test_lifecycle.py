import asyncio
import signal
import threading
from types import SimpleNamespace

import pytest

from shopbot.async_store import AsyncStore
from shopbot.lifecycle import run_sync, wait_for_exit
from shopbot.telegram.lifecycle import RequestTasks


@pytest.mark.parametrize("fails", [False, True])
async def test_repeated_cancellation_keeps_store_locked_until_sql_finishes(fails):
    entered, release = threading.Event(), threading.Event()
    events = []

    def write():
        entered.set()
        assert release.wait(5)
        events.append("committed")
        if fails:
            raise ValueError("database failure")

    def read():
        events.append("read")
        return list(events)

    store = AsyncStore(SimpleNamespace(vault=None, admins=(), write=write, read=read))
    first = asyncio.create_task(store.write())
    second = None
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        first.cancel()
        await asyncio.sleep(0)
        first.cancel()
        second = asyncio.create_task(store.read())
        await asyncio.sleep(0)
        assert not first.done() and not second.done() and events == []
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(first, 2)
        assert await asyncio.wait_for(second, 2) == ["committed", "read"]
    finally:
        release.set()
        await asyncio.gather(first, *([second] if second else []), return_exceptions=True)


async def test_shutdown_drains_active_telegram_updates_before_closing_and_rejects_new_ones():
    requests = RequestTasks()
    entered, release = threading.Event(), threading.Event()
    committed = []

    def write():
        entered.set()
        assert release.wait(5)
        committed.append(True)

    async def handler(event, data):
        await run_sync(write)

    update = asyncio.create_task(requests(handler, None, {}))
    shutdown = None
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        shutdown = asyncio.create_task(requests.close())
        await asyncio.sleep(0)
        assert not shutdown.done()
        assert await requests(handler, None, {}) is None
        release.set()
        await asyncio.wait_for(shutdown, 2)
        assert update.cancelled() and committed == [True] and requests.tasks == set()
    finally:
        release.set()
        await asyncio.gather(update, *([shutdown] if shutdown else []), return_exceptions=True)


async def test_shutdown_signal_returns_control_to_resource_owner_and_restores_handlers(monkeypatch):
    previous = {signal.SIGINT: object(), signal.SIGTERM: object()}
    handlers = previous.copy()

    def install(signum, handler):
        old, handlers[signum] = handlers[signum], handler
        return old

    monkeypatch.setattr("shopbot.lifecycle.signal.signal", install)
    service = asyncio.create_task(asyncio.Event().wait())
    waiter = asyncio.create_task(wait_for_exit([service]))
    try:
        await asyncio.sleep(0)
        handlers[signal.SIGTERM](signal.SIGTERM, None)
        assert await asyncio.wait_for(waiter, 2) == set()
        assert not service.done() and handlers == previous
    finally:
        service.cancel()
        await asyncio.gather(service, waiter, return_exceptions=True)


async def test_background_failure_is_returned_for_runtime_to_propagate():
    async def fail():
        raise ConnectionError("safe error")

    service = asyncio.create_task(fail())
    done = await wait_for_exit([service])
    assert done == {service}
    with pytest.raises(ConnectionError):
        service.result()
