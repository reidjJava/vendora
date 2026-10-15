"""Track active updates so shutdown cannot close the database beneath a handler."""

import asyncio

from aiogram import BaseMiddleware


class RequestTasks(BaseMiddleware):
    def __init__(self):
        self.tasks: set[asyncio.Task] = set()
        self.closing = False

    async def __call__(self, handler, event, data):
        if self.closing:
            return
        task = asyncio.current_task()
        self.tasks.add(task)
        try:
            return await handler(event, data)
        finally:
            self.tasks.discard(task)

    async def close(self):
        self.closing = True
        tasks = self.tasks - {asyncio.current_task()}
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
