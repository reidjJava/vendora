import asyncio
import logging

from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession

from ..config import Settings
from ..lifecycle import run_sync, wait_for_exit
from ..logging_config import configure_logging
from ..postgres import PostgresDatabase
from .handlers import configure_bot_menu, create_dispatcher
from .notifications import NotificationSupervisor
from .platform import ControlPlatform

log = logging.getLogger(__name__)


async def run(settings: Settings):
    path = configure_logging(settings.log_level, "telegram")
    log.info("Telegram module starting file=%s", path)
    database = await asyncio.to_thread(PostgresDatabase, settings.database_url)
    lease = bot = platform = dp = None
    tasks = []
    try:
        await asyncio.to_thread(database.migrate)
        lease = await asyncio.to_thread(
            database.lease, f"telegram:{settings.telegram_token.split(':')[0]}"
        )
        platform = ControlPlatform(database, settings)
        # Keep Telegram traffic independent from PLAYEROK_PROXY and other services.
        session = AiohttpSession(proxy=settings.telegram_proxy) if settings.telegram_proxy else None
        bot = Bot(settings.telegram_token, session=session)
        if settings.telegram_proxy:
            log.info("Telegram API proxy enabled")
        await configure_bot_menu(bot, settings.miniapp_url)
        identity = await bot.get_me()
        if identity.username:
            await platform.registry.set_bot_username(identity.id, identity.username)
        dp = create_dispatcher(bot, platform, settings)

        notifications = NotificationSupervisor(
            platform, bot, settings.notification_interval, miniapp_url=settings.miniapp_url
        )

        async def watch_lease():
            while True:
                await asyncio.sleep(5)
                await run_sync(lease.alive)

        tasks = [
            asyncio.create_task(
                dp.start_polling(
                    bot,
                    allowed_updates=dp.resolve_used_update_types(),
                    close_bot_session=False,
                    handle_signals=False,
                    tasks_concurrency_limit=32,
                )
            ),
            asyncio.create_task(notifications.run()),
            asyncio.create_task(watch_lease()),
        ]
        log.info("Telegram module started")
        done = await wait_for_exit(tasks)
        for task in done:
            task.result()
    finally:
        if dp and tasks and not tasks[0].done():
            try:
                # Let aiogram stop its polling children and run shutdown callbacks first.
                await asyncio.wait_for(dp.stop_polling(), timeout=30)
            except RuntimeError:
                pass  # Polling had not started yet.
            except TimeoutError:
                log.warning("Telegram polling shutdown timed out")
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if platform:
            await platform.close()
        if dp:
            await dp.storage.close()
            await dp.fsm.events_isolation.close()
        if bot:
            await bot.session.close()
        if lease:
            await asyncio.to_thread(lease.close)
        await asyncio.to_thread(database.close)
