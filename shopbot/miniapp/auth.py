"""Validate Telegram Mini App initData before trusting the actor identity."""

import hashlib
import hmac
import json
import re
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl


class AuthenticationError(ValueError):
    pass


@dataclass(frozen=True)
class Actor:
    id: int
    name: str


def authenticate(value: str, bot_token: str, *, now: float | None = None) -> Actor:
    if not value or len(value) > 16384:
        raise AuthenticationError("Откройте панель через Telegram.")
    try:
        pairs = parse_qsl(value, keep_blank_values=True, strict_parsing=True, errors="strict")
        fields = dict(pairs)
        if len(pairs) != len(fields):
            raise ValueError
        received = fields.pop("hash")
        if not re.fullmatch(r"[a-fA-F0-9]{64}", received):
            raise ValueError
        secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
        data = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
        expected = hmac.new(secret, data.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, received.lower()):
            raise ValueError
        timestamp = int(fields["auth_date"])
        current = time.time() if now is None else now
        if timestamp <= 0 or timestamp > current + 30 or current - timestamp > 3600:
            raise ValueError
        user = json.loads(fields["user"])
        actor = user["id"]
        if type(actor) is not int or not 0 < actor < 2**63 or user.get("is_bot"):
            raise ValueError
        name = " ".join(str(user.get("first_name", "")).split())[:100] or "Пользователь"
        return Actor(actor, name)
    except (ValueError, KeyError, TypeError, UnicodeError) as exc:
        raise AuthenticationError("Сессия истекла. Закройте панель и откройте её снова.") from exc
