import asyncio
import logging
from time import monotonic

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError, TelegramRetryAfter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from ..chat import chat_id
from ..contracts import ShopControl
from ..domain import ORDER_STATES
from .platform import ControlPlatform

log = logging.getLogger(__name__)


async def flush_notifications(
    bot: Bot, service: ShopControl, *, slots: asyncio.Semaphore | None = None, miniapp_url: str = ""
):
    async def chat_buttons(row: dict):
        key = row["event_key"]
        target, candidate, deal_id = None, None, None
        if key.startswith("buyer-message:"):
            candidate, _, _ = key.removeprefix("buyer-message:").partition(":")
        elif key.startswith(("sale:", "processing-error:", "low:")):
            _, _, deal_id = key.partition(":")
        elif key.startswith("order:"):
            deal_id, separator, _ = key.removeprefix("order:").rpartition(":")
            if not separator:
                deal_id = None
        if deal_id:
            order = await service.store.order(deal_id)
            if order:
                candidate = order["chat_id"]
        try:
            target = chat_id(candidate)
        except ValueError:
            pass
        buttons = []
        if miniapp_url and service.store.store_id > 0:
            destination = f"chat={target}" if target else "view=messages"
            url = f"{miniapp_url}#shop={service.store.store_id}&{destination}"
            buttons.append(
                [
                    InlineKeyboardButton(
                        text="💬 Чат в панели" if target else "💬 Чаты в панели",
                        web_app=WebAppInfo(url=url),
                    )
                ]
            )
        buttons.append(
            [
                InlineKeyboardButton(
                    text="↗️ Чат на Playerok" if target else "↗️ Чаты на Playerok",
                    url=f"https://playerok.com/chats/{target}"
                    if target
                    else "https://playerok.com/chats",
                )
            ]
        )
        return InlineKeyboardMarkup(inline_keyboard=buttons), deal_id

    async def send(row: dict) -> bool:
        markup, deal_id = await chat_buttons(row)
        if not await service.store.prepare_notification(row):
            return False
        options = {"reply_markup": markup} if markup else {}
        text = row["text"]
        if deal_id and row["event_key"].startswith(("order:", "processing-error:")):
            old_titles = (f"📦 Сделка {deal_id}", f"⚠️ Сделка {deal_id}")
            old_error = f"⚠️ Не удалось обработать сделку {deal_id}. "
            if any(line in old_titles or line.startswith(old_error) for line in text.split("\n")):
                name = await service.store.order_name(deal_id)
                text = "\n".join(
                    line.replace(f"Сделка {deal_id}", f"Сделка: {name}", 1)
                    if line in old_titles
                    else line.replace(old_error, f"⚠️ Не удалось обработать сделку «{name}». ", 1)
                    if line.startswith(old_error)
                    else line
                    for line in text.split("\n")
                )
        if row["event_key"].startswith("order:"):
            # Also translate notifications queued before the worker was updated.
            text = "\n".join(
                "Статус: " + ORDER_STATES.get(line[8:], line[8:])
                if line.startswith("Статус: ")
                else line
                for line in text.split("\n")
            )
            text = text.replace("Playerok: SENT", "Playerok: Товар передан")
        await bot.send_message(row["admin_id"], text[:4000], **options)
        return True

    for row in await service.store.due_notifications():
        try:
            if slots is None:
                sent = await send(row)
            else:
                # Limit individual HTTP requests, not an entire shop's backlog.
                async with slots:
                    sent = await send(row)
            if not sent:
                continue
        except TelegramNetworkError as exc:
            delay = min(300, 2 ** min(row["attempts"] + 1, 12))
            cause = exc.__cause__ or exc.__context__
            reason = type(cause).__name__ if cause else "network"
            log.warning(
                "Notification %s: TelegramNetworkError (%s), retry in %ss", row["id"], reason, delay
            )
            await service.store.notification_result(row, False, retry_after=delay)
        except TelegramRetryAfter as exc:
            delay = max(1, exc.retry_after) + 1
            log.warning("Notification %s: TelegramRetryAfter, retry in %ss", row["id"], delay)
            await service.store.notification_result(row, False, retry_after=delay)
        except TelegramAPIError as exc:
            log.warning("Notification %s: %s", row["id"], type(exc).__name__)
            await service.store.notification_result(row, False)
        else:
            await service.store.notification_result(row, True)


class NotificationSupervisor:
    def __init__(
        self,
        platform: ControlPlatform,
        bot: Bot,
        interval: int,
        concurrency: int = 4,
        *,
        miniapp_url: str = "",
    ):
        self.platform, self.bot, self.interval = platform, bot, interval
        self.slots = asyncio.Semaphore(concurrency)
        self.jobs: dict[int, asyncio.Task] = {}
        self.miniapp_url = miniapp_url

    async def _shop(self, row: dict):
        backoff = self.interval
        next_monitor = 0.0
        while True:
            try:
                service = await self.platform.load(row)
                # Independent Telegram-side watchdog remains alive if the entire
                # Playerok process stops and cannot run its own monitoring task.
                if (
                    monotonic() >= next_monitor
                    and getattr(self.platform, "settings", None) is not None
                    and hasattr(service.store, "monitor_check")
                ):
                    await service.store.monitor_check(
                        poll_interval=self.platform.settings.poll_interval
                    )
                    next_monitor = monotonic() + 60
                await flush_notifications(
                    self.bot, service, slots=self.slots, miniapp_url=self.miniapp_url
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Notification loop shop_id=%s error=%s", row["id"], type(exc).__name__)
                backoff = min(300, max(self.interval, backoff * 2))
            else:
                backoff = self.interval
            await asyncio.sleep(backoff)

    async def sync_jobs(self):
        rows = await self.platform.registry.enabled()
        enabled = {row["id"] for row in rows}
        for shop_id, job in list(self.jobs.items()):
            if shop_id not in enabled or job.done():
                job.cancel()
                await asyncio.gather(job, return_exceptions=True)
                self.jobs.pop(shop_id, None)
        for row in rows:
            if row["id"] not in self.jobs:
                self.jobs[row["id"]] = asyncio.create_task(self._shop(row))

    async def close(self):
        for job in self.jobs.values():
            job.cancel()
        await asyncio.gather(*self.jobs.values(), return_exceptions=True)
        self.jobs.clear()

    async def run(self):
        try:
            while True:
                await self.sync_jobs()
                await asyncio.sleep(self.interval)
        finally:
            await self.close()
