"""Shared HTTP validation; business routes never accept arbitrary repository calls."""

from urllib.parse import urlsplit

from aiohttp import web

from .auth import Actor

ACTOR = web.RequestKey("actor", Actor)


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        self.status, self.message = status, message


def _origin(value: str) -> tuple[str, str, int]:
    if not value or len(value) > 2048 or any(char.isspace() for char in value):
        raise ValueError("Invalid origin")
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Invalid origin")
    port = parsed.port
    if port is None:
        port = 443 if parsed.scheme == "https" else 80
    if not 0 < port <= 65535:
        raise ValueError("Invalid origin port")
    return parsed.scheme, parsed.hostname.lower(), port


def validate_origin(request, public_url: str) -> None:
    value = request.headers.get("Origin")
    if value is None:
        return
    try:
        actual = _origin(value)
        if public_url:
            allowed = {_origin(public_url)}
        else:
            allowed = {_origin(f"{request.scheme}://{request.host}")}
            # TLS may terminate at the proxy. Keep the same Host and port;
            # never authorize another host from untrusted Forwarded headers.
            if request.scheme == "http":
                allowed.add(_origin(f"https://{request.host}"))
        if actual in allowed:
            return
    except ValueError:
        pass
    raise ApiError(
        403,
        "Адрес панели не совпадает с настройками сервера. Обратитесь к владельцу бота.",
    )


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
