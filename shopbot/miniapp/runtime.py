import asyncio
import logging

from aiohttp import web

from ..config import Settings
from ..control import ControlPlatform
from ..lifecycle import run_sync, wait_for_exit
from ..logging_config import configure_logging
from ..postgres import PostgresDatabase
from .app import create_app

log = logging.getLogger(__name__)


async def run(settings: Settings):
    configure_logging(settings.log_level, "miniapp")
    database = await asyncio.to_thread(PostgresDatabase, settings.database_url)
    runner = platform = None
    tasks = []
    try:
        await run_sync(database.migrate)
        platform = ControlPlatform(database, settings)
        runner = web.AppRunner(
            create_app(settings, platform),
            access_log=None,
            handler_cancellation=True,
            shutdown_timeout=20,
        )
        await runner.setup()
        site = web.TCPSite(runner, settings.miniapp_host, settings.miniapp_port)
        await site.start()
        log.info("Mini App listening host=%s port=%s", settings.miniapp_host, settings.miniapp_port)
        tasks = [asyncio.create_task(asyncio.Event().wait())]
        await wait_for_exit(tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if runner:
            await runner.cleanup()
        if platform:
            await platform.close()
        await run_sync(database.close)
