"""Actor-bound, expiring Playerok login flows. No SDK or Telegram bot imports."""

import asyncio
import secrets
import time
from dataclasses import dataclass, field

from aiohttp import web

from ..contracts import (
    NetworkError,
    PlayerokError,
    ResultUnknown,
    ServerError,
    validate_code,
    validate_email,
)
from .http import ACTOR, ApiError, body, positive, string


@dataclass
class Login:
    actor: int
    replace: int | None
    id: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    stage: str = "email"
    email: str = ""
    cipher: str = field(default="", repr=False)
    transport: str = "bff"
    attempts: int = 0
    expires: float = field(default_factory=lambda: time.monotonic() + 600)
    next_send: float = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)


class LoginFlows:
    def __init__(self, platform, settings):
        self.platform, self.settings = platform, settings
        self.sessions = {}

    async def options(self, actor, replace):
        if replace is not None:
            row = await self.platform.registry.managed(actor, replace)
            credentials = self.platform.registry.credentials(row)
            return {key: credentials.get(key, "") for key in ("user_agent", "proxy")}
        if not (self.settings.registration_open or actor in self.settings.admin_ids):
            raise ApiError(403, "Подключение новых магазинов закрыто.")
        shops = await self.platform.registry.shops(actor)
        if (
            sum(row.get("role", "owner") == "owner" for row in shops)
            >= self.settings.max_shops_per_user
        ):
            raise ValueError("Достигнут лимит магазинов.")
        return {"user_agent": self.settings.user_agent, "proxy": self.settings.proxy}

    def lookup(self, actor, session_id):
        state = self.sessions.get(actor)
        if not state or state.id != session_id or state.expires <= time.monotonic():
            if state and state.expires <= time.monotonic():
                self.sessions.pop(actor, None)
            raise ApiError(409, "Вход истёк или уже закрыт. Начните подключение заново.")
        return state

    @staticmethod
    def result(state, message="", error=False):
        return {
            "id": state.id,
            "stage": state.stage,
            "message": message,
            "error": error,
            "resend_after": max(0, int(state.next_send - time.monotonic()) + 1),
        }

    async def send(self, state, options):
        if time.monotonic() < state.next_send:
            raise ApiError(429, "Новый код можно запросить через минуту после предыдущего.")
        state.next_send = time.monotonic() + 60
        state.expires = time.monotonic() + 600
        try:
            async with self.platform.network_slots:
                state.transport = (
                    await self.platform.login.send_code(
                        state.actor, state.email, **options, transport=state.transport
                    )
                    or "bff"
                )
        except (NetworkError, ServerError, ResultUnknown) as exc:
            state.transport = getattr(exc, "login_transport", state.transport)
            state.stage = "otp"
            return self.result(
                state,
                (
                    "Отправка письма не подтверждена. Если код пришёл, введите его. "
                    "Иначе подождите минуту и запросите новый."
                ),
                True,
            )
        state.stage, state.attempts = "otp", 0
        return self.result(
            state, "Введите 6 цифр из письма Playerok. Проверьте также папку «Спам»."
        )

    async def finish(self, state, options):
        token = self.platform.vault.scoped(state.actor).decrypt(state.cipher)
        credentials = {"token": token, **options}
        async with self.platform.network_slots:
            seller, name = await self.platform.verify_credentials(
                owner_id=state.actor, **credentials
            )
        if state.replace:
            shop = state.replace
            await self.platform.registry.replace_credentials(
                state.actor, shop, seller, credentials, name=name
            )
            message = "Сессия обновлена."
            try:
                await self.platform.refresh(state.actor, shop)
            except (PlayerokError, ValueError):
                message = (
                    "Сессия сохранена. Проверьте подключение: "
                    "перезапуск магазина ещё не подтверждён."
                )
        else:
            # Retrying after a lost HTTP response must not create another shop.
            existing = next(
                (
                    row
                    for row in await self.platform.registry.shops(state.actor)
                    if row.get("seller_id") == seller and row.get("role", "owner") == "owner"
                ),
                None,
            )
            shop = (
                existing["id"]
                if existing
                else await self.platform.registry.create(
                    state.actor, name, "live", seller, credentials
                )
            )
            message = "Магазин подключён."
        self.sessions.pop(state.actor, None)
        return {"stage": "done", "shop_id": shop, "name": name, "message": message}

    async def start(self, request):
        value = await body(request, {"email", "token", "shop_id"})
        if ("email" in value) == ("token" in value):
            raise ApiError(400, "Выберите вход по почте или токену.")
        actor, replace = request[ACTOR].id, value.get("shop_id")
        if replace is not None:
            positive(replace)
        options = await self.options(actor, replace)
        self.sessions = {
            key: row
            for key, row in self.sessions.items()
            if row.expires > time.monotonic() or row.lock.locked()
        }
        if len(self.sessions) >= 1024 and actor not in self.sessions:
            raise ApiError(429, "Слишком много подключений. Попробуйте позже.")
        previous = self.sessions.get(actor)
        if previous and previous.lock.locked():
            raise ApiError(409, "Предыдущая операция входа ещё выполняется.")
        state = Login(actor, replace)
        if "email" in value:
            state.email = validate_email(string(value["email"], maximum=254, name="Почта"))
        else:
            token = string(value["token"], maximum=8192, name="Токен").strip()
            if not token or len(token.splitlines()) != 1:
                raise ValueError("Введите только token одной строкой.")
            state.cipher = self.platform.vault.scoped(actor).encrypt(token)
            state.stage = "ready"
        self.sessions[actor] = state
        async with state.lock:
            try:
                if state.stage == "ready":
                    return web.json_response(await self.finish(state, options))
                # Match the site's selected auth transport; never guess a different one on retry.
                async with self.platform.network_slots:
                    state.transport = await self.platform.client.call(
                        actor, None, "auth.transport", **options
                    )
                return web.json_response(await self.send(state, options))
            except PlayerokError as exc:
                return web.json_response(self.result(state, safe_error(exc), True))

    async def advance(self, request):
        state = self.lookup(request[ACTOR].id, request.match_info["session"])
        async with state.lock:
            self.lookup(state.actor, state.id)
            options = await self.options(state.actor, state.replace)
            action = request.match_info["step"]
            value = await body(
                request,
                {"code"} if action == "code" else set(),
                {"code"} if action == "code" else set(),
            )
            try:
                if action == "resend" and state.stage == "otp":
                    return web.json_response(await self.send(state, options))
                if action == "finish" and state.stage == "ready":
                    return web.json_response(await self.finish(state, options))
                if action != "code" or state.stage not in {"otp", "second_factor"}:
                    raise ApiError(409, "Этап входа уже изменился. Начните заново.")
                code = validate_code(string(value["code"], maximum=6, name="Код"))
                if state.attempts >= 5:
                    self.sessions.pop(state.actor, None)
                    raise ApiError(409, "Попытки закончились. Начните подключение заново.")
                state.attempts += 1
                async with self.platform.network_slots:
                    if state.stage == "second_factor":
                        session = self.platform.vault.scoped(state.actor).decrypt(state.cipher)
                        result = await self.platform.confirm_second_factor(
                            state.actor, session, code, **options, transport=state.transport
                        )
                    else:
                        result = await self.platform.confirm_login(
                            state.actor, state.email, code, **options, transport=state.transport
                        )
                if result.second_factor_session:
                    state.cipher = self.platform.vault.scoped(state.actor).encrypt(
                        result.second_factor_session
                    )
                    state.stage, state.attempts = "second_factor", 0
                    return web.json_response(
                        self.result(state, "Введите 6 цифр из приложения-аутентификатора.")
                    )
                if not result.token:
                    raise ValueError("Playerok не подтвердил вход.")
                state.cipher = self.platform.vault.scoped(state.actor).encrypt(result.token)
                state.stage = "ready"
                return web.json_response(await self.finish(state, options))
            except PlayerokError as exc:
                if state.attempts >= 5 and state.stage != "ready":
                    self.sessions.pop(state.actor, None)
                    raise ApiError(409, "Попытки закончились. Начните подключение заново.") from exc
                return web.json_response(self.result(state, safe_error(exc), True))

    async def cancel(self, request):
        state = self.lookup(request[ACTOR].id, request.match_info["session"])
        if state.lock.locked():
            raise ApiError(409, "Дождитесь завершения текущей операции.")
        self.sessions.pop(state.actor, None)
        return web.json_response({"cancelled": True})


def safe_error(exc):
    name = type(exc).__name__
    if name in {"BadRequestError", "UnauthorizedError"}:
        return "Playerok отклонил вход. Проверьте код или начните заново."
    if name == "RateLimitError":
        return "Playerok ограничил частоту запросов. Подождите и попробуйте позже."
    if isinstance(exc, ResultUnknown):
        return "Результат запроса неизвестен. Проверьте почту или магазин перед повтором."
    return f"Playerok временно недоступен ({name}). Попробуйте позже."


def register_login(app, settings, platform):
    flows = LoginFlows(platform, settings)
    app.router.add_post("/api/login", flows.start)
    app.router.add_post("/api/login/{session}/{step:code|resend|finish}", flows.advance)
    app.router.add_delete("/api/login/{session}", flows.cancel)
