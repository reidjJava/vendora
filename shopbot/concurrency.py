"""Writer-preferring lifecycle lock for concurrent, read-only account requests."""

import asyncio
from contextlib import asynccontextmanager


class ReadWriteLock:
    def __init__(self):
        self._changed = asyncio.Event()
        self._readers = 0
        self._writer = False
        self._waiting_writers = 0

    def locked(self):
        return self._writer or self._readers > 0

    async def acquire(self):
        self._waiting_writers += 1
        try:
            while self.locked():
                self._changed.clear()
                await self._changed.wait()
            self._writer = True
            return True
        finally:
            self._waiting_writers -= 1
            self._changed.set()

    def release(self):
        if not self._writer:
            raise RuntimeError("Lock is not acquired")
        self._writer = False
        self._changed.set()

    async def __aenter__(self):
        await self.acquire()
        return self

    async def __aexit__(self, *exc):
        self.release()

    @asynccontextmanager
    async def read(self):
        while self._writer or self._waiting_writers:
            self._changed.clear()
            await self._changed.wait()
        self._readers += 1
        try:
            yield
        finally:
            self._readers -= 1
            self._changed.set()
