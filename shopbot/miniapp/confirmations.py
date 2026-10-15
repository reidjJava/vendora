"""Short-lived, single-use confirmations bound to actor, shop and exact parameters."""

import secrets
import time

from ..management import revision
from .http import ApiError


class Confirmations:
    def __init__(self):
        self.entries = {}

    def issue(self, actor, shop, action, target, parameters, version, summary):
        now = time.monotonic()
        self.entries = {key: row for key, row in self.entries.items() if row[0] > now}
        if len(self.entries) >= 4096:
            raise ApiError(429, "Слишком много подтверждений. Попробуйте позже.")
        token = secrets.token_urlsafe(32)
        self.entries[token] = (
            now + 180,
            actor,
            shop,
            action,
            target,
            revision(parameters),
            version,
        )
        return {"confirmation": token, "summary": summary, "expires_in": 180}

    def consume(self, token, actor, shop, action, target, parameters, version):
        if not isinstance(token, str):
            raise ApiError(409, "Подтвердите действие заново.")
        entry = self.entries.get(token)
        expected = (actor, shop, action, target, revision(parameters), version)
        if not entry or entry[0] <= time.monotonic() or entry[1:] != expected:
            raise ApiError(409, "Подтверждение устарело или данные изменились. Подтвердите заново.")
        del self.entries[token]
