import asyncio

from .lifecycle import run_sync
from .store import Store


class AsyncStore:
    """Run complete short repository operations off the Telegram/network event loop.

    SQL transactions remain synchronous inside a bounded worker thread. Each PostgreSQL
    operation obtains a pooled connection, sets the tenant locally, and returns it before
    any Playerok/Telegram I/O. Cancellation waits for that SQL operation to finish.
    """

    def __init__(self, backend: Store):
        self.backend = backend
        self.vault = backend.vault
        self.admins = backend.admins
        self.store_id = getattr(backend, "store_id", 0)
        self._lock = asyncio.Lock()

    def __getattr__(self, name):
        if name.startswith("_") or name in {"db", "transaction", "call"}:
            raise AttributeError(name)
        function = getattr(self.backend, name)
        if not callable(function):
            return function

        async def invoke(*args, **kwargs):
            async with self._lock:
                call = getattr(self.backend, "call", None)
                if call:
                    return await run_sync(call, name, *args, **kwargs)
                return await run_sync(function, *args, **kwargs)

        return invoke


def asynchronous(store: Store | AsyncStore) -> AsyncStore:
    return store if isinstance(store, AsyncStore) else AsyncStore(store)
