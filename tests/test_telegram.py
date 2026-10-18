from collections.abc import AsyncGenerator
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramNetworkError, TelegramRetryAfter
from aiogram.methods import (
    AnswerCallbackQuery,
    DeleteMessage,
    EditMessageReplyMarkup,
    GetMe,
    SendMessage,
)
from aiogram.types import Chat, Message, ReplyKeyboardMarkup, Update, User

from shopbot.domain import BuyerChat, BuyerMessage, Sale, utcnow
from shopbot.telegram import create_dispatcher, flush_notifications
from tests.miniapp_support import LocalPlatform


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
        if isinstance(method, (AnswerCallbackQuery, DeleteMessage, EditMessageReplyMarkup)):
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
async def console(tmp_path):
    platform = LocalPlatform(tmp_path / "console.sqlite")
    platform.settings = replace(platform.settings, miniapp_url="https://panel.example")
    session = FakeTelegram()
    bot = Bot(platform.settings.telegram_token, session=session)
    dispatcher = create_dispatcher(bot, platform, platform.settings)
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
        payload = {"message": msg}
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
        await dispatcher.feed_update(bot, Update.model_validate({"update_id": counter, **payload}))

    yield platform, session, update, dispatcher
    await dispatcher.storage.close()
    await dispatcher.fsm.events_isolation.close()
    await bot.session.close()
    platform.close()


async def test_start_is_public_but_private_and_only_opens_miniapp(console):
    platform, session, update, _ = console
    await update(text="/start", chat_type="group")
    assert session.calls == []
    await update(text="/start", actor=555)
    message = session.calls[-2]
    assert isinstance(message, SendMessage)
    assert "Vendora" in message.text
    buttons = [b for row in message.reply_markup.inline_keyboard for b in row]
    assert len(buttons) == 1 and buttons[0].web_app.url == "https://panel.example"
    assert buttons[0].callback_data is None
    keyboard_message = session.calls[-1]
    assert isinstance(keyboard_message.reply_markup, ReplyKeyboardMarkup)
    keyboard = keyboard_message.reply_markup
    assert keyboard.is_persistent and keyboard.resize_keyboard and not keyboard.one_time_keyboard
    assert [[button.text for button in row] for row in keyboard.keyboard] == [
        ["ℹ️ Помощь", "📊 Статус", "⏸ Приостановить"]
    ]
    await update(text="/status", actor=555)
    assert "Нет доступных магазинов" in session.calls[-1].text
    assert not session.calls[-1].reply_markup
    await update(text="/pause", actor=555)
    assert platform.backend.setting("fulfillment_paused") != "1"


@pytest.mark.parametrize("text", ["ℹ️ Помощь", "📊 Статус", "⏸ Приостановить"])
async def test_command_buttons_are_ignored_in_groups(console, text):
    platform, session, update, _ = console
    await update(text=text, chat_type="group")
    assert session.calls == []
    assert platform.backend.setting("fulfillment_paused") != "1"


@pytest.mark.parametrize(
    ("help_text", "status_text"),
    [("/help", "/status"), ("ℹ️ Помощь", "📊 Статус")],
)
async def test_help_and_status_show_same_information_from_commands_and_buttons(
    console, help_text, status_text
):
    platform, session, update, _ = console
    product = platform.backend.create_product("Account", "account", 123)
    platform.backend.add_stock(product, ["sample-login:sample-pass"], 123)
    await update(text=help_text)
    assert "поддержки" in session.calls[-1].text
    assert isinstance(session.calls[-1].reply_markup, ReplyKeyboardMarkup)
    await update(text=status_text)
    message = session.calls[-1]
    assert "Elysium Store" in message.text and "выбран для /pause" in message.text
    assert "Товаров: 1" in message.text and "На складе: 1" in message.text
    assert "Автовыдача: включена" in message.text
    assert not message.reply_markup
    assert "sample-login" not in message.text


@pytest.mark.parametrize(
    "callback",
    [
        "new",
        "kind:account",
        "edit:1:stock",
        "archiveyes:1",
        "pause",
        "budget",
        "retryyes:deal",
        "stockclearyes:1:old",
        "s1|new",
        "s1|pause",
        "s1|stockyes:1:1",
        "p:new:live",
        "p:login:token",
        "p:invite:1",
        "p:delete:1",
        "p:deleteyes:1:old",
        "p:revoke:1:123",
        "p:restore:1",
    ],
)
async def test_every_old_management_callback_is_inert(console, callback):
    platform, session, update, _ = console
    await update(callback=callback)
    assert platform.backend.products() == []
    assert platform.backend.setting("fulfillment_paused") != "1"
    assert not [call for call in session.calls if isinstance(call, SendMessage)]
    assert any(isinstance(call, AnswerCallbackQuery) for call in session.calls)
    assert any(isinstance(call, EditMessageReplyMarkup) for call in session.calls)


async def test_invitation_is_handed_to_panel_without_acceptance_in_bot(console):
    platform, session, update, _ = console
    token = "a" * 43
    await update(text="/start join_" + token, actor=555)
    message = session.calls[-2]
    url = message.reply_markup.inline_keyboard[0][0].web_app.url
    assert url == "https://panel.example#invite=" + token
    assert token not in message.text
    assert platform.invite_token is None and platform.member_rows == []


@pytest.mark.parametrize("pause_text", ["/pause", "⏸ Приостановить"])
async def test_pause_requires_confirmation_is_one_way_and_audits_actor(console, pause_text):
    platform, session, update, _ = console
    await update(text=pause_text)
    assert platform.backend.setting("fulfillment_paused") != "1"
    assert "Elysium Store" in session.calls[-1].text
    assert "/pause подтвердить" in session.calls[-1].text
    assert not session.calls[-1].reply_markup
    await update(text="/pause подтвердить", actor=555)
    assert platform.backend.setting("fulfillment_paused") != "1"
    await update(text="/pause подтвердить")
    assert platform.backend.setting("fulfillment_paused") == "1"
    assert "приостановлена" in session.calls[-1].text
    await update(text="/pause подтвердить")
    await update(text="/pause")
    assert platform.backend.setting("fulfillment_paused") == "1"
    audit = platform.backend.all("SELECT actor FROM audit WHERE action='shop.fulfillment_pause'")
    assert [row["actor"] for row in audit] == [123]


async def test_expired_pause_confirmation_cannot_modify_store(console, monkeypatch):
    from shopbot.telegram import handlers

    platform, session, update, _ = console
    monkeypatch.setattr(handlers, "monotonic", lambda: 1000)
    await update(text="/pause")
    monkeypatch.setattr(handlers, "monotonic", lambda: 1121)
    await update(text="/pause подтвердить")
    assert platform.backend.setting("fulfillment_paused") != "1"
    assert "устарело" in session.calls[-1].text


@pytest.mark.parametrize(
    "reset",
    ["/pause отмена", "/help", "/start", "/status", "текст", "ℹ️ Помощь", "📊 Статус"],
)
async def test_other_commands_or_text_cancel_pending_pause(console, reset):
    platform, _, update, _ = console
    await update(text="/pause")
    await update(text=reset)
    await update(text="/pause подтвердить")
    assert platform.backend.setting("fulfillment_paused") != "1"


@pytest.mark.parametrize(
    "text",
    [
        "/shops",
        "/menu",
        "/cancel",
        "/demo 1",
        "owner@example.com",
        "123456",
        "secret-login:secret-password",
    ],
)
async def test_removed_commands_and_old_form_text_cannot_change_data(console, text):
    platform, session, update, _ = console
    await update(text=text)
    assert platform.backend.products() == []
    assert platform.backend.setting("daily_bump_budget") is None
    assert "🚀 Открыть панель" in session.calls[-1].text
    assert isinstance(session.calls[-1].reply_markup, ReplyKeyboardMarkup)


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


@pytest.mark.parametrize(
    "target,url,has_chat",
    [
        ("11111111-1111-4111-8111-111111111111", "https://panel.example", True),
        ("11111111-1111-4111-8111-111111111111", "", True),
        ("", "https://panel.example", False),
        ("invalid", "https://panel.example", False),
    ],
)
@pytest.mark.parametrize(
    "event", ["purchase", "status", "legacy-status", "buyer-message", "processing-error", "general"]
)
async def test_all_notifications_link_to_their_chat_or_the_shop_chat_list(
    shop, target, url, has_chat, event
):
    store, _, service = shop
    service.store.store_id = 7
    store.observe(
        Sale(
            "test-purchase",
            "item",
            target,
            "Buyer",
            100,
            "PAID",
            utcnow(),
            True,
            item_name="Тестовый товар",
        )
    )
    if event == "status":
        store.state("test-purchase", "delivered", "Товар передан покупателю")
    elif event == "legacy-status":
        store.notify(
            "order:test-purchase:delivered",
            "📦 Сделка test-purchase\nСтатус: delivered\n"
            "Товар отправлен покупателю; Playerok: SENT",
        )
    elif event == "buyer-message":
        now = utcnow()
        store.record_buyer_messages(
            BuyerChat(target, "buyer", "Buyer", "message", now),
            [BuyerMessage("message", target, "Buyer", "Здравствуйте", now)],
            now,
        )
    elif event == "processing-error":
        store.notify("processing-error:test-purchase", "Ошибка выдачи")
    elif event == "general":
        store.notify("bump-uncertain:123", "Общее уведомление")
    store.notify("sale:missing-order", "Purchase without stored chat")
    store.notify("order:missing-order:delivered", "Status without stored chat")
    store.notify("low:test-purchase", "Low stock")
    session = FakeTelegram()
    bot = Bot("98765:test-token", session=session)
    try:
        await flush_notifications(bot, service, miniapp_url=url)
        sends = [method for method in session.calls if isinstance(method, SendMessage)]
        assert len(sends) == (8 if event == "purchase" else 10)
        if event in {"status", "legacy-status"}:
            updates = [method for method in sends if "Статус: Выдано" in method.text]
            assert len(updates) == 2
            assert all("📦 Сделка: Тестовый товар\n" in method.text for method in updates)
            assert all("test-purchase" not in method.text for method in updates)
            assert all("Статус: Выдано\n" in method.text for method in updates)
            assert all(
                "delivered" not in method.text and "SENT" not in method.text for method in updates
            )
        for method in sends:
            direct = has_chat and method.text not in {
                "Purchase without stored chat",
                "Status without stored chat",
                "Общее уведомление",
            }
            buttons = [row[0] for row in method.reply_markup.inline_keyboard]
            if url:
                assert len(buttons) == 2
                assert buttons[0].text == ("💬 Чат в панели" if direct else "💬 Чаты в панели")
                destination = f"chat={target}" if direct else "view=messages"
                assert buttons[0].web_app.url == f"https://panel.example#shop=7&{destination}"
            else:
                assert len(buttons) == 1
            assert buttons[-1].text == ("↗️ Чат на Playerok" if direct else "↗️ Чаты на Playerok")
            assert buttons[-1].url == (
                f"https://playerok.com/chats/{target}" if direct else "https://playerok.com/chats"
            )
        assert all(row["sent"] == 1 for row in store.all("SELECT * FROM outbox"))
    finally:
        await bot.session.close()


@pytest.mark.parametrize(
    "state,label",
    [
        ("waiting_stock", "Ожидает склад"),
        ("unmapped", "Лот не привязан"),
        ("paused", "Пауза"),
        ("uncertain", "Нужна проверка"),
        ("held", "Остановлено"),
        ("delivered", "Выдано"),
    ],
)
async def test_order_status_notifications_use_panel_labels(shop, state, label):
    store, _, _ = shop
    store.observe(Sale("test-status", "item", "chat", "Buyer", 100, "PAID", utcnow(), True))
    store.state("test-status", state, "Пояснение")
    rows = store.all("SELECT text FROM outbox WHERE event_key=?", (f"order:test-status:{state}",))
    assert len(rows) == 2
    assert all(f"Статус: {label}\nПояснение" in row["text"] for row in rows)
