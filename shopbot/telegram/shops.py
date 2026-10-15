import logging
import re
import secrets
import time
from contextlib import suppress

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from ..contracts import (
    BadRequestError,
    ForbiddenError,
    NetworkError,
    PlayerokError,
    RateLimitError,
    ResultUnknown,
    ServerError,
    UnauthorizedError,
)
from .context import callback_data, request_service
from .platform import ControlPlatform

log = logging.getLogger(__name__)

MANAGER_ACCESS_TEXT = (
    "Права управляющего:\n"
    "• Создавать, изменять и удалять товары, управлять складом и ссылками выдачи.\n"
    "• Просматривать сделки и запускать ручную выдачу.\n"
    "• Настраивать поднятия лотов и их бюджет.\n"
    "• Управлять автовыдачей и подключением, отключать и восстанавливать магазин.\n\n"
    "Только владелец может просматривать список участников, приглашать новых, "
    "отзывать их доступ и удалять магазин. "
    "Доступ владельца отозвать нельзя."
)


def buttons(*rows):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=label, callback_data=value) for label, value in row]
            for row in rows
        ]
    )


class ConnectShop(StatesGroup):
    email = State()
    otp = State()
    second_factor = State()
    ready = State()
    token = State()


class DeleteShop(StatesGroup):
    confirm = State()


class PrivateAccess(BaseMiddleware):
    def __init__(self, platform: ControlPlatform):
        self.platform = platform

    def can_register(self, actor: int) -> bool:
        return self.platform.settings.registration_open or actor in self.platform.settings.admin_ids

    async def allowed(self, event):
        message = event.message if isinstance(event, CallbackQuery) else event
        if not event.from_user or not message or message.chat.type != "private":
            return False
        if self.can_register(event.from_user.id):
            return True
        if not isinstance(event, CallbackQuery) and re.fullmatch(
            r"/start(?:@\w+)?\s+join_[A-Za-z0-9_-]{43}", message.text or ""
        ):
            return True
        return await self.platform.registry.has_access(event.from_user.id)

    async def __call__(self, handler, event, data):
        if not await self.allowed(event):
            if isinstance(event, CallbackQuery):
                await event.answer("Доступ закрыт", show_alert=True)
            elif (
                event.from_user
                and event.chat.type == "private"
                and await self.platform.registry.registered(event.from_user.id)
            ):
                await event.answer(
                    "Доступ к магазину закрыт. Попросите владельца прислать приглашение."
                )
            return
        message = event.message if isinstance(event, CallbackQuery) else event
        try:
            return await handler(event, data)
        except ValueError as exc:
            await message.answer(str(exc)[:1000])
        except Exception as exc:
            log.warning("Platform UI: %s", type(exc).__name__)
            await message.answer(
                f"Операция не завершена: {type(exc).__name__}. "
                "Попробуйте ещё раз; /cancel отменяет ввод."
            )


class TenantAccess(PrivateAccess):
    async def __call__(self, handler, event, data):
        if not await self.allowed(event):
            if isinstance(event, CallbackQuery):
                await event.answer("Доступ закрыт", show_alert=True)
            elif event.from_user and event.chat.type == "private":
                await event.answer(
                    "Доступ к магазину закрыт. Попросите владельца прислать приглашение."
                )
            return
        message = event.message if isinstance(event, CallbackQuery) else event
        context_token = None
        try:
            shop_id = None
            if isinstance(event, CallbackQuery):
                if not event.data or "|" not in event.data:
                    await event.answer("Откройте актуальное меню магазина", show_alert=True)
                    return
                tag, command = event.data.split("|", 1)
                if not tag.startswith("s"):
                    raise ValueError("Магазин недоступен")
                try:
                    shop_id = int(tag[1:], 36)
                except ValueError as exc:
                    raise ValueError("Магазин недоступен") from exc
                event = event.model_copy(update={"data": command})
            state = data.get("state")
            form = await state.get_data() if state else {}
            if not isinstance(event, CallbackQuery):
                shop_id = form.get("_shop_id")
            service = await self.platform.service_for(event.from_user.id, shop_id)
            if not service:
                await message.answer("Сначала подключите или выберите магазин: /shops")
                return
            if not service.active:
                raise ValueError("Магазин отключён")
            if form.get("_shop_id") not in {None, service.store.store_id}:
                await state.clear()
                form = {}
            context_token = request_service.set(service)
            return await handler(event, data)
        except ValueError as exc:
            await message.answer(str(exc)[:1000])
        except Exception as exc:
            log.warning("Shop UI: %s", type(exc).__name__)
            await message.answer(
                f"Операция не завершена: {type(exc).__name__}. "
                "Проверьте карточку сделки. /shops — магазины."
            )
        finally:
            if context_token is not None:
                request_service.reset(context_token)


def create_platform_router(bot: Bot, platform: ControlPlatform) -> Router:
    router = Router(name="platform")
    guard = PrivateAccess(platform)
    router.message.outer_middleware(guard)
    router.callback_query.outer_middleware(guard)

    async def show_shops(message: Message, owner: int):
        shops = await platform.registry.shops(owner)
        rows = []
        for shop in shops:
            owner_role = shop.get("role", "owner") == "owner"
            label = f"{'🏪' if owner_role else '👤'} {shop['name']}"
            if shop["enabled"]:
                rows.append([(label[:50], f"p:select:{shop['id']}")])
            else:
                rows.append(
                    [
                        (f"⏸ {shop['name'][:35]} • восстановить", f"p:restore:{shop['id']}"),
                    ]
                )
        if guard.can_register(owner):
            rows.append([("➕ Подключить Playerok", "p:new:live")])
        await message.answer(
            "Ваши магазины" if shops else "Подключите свой магазин Playerok.",
            reply_markup=buttons(*rows),
        )

    async def show_members(message: Message, owner: int, shop_id: int, offset: int = 0):
        await platform.registry.owned(owner, shop_id, include_disabled=True)
        members = await platform.registry.members(owner, shop_id)
        offset = max(0, min(offset, max(0, len(members) - 1)))
        rows = [[("➕ Пригласить участника", f"p:invite:{shop_id}")]]
        lines = [
            "Участники магазина",
            "Владелец — вы.",
            "",
            "Управляющие:",
        ]
        for member in members[offset : offset + 10]:
            name = member["display_name"] or str(member["user_id"])
            lines.append(f"👤 {name} • ID {member['user_id']}")
            rows.append(
                [(f"Убрать доступ: {name}"[:60], f"p:revoke:{shop_id}:{member['user_id']}")]
            )
        if not members:
            lines.append("Пока никого нет.")
        navigation = []
        if offset:
            navigation.append(("⬅️", f"p:members:{shop_id}:{max(0, offset - 10)}"))
        if offset + 10 < len(members):
            navigation.append(("➡️", f"p:members:{shop_id}:{offset + 10}"))
        if navigation:
            rows.append(navigation)
        rows.extend(
            [
                [("🚫 Отозвать неиспользованные приглашения", f"p:revokeinvites:{shop_id}")],
                [("⬅️ Магазин", f"p:select:{shop_id}")],
            ]
        )
        await message.answer("\n".join(lines), reply_markup=buttons(*rows))

    async def ask_email(message: Message):
        await message.answer(
            "Введите почту вашего аккаунта Playerok. На неё придёт код входа. "
            "После подтверждения магазин подключится автоматически.\n/cancel — отмена",
            reply_markup=buttons([("Другой способ подключения", "p:login:token")]),
        )

    async def ask_token(message: Message):
        await message.answer(
            "🔑 Подключение Playerok по токену\n\n"
            "Как получить токен на компьютере в Chrome или Edge:\n"
            "1. Откройте https://playerok.com и войдите в нужный аккаунт.\n"
            "2. Нажмите F12 или Ctrl + Shift + I, чтобы открыть инструменты разработчика.\n"
            "3. Выберите вкладку Application (Приложение). "
            "Если её не видно, откройте список дополнительных вкладок.\n"
            "4. Слева раскройте Storage (Хранилище) → Cookies "
            "и выберите https://playerok.com.\n"
            "5. Найдите строку с именем token. Выберите её и скопируйте "
            "полное содержимое поля Value (Значение).\n"
            "6. Отправьте сюда только скопированное значение одной строкой, "
            "без token=, кавычек и других cookies.\n\n"
            "Если строки token нет, убедитесь, что вошли в аккаунт, "
            "обновите страницу и проверьте снова. "
            "Либо используйте кнопку «Войти по почте».\n\n"
            "Сессия сохранится в зашифрованном виде. После обработки бот попытается "
            "удалить сообщение с токеном.\n\n/cancel — отмена",
            reply_markup=buttons([("Войти по почте", "p:login:email")]),
        )

    async def login_options(owner: int, data: dict) -> dict:
        if data.get("replace_shop"):
            row = await platform.registry.managed(owner, data["replace_shop"])
            credentials = platform.registry.credentials(row)
            return {key: credentials.get(key, "") for key in ("user_agent", "proxy")}
        if not guard.can_register(owner):
            raise ValueError("Подключение новых магазинов закрыто")
        return {"user_agent": platform.settings.user_agent, "proxy": platform.settings.proxy}

    async def pending_login(state: FSMContext, allowed: set[str]) -> dict:
        if await state.get_state() not in allowed:
            raise ValueError("Начните подключение магазина заново: /shops")
        data = await state.get_data()
        if data.get("login_expires", float("inf")) <= time.time():
            await state.clear()
            raise ValueError("Время подключения истекло. Начните заново: /shops")
        return data

    async def login_error(
        message: Message,
        exc: PlayerokError,
        code_input: bool = False,
        stage: str = "unknown",
        transport: str = "-",
    ):
        log.warning(
            "Playerok login stage=%s transport=%s: %s HTTP=%s",
            stage,
            transport,
            type(exc).__name__,
            getattr(exc, "status_code", "-"),
        )
        if isinstance(exc, RateLimitError):
            text = "Playerok ограничил частоту запросов. Подождите немного и попробуйте снова."
        elif isinstance(exc, (BadRequestError, UnauthorizedError)):
            text = (
                "Код неверный или срок его действия истёк. Проверьте код или запросите новый."
                if code_input
                else "Playerok не подтвердил вход. Проверьте почту или начните подключение заново."
            )
        elif isinstance(exc, ForbiddenError):
            text = (
                "Playerok сейчас отклонил вход. "
                "Попробуйте позже или выберите другой способ подключения."
            )
        elif isinstance(exc, (NetworkError, ResultUnknown)):
            text = "Не удалось связаться с Playerok. Попробуйте ещё раз немного позже."
        elif isinstance(exc, ServerError):
            text = (
                "Сервис входа Playerok временно вернул ошибку. "
                "Подождите немного и попробуйте снова."
            )
        else:
            text = "Не удалось завершить вход в Playerok. Попробуйте ещё раз или начните заново."
        await message.answer(text)

    async def finish_connection(message: Message, state: FSMContext, owner: int, credentials: dict):
        data = await state.get_data()
        await login_options(owner, data)
        seller, username = await platform.verify_credentials(owner_id=owner, **credentials)
        if data.get("replace_shop"):
            shop_id = data["replace_shop"]
            await platform.registry.replace_credentials(
                owner, shop_id, seller, credentials, name=username
            )
            await platform.refresh(owner, shop_id)
        else:
            await platform.registry.create(owner, username, "live", seller, credentials)
        await state.clear()
        await message.answer(f"Магазин подключён: {username}. Выберите его для управления.")
        await show_shops(message, owner)

    async def finish_email_login(message: Message, state: FSMContext, owner: int):
        data = await pending_login(state, {ConnectShop.ready.state})
        credentials = {
            "token": platform.vault.scoped(owner).decrypt(data["login_token_cipher"]),
            **await login_options(owner, data),
        }
        try:
            await finish_connection(message, state, owner, credentials)
        except PlayerokError as exc:
            await login_error(message, exc, stage="shop-check")
            await message.answer(
                "Вход подтверждён, но проверка магазина не завершилась. Попробуйте продолжить.",
                reply_markup=buttons([("Завершить подключение", "p:login:finish")]),
            )

    @router.message(CommandStart())
    @router.message(Command("shops"))
    @router.message(Command("cancel"))
    async def shops_command(message: Message, state: FSMContext):
        await state.clear()
        parts = (message.text or "").split(maxsplit=1)
        if (
            parts
            and parts[0].split("@")[0] == "/start"
            and len(parts) == 2
            and parts[1].startswith("join_")
        ):
            shop = await platform.registry.accept_invite(
                message.from_user.id, parts[1][5:], message.from_user.full_name
            )
            await message.answer(
                f"Доступ к магазину «{shop['name']}» открыт. Ваша роль: управляющий.\n\n"
                + MANAGER_ACCESS_TEXT
            )
        await show_shops(message, message.from_user.id)

    @router.message(ConnectShop.email, F.text, ~F.text.startswith("/"))
    async def email(message: Message, state: FSMContext):
        with suppress(TelegramAPIError):
            await message.delete()
        owner = message.from_user.id
        address = platform.login.validate_email(message.text)
        data = await state.get_data()
        requested = True
        transport = "bff"
        try:
            async with platform.network_slots:
                transport = (
                    await platform.login.send_code(
                        owner, address, **await login_options(owner, data)
                    )
                    or "bff"
                )
        except PlayerokError as exc:
            transport = getattr(exc, "login_transport", "bff")
            await login_error(message, exc, stage="email-send", transport=transport)
            if not isinstance(exc, (NetworkError, ServerError, ResultUnknown)):
                return
            requested = False
        await state.update_data(
            login_email=address,
            login_expires=time.time() + 600,
            login_attempts=0,
            login_transport=transport,
        )
        await state.set_state(ConnectShop.otp)
        await message.answer(
            (
                "Код отправлен на почту. "
                if requested
                else "Если письмо уже пришло, используйте его код. "
            )
            + "Введите 6 цифр из письма Playerok. "
            "Если письма нет, проверьте папку «Спам».\n/cancel — отмена",
            reply_markup=buttons(
                [("Отправить код ещё раз", "p:login:resend")],
                [("Изменить почту", "p:login:email")],
                [("Другой способ подключения", "p:login:token")],
            ),
        )

    @router.message(ConnectShop.otp, F.text, ~F.text.startswith("/"))
    @router.message(ConnectShop.second_factor, F.text, ~F.text.startswith("/"))
    async def login_code(message: Message, state: FSMContext):
        with suppress(TelegramAPIError):
            await message.delete()
        data = await pending_login(state, {ConnectShop.otp.state, ConnectShop.second_factor.state})
        owner = message.from_user.id
        code = platform.login.validate_code(message.text)
        attempts = data.get("login_attempts", 0) + 1
        await state.update_data(login_attempts=attempts)
        is_second_factor = await state.get_state() == ConnectShop.second_factor.state
        transport = data.get("login_transport", "bff")
        try:
            options = {**await login_options(owner, data), "transport": transport}
            async with platform.network_slots:
                if is_second_factor:
                    session = platform.vault.scoped(owner).decrypt(
                        data["login_second_factor_cipher"]
                    )
                    result = await platform.confirm_second_factor(owner, session, code, **options)
                else:
                    result = await platform.confirm_login(
                        owner, data["login_email"], code, **options
                    )
        except PlayerokError as exc:
            await login_error(
                message,
                exc,
                code_input=True,
                stage="second-factor" if is_second_factor else "email-confirm",
                transport=transport,
            )
            if attempts >= 5:
                await state.clear()
                await message.answer(
                    "Попытки входа закончились. Начните подключение заново: /shops"
                )
            return
        if result.second_factor_session:
            await state.update_data(
                login_second_factor_cipher=platform.vault.scoped(owner).encrypt(
                    result.second_factor_session
                ),
                login_attempts=0,
            )
            await state.set_state(ConnectShop.second_factor)
            await message.answer(
                "На аккаунте включена двухфакторная проверка. "
                "Введите 6 цифр из приложения-аутентификатора.\n/cancel — отмена",
                reply_markup=buttons([("Другой способ подключения", "p:login:token")]),
            )
            return
        if not result.token:
            raise ValueError("Playerok не подтвердил вход. Начните подключение заново: /shops")
        await state.set_data(
            {
                **{key: data[key] for key in ("replace_shop",) if key in data},
                "login_token_cipher": platform.vault.scoped(owner).encrypt(result.token),
                "login_expires": time.time() + 600,
            }
        )
        await state.set_state(ConnectShop.ready)
        await finish_email_login(message, state, owner)

    @router.message(ConnectShop.token, F.text)
    async def token(message: Message, state: FSMContext):
        try:
            value = message.text.strip()
            if not value or len(value.splitlines()) != 1:
                raise ValueError("Отправьте только значение token одной строкой, без других данных")
            credentials = {
                "token": value,
                **await login_options(message.from_user.id, await state.get_data()),
            }
            await finish_connection(message, state, message.from_user.id, credentials)
        finally:
            with suppress(TelegramAPIError):
                await message.delete()

    @router.callback_query(F.data.startswith("p:login:"))
    async def login_actions(callback: CallbackQuery, state: FSMContext):
        await callback.answer()
        action = callback.data.split(":")[-1]
        owner, message = callback.from_user.id, callback.message
        data = await pending_login(
            state,
            {
                ConnectShop.email.state,
                ConnectShop.otp.state,
                ConnectShop.second_factor.state,
                ConnectShop.ready.state,
                ConnectShop.token.state,
            },
        )
        if action in {"email", "token"}:
            await state.set_data({key: data[key] for key in ("replace_shop",) if key in data})
            await state.set_state(ConnectShop.email if action == "email" else ConnectShop.token)
            await (ask_email(message) if action == "email" else ask_token(message))
        elif action == "resend":
            data = await pending_login(state, {ConnectShop.otp.state})
            try:
                async with platform.network_slots:
                    await platform.login.send_code(
                        owner,
                        data["login_email"],
                        **await login_options(owner, data),
                        transport=data.get("login_transport", "bff"),
                    )
            except PlayerokError as exc:
                await login_error(
                    message, exc, stage="email-resend", transport=data.get("login_transport", "bff")
                )
                return
            await state.update_data(login_expires=time.time() + 600, login_attempts=0)
            await message.answer(
                "Новый код отправлен. Введите 6 цифр из последнего письма Playerok."
            )
        elif action == "finish":
            await finish_email_login(message, state, owner)

    @router.callback_query(F.data.startswith("p:"))
    async def actions(callback: CallbackQuery, state: FSMContext):
        await callback.answer()
        parts = callback.data.split(":")
        actor, message = callback.from_user.id, callback.message
        previous_state = await state.get_state()
        previous_data = await state.get_data()
        await state.clear()
        if parts[1] == "shops":
            await show_shops(message, actor)
        elif parts[1] == "new":
            if not guard.can_register(actor):
                raise ValueError("Подключение новых магазинов закрыто")
            if len(parts) != 3 or parts[2] != "live":
                await show_shops(message, actor)
                return
            await state.set_state(ConnectShop.email)
            await ask_email(message)
        elif parts[1] == "select":
            shop_id = int(parts[2])
            await platform.registry.select(actor, shop_id)
            service = await platform.service_for(actor, shop_id)
            token = request_service.set(service)
            try:
                rows = [[("📊 Открыть панель", callback_data("home"))]]
                if service.owner_id == actor:
                    rows.append([("👥 Участники", f"p:members:{shop_id}")])
                rows.extend(
                    [
                        [("🔄 Обновить сессию Playerok", f"p:credentials:{shop_id}")],
                        [("⏸ Отключить магазин", f"p:disable:{shop_id}")],
                    ]
                )
                if service.owner_id == actor:
                    rows.append([("🗑 Удалить магазин", f"p:delete:{shop_id}")])
                rows.append([("⬅️ Магазины", "p:shops")])
                await message.answer(
                    f"🏪 Выбран магазин: {service.shop_name}",
                    reply_markup=buttons(*rows),
                )
            finally:
                request_service.reset(token)
        elif parts[1] == "members":
            await show_members(
                message, actor, int(parts[2]), int(parts[3]) if len(parts) > 3 else 0
            )
        elif parts[1] == "invite":
            token = await platform.registry.invite(actor, int(parts[2]))
            me = await bot.get_me()
            if not me.username:
                raise ValueError("У Telegram-бота не задано имя пользователя")
            await message.answer(
                "Отправьте эту ссылку человеку, которому хотите дать доступ:\n"
                f"https://t.me/{me.username}?start=join_{token}\n\n"
                "Ссылка действует 24 часа и работает один раз. "
                "Доступ получит первый пользователь, который перейдёт по ней "
                "и нажмёт «Запустить».\n\n" + MANAGER_ACCESS_TEXT,
                reply_markup=buttons([("⬅️ Участники", f"p:members:{parts[2]}")]),
            )
        elif parts[1] == "revoke":
            await platform.registry.revoke_member(actor, int(parts[2]), int(parts[3]))
            await message.answer("Доступ участника отозван.")
            await show_members(message, actor, int(parts[2]))
        elif parts[1] == "revokeinvites":
            await platform.registry.revoke_invites(actor, int(parts[2]))
            await message.answer("Неиспользованные приглашения отозваны.")
            await show_members(message, actor, int(parts[2]))
        elif parts[1] == "credentials":
            row = await platform.registry.managed(actor, int(parts[2]))
            await state.set_state(ConnectShop.email)
            await state.update_data(replace_shop=row["id"])
            await message.answer("Войдите в тот же аккаунт Playerok, чтобы обновить подключение.")
            await ask_email(message)
        elif parts[1] == "disable":
            row = await platform.registry.managed(actor, int(parts[2]))
            await message.answer(
                f"Отключить магазин «{row['name']}»? Выдача и поднятия остановятся. "
                "Данные сохранятся, объявления Playerok останутся.",
                reply_markup=buttons(
                    [("Отключить", f"p:disableyes:{row['id']}")], [("Отмена", "p:shops")]
                ),
            )
        elif parts[1] == "disableyes":
            await platform.disable(actor, int(parts[2]))
            await show_shops(message, actor)
        elif parts[1] == "delete":
            row = await platform.registry.owned(actor, int(parts[2]), include_disabled=True)
            confirmation = secrets.token_urlsafe(8)
            await state.set_state(DeleteShop.confirm)
            await state.update_data(delete_shop_id=row["id"], delete_confirmation=confirmation)
            await message.answer(
                f"Удалить магазин «{row['name']}» из бота?\n\n"
                "Подключение Playerok, товары, весь склад, история сделок и настройки "
                "этого магазина будут удалены без возможности восстановления в боте. "
                "Выдача и поднятия остановятся.\n\n"
                "Объявления и сделки на самом Playerok останутся.",
                reply_markup=buttons(
                    [("🗑 Удалить безвозвратно", f"p:deleteyes:{row['id']}:{confirmation}")],
                    [("Отмена", "p:shops")],
                ),
            )
        elif parts[1] == "deleteyes":
            if (
                len(parts) != 4
                or previous_state != DeleteShop.confirm.state
                or previous_data.get("delete_shop_id") != int(parts[2])
                or previous_data.get("delete_confirmation") != parts[3]
            ):
                raise ValueError("Подтверждение удаления устарело. Откройте магазины: /shops")
            await platform.delete(actor, int(parts[2]))
            await message.answer("Магазин и его данные удалены из бота.")
            await show_shops(message, actor)
        elif parts[1] == "restore":
            await platform.registry.restore(actor, int(parts[2]))
            await show_shops(message, actor)
        else:
            await show_shops(message, actor)

    return router
