"""Shared data and error contracts; neither bot imports the other's implementation."""

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol


@dataclass(frozen=True)
class LoginResult:
    token: str | None = field(default=None, repr=False)
    second_factor_session: str | None = field(default=None, repr=False)


def validate_email(value: str) -> str:
    value = value.strip()
    if len(value) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
        raise ValueError("Введите почту аккаунта Playerok, например name@example.com")
    return value


def validate_code(value: str) -> str:
    value = value.strip()
    if not re.fullmatch(r"[0-9]{6}", value):
        raise ValueError("Код должен содержать 6 цифр. Отправьте только код.")
    return value


def cents(value) -> int:
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0 or amount * 100 != int(amount * 100):
            raise ValueError("Некорректная стоимость")
        return int(amount * 100)
    except (InvalidOperation, TypeError) as exc:
        raise ValueError("Некорректная стоимость") from exc


class ShopControl(Protocol):
    store: Any
    active: bool
    last_poll: str
    last_error: str

    async def bind(self, product_id: int, reference: str, actor: int): ...
    async def bump(self, listing_id: int, manual: bool = False) -> str: ...
    async def process(self, deal_id: str, manual_retry: bool = False, actor: int = 0): ...
    async def finance_transactions(self, cursor=None): ...
    async def finance_sync_wallet_page(self): ...
    async def finance_reconcile_deal(self, deal_id: str): ...
    async def finance_reconcile_pending(self): ...
    async def check_connection(self) -> str: ...
    async def discontinue(self, listing_id: int, actor: int): ...
    async def chats(self, cursor=None): ...
    async def chat_history(self, target, cursor=None): ...
    async def reply(self, target, text, images=None): ...
    async def read_chat(self, target): ...
    async def chat_deal(self, target, deal_id): ...
    async def chat_deal_action(self, target, deal_id, action, **options): ...


class PlayerokError(Exception):
    def __init__(self, *args, status_code=None, **kwargs):
        # SDK-compatible status metadata; exception bodies never cross the boundary.
        self.status_code = status_code or (args[0] if args and isinstance(args[0], int) else None)
        super().__init__(type(self).__name__)


class NetworkError(PlayerokError):
    pass


class RequestTimeoutError(NetworkError):
    pass


class ServerError(PlayerokError):
    pass


class BadRequestError(PlayerokError):
    pass


class UnauthorizedError(PlayerokError):
    pass


class ForbiddenError(PlayerokError):
    pass


class RateLimitError(PlayerokError):
    pass


class TokenError(PlayerokError):
    pass


class WorkerUnavailable(ValueError):
    pass


class CommandNotStarted(Exception):
    """Internal control flow: cancelled/expired before any business operation started."""


class ResultUnknown(PlayerokError, ValueError):
    def __init__(self, message: str):
        self.status_code = None
        Exception.__init__(self, message)


REMOTE_ERRORS = {
    cls.__name__: cls
    for cls in (
        PlayerokError,
        NetworkError,
        RequestTimeoutError,
        ServerError,
        BadRequestError,
        UnauthorizedError,
        ForbiddenError,
        RateLimitError,
        TokenError,
    )
}


def error_payload(exc: Exception) -> dict:
    code = type(exc).__name__
    payload = {"code": code if code in REMOTE_ERRORS else "PlayerokError"}
    if isinstance(exc, ResultUnknown):
        payload = {"code": "ResultUnknown"}
    elif isinstance(exc, ValueError):
        # Only our validation messages are safe to show; SDK exception bodies may contain secrets.
        frame = exc.__traceback__
        while frame and frame.tb_next:
            frame = frame.tb_next
        module = frame.tb_frame.f_globals.get("__name__", "") if frame else ""
        payload = {
            "code": "ValueError",
            "message": str(exc)
            if module.startswith("shopbot.")
            else "Проверьте параметры операции",
        }
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        payload["status_code"] = status
    transport = getattr(exc, "login_transport", None)
    if transport in {"graphql", "bff", "auth-http"}:
        payload["login_transport"] = transport
    return payload


def raise_remote_error(payload: dict):
    code = payload.get("code")
    if code == "ValueError":
        raise ValueError(payload["message"])
    if code == "ResultUnknown":
        raise ResultUnknown(
            "Результат операции неизвестен. Проверьте карточку и Playerok перед повтором."
        )
    exc = REMOTE_ERRORS.get(code, PlayerokError)(status_code=payload.get("status_code"))
    if payload.get("login_transport"):
        exc.login_transport = payload["login_transport"]
    raise exc
