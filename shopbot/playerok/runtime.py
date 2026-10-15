import asyncio
import logging

from ..commands import CommandQueue
from ..config import Settings
from ..lifecycle import run_sync, wait_for_exit
from ..logging_config import configure_logging
from ..postgres import PostgresDatabase
from .commands import CommandWorker
from .platform import ShopPlatform

log = logging.getLogger(__name__)


async def run(settings: Settings):
    path = configure_logging(settings.log_level, "playerok")
    log.info("Playerok module starting file=%s", path)
    database = await asyncio.to_thread(PostgresDatabase, settings.database_url)
    lease = platform = queue = None
    tasks = []
    try:
        await asyncio.to_thread(database.migrate)
        # Independent of the Telegram token: exactly one issuer per database, across hosts.
        lease = await asyncio.to_thread(database.lease, "playerok:automation")
        platform = ShopPlatform(database, settings)
        queue = CommandQueue(database, platform.vault)
        await platform.bootstrap()
        worker = CommandWorker(platform, queue)

        async def heartbeat():
            while True:
                await run_sync(lease.alive)
                await run_sync(queue.heartbeat)
                await asyncio.sleep(5)

        tasks = [
            asyncio.create_task(platform.supervise()),
            asyncio.create_task(worker.run()),
            asyncio.create_task(heartbeat()),
        ]
        log.info("Playerok module started")
        done = await wait_for_exit(tasks)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if platform:
            await platform.close()
        if queue:
            await asyncio.to_thread(queue.offline)
        if lease:
            await asyncio.to_thread(lease.close)
        await asyncio.to_thread(database.close)
