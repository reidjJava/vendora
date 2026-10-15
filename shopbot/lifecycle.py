"""Process shutdown and cancellation-safe synchronous database work."""

import asyncio
import logging
import signal
import threading
from collections.abc import Callable, Collection

log = logging.getLogger(__name__)


async def run_sync[T](function: Callable[..., T], *args, **kwargs) -> T:
    """Keep SQL work and its caller's lock alive until the worker thread has finished."""
    task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # Cancelling a to_thread await does not stop its thread or roll back its transaction.
        # A second cancellation must not release the caller's lock before the commit either.
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not task.cancelled():
            task.exception()  # Retrieve a possible SQL error without replacing cancellation.
        raise


async def wait_for_exit(tasks: Collection[asyncio.Task]) -> set[asyncio.Task]:
    """Return on a service exit or SIGINT/SIGTERM; callers own cleanup of their tasks."""
    loop = asyncio.get_running_loop()
    stopped = asyncio.Event()
    previous = {}

    def request_stop(signum, frame):
        loop.call_soon_threadsafe(stopped.set)

    if threading.current_thread() is threading.main_thread():
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous[signum] = signal.signal(signum, request_stop)
    waiter = asyncio.create_task(stopped.wait())
    try:
        done, _ = await asyncio.wait([*tasks, waiter], return_when=asyncio.FIRST_COMPLETED)
        if waiter in done:
            log.info("Shutdown requested; stopping background tasks")
        return done - {waiter}
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)
