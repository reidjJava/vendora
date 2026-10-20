import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from cryptography.fernet import Fernet

from shopbot.config import Settings
from shopbot.domain import BuyerChat, BuyerMessage
from shopbot.playerok.platform import ShopPlatform
from shopbot.playerok.service import ShopService
from shopbot.store import Store
from shopbot.telegram.notifications import flush_notifications
from tests.test_telegram import FakeTelegram

START = "2026-10-16T09:00:00+00:00"
LATER = "2026-10-16T09:01:00+00:00"


def chat(message_id="first", chat_id="chat"):
    return BuyerChat(chat_id, "buyer-id", "Buyer <name>", message_id, LATER)


def message(message_id="first", chat_id="chat", text="Здравствуйте!"):
    return BuyerMessage(message_id, chat_id, "Buyer <name>", text, LATER)


async def test_polls_skip_unchanged_chats_and_replay_equal_dates_without_duplicates(shop):
    store, market, service = shop
    store.setting("buyer_messages:started_at", START)
    market.buyer_chats = AsyncMock(return_value=[chat()])
    market.buyer_messages = AsyncMock(return_value=[message()])
    await service.message_tick()
    await service.message_tick()
    market.buyer_messages.assert_awaited_once_with(chat(), START)
    assert len(store.all("SELECT * FROM outbox")) == 2  # Two configured recipients.

    # The next message shares its timestamp with the previous one.
    market.buyer_chats.return_value = [chat("second")]
    market.buyer_messages.return_value = [message(), message("second")]
    await service.message_tick()
    market.buyer_messages.assert_awaited_with(chat("second"), LATER)
    assert len(store.all("SELECT * FROM outbox")) == 4


async def test_checkpoint_survives_database_and_service_restart(shop):
    store, market, service = shop
    since = await service.store.buyer_messages_since()
    path = Path(store.db.execute("PRAGMA database_list").fetchone()["file"])
    # A real initialization boundary is persisted before the first network request.
    assert since == store.setting("buyer_messages:started_at")
    store.setting("buyer_messages:started_at", START)
    market.buyer_chats = AsyncMock(return_value=[chat()])
    market.buyer_messages = AsyncMock(return_value=[message()])
    await service.message_tick()
    reopened = Store(path, store.vault, store.admins)
    try:
        restarted = ShopService(reopened, market)
        await restarted.message_tick()
        assert market.buyer_messages.await_count == 1
        assert reopened.buyer_messages_since() == START
        market.buyer_chats.return_value = [chat("while-offline")]
        market.buyer_messages.return_value = [message(), message("while-offline")]
        await restarted.message_tick()
        assert len(reopened.all("SELECT * FROM outbox")) == 4
    finally:
        reopened.close()


async def test_first_enable_skips_old_history_but_collects_all_messages_from_new_chats(shop):
    store, market, service = shop
    store.setting("buyer_messages:started_at", LATER)
    old_chat = BuyerChat("old-chat", "buyer", "Buyer", "old", START)
    market.buyer_chats = AsyncMock(return_value=[old_chat])
    market.buyer_messages = AsyncMock(return_value=[])
    await service.message_tick()
    market.buyer_messages.assert_not_awaited()
    assert store.all("SELECT * FROM outbox") == []
    market.buyer_chats.return_value = [old_chat, chat("new-2", "new-chat")]
    market.buyer_messages.return_value = [
        message("new-1", "new-chat"),
        message("new-2", "new-chat"),
    ]
    await service.message_tick()
    market.buyer_messages.assert_awaited_once_with(chat("new-2", "new-chat"), LATER)
    assert len(store.all("SELECT * FROM outbox")) == 4


async def test_failed_chat_does_not_advance_checkpoint_or_block_other_buyers(shop, caplog):
    store, market, service = shop
    store.setting("buyer_messages:started_at", START)
    market.buyer_chats = AsyncMock(return_value=[chat(), chat(chat_id="healthy")])
    market.buyer_messages = AsyncMock(
        side_effect=[ConnectionError("private message body"), [message(chat_id="healthy")]]
    )
    with pytest.raises(ConnectionError):
        await service.message_tick()
    assert store.buyer_message_checkpoint("chat") is None
    assert store.buyer_message_checkpoint("healthy")["last_message_id"] == "first"
    assert len(store.all("SELECT * FROM outbox")) == 2
    assert "private message body" not in caplog.text
    market.buyer_messages.side_effect = None
    market.buyer_messages.return_value = [message()]
    await service.message_tick()
    assert len(store.all("SELECT * FROM outbox")) == 4


async def test_queue_and_checkpoint_roll_back_together(shop, monkeypatch):
    store, _, _ = shop
    original = store.notify

    def fail_after_enqueue(key, text):
        original(key, text)
        raise RuntimeError("database failure")

    monkeypatch.setattr(store, "notify", fail_after_enqueue)
    with pytest.raises(RuntimeError):
        store.record_buyer_messages(chat(), [message()], START)
    assert store.buyer_message_checkpoint("chat") is None
    assert store.all("SELECT * FROM outbox") == []
    monkeypatch.setattr(store, "notify", original)
    store.record_buyer_messages(chat(), [message()], START)
    assert len(store.all("SELECT * FROM outbox")) == 2


async def test_buyer_notification_reaches_telegram_with_shop_text_and_chat_link(shop):
    from aiogram import Bot

    store, _, service = shop
    store.shop_label = "🏪 My Shop"
    store.record_buyer_messages(chat(), [message(text="😀" * 5000)], START)
    session = FakeTelegram()
    bot = Bot("98765:test-token", session=session)
    try:
        await flush_notifications(bot, service)
        assert len(session.calls) == 2
        for sent in session.calls:
            assert "🏪 My Shop\n💬 Новое сообщение покупателя" in sent.text
            assert "Buyer <name>" in sent.text
            assert "https://playerok.com/chats/chat" in sent.text
            assert len(sent.text.encode("utf-16-le")) // 2 <= 4096
        assert all(row["sent"] for row in store.all("SELECT * FROM outbox"))
    finally:
        await bot.session.close()


async def test_cancelled_poll_leaves_checkpoint_for_retry(shop):
    store, market, service = shop
    store.setting("buyer_messages:started_at", START)
    market.buyer_chats = AsyncMock(return_value=[chat()])
    market.buyer_messages = AsyncMock(side_effect=asyncio.CancelledError)
    with pytest.raises(asyncio.CancelledError):
        await service.message_tick()
    assert store.buyer_message_checkpoint("chat") is None
    assert store.all("SELECT * FROM outbox") == []


async def test_message_polling_runs_while_order_polling_is_waiting(shop):
    _, _, service = shop
    orders_waiting, messages_polled = asyncio.Event(), asyncio.Event()

    async def blocked_orders():
        orders_waiting.set()
        await asyncio.Event().wait()

    async def messages():
        await orders_waiting.wait()
        messages_polled.set()

    service.tick = blocked_orders
    service.message_tick = messages
    service.bump_tick = AsyncMock()
    platform = ShopPlatform(None, Settings("", (), "", Fernet.generate_key().decode()))
    job = asyncio.create_task(platform._shop_job(service))
    try:
        await asyncio.wait_for(messages_polled.wait(), 2)
    finally:
        job.cancel()
        await asyncio.gather(job, return_exceptions=True)


async def test_corrupt_checkpoint_does_not_block_other_chats_after_batch_read(shop):
    import json

    store, market, service = shop
    store.setting("buyer_messages:started_at", START)
    store.setting("buyer_messages:chat:broken", "not-valid-json")
    market.buyer_chats = AsyncMock(return_value=[chat(chat_id="broken"), chat(chat_id="healthy")])
    market.buyer_messages = AsyncMock(return_value=[message(chat_id="healthy")])
    with pytest.raises(json.JSONDecodeError):
        await service.message_tick()
    market.buyer_messages.assert_awaited_once_with(chat(chat_id="healthy"), START)
    assert store.buyer_message_checkpoint("healthy") is not None
    assert store.setting("buyer_messages:chat:broken") == "not-valid-json"
