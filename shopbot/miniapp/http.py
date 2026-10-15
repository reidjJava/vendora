"""Shared HTTP validation; business routes never accept arbitrary repository calls."""

from aiohttp import web

from .auth import Actor

ACTOR = web.RequestKey("actor", Actor)


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        self.status, self.message = status, message


async def body(request, allowed: set[str], required: set[str] | None = None) -> dict:
    if request.content_type != "application/json":
        raise ApiError(415, "Отправьте данные в формате JSON.")
    try:
        value = await request.json()
    except (ValueError, UnicodeError) as exc:
        raise ApiError(400, "Не удалось прочитать данные.") from exc
    if not isinstance(value, dict) or set(value) - allowed or (required or set()) - set(value):
        raise ApiError(400, "Проверьте поля запроса.")
    return value


def string(value, *, maximum: int, name: str) -> str:
    if not isinstance(value, str) or len(value) > maximum:
        raise ApiError(400, f"Проверьте поле «{name}».")
    return value


def positive(value) -> int:
    if type(value) is not int or not 0 < value < 2**63:
        raise ApiError(400, "Неверный идентификатор.")
    return value


def identifier(request, key: str) -> int:
    value = request.match_info[key]
    if len(value) > 19 or not value.isascii() or not value.isdigit():
        raise ApiError(400, "Неверный идентификатор.")
    return positive(int(value))
