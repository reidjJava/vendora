import json
from unittest.mock import AsyncMock

import httpx
import pytest
from aiogram import Bot
from PlayerokAPI.types import Deal

from shopbot.domain import BuyerChat, BuyerMessage
from shopbot.telegram.notifications import flush_notifications
from tests.test_chats import CHAT, connection, message
from tests.test_playerok_adapter import adapter as adapter
from tests.test_playerok_adapter import wire
from tests.test_telegram import FakeTelegram

SINCE = "2026-10-16T09:00:00+00:00"
AT = "2026-10-16T10:00:00+00:00"


@pytest.mark.parametrize(
    "kind,code", [("problem", "DEAL_HAS_PROBLEM"), ("refund", "DEAL_ROLLED_BACK")]
)
@pytest.mark.parametrize("template", [False, True])
async def test_platform_deal_events_are_verified_and_returned_as_notifications(
    adapter, kind, code, template
):
    data = message(
        id="event",
        user=None,
        text="{{" + code + "}}" if template else None,
        event=None if template else code,
        deal={"id": "deal"},
    )

    def handler(request):
        body = json.loads(request.content)
        assert body["operationName"] == "ChatMessages"
        assert "deal {" in body["query"]
        return httpx.Response(200, json={"data": {"chatMessages": connection([data])}})

    adapter._deal = AsyncMock(
        return_value=Deal.from_dict(
            {
                "id": "deal",
                "chat": {"id": CHAT},
                "direction": "OUT",
                "status": "ROLLED_BACK",
                "hasProblem": True,
                "item": {"id": "item", "name": "Аккаунт", "user": {"id": "seller"}},
            }
        )
    )
    client, original = wire(adapter, handler)
    try:
        result = await adapter.buyer_messages(BuyerChat(CHAT, "buyer", "Buyer", "event", AT), SINCE)
        assert len(result) == 1 and result[0].kind == kind
        assert "Аккаунт" in result[0].text and "deal" in result[0].text
        adapter._deal.assert_awaited_once_with("deal")
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


@pytest.mark.parametrize(
    "change",
    [
        {"chat": {"id": "foreign"}},
        {"direction": "IN"},
        {"item": {"id": "item", "user": {"id": "other"}}},
        {"hasProblem": False},
    ],
)
async def test_unverified_disputes_never_create_notifications(adapter, change):
    data = message(id="event", text="{{DEAL_HAS_PROBLEM}}", deal={"id": "deal"})
    client, original = wire(
        adapter,
        lambda request: httpx.Response(200, json={"data": {"chatMessages": connection([data])}}),
    )
    adapter._deal = AsyncMock(
        return_value=Deal.from_dict(
            {
                "id": "deal",
                "chat": {"id": CHAT},
                "direction": "OUT",
                "hasProblem": True,
                "item": {"id": "item", "user": {"id": "seller"}},
                **change,
            }
        )
    )
    try:
        assert (
            await adapter.buyer_messages(BuyerChat(CHAT, "buyer", "Buyer", "event", AT), SINCE)
            == []
        )
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


@pytest.mark.parametrize(
    "kind,title",
    [
        ("problem", "Открыт спор по сделке"),
        ("refund", "Выполнен возврат покупателю"),
    ],
)
async def test_deal_notification_reaches_telegram_once_without_auto_replies(shop, kind, title):
    store, market, service = shop
    service.store.store_id = 1
    store.shop_label = "🏪 ElysiumStore1"
    store.setting("buyer_messages:started_at", SINCE)
    assert not store.reply_settings()["enabled"]
    event = BuyerMessage("event", CHAT, "Buyer", "Товар: Аккаунт\nСделка: deal", AT, kind=kind)
    market.buyer_chats = AsyncMock(return_value=[BuyerChat(CHAT, "buyer", "Buyer", "event", AT)])
    market.buyer_messages = AsyncMock(return_value=[event])
    await service.message_tick()
    # Inclusive history boundaries can replay events when a newer message arrives.
    market.buyer_chats.return_value = [BuyerChat(CHAT, "buyer", "Buyer", "later", AT)]
    await service.message_tick()
    assert len(store.all("SELECT * FROM outbox")) == 2  # Two recipients, one event each.
    session = FakeTelegram()
    bot = Bot("98765:test-token", session=session)
    try:
        await flush_notifications(bot, service, miniapp_url="https://panel.example")
        await flush_notifications(bot, service, miniapp_url="https://panel.example")
        assert len(session.calls) == 2
        for sent in session.calls:
            assert title in sent.text and "ElysiumStore1" in sent.text and "Аккаунт" in sent.text
            buttons = sent.reply_markup.inline_keyboard
            assert buttons[1][0].url == "https://playerok.com/chats/" + CHAT
    finally:
        await bot.session.close()
