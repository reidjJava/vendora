from collections.abc import AsyncGenerator
from datetime import UTC, datetime

import pytest
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramNetworkError, TelegramRetryAfter
from aiogram.methods import AnswerCallbackQuery, DeleteMessage, GetMe, SendMessage
from aiogram.types import Chat, Message, Update, User

from shopbot.config import Settings
from shopbot.delivery import delivery_schema
from shopbot.playerok.service import ShopService
from shopbot.telegram import create_dispatcher, flush_notifications
from tests.fakes import MockMarketplace


class FakeTelegram(BaseSession):
    def __init__(self):
        super().__init__()
        self.calls = []

    async def close(self):
        pass

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        if isinstance(method, GetMe):
            return User(id=98765, is_bot=True, first_name="Shop", username="test_shop_bot")
        if isinstance(method, (AnswerCallbackQuery, DeleteMessage)):
            return True
        if isinstance(method, SendMessage):
            return Message(
                message_id=len(self.calls),
                date=datetime.now(UTC),
                chat=Chat(id=int(method.chat_id), type="private"),
                text=method.text,
            )
        raise AssertionError(type(method).__name__)

    async def stream_content(
        self, url, headers=None, timeout=30, chunk_size=65536, raise_for_status=True
    ) -> AsyncGenerator[bytes, None]:
        yield b""


@pytest.fixture
async def console(shop):
    store, _, service = shop
    session = FakeTelegram()
    bot = Bot("98765:test-token", session=session)
    settings = Settings(bot.token, (123,), "", "")
    dispatcher = create_dispatcher(bot, service, settings)
    counter = 0

    async def update(text=None, callback=None, actor=123, chat_type="private"):
        nonlocal counter
        counter += 1
        user = {"id": actor, "is_bot": False, "first_name": "Admin"}
        msg = {
            "message_id": counter,
            "date": datetime.now(UTC),
            "chat": {"id": actor, "type": chat_type},
            "from": user,
            "text": text or "Panel",
        }
        if callback:
            payload = {
                "callback_query": {
                    "id": str(counter),
                    "from": user,
                    "chat_instance": "shop",
                    "data": callback,
                    "message": msg,
                }
            }
        else:
            payload = {"message": msg}
        await dispatcher.feed_update(bot, Update.model_validate({"update_id": counter, **payload}))

    yield store, session, update
    await dispatcher.storage.close()
    await dispatcher.fsm.events_isolation.close()
    await bot.session.close()


async def test_admin_menu_is_private_and_denies_unauthorized_users(console):
    store, session, update = console
    await update(text="/start", actor=555)
    await update(text="/start", chat_type="group")
    assert session.calls == []
    await update(text="/start")
    message = session.calls[-1]
    assert isinstance(message, SendMessage)
    assert "Playerok LIVE" in message.text
    assert any(
        b.callback_data == "new" for row in message.reply_markup.inline_keyboard for b in row
    )


async def test_product_creation_stock_import_purchase_and_archive(console):
    store, session, update = console
    await update(callback="new")
    await update(text="Rockstar Test")
    await update(callback="kind:account")
    product = store.products()[0]
    await update(callback=f"edit:{product['id']}:bind")
    await update(text="demo:rockstar")
    await update(callback=f"edit:{product['id']}:stock")
    await update(text="private-login:private-password\nprivate-login:private-password")
    assert store.stock_count(product["id"]) == 1
    assert any(isinstance(m, DeleteMessage) for m in session.calls)
    assert "private-login:private-password" in " ".join(
        m.text for m in session.calls if isinstance(m, SendMessage)
    )
    await update(text=f"/demo {product['id']}")
    assert store.all("SELECT * FROM orders") == []
    market = MockMarketplace(store)
    sale = await market.create_sale("demo:rockstar")
    store.observe(sale)
    await ShopService(store, market).process(sale.id)
    order = store.all("SELECT * FROM orders")[0]
    assert order["state"] == "delivered"
    await update(callback=f"archive:{product['id']}")
    assert store.product(product["id"])
    await update(callback=f"archiveyes:{product['id']}")
    assert store.products() == []
    assert store.order(order["id"])["state"] == "delivered"


async def test_cancel_and_old_kind_callback_do_not_create_product(console):
    store, session, update = console
    await update(callback="new")
    await update(text="Test")
    await update(text="/cancel")
    await update(callback="kind:account")
    assert store.products() == []


async def test_link_form_and_budget_update(console):
    store, session, update = console
    await update(callback="new")
    await update(text="App")
    await update(callback="kind:link")
    product = store.products()[0]
    await update(callback=f"edit:{product['id']}:link")
    await update(text="http://example.com")
    assert not store.product(product["id"])["link_cipher"]
    await update(text="https://example.com/download")
    assert (
        store.vault.decrypt(store.product(product["id"])["link_cipher"])
        == "https://example.com/download"
    )
    await update(callback="budget")
    await update(text="100,50")
    assert store.setting("daily_bump_budget") == "10050"


async def test_menu_cancels_unfinished_stock_import(console):
    store, session, update = console
    product = store.create_product("Account", "account")
    await update(callback=f"edit:{product}:stock")
    await update(callback="home")
    await update(text="accidental-text")
    assert store.stock_count(product) == 0


async def test_stock_pages_show_complete_values_and_keep_navigation_with_long_unicode(console):
    store, session, update = console
    product = store.create_product("Long accounts", "account")
    values = [f"login-{i}:" + "🔑" * 1400 + f":end-{i}" for i in range(11)]
    store.add_stock(product, values, 123)
    await update(callback=f"stock:{product}:0")
    first = [m for m in session.calls if isinstance(m, SendMessage)]
    combined = "\n".join(m.text for m in first)
    assert all(value in combined for value in values[:10])
    assert values[10] not in combined
    assert all(len(m.text.encode("utf-16-le")) // 2 <= 4096 for m in first)
    assert all(not m.reply_markup for m in first[:-1])
    assert any(
        b.callback_data == f"stock:{product}:10"
        for row in first[-1].reply_markup.inline_keyboard
        for b in row
    )
    before = len(session.calls)
    await update(callback=f"stock:{product}:10")
    second = [m for m in session.calls[before:] if isinstance(m, SendMessage)]
    assert values[10] in "\n".join(m.text for m in second)
    assert any(
        b.callback_data == f"stock:{product}:0"
        for row in second[-1].reply_markup.inline_keyboard
        for b in row
    )
    assert all(value not in repr(store.all("SELECT cipher FROM stock")) for value in values)


async def test_card_and_stock_show_only_available_inventory(console):
    store, session, update = console
    product = store.create_product("Account", "account")
    store.bind(product, "demo:visible", "Visible", 123)
    store.add_stock(product, ["reserved:secret", "available:secret", "removed:secret"], 123)
    market = MockMarketplace(store)
    sale = await market.create_sale("demo:visible")
    store.observe(sale)
    store.reserve(sale)
    removed = store.one(
        "SELECT id FROM stock WHERE product_id=? ORDER BY id DESC LIMIT 1", (product,)
    )
    store.remove_stock(product, removed["id"], 123)
    await update(callback=f"product:{product}")
    assert "available:secret" in session.calls[-1].text
    await update(callback=f"preview:{product}")
    assert "available:secret" in session.calls[-1].text
    await update(callback=f"stock:{product}:0")
    texts = "\n".join(m.text for m in session.calls if isinstance(m, SendMessage))
    assert "available:secret" in texts
    assert "reserved:secret" not in texts and "removed:secret" not in texts
    available = store.one(
        "SELECT id FROM stock WHERE product_id=? AND state='available'", (product,)
    )
    await update(callback=f"stockyes:{product}:{available['id']}")
    assert store.stock_count(product) == 0
    await update(callback=f"preview:{product}")
    assert "Доступных данных товара нет" in session.calls[-1].text
    assert "reserved:secret" not in session.calls[-1].text


async def test_account_template_can_be_saved_without_raw_payload(console):
    store, session, update = console
    product = store.create_product("Rockstar", "account")
    await update(callback=f"edit:{product}:schema")
    await update(text="email,account_pass,email_pass\n:")
    template = "{title}\nПочта: {email}\nRockstar: {account_pass}\nOutlook: {email_pass}"
    await update(callback=f"edit:{product}:template")
    await update(text=template)
    assert store.product(product)["template"] == template
    await update(callback=f"edit:{product}:stock")
    await update(text="a@example.com:private-rockstar:private-mail")
    assert store.stock_count(product) == 1
    assert "a@example.com:private-rockstar:private-mail" in " ".join(
        m.text for m in session.calls if isinstance(m, SendMessage)
    )


async def test_legacy_instruction_button_opens_and_saves_unified_delivery_text(console):
    store, session, update = console
    product = store.create_product("Account", "account")
    store.change_product(product, "template", "{payload}\n{instructions}")
    store.change_product(product, "instructions", "Как войти в аккаунт")
    await update(callback=f"product:{product}")
    card = session.calls[-1]
    callbacks = [b.callback_data for row in card.reply_markup.inline_keyboard for b in row]
    assert f"edit:{product}:instructions" not in callbacks
    assert any(
        b.text == "💬 Текст выдачи" for row in card.reply_markup.inline_keyboard for b in row
    )
    session.calls.clear()
    await update(callback=f"edit:{product}:instructions")
    messages = [m for m in session.calls if isinstance(m, SendMessage)]
    assert len(messages) == 1
    assert "Как войти в аккаунт" not in messages[0].text
    text = "{payload}\nКак войти в аккаунт"
    await update(text=text)
    assert store.product(product)["template"] == text
    await update(callback=f"edit:{product}:template")
    await update(text="Данные: {payload}\nНовая инструкция")
    assert store.product(product)["template"] == "Данные: {payload}\nНовая инструкция"


async def test_program_custom_fields_and_preview_through_telegram(console):
    store, session, update = console
    product = store.create_product("Program", "link")
    await update(callback=f"edit:{product}:schema")
    await update(text="download_url,activation_code\njson")
    await update(callback=f"edit:{product}:template")
    await update(text="Download: {download_url}\nCode: {activation_code}")
    await update(callback=f"edit:{product}:link")
    await update(text='{"download_url":"https://example.com/app","activation_code":"private-key"}')
    assert store.product(product)["link_cipher"]
    assert "https://example.com/app" in session.calls[-1].text
    assert "private-key" in session.calls[-1].text
    await update(callback=f"preview:{product}")
    last = [m for m in session.calls if isinstance(m, SendMessage)][-1]
    assert "Пример с реальными данными товара" in last.text
    assert "https://example.com/app" in last.text and "private-key" in last.text


async def test_catalog_preview_handles_unicode_and_leaves_available_stock_unchanged(console):
    store, session, update = console
    product = store.create_product("Account", "account")
    template = "🎮" * 2000 + "\n{payload}"
    payload = "login:" + "🔑" * 1400
    store.save_delivery_text(product, template, 123)
    store.add_stock(product, [payload], 123)
    await update(callback=f"preview:{product}")
    messages = [m for m in session.calls if isinstance(m, SendMessage)]
    assert "Пример с реальными данными товара" in messages[0].text
    assert "".join(m.text for m in messages[1:]) == template.format(payload=payload)
    assert all(len(m.text.encode("utf-16-le")) // 2 <= 4096 for m in messages)
    assert store.stock_count(product) == 1 and store.all("SELECT * FROM orders") == []


async def test_empty_catalog_preview_explains_sample_data(console):
    store, session, update = console
    product = store.create_product("Empty account", "account")
    await update(callback=f"preview:{product}")
    assert "Доступных данных товара нет" in session.calls[-1].text
    assert "Пример с вымышленными данными" in session.calls[-1].text
    assert "DEMO-1234-ABCD-5678" in session.calls[-1].text


async def test_fields_can_be_entered_as_one_line_then_format_selected(console):
    store, session, update = console
    pid = store.create_product("Account", "account")
    await update(callback=f"edit:{pid}:schema")
    await update(text="email,password,email_password")
    assert delivery_schema(store.product(pid)) == {}
    last = [m for m in session.calls if isinstance(m, SendMessage)][-1]
    assert "Выберите формат" in last.text
    assert any(
        b.callback_data == "schemaformat:colon"
        for row in last.reply_markup.inline_keyboard
        for b in row
    )
    await update(callback="schemaformat:colon")
    assert delivery_schema(store.product(pid)) == {
        "fields": ["email", "password", "email_password"],
        "format": "delimited",
        "delimiter": ":",
    }


async def test_format_can_also_be_sent_in_a_separate_message(console):
    store, _, update = console
    pid = store.create_product("Key", "account")
    await update(callback=f"edit:{pid}:schema")
    await update(text="license_key")
    await update(text="json")
    assert delivery_schema(store.product(pid)) == {"fields": ["license_key"], "format": "json"}


async def test_cancel_and_stale_format_buttons_do_not_change_products(console):
    store, _, update = console
    first = store.create_product("First", "account")
    second = store.create_product("Second", "account")
    await update(callback=f"edit:{first}:schema")
    await update(text="login,password")
    await update(text="/cancel")
    await update(callback="schemaformat:pipe")
    assert delivery_schema(store.product(first)) == {}
    await update(callback=f"edit:{first}:schema")
    await update(text="login,password")
    await update(callback=f"product:{second}")
    await update(callback="schemaformat:json")
    assert delivery_schema(store.product(first)) == {}
    assert delivery_schema(store.product(second)) == {}


@pytest.mark.parametrize("rate_limit", [False, True])
async def test_notification_network_retry_is_bounded_and_rate_limit_is_respected(
    shop, monkeypatch, caplog, rate_limit
):
    store, _, service = shop
    store.notify("delivery-test", "Purchase notification")
    store.db.execute("UPDATE outbox SET attempts=11")
    session = FakeTelegram()
    original = session.make_request

    async def failing_request(bot, method, timeout=None):
        if isinstance(method, SendMessage) and int(method.chat_id) == 123:
            if rate_limit:
                raise TelegramRetryAfter(method=method, message="private-error", retry_after=600)
            raise TelegramNetworkError(
                method=method, message="private-secret-token"
            ) from TimeoutError("private-secret-token")
        return await original(bot, method, timeout)

    monkeypatch.setattr(session, "make_request", failing_request)
    bot = Bot("98765:test-token", session=session)
    try:
        before = datetime.now(UTC)
        await flush_notifications(bot, service)
        first = store.one("SELECT * FROM outbox WHERE admin_id=123")
        delay = (datetime.fromisoformat(first["next_attempt_at"]) - before).total_seconds()
        assert 600 <= delay <= 603 if rate_limit else 299 <= delay <= 302
        assert first["sent"] == 0 and first["attempts"] == 12
        assert store.one("SELECT * FROM outbox WHERE admin_id=456")["sent"] == 1
        assert "private-secret-token" not in caplog.text
        assert "private-error" not in caplog.text
        if not rate_limit:
            assert "TimeoutError" in caplog.text
    finally:
        await bot.session.close()


async def test_stock_import_after_product_deletion_reports_new_inventory(console):
    store, session, update = console
    source = store.create_product("Old", "account")
    store.add_stock(source, ["private-account:private-password"], 123)
    store.archive_product(source, 123)
    target = store.create_product("New", "account")
    await update(callback=f"edit:{target}:stock")
    await update(text="private-account:private-password")
    messages = [m.text for m in session.calls if isinstance(m, SendMessage)]
    assert any("Новых: 1" in text for text in messages)
    assert "private-account:private-password" in " ".join(messages)
    assert store.stock_count(target) == 1


async def test_product_deletion_confirmation_explains_inventory_purge(console):
    store, session, update = console
    product = store.create_product("Account", "account")
    store.add_stock(product, ["private-account:private-password"], 123)
    await update(callback=f"archive:{product}")
    messages = [m.text for m in session.calls if isinstance(m, SendMessage)]
    assert any("Свободные аккаунты и ключи" in text for text in messages)
    assert store.stock_count(product) == 1
    await update(callback=f"archiveyes:{product}")
    messages = [m.text for m in session.calls if isinstance(m, SendMessage)]
    assert any("Удалено свободных единиц склада: 1" in text for text in messages)
    assert "private-password" not in " ".join(messages)
    assert store.all("SELECT * FROM stock") == []


async def test_old_connection_alerts_are_discarded_but_purchase_is_delivered(shop):
    store, _, service = shop
    store.notify("worker:Playerok:1", "Connection failed")
    store.notify("worker-recovered:Playerok:1", "Connection restored")
    store.notify("worker:Поднятие:1", "Promotion connection failed")
    # Delayed alerts must also be removed before their scheduled retry.
    store.db.execute("UPDATE outbox SET next_attempt_at='2099-01-01T00:00:00+00:00'")
    store.notify("purchase:test-sale", "Purchase notification")
    session = FakeTelegram()
    bot = Bot("98765:test-token", session=session)
    try:
        await flush_notifications(bot, service)
        messages = [m.text for m in session.calls if isinstance(m, SendMessage)]
        assert messages == ["Purchase notification", "Purchase notification"]
        rows = store.all("SELECT * FROM outbox")
        assert len(rows) == 2 and all(row["sent"] == 1 for row in rows)
    finally:
        await bot.session.close()
