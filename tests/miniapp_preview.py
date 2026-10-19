"""Synthetic local browser preview. No live DB, tokens, or Playerok traffic.

Run: python -m tests.miniapp_preview
The SDK fixture is only present in this test module, never in the packaged server.
"""

import json
import tempfile
from pathlib import Path

from aiohttp import web

from shopbot.domain import Sale, utcnow
from shopbot.miniapp.app import INDEX_HTML, create_app
from tests.miniapp_support import LocalPlatform, signed


def preview():
    folder = tempfile.TemporaryDirectory(prefix="vendora-preview-")
    platform = LocalPlatform(Path(folder.name) / "preview.sqlite")
    store = platform.backend
    for name, amount in [
        ("Rockstar Games · аккаунт", 8),
        ("City Car Driving · ключ", 2),
        ("Steam · ключ активации", 24),
    ]:
        product = store.create_product(name, "account", 123)
        if name.startswith("Rockstar"):
            original = store.catalog_product(product)
            store.catalog_save(
                product,
                {
                    "template": (
                        "Спасибо за покупку «{product}»!\n\n"
                        "Данные аккаунта:\nПочта: {email}\nПароль: {password}\n\n"
                        "Если возникнут вопросы — напишите продавцу."
                    ),
                    "schema": {
                        "fields": ["email", "password"],
                        "format": "delimited",
                        "delimiter": ":",
                    },
                },
                original["revision"],
                123,
            )
            values = [f"player{i}@example.com:GamePass{i}-example" for i in range(amount)]
        else:
            values = [f"EXAMPLE-KEY-{product}-{i:04}" for i in range(amount)]
        store.add_stock(product, values, 123)
    product = store.create_product("Photo Studio · программа", "link", 123)
    original = store.catalog_product(product)
    store.catalog_link(
        product, "https://example.com/download/photo-studio", original["revision"], 123
    )

    product = store.products()[0]["id"]
    store.bind(product, "demo:preview", "Объявление Playerok", 123)
    store.observe(
        Sale(
            "preview-order-001",
            "demo:preview",
            "preview-chat",
            "Алексей",
            250,
            "PAID",
            utcnow(),
            True,
        )
    )
    platform.member_rows = [
        {"user_id": 456, "display_name": "Управляющий", "role": "manager", "created_at": utcnow()}
    ]

    async def preview_chats(cursor=None):
        return {"chats": [], "next_cursor": None}

    platform.service.chats = preview_chats

    @web.middleware
    async def sdk_fixture(request, handler):
        if request.path == "/":
            html = INDEX_HTML
            return web.Response(
                text=html.replace(
                    "https://telegram.org/js/telegram-web-app.js", "/preview-telegram.js"
                ),
                content_type="text/html",
            )
        if request.path == "/preview-telegram.js":
            data = json.dumps(signed())
            script = (
                "const noop=()=>{};window.Telegram={WebApp:{initData:" + data + ","
                "colorScheme:new URLSearchParams(location.search).get('theme')||'light',"
                "ready:noop,expand:noop,onEvent:noop,close:noop,"
                "enableClosingConfirmation:noop,disableClosingConfirmation:noop,"
                "BackButton:{show:noop,hide:noop,onClick:noop}}};"
            )
            return web.Response(text=script, content_type="application/javascript")
        return await handler(request)

    app = create_app(platform.settings, platform)
    app.middlewares.append(sdk_fixture)

    async def cleanup(app):
        platform.close()
        folder.cleanup()

    app.on_cleanup.append(cleanup)
    web.run_app(app, host="127.0.0.1", port=8091, access_log=None)


if __name__ == "__main__":
    preview()
