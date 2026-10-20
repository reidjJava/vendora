"""Shared Telegram transport for polling, API calls and file downloads."""

from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer

from ..config import Settings


class CloudflareSession(AiohttpSession):
    def __init__(self, base_url: str, secret: str):
        super().__init__(api=TelegramAPIServer.from_base(base_url))
        self._proxy_secret = secret

    async def create_session(self):
        session = await super().create_session()
        session.headers["X-Vendora-Secret"] = self._proxy_secret
        return session


def create_session(settings: Settings) -> AiohttpSession:
    if settings.telegram_transport == "cloudflare":
        return CloudflareSession(settings.telegram_api_base_url, settings.proxy_secret)
    return AiohttpSession()
