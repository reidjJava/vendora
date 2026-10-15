import io
import logging
import secrets
from contextlib import suppress

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage, SimpleEventIsolation
from aiogram.types import (
    BotCommand,
    BotCommandScopeAllPrivateChats,
    CallbackQuery,
    MenuButtonCommands,
    MenuButtonWebApp,
    Message,
    WebAppInfo,
)

from ..config import Settings
from ..contracts import ShopControl, cents
from ..delivery import (
    KINDS,
    parse_schema_form,
    schema_description,
    validate_delivery_payload,
    validate_payload,
)
from .context import request_service
from .lifecycle import RequestTasks
from .platform import ControlPlatform
from .prompts import delivery_text_prompt, schema_prompt
from .shops import TenantAccess, create_platform_router
from .ui import STATE_NAMES, answer_blocks, keyboard

log = logging.getLogger(__name__)


async def configure_bot_menu(bot: Bot, miniapp_url: str = ""):
    await bot.set_my_commands(
        [BotCommand(command="start", description="Запустить бота")],
        scope=BotCommandScopeAllPrivateChats(),
    )
    button = (
        MenuButtonWebApp(text="Панель", web_app=WebAppInfo(url=miniapp_url))
        if miniapp_url
        else MenuButtonCommands()
    )
    await bot.set_chat_menu_button(menu_button=button)


class Form(StatesGroup):
    name = State()
    kind = State()
    value = State()
    schema_format = State()


class ClearStock(StatesGroup):
    confirm = State()


class AdminOnly(BaseMiddleware):
    def __init__(self, admins: tuple[int, ...], service: ShopControl):
        self.admins, self.service = (admins, service)

    async def __call__(self, handler, event, data):
        message = event.message if isinstance(event, CallbackQuery) else event
        if (
            not event.from_user
            or event.from_user.id not in self.admins
            or (not message)
            or (message.chat.type != "private")
        ):
            if isinstance(event, CallbackQuery):
                await event.answer("Доступ закрыт", show_alert=True)
            return
        token = request_service.set(self.service)
        try:
            return await handler(event, data)
        except ValueError as exc:
            await message.answer(str(exc)[:1000])
        except Exception as exc:
            log.warning("Telegram handler: %s", type(exc).__name__)
            await message.answer(
                f"Операция не завершена: {type(exc).__name__}. "
                "Проверьте статус в карточке. /cancel отменяет ввод."
            )
        finally:
            request_service.reset(token)


def create_dispatcher(
    bot: Bot, service: ShopControl | ControlPlatform, settings: Settings
) -> Dispatcher:
    router = Router()
    guard = (
        TenantAccess(service)
        if hasattr(service, "registry")
        else AdminOnly(settings.admin_ids, service)
    )
    router.message.outer_middleware(guard)
    router.callback_query.outer_middleware(guard)
    dp = Dispatcher(storage=MemoryStorage(), events_isolation=SimpleEventIsolation())
    requests = RequestTasks()
    dp.update.outer_middleware(requests)
    dp.shutdown.register(requests.close)
    if hasattr(service, "registry"):
        dp.include_router(create_platform_router(bot, service))
    dp.include_router(router)

    async def home(message: Message):
        service = request_service.get()
        store = service.store
        paused = await store.setting("fulfillment_paused") == "1"
        mode = "🏪 Playerok LIVE"
        title = f"Playerok • {getattr(service, 'shop_name', 'управление магазином')}"
        await message.answer(
            f"{title}\n{mode}\n"
            f"Автовыдача: {('пауза' if paused else 'включена')}\n"
            f"Товаров: {len(await store.products())}\n"
            f"Последняя проверка: {service.last_poll}\n"
            f"{('Ошибка подключения: ' + service.last_error if service.last_error else '')}",
            reply_markup=keyboard(
                [("📦 Товары", "products:0"), ("➕ Новый товар", "new")],
                [("🛒 Сделки", "orders:0"), ("⬆️ Бюджет поднятий", "budget")],
                [("▶️ Возобновить выдачу" if paused else "⏸ Пауза выдачи", "pause")],
                [("🔄 Проверить подключение", "health"), ("❔ Помощь", "help")],
                *(
                    [[("⬅️ Назад к магазину", f"p:select:{store.store_id}")]]
                    if store.store_id
                    else []
                ),
            ),
        )

    async def show_product(message: Message, product_id: int):
        service = request_service.get()
        store = service.store
        product = await store.product(product_id)
        kind = KINDS[product["kind"]]
        stock = (
            str(await store.stock_count(product_id))
            if kind.unique_stock
            else "ссылка настроена"
            if product["link_cipher"]
            else "ссылка не задана"
        )
        rows = [
            [
                (
                    "📥 Загрузить склад" if kind.unique_stock else "🔗 Ссылка скачивания",
                    f"edit:{product_id}:stock" if kind.unique_stock else f"edit:{product_id}:link",
                )
            ]
        ]
        if kind.unique_stock:
            rows.append([("🗃 Единицы склада", f"stock:{product_id}:0")])
        rows.extend(
            [
                [("🔌 Привязать лот Playerok", f"edit:{product_id}:bind")],
                [("💬 Текст выдачи", f"edit:{product_id}:template")],
                [
                    ("⚙️ Поля выдачи", f"edit:{product_id}:schema"),
                    ("👁 Пример выдачи", f"preview:{product_id}"),
                ],
                [
                    ("✏️ Название", f"edit:{product_id}:name"),
                    ("⚠️ Порог остатка", f"edit:{product_id}:low_stock"),
                ],
                [
                    (
                        "⏸ Приостановить" if product["enabled"] else "▶️ Включить",
                        f"toggle:{product_id}",
                    )
                ],
            ]
        )
        for listing in await store.listings(product_id):
            rows.append([(f"⬆️ {listing['name'][:35]}", f"lot:{listing['id']}")])
        rows.extend(
            [[("🗑 Удалить из бота", f"archive:{product_id}")], [("⬅️ Товары", "products:0")]]
        )
        blocks = [
            f"📦 #{product_id} • {product['name']}\nТип: {kind.label}\n"
            f"Автовыдача: {('включена' if product['enabled'] else 'пауза')}\n"
            f"Склад: {stock}\n\n"
            f"Формат данных: {schema_description(product)}"
        ]
        if kind.unique_stock:
            first = await store.one(
                "SELECT id,cipher FROM stock WHERE product_id=? AND state='available' "
                "ORDER BY id LIMIT 1",
                (product_id,),
            )
            if first:
                blocks.append(
                    f"Первая доступная единица #{first['id']}:\n"
                    + store.vault.decrypt(first["cipher"])
                )
        elif product["link_cipher"]:
            blocks.append("Ссылка и данные выдачи:\n" + store.vault.decrypt(product["link_cipher"]))
        await answer_blocks(message, blocks, keyboard(*rows))

    async def show_lot(message: Message, listing_id: int):
        service = request_service.get()
        store = service.store
        listing = await store.listing(listing_id)
        uncertain = await store.one(
            "SELECT id FROM promotions WHERE listing_id=? AND state='uncertain'", (listing_id,)
        )
        rows = [
            [
                ("⏱ Интервал поднятия", f"lotedit:{listing_id}:interval"),
                ("💰 Лимит операции", f"lotedit:{listing_id}:cost"),
            ],
            [("⬆️ Поднять сейчас", f"bumpconfirm:{listing_id}")],
            [
                (
                    "🔌 Отключить привязку" if listing["enabled"] else "🔌 Включить привязку",
                    f"lotenable:{listing_id}",
                )
            ],
            [("⛔ Снять с продажи на Playerok", f"stopconfirm:{listing_id}")],
        ]
        if uncertain:
            rows.append([("🔎 Проверил историю списаний", f"review:{listing_id}")])
        rows.append([("⬅️ Товар", f"product:{listing['product_id']}")])
        bump_interval = f"{listing['bump_minutes']} мин" if listing["bump_enabled"] else "выкл"
        await message.answer(
            f"Лот: {listing['name']}\nID: {listing['item_id']}\n"
            f"Привязка: {('включена' if listing['enabled'] else 'отключена')}\n"
            f"Автоподнятие: {bump_interval}\n"
            f"Лимит операции: {listing['bump_max_cost'] / 100:g} ₽\n"
            f"Результат: {listing['last_bump_result']}\n"
            f"{('⚠️ Повторы поднятия заблокированы до проверки.' if uncertain else '')}",
            reply_markup=keyboard(*rows),
        )

    async def show_order(message: Message, deal_id: str):
        service = request_service.get()
        store = service.store
        order = await store.order(deal_id)
        if not order:
            raise ValueError("Сделка не найдена")
        rows = [[("🔎 Проверить / продолжить", f"check:{deal_id}")]]
        if order["delivery_cipher"] and order["state"] in {"uncertain", "held"}:
            rows.append([("↻ Ручной повтор той же выдачи", f"retryconfirm:{deal_id}")])
        rows.append([("⬅️ Сделки", "orders:0")])
        await message.answer(
            f"Сделка: {deal_id}\nПокупатель: {order['buyer']}\n"
            f"Сумма: {order['amount']:g} ₽\nЛот: {order['item_id']}\n"
            f"Playerok: {order['market_status']}\n"
            f"Выдача: {STATE_NAMES.get(order['state'], order['state'])}\n"
            f"Резерв склада: {order['stock_id'] or '—'}\n{order['reason']}",
            reply_markup=keyboard(*rows),
        )

    async def ask_value(
        message: Message, state: FSMContext, action: str, reference: int, prompt: str
    ):
        service = request_service.get()
        store = service.store
        await state.clear()
        await state.set_state(Form.value)
        await state.update_data(action=action, reference=reference, _shop_id=store.store_id)
        await message.answer(prompt + "\n\n/cancel — отменить")

    formats = {
        "pipe": "|",
        "colon": ":",
        "semicolon": ";",
        "comma": ",",
        "tab": "tab",
        "json": "json",
    }

    async def ask_schema_format(message: Message, ref: int, fields: list[str]):
        await message.answer(
            "Поля: " + ", ".join(fields) + "\n\n"
            "Выберите формат данных для загрузки: нажмите на символ, который стоит "
            "между значениями в вашем файле. Например, для login:password "
            "подойдёт «Двоеточие :». Для одного поля выбирайте символ, "
            "которого нет в ваших данных. "
            "Если каждая строка — объект JSON, нажмите JSON.",
            reply_markup=keyboard(
                [("Черта |", "schemaformat:pipe"), ("Двоеточие :", "schemaformat:colon")],
                [
                    ("Точка с запятой ;", "schemaformat:semicolon"),
                    ("Запятая ,", "schemaformat:comma"),
                ],
                [("Табуляция", "schemaformat:tab"), ("JSON", "schemaformat:json")],
                [("Отмена", f"product:{ref}")],
            ),
        )

    async def save_schema_format(message: Message, state: FSMContext, mode: str, actor: int):
        if await state.get_state() != Form.schema_format.state:
            raise ValueError("Эта настройка уже закрыта. Откройте «Поля выдачи» заново")
        data = await state.get_data()
        store = request_service.get().store
        ref = data["reference"]
        schema = parse_schema_form(",".join(data["schema_fields"]) + "\n" + mode)
        await store.configure_delivery_schema(ref, schema, actor)
        await state.clear()
        await message.answer(
            "Поля выдачи сохранены. Теперь настройте текст выдачи и загрузите данные."
        )
        await show_product(message, ref)

    @router.callback_query(F.data.startswith("schemaformat:"))
    async def choose_schema_format(callback: CallbackQuery, state: FSMContext):
        await callback.answer()
        mode = formats.get(callback.data.split(":", 1)[1])
        if mode is None:
            raise ValueError("Выберите формат одной из кнопок")
        await save_schema_format(callback.message, state, mode, callback.from_user.id)

    @router.message(Form.schema_format, F.text, ~F.text.startswith("/"))
    async def type_schema_format(message: Message, state: FSMContext):
        mode = message.text.strip().lower()
        if mode not in formats.values():
            raise ValueError(
                "Выберите формат кнопкой либо отправьте |, :, ;, запятую, tab или json"
            )
        await save_schema_format(message, state, mode, message.from_user.id)

    @router.message(CommandStart())
    @router.message(Command("menu", "status"))
    async def start(message: Message, state: FSMContext):
        await state.clear()
        await home(message)

    @router.message(Command("cancel"))
    async def cancel(message: Message, state: FSMContext):
        await state.clear()
        await message.answer("Ввод отменён.")
        await home(message)

    async def help_message(message: Message):
        await message.answer(
            "1. Создайте товар через «Новый товар».\n"
            "2. Привяжите существующий лот по ссылке Playerok.\n"
            "3. Для аккаунтов загрузите склад: одна строка = один аккаунт. "
            "Например, email:пароль:пароль_почты. Для программы задайте HTTPS-ссылку.\n"
            "4. В «Текст выдачи» добавьте сообщение покупателю, данные товара и инструкцию.\n"
            "5. В карточке лота задайте интервал автоподнятия. "
            "Платные тарифы требуют лимит операции и общий дневной бюджет.\n\n"
            "Выдача происходит в чате сделки Playerok после статуса PAID. "
            "Удаление товара из бота сохраняет историю и отключает автоматизацию; "
            "снятие объявления на Playerok — отдельная кнопка.\n"
            "При споре или неизвестном результате отправки проверьте сделку вручную.\n\n"
            "/menu • /status • /cancel • /help"
        )

    @router.message(Command("help"))
    async def help_command(message: Message):
        await help_message(message)

    @router.message(Form.name, F.text)
    async def new_name(message: Message, state: FSMContext):
        name = message.text.strip()
        if not 1 <= len(name) <= 100:
            raise ValueError("Название: 1–100 символов")
        await state.update_data(name=name)
        await state.set_state(Form.kind)
        await message.answer(
            "Как выдавать товар?",
            reply_markup=keyboard(
                *[[(kind.label, f"kind:{kind.code}")] for kind in KINDS.values()]
            ),
        )

    @router.callback_query(F.data.startswith("kind:"))
    async def new_kind(callback: CallbackQuery, state: FSMContext):
        service = request_service.get()
        store = service.store
        await callback.answer()
        if await state.get_state() != Form.kind.state:
            raise ValueError("Создание товара уже завершено; нажмите «Новый товар»")
        data = await state.get_data()
        product_id = await store.create_product(
            data["name"], callback.data.split(":")[1], callback.from_user.id
        )
        await state.clear()
        await show_product(callback.message, product_id)

    @router.message(Form.value, F.text | F.document)
    async def input_value(message: Message, state: FSMContext):
        service = request_service.get()
        store = service.store
        data = await state.get_data()
        action, ref = (data["action"], data["reference"])
        sensitive = action in {"stock", "link"}
        if message.document:
            if action != "stock":
                raise ValueError("Здесь ожидается текст; файлы поддерживаются только для склада")
            if not message.document.file_size or message.document.file_size > 1000000:
                raise ValueError("Нужен UTF-8 TXT-файл размером не более 1 МБ")
            buffer = io.BytesIO()
            await bot.download(message.document, destination=buffer)
            try:
                value = buffer.getvalue().decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise ValueError("Сохраните файл в кодировке UTF-8") from exc
        else:
            value = message.text.strip()
        actor = message.from_user.id
        try:
            if action == "stock":
                values = [line.strip() for line in value.splitlines() if line.strip()]
                imported = await store.import_stock(ref, values, actor)
                loaded = imported["added"] + imported["restored"]
                result = (
                    f"Загружено: {loaded}. Новых: {imported['added']}. "
                    f"Восстановлено удалённых единиц: {imported['restored']}.\n"
                    f"Дубликатов пропущено: {imported['duplicates']}."
                )
                if imported["duplicates"]:
                    result += (
                        f"\nУже в этом товаре: {imported['already_available']}. "
                        f"В других товарах: {imported['other_product']}. "
                        f"Выдавались, в резерве или связаны со сделками: {imported['unavailable']}."
                    )
            elif action == "link":
                product = await store.product(ref)
                if value == "-":
                    await store.change_product(ref, "link_cipher", None, actor)
                    result = "Ссылка очищена. Подготовленные выдачи сохранены."
                else:
                    link = validate_payload(value)
                    validate_delivery_payload(product, link)
                    await store.change_product(ref, "link_cipher", store.vault.encrypt(link), actor)
                    result = "Данные сохранены. Подготовленные выдачи сохраняют прежние данные."
            elif action == "bind":
                lot = await service.bind(ref, value, actor)
                result = f"Лот подключён: {lot.name}. Покупки до привязки требуют ручной проверки."
            elif action in {"template", "instructions"}:
                await store.save_delivery_text(ref, value, actor)
                result = "Текст выдачи сохранён."
            elif action == "schema":
                if value != "-" and len(value.splitlines()) == 1:
                    schema = parse_schema_form(value + "\n|")
                    await state.update_data(schema_fields=schema["fields"])
                    await state.set_state(Form.schema_format)
                    await ask_schema_format(message, ref, schema["fields"])
                    return
                await store.configure_delivery_schema(ref, parse_schema_form(value), actor)
                result = (
                    "Поля выдачи сохранены. Настройте текст выдачи "
                    "и загрузите данные в этом формате."
                )
            elif action == "name":
                if not 1 <= len(value) <= 100:
                    raise ValueError("Название: 1–100 символов")
                await store.change_product(ref, "name", value, actor)
                result = "Сохранено."
            elif action == "low_stock":
                if not value.isdigit() or not 0 <= int(value) <= 1000:
                    raise ValueError("Порог: целое число 0–1000")
                await store.change_product(ref, "low_stock", int(value), actor)
                result = "Порог уведомления сохранён."
            elif action == "interval":
                if not value.isdigit():
                    raise ValueError("Введите количество минут целым числом")
                await store.change_listing(ref, bump_minutes=int(value), actor=actor)
                result = "Расписание сохранено."
            elif action == "cost":
                await store.set_bump_cost(ref, cents(value.replace(",", ".")), actor)
                result = "Лимит операции сохранён; платные операции также требуют дневной бюджет."
            elif action == "budget":
                budget = cents(value.replace(",", "."))
                if budget > 1000000:
                    raise ValueError("Бюджет: 0–10000 ₽")
                await store.setting("daily_bump_budget", str(budget))
                await store.audit(actor, "budget.configure", str(budget))
                result = "Дневной бюджет сохранён (сутки UTC)."
            else:
                raise ValueError("Неизвестная операция")
        finally:
            if sensitive:
                with suppress(TelegramAPIError):
                    await message.delete()
        await state.clear()
        await message.answer(result)
        if action in {"interval", "cost"}:
            await show_lot(message, ref)
        elif action == "budget":
            await home(message)
        else:
            await show_product(message, ref)

    @router.callback_query()
    async def actions(callback: CallbackQuery, state: FSMContext):
        service = request_service.get()
        store = service.store
        await callback.answer()
        message, actor = (callback.message, callback.from_user.id)
        parts = callback.data.split(":")
        action = parts[0]
        previous_state = await state.get_state()
        previous_data = await state.get_data()
        await state.clear()
        if action == "home":
            await home(message)
        elif action == "help":
            await help_message(message)
        elif action == "new":
            await state.set_state(Form.name)
            await state.update_data(_shop_id=store.store_id)
            await message.answer("Введите название нового товара. /cancel — отменить")
        elif action == "products":
            offset = max(0, int(parts[1]))
            products = await store.products()
            rows = [
                [
                    (
                        f"{('🟢' if p['enabled'] else '⏸')} #{p['id']} {p['name'][:40]}",
                        f"product:{p['id']}",
                    )
                ]
                for p in products[offset : offset + 10]
            ]
            pages = []
            if offset:
                pages.append(("⬅️", f"products:{max(0, offset - 10)}"))
            if len(products) > offset + 10:
                pages.append(("➡️", f"products:{offset + 10}"))
            if pages:
                rows.append(pages)
            rows.extend([[("➕ Новый товар", "new")], [("⬅️ Меню", "home")]])
            await message.answer(
                "Товары магазина" if products else "Пока нет товаров", reply_markup=keyboard(*rows)
            )
        elif action == "product":
            await show_product(message, int(parts[1]))
        elif action == "preview":
            preview = await store.delivery_preview(int(parts[1]))
            heading = (
                "Пример с реальными данными товара:"
                if preview["real"]
                else "Доступных данных товара нет. Пример с вымышленными данными:"
            )
            await answer_blocks(message, [heading, preview["text"]], None)
        elif action == "toggle":
            product = await store.product(int(parts[1]))
            await store.change_product(product["id"], "enabled", int(not product["enabled"]), actor)
            await show_product(message, product["id"])
        elif action == "edit":
            ref, field = (int(parts[1]), parts[2])
            if field == "instructions":
                field = "template"  # Old inline buttons open the unified editor too.
            product = await store.product(ref)
            prompts = {
                "stock": (
                    "Отправьте данные: одна строка = один товар. "
                    "Можно TXT-файлом UTF-8 до 1 МБ, максимум 1000 строк. "
                    "Сообщение с данными будет удалено.\nФормат: " + schema_description(product)
                ),
                "link": (
                    "Отправьте данные для повторной выдачи. "
                    "Если поля настроены, первое значение должно быть HTTPS-ссылкой. "
                    "Без полей: первая строка — HTTPS-ссылка, ниже любые сведения. "
                    "«-» очищает ссылку. Сообщение будет удалено.\nФормат: "
                    + schema_description(product)
                ),
                "bind": ("Отправьте ссылку на свой лот Playerok или его UUID."),
                "template": delivery_text_prompt(product),
                "schema": schema_prompt(product),
                "name": "Введите новое название (до 100 символов).",
                "low_stock": "Когда предупреждать о низком остатке? Целое число 0–1000.",
            }
            await ask_value(message, state, field, ref, prompts[field])
        elif action == "archive":
            product = await store.product(int(parts[1]))
            await message.answer(
                f"Удалить «{product['name']}» из бота? Выдача и поднятие отключатся. "
                "Свободные аккаунты и ключи, а также ссылка скачивания будут удалены. "
                "История сделок и связанные с ними резервы сохранятся. "
                "Объявления на Playerok останутся.",
                reply_markup=keyboard(
                    [("Удалить", f"archiveyes:{product['id']}")],
                    [("Отмена", f"product:{product['id']}")],
                ),
            )
        elif action == "archiveyes":
            deleted = await store.archive_product(int(parts[1]), actor)
            await message.answer(
                f"Товар удалён. Удалено свободных единиц склада: {deleted}. "
                "Ссылка скачивания очищена. История сделок сохранена."
            )
            await home(message)
        elif action == "stock":
            ref, offset = (int(parts[1]), max(0, int(parts[2])))
            product = await store.product(ref)
            stock = await store.all(
                "SELECT id,cipher FROM stock WHERE product_id=? AND state='available' "
                "ORDER BY id LIMIT 11 OFFSET ?",
                (ref, offset),
            )
            rows = [
                [(f"Удалить единицу #{s['id']}", f"stockremove:{ref}:{s['id']}")]
                for s in stock[:10]
            ]
            pages = []
            if offset:
                pages.append(("⬅️", f"stock:{ref}:{max(0, offset - 10)}"))
            if len(stock) > 10:
                pages.append(("➡️", f"stock:{ref}:{offset + 10}"))
            if pages:
                rows.append(pages)
            if KINDS[product["kind"]].unique_stock:
                rows.append([("🧹 Очистить склад", f"stockclear:{ref}")])
            rows.append([("⬅️ Товар", f"product:{ref}")])
            blocks = [f"Свободные единицы склада\nВсего: {await store.stock_count(ref)}"]
            blocks.extend(
                f"📦 #{unit['id']}\n" + store.vault.decrypt(unit["cipher"]) for unit in stock[:10]
            )
            if not stock:
                blocks.append("Свободных единиц нет.")
            await answer_blocks(message, blocks, keyboard(*rows))
        elif action == "stockclear":
            ref = int(parts[1])
            product = await store.product(ref)
            if not KINDS[product["kind"]].unique_stock:
                raise ValueError("Для программы очистите ссылку в карточке товара")
            nonce = secrets.token_urlsafe(8)
            await state.set_state(ClearStock.confirm)
            await state.update_data(
                _shop_id=store.store_id, clear_stock_product=ref, clear_stock_nonce=nonce
            )
            await message.answer(
                f"Очистить склад товара «{product['name']}»?\n\n"
                "Неиспользованные аккаунты и ключи будут удалены из базы, "
                "включая ранее убранные из списка склада. Их можно будет загрузить заново.\n"
                "Зарезервированные и проданные единицы, история сделок, "
                "сам товар и его настройки сохранятся.",
                reply_markup=keyboard(
                    [("🧹 Очистить склад", f"stockclearyes:{ref}:{nonce}")],
                    [("Отмена", f"stock:{ref}:0")],
                ),
            )
        elif action == "stockclearyes":
            if (
                len(parts) != 3
                or previous_state != ClearStock.confirm.state
                or previous_data.get("_shop_id") != store.store_id
                or previous_data.get("clear_stock_product") != int(parts[1])
                or previous_data.get("clear_stock_nonce") != parts[2]
            ):
                raise ValueError("Подтверждение очистки устарело. Откройте склад заново.")
            deleted = await store.clear_stock(int(parts[1]), actor)
            await message.answer(f"🧹 Склад очищен. Удалено неиспользованных единиц: {deleted}.")
            await show_product(message, int(parts[1]))
        elif action == "stockremove":
            await message.answer(
                f"Удалить свободную единицу #{parts[2]}? "
                "Вернуть её можно повторным импортом, если она не использовалась в сделке.",
                reply_markup=keyboard(
                    [("Удалить", f"stockyes:{parts[1]}:{parts[2]}")],
                    [("Отмена", f"stock:{parts[1]}:0")],
                ),
            )
        elif action == "stockyes":
            await store.remove_stock(int(parts[1]), int(parts[2]), actor)
            await show_product(message, int(parts[1]))
        elif action == "lot":
            await show_lot(message, int(parts[1]))
        elif action == "lotedit":
            ref, field = (int(parts[1]), parts[2])
            await store.listing(ref)
            prompt = (
                "Интервал в минутах: 30–10080. 0 отключает расписание."
                if field == "interval"
                else "Максимальная стоимость одного поднятия в ₽: 0–1000. "
                "0 разрешает только бесплатные тарифы. Для платных задайте дневной бюджет."
            )
            await ask_value(message, state, field, ref, prompt)
        elif action == "lotenable":
            listing = await store.listing(int(parts[1]))
            await store.change_listing(listing["id"], enabled=not listing["enabled"], actor=actor)
            await show_lot(message, listing["id"])
        elif action == "bumpconfirm":
            listing = await store.listing(int(parts[1]))
            await message.answer(
                f"Поднять «{listing['name']}» сейчас? "
                f"Стоимость до {listing['bump_max_cost'] / 100:g} ₽, "
                "в пределах дневного бюджета.",
                reply_markup=keyboard(
                    [("Поднять", f"bumpyes:{listing['id']}")], [("Отмена", f"lot:{listing['id']}")]
                ),
            )
        elif action == "bumpyes":
            await message.answer(await service.bump(int(parts[1]), manual=True))
            await show_lot(message, int(parts[1]))
        elif action == "stopconfirm":
            listing = await store.listing(int(parts[1]))
            await message.answer(
                f"Снять «{listing['name']}» с продажи на Playerok? Привязка и поднятие отключатся.",
                reply_markup=keyboard(
                    [("Снять с продажи", f"stopyes:{listing['id']}")],
                    [("Отмена", f"lot:{listing['id']}")],
                ),
            )
        elif action == "stopyes":
            listing = await store.listing(int(parts[1]))
            await service.discontinue(listing["id"], actor)
            await message.answer("Лот снят с продажи, автоматизация отключена.")
            await show_lot(message, listing["id"])
        elif action == "review":
            await store.listing(int(parts[1]))
            await message.answer(
                "После проверки истории операций Playerok: поднятие было списано? "
                "Ответ снимет блокировку повторов.",
                reply_markup=keyboard(
                    [("Да, операция прошла", f"reviewyes:{parts[1]}:1")],
                    [("Нет, списания не было", f"reviewyes:{parts[1]}:0")],
                    [("Отмена", f"lot:{parts[1]}")],
                ),
            )
        elif action == "reviewyes":
            await store.review_promotions(int(parts[1]), bool(int(parts[2])), actor)
            await show_lot(message, int(parts[1]))
        elif action == "budget":
            current = int(await store.setting("daily_bump_budget") or "0") / 100
            await ask_value(
                message,
                state,
                "budget",
                0,
                f"Текущий бюджет: {current:g} ₽/сутки UTC.\n"
                "Введите новый бюджет (0–10000 ₽). 0 запрещает платные поднятия. "
                "Настройка разрешает автоматические списания с баланса Playerok "
                "в пределах лимитов.",
            )
        elif action == "pause":
            await store.setting(
                "fulfillment_paused",
                "0" if await store.setting("fulfillment_paused") == "1" else "1",
            )
            await store.audit(actor, "fulfillment.pause_toggle", "global")
            await home(message)
        elif action == "health":
            try:
                name = await service.check_connection()
                await message.answer(
                    f"Авторизация и чтение сделок проверены: {name}. "
                    f"Режим: {getattr(service, 'mode', settings.mode)}."
                )
            except Exception as exc:
                await message.answer(
                    f"Подключение не удалось: {type(exc).__name__}. "
                    "Проверьте токен, User-Agent и сеть в настройках магазина."
                )
            await home(message)
        elif action == "orders":
            offset = max(0, int(parts[1]))
            orders = await store.all(
                "SELECT * FROM orders ORDER BY updated_at DESC LIMIT 11 OFFSET ?", (offset,)
            )
            rows = [
                [
                    (
                        f"{STATE_NAMES.get(o['state'], o['state'])} • "
                        f"{o['buyer'][:15]} • {o['id'][:8]}",
                        f"order:{o['id']}",
                    )
                ]
                for o in orders[:10]
            ]
            pages = []
            if offset:
                pages.append(("⬅️", f"orders:{max(0, offset - 10)}"))
            if len(orders) > 10:
                pages.append(("➡️", f"orders:{offset + 10}"))
            if pages:
                rows.append(pages)
            rows.append([("⬅️ Меню", "home")])
            await message.answer(
                "Последние сделки" if orders else "Покупок пока нет", reply_markup=keyboard(*rows)
            )
        elif action == "order":
            await show_order(message, parts[1])
        elif action == "check":
            await service.process(parts[1])
            await show_order(message, parts[1])
        elif action == "retryconfirm":
            order = await store.order(parts[1])
            if not order or not order["delivery_cipher"]:
                raise ValueError("У сделки нет сохранённой выдачи")
            await message.answer(
                "Проверьте чат Playerok вручную. Если выдачи там нет, "
                "бот повторно отправит те же данные. Новая единица склада не расходуется. "
                "Повтор возможен только для оплаченной сделки.",
                reply_markup=keyboard(
                    [("Проверил: повторить выдачу", f"retryyes:{parts[1]}")],
                    [("Отмена", f"order:{parts[1]}")],
                ),
            )
        elif action == "retryyes":
            await service.process(parts[1], manual_retry=True, actor=actor)
            await show_order(message, parts[1])
        else:
            await home(message)

    @router.message()
    async def fallback(message: Message):
        await message.answer("Используйте кнопки меню. /menu — меню, /cancel — отмена ввода.")

    return dp
