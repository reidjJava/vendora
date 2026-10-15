"""Telegram notifications companion: four commands, no shop management menus."""

import logging
import re
from contextlib import suppress
from time import monotonic

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage, SimpleEventIsolation
from aiogram.types import (
    BotCommand,
    BotCommandScopeAllPrivateChats,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    MenuButtonCommands,
    MenuButtonWebApp,
    Message,
    ReplyKeyboardMarkup,
    WebAppInfo,
)

from ..config import Settings
from ..control import ControlPlatform
from .lifecycle import RequestTasks
from .ui import answer_blocks

log = logging.getLogger(__name__)
PAUSE_TTL = 120
COMMANDS = (
    ("help", "Помощь и поддержка"),
    ("status", "Состояние магазина и автоматизации"),
    ("pause", "Экстренная приостановка автовыдачи"),
)
HELP_BUTTON = "ℹ️ Помощь"
STATUS_BUTTON = "📊 Статус"
PAUSE_BUTTON = "⏸ Приостановить"


def command_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(text=HELP_BUTTON),
                KeyboardButton(text=STATUS_BUTTON),
                KeyboardButton(text=PAUSE_BUTTON),
            ]
        ],
        resize_keyboard=True,
        is_persistent=True,
        one_time_keyboard=False,
    )


async def configure_bot_menu(bot: Bot, miniapp_url: str = ""):
    await bot.set_my_commands(
        [BotCommand(command=name, description=description) for name, description in COMMANDS],
        scope=BotCommandScopeAllPrivateChats(),
    )
    menu_button = (
        MenuButtonWebApp(text="🚀 Открыть панель", web_app=WebAppInfo(url=miniapp_url))
        if miniapp_url
        else MenuButtonCommands()
    )
    await bot.set_chat_menu_button(menu_button=menu_button)


class PrivateChat(BaseMiddleware):
    async def __call__(self, handler, event, data):
        message = event.message if isinstance(event, CallbackQuery) else event
        if not event.from_user or event.from_user.is_bot or not message:
            return
        if message.chat.type != "private" or message.chat.id != event.from_user.id:
            if isinstance(event, CallbackQuery):
                await event.answer("Откройте личный чат с ботом.", show_alert=True)
            return
        try:
            return await handler(event, data)
        except ValueError as exc:
            await message.answer(str(exc)[:1000])
        except Exception as exc:
            log.warning("Telegram command failed error=%s", type(exc).__name__)
            await message.answer(
                "Не удалось выполнить команду. Проверьте результат в панели перед повтором."
            )


def create_dispatcher(bot: Bot, platform: ControlPlatform, settings: Settings) -> Dispatcher:
    router = Router(name="notifications_companion")
    router.message.outer_middleware(PrivateChat())
    router.callback_query.outer_middleware(PrivateChat())
    dp = Dispatcher(storage=MemoryStorage(), events_isolation=SimpleEventIsolation())
    requests = RequestTasks()
    dp.update.outer_middleware(requests)
    dp.shutdown.register(requests.close)
    dp.include_router(router)

    @router.message(CommandStart())
    async def start(message: Message, state: FSMContext, command: CommandObject):
        await state.clear()
        args = (command.args or "").strip()
        invitation = args[5:] if re.fullmatch(r"join_[A-Za-z0-9_-]{43}", args) else ""
        text = (
            "👋 <b>Добро пожаловать в Vendora!</b>\n\n"
            "<b>Vendora</b> — сервис автоматизации продаж на Playerok.\n\n"
            "Развивайте свой магазин, а рутинные задачи доверьте нам!\n\n"
            "🚀 <b>Что умеет Vendora:</b>\n"
            "📦 <b>Автоматическая выдача</b> — заказы выполняются без вашего участия.\n"
            "🛍 <b>Управление товарами</b> — создавайте и редактируйте объявления "
            "в удобной панели.\n"
            "📊 <b>Контроль заказов</b> — отслеживайте продажи и состояние заказов.\n"
            "⚡ <b>Работа 24/7</b> — автоматизация продолжает работать, "
            "даже когда вы не в сети.\n\n"
            "<b>Готовы автоматизировать продажи?</b>\n\n"
            "Нажмите «🚀 Открыть панель», чтобы подключить свой магазин и начать работу.\n\n"
            "💎 <b>Vendora — ваш магазин работает, даже когда вы отдыхаете.</b>"
        )
        if invitation:
            text += "\n\nВас пригласили в магазин. Откройте панель и подтвердите приглашение."
        elif args.startswith("join_"):
            text += "\n\nПриглашение некорректно. Попросите владельца прислать новую ссылку."
        markup = None
        if settings.miniapp_url:
            url = settings.miniapp_url + ("#invite=" + invitation if invitation else "")
            markup = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="🚀 Открыть панель", web_app=WebAppInfo(url=url))]
                ]
            )
        else:
            text += "\n\nПанель пока не настроена. Обратитесь к владельцу сервиса."
        await message.answer(text, reply_markup=markup, parse_mode="HTML")
        await message.answer(
            "Быстрые команды доступны на кнопках ниже.\n"
            "/help — помощь и поддержка\n"
            "/status — состояние магазина\n"
            "/pause — приостановить автовыдачу с подтверждением",
            reply_markup=command_keyboard(),
        )

    @router.message(F.text == HELP_BUTTON)
    @router.message(Command("help"))
    async def help_command(message: Message, state: FSMContext):
        await state.clear()
        await message.answer(
            "Помощь Vendora\n\n"
            "Нажмите «🚀 Открыть панель» рядом с полем ввода сообщения. "
            "Все настройки магазина, товары, склад, сделки, поднятия и доступ участников "
            "находятся в Mini App.\n\n"
            "/status — состояние магазинов и автоматизации.\n"
            "/pause — приостановить автовыдачу выбранного в панели магазина. "
            "Команда попросит подтверждение; возобновление доступно в панели.\n\n"
            "Для поддержки передайте владельцу сервиса название магазина "
            "и описание проблемы.",
            reply_markup=command_keyboard(),
        )

    async def selected(actor: int):
        row = await platform.registry.selected(actor)
        if row:
            return row
        active = [row for row in await platform.registry.shops(actor) if row["enabled"]]
        if len(active) == 1:
            return active[0]
        raise ValueError(
            "Выберите магазин в панели, затем повторите команду."
            if active
            else "Нет подключённого магазина. Откройте панель через /start."
        )

    @router.message(F.text == STATUS_BUTTON)
    @router.message(Command("status"))
    async def status(message: Message, state: FSMContext):
        await state.clear()
        actor = message.from_user.id
        shops = await platform.registry.shops(actor)
        if not shops:
            await message.answer("Нет доступных магазинов. Откройте панель через /start.")
            return
        chosen = await platform.registry.selected(actor)
        active = [row for row in shops if row["enabled"]]
        chosen_id = chosen["id"] if chosen else active[0]["id"] if len(active) == 1 else None
        blocks = []
        for row in shops:
            title = "🏪 " + row["name"]
            if row["id"] == chosen_id:
                title += " • выбран для /pause"
            if not row["enabled"]:
                blocks.append(title + "\nМагазин отключён. Автоматизация остановлена.")
                continue
            try:
                service = await platform.service_for(actor, row["id"])
                if not service:
                    continue
                paused = await service.store.setting("fulfillment_paused") == "1"
                counts = await service.store.one(
                    "SELECT (SELECT COUNT(*) FROM products WHERE archived=0) AS products,"
                    "(SELECT COUNT(*) FROM stock WHERE state='available') AS stock,"
                    "(SELECT COUNT(*) FROM listings WHERE enabled=1 AND bump_enabled=1) AS bumps"
                )
                blocks.append(
                    title + "\n"
                    f"Автовыдача: {'на паузе' if paused else 'включена'}\n"
                    f"Товаров: {counts['products']} • На складе: {counts['stock']}\n"
                    f"Лотов с автоподнятием: {counts['bumps']}\n"
                    f"Последняя проверка Playerok: {service.last_poll}"
                    + ("\nОшибка подключения: " + service.last_error if service.last_error else "")
                )
            except ValueError:
                continue  # Membership may have been revoked after the initial list.
        await answer_blocks(
            message, blocks or ["Доступ к магазину изменился. Откройте панель через /start."]
        )

    @router.message(F.text == PAUSE_BUTTON)
    @router.message(Command("pause"))
    async def pause(message: Message, state: FSMContext, command: CommandObject | None = None):
        actor = message.from_user.id
        argument = ((command.args if command else "") or "").strip().casefold()
        if argument == "отмена":
            await state.clear()
            await message.answer("Приостановка отменена.")
            return
        if argument == "подтвердить":
            pending = (await state.get_data()).get("pause_confirmation")
            await state.clear()
            if not pending or pending["expires"] <= monotonic():
                await message.answer("Подтверждение отсутствует или устарело. Отправьте /pause.")
                return
            # Bind confirmation to the original shop and recheck current access.
            current = await platform.service_for(actor, pending["shop"])
            if not current:
                raise ValueError("Магазин недоступен. Откройте панель через /start.")
            await current.store.catalog_pause(True, actor)
            await message.answer(
                f"⏸ Автовыдача магазина «{current.shop_name}» приостановлена.\n"
                "Уже начатая отправка может завершиться. Возобновите выдачу в панели."
            )
            return
        await state.clear()
        if argument:
            await message.answer("Отправьте /pause, чтобы запросить подтверждение приостановки.")
            return
        row = await selected(actor)
        current = await platform.service_for(actor, row["id"])
        if not current:
            raise ValueError("Магазин недоступен. Откройте панель через /start.")
        if await current.store.setting("fulfillment_paused") == "1":
            await message.answer(
                f"Автовыдача магазина «{current.shop_name}» уже на паузе. "
                "Возобновление доступно в панели."
            )
            return
        await state.update_data(
            pause_confirmation={"shop": row["id"], "expires": monotonic() + PAUSE_TTL}
        )
        await message.answer(
            f"Приостановить автовыдачу магазина «{current.shop_name}»?\n\n"
            "Новые выдачи будут остановлены. Уже начатая отправка может завершиться. "
            "Настройки поднятий не меняются.\n\n"
            "В течение 2 минут отправьте:\n/pause подтвердить\n\n"
            "Чтобы отменить: /pause отмена"
        )

    @router.callback_query()
    async def obsolete_button(callback: CallbackQuery):
        await callback.answer("Управление перенесено в Mini App. Откройте /start.", show_alert=True)
        if isinstance(callback.message, Message):
            with suppress(TelegramAPIError):
                await callback.message.edit_reply_markup(reply_markup=None)

    @router.message()
    async def fallback(message: Message, state: FSMContext):
        await state.clear()
        await message.answer(
            "Управление магазином доступно по кнопке «🚀 Открыть панель» "
            "рядом с полем ввода.\n"
            "Команды бота: /help, /status, /pause. Выберите команду на кнопках ниже.",
            reply_markup=command_keyboard(),
        )

    return dp
