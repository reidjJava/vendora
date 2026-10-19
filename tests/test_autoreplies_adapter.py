import json
from unittest.mock import AsyncMock

import httpx
import pytest

from shopbot.domain import BuyerChat, Sale
from tests.test_chats import CHAT, connection, message
from tests.test_playerok_adapter import adapter as adapter
from tests.test_playerok_adapter import wire

BOUNDARY = "2026-10-16T10:00:00+00:00"
CHAT_SNAPSHOT = BuyerChat(CHAT, "buyer", "Иван", "new", BOUNDARY)


async def test_initial_scan_proves_first_message_even_beyond_activation_boundary(adapter):
    operations = []

    def handler(request):
        payload = json.loads(request.content)
        assert payload["operationName"] == "ChatMessages"
        cursor = payload["variables"]["pagination"].get("after")
        operations.append(cursor)
        page = (
            connection([message(id="new", text="Как войти?")], has_next=True)
            if cursor is None
            else connection(
                [
                    message(id="old", text="Старое приветствие", createdAt="2026-10-15T10:00:00Z"),
                ]
            )
        )
        return httpx.Response(200, json={"data": {"chatMessages": page}})

    client, original = wire(adapter, handler)
    try:
        result = await adapter.automation_events(CHAT_SNAPSHOT, BOUNDARY)
        assert operations == [None, "older"]
        assert result["first_message_id"] == "old"
        assert len(result["events"]) == 1 and not result["events"][0]["first"]
        assert result["events"][0]["key"] == "message:new"
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_new_buyer_in_existing_seller_only_chat_is_a_verified_first_message(adapter):
    def handler(request):
        return httpx.Response(
            200,
            json={
                "data": {
                    "chatMessages": connection(
                        [
                            message(id="new", text="Привет"),
                            message(
                                id="seller", user={"id": "seller"}, createdAt="2026-10-15T10:00:00Z"
                            ),
                        ]
                    )
                }
            },
        )

    client, original = wire(adapter, handler)
    try:
        result = await adapter.automation_events(CHAT_SNAPSHOT, BOUNDARY, initialized=True)
        assert result["first_message_id"] == "new" and result["events"][0]["first"]
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_own_bulk_auto_system_and_deleted_messages_cannot_trigger_replies(adapter):
    def handler(request):
        return httpx.Response(
            200,
            json={
                "data": {
                    "chatMessages": connection(
                        [
                            message(id="new", text="Новое сообщение"),
                            message(id="auto", text="Бот", isAutoResponse=True),
                            message(id="bulk", text="Рассылка", isBulkMessaging=True),
                            message(id="system", text="{{ITEM_PAID}}"),
                            message(id="deleted", deletedAt="2026-10-16T11:00:00Z"),
                            message(
                                id="manual", text="PRIVATE-DELIVERY-DATA", user={"id": "seller"}
                            ),
                        ]
                    )
                }
            },
        )

    client, original = wire(adapter, handler)
    try:
        result = await adapter.automation_events(
            CHAT_SNAPSHOT, BOUNDARY, initialized=True, first_message_id="old"
        )
        assert {row["kind"] for row in result["events"]} == {"message", "manual"}
        assert len(result["events"]) == 2
        manual = next(row for row in result["events"] if row["kind"] == "manual")
        assert "text" not in manual and "PRIVATE" not in str(manual)
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


@pytest.mark.parametrize(
    "code,status,problem,expected",
    [
        ("ITEM_PAID", "PAID", False, "paid"),
        ("ITEM_PAID", "FAILED", False, None),
        ("DEAL_ROLLED_BACK", "ROLLED_BACK", False, "refund"),
        ("DEAL_ROLLED_BACK", "PAID", False, None),
        ("DEAL_CONFIRMED", "CONFIRMED", False, "completed"),
        ("DEAL_HAS_PROBLEM", "PAID", True, "problem"),
        ("DEAL_HAS_PROBLEM", "PAID", False, None),
    ],
)
async def test_lifecycle_events_require_verified_seller_owned_deal(
    adapter, code, status, problem, expected
):
    def handler(request):
        return httpx.Response(
            200,
            json={
                "data": {
                    "chatMessages": connection(
                        [
                            message(
                                id="new", text="{{" + code + "}}", user=None, deal={"id": "order"}
                            ),
                        ]
                    )
                }
            },
        )

    adapter.sale = AsyncMock(
        return_value=Sale(
            "order", "verified-original-lot", CHAT, "Иван", 100, status, BOUNDARY, True, problem
        )
    )
    client, original = wire(adapter, handler)
    try:
        result = await adapter.automation_events(CHAT_SNAPSHOT, BOUNDARY)
        if expected:
            assert len(result["events"]) == 1 and result["events"][0]["kind"] == expected
            assert result["events"][0]["item_id"] == "verified-original-lot"
        else:
            assert result["events"] == []
        adapter.sale.assert_awaited_once_with("order")
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()
