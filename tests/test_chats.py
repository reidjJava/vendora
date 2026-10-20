import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from PlayerokAPI.types import Chat, ChatMessage, Page

from shopbot.concurrency import ReadWriteLock
from shopbot.contracts import ResultUnknown, error_payload, raise_remote_error
from shopbot.playerok.commands import CommandWorker
from shopbot.playerok.marketplace import PlayerokMarketplace
from tests.test_miniapp_http import headers
from tests.test_miniapp_http import panel as panel
from tests.test_playerok_adapter import adapter as adapter
from tests.test_playerok_adapter import wire

CHAT = "11111111-1111-4111-8111-111111111111"


def conversation(**extra):
    return {
        "id": CHAT,
        "type": "PM",
        "participants": [{"id": "seller"}, {"id": "buyer", "username": "Buyer"}],
        "unreadMessagesCounter": 2,
        "isTextingAllowed": True,
        "lastMessage": message(),
        **extra,
    }


def message(**extra):
    return {
        "id": "message-2",
        "text": "Hello <script>",
        "user": {"id": "buyer"},
        "createdAt": "2026-10-16T10:00:00Z",
        **extra,
    }


def connection(nodes, has_next=False):
    return {
        "edges": [{"node": node} for node in nodes],
        "pageInfo": {"hasNextPage": has_next, "endCursor": "older"},
    }


async def test_chat_metadata_and_history_load_concurrently(adapter):
    metadata_started, history_started = asyncio.Event(), asyncio.Event()

    async def metadata(target):
        metadata_started.set()
        await history_started.wait()
        return Chat.from_dict(conversation())

    async def history(target, **options):
        history_started.set()
        await metadata_started.wait()
        return Page.from_connection(connection([message()]), ChatMessage)

    adapter._panel_chat = metadata
    adapter._panel_messages = history
    try:
        result = await asyncio.wait_for(adapter.conversation(CHAT), timeout=1)
        assert result["chat"]["id"] == CHAT
        assert result["messages"][0]["id"] == "message-2"
    finally:
        await adapter.close()


async def test_chat_delivery_reads_are_concurrent_and_bounded(adapter):
    active = maximum = 0
    started = asyncio.Event()

    async def delivery(target, deal_id):
        nonlocal active, maximum
        active += 1
        maximum = max(maximum, active)
        if active == 3:
            started.set()
        try:
            await started.wait()
            await asyncio.sleep(0)
            return {"fields": [{"label": "Инструкция", "value": deal_id}]}
        finally:
            active -= 1

    adapter._chat_delivery = delivery
    source = [
        ChatMessage.from_dict(message(id=str(i), text="{{ITEM_PAID}}", deal={"id": str(i)}))
        for i in range(5)
    ]
    rendered = [adapter._chat_message(item, "seller") for item in source]
    try:
        await asyncio.wait_for(
            adapter._chat_deliveries(Chat.from_dict(conversation()), source, rendered), timeout=1
        )
        assert maximum == 3
        assert [item["delivery"]["fields"][0]["value"] for item in rendered] == list(
            map(str, range(5))
        )
    finally:
        await adapter.close()


async def test_chat_list_reads_automation_in_one_batch(shop):
    store, market, service = shop
    ids = [f"chat-{i}" for i in range(30)]
    store.reply_chat_save(ids[0], {"paused": True}, 123)
    store.reply_chat_save(ids[1], {"needs_attention": True}, 123)
    store.setting("replies:first:" + ids[1], "first-message")
    expected = {target: store.reply_chat(target) for target in ids}
    market.conversations = AsyncMock(
        return_value={"chats": [{"id": target} for target in ids], "next_cursor": None}
    )
    queries = []
    store.db.set_trace_callback(queries.append)
    try:
        result = await service.chats()
    finally:
        store.db.set_trace_callback(None)
    assert {chat["id"]: chat["automation"] for chat in result["chats"]} == expected
    assert len([query for query in queries if query.startswith("SELECT")]) == 3


async def test_slow_delivery_does_not_block_messages(adapter, monkeypatch):
    monkeypatch.setattr("shopbot.playerok.marketplace.CHAT_DELIVERY_TIMEOUT", 0.01)

    async def slow_delivery(*args):
        await asyncio.Event().wait()

    adapter._chat_delivery = slow_delivery
    source = [
        ChatMessage.from_dict(message(id=str(i), text="{{ITEM_PAID}}", deal={"id": str(i)}))
        for i in range(5)
    ]
    rendered = [adapter._chat_message(item, "seller") for item in source]
    try:
        await asyncio.wait_for(
            adapter._chat_deliveries(Chat.from_dict(conversation()), source, rendered), timeout=1
        )
        assert all("delivery_error" in item and "delivery" not in item for item in rendered)
    finally:
        await adapter.close()


@pytest.mark.parametrize(
    "data,expected,system,outgoing",
    [
        (message(text="{{ITEM_PAID}}", user=None), "Покупатель оплатил товар.", True, False),
        (
            message(text="{{ITEM_SENT}}", user={"id": "seller"}),
            "Продавец отметил товар как переданный покупателю.",
            True,
            False,
        ),
        (
            message(text="{{DEAL_CONFIRMED}}"),
            "Покупатель подтвердил получение товара. Сделка завершена.",
            True,
            False,
        ),
        (
            message(text="{{NEW_PLATFORM_EVENT}}"),
            "Событие Playerok: NEW_PLATFORM_EVENT",
            True,
            False,
        ),
        (message(text=None, event="CHAT_STARTED"), "Чат открыт.", True, False),
        (
            message(text=None, event="NEW_PLATFORM_EVENT"),
            "Событие Playerok: NEW_PLATFORM_EVENT",
            True,
            False,
        ),
        (
            message(text="Playerok: {{ITEM_PAID}}", user=None),
            "Playerok: Покупатель оплатил товар.",
            True,
            False,
        ),
        (message(text="Обращение принято", user=None), "Обращение принято", True, False),
        (message(text="Где товар?"), "Где товар?", False, False),
        (message(text="Здравствуйте", user={"id": "seller"}), "Здравствуйте", False, True),
        (message(text="Что означает {{ITEM_SENT}}?"), "Что означает {{ITEM_SENT}}?", False, False),
        (
            message(text="{{ITEM_SENT}}", deletedAt="2026-10-16T10:01:00Z"),
            "Сообщение удалено",
            True,
            False,
        ),
    ],
)
def test_playerok_events_are_readable_in_history_and_chat_previews(
    adapter, data, expected, system, outgoing
):
    rendered = PlayerokMarketplace._chat_message(ChatMessage.from_dict(data), "seller")
    assert rendered["text"] == expected
    assert rendered["system"] is system and rendered["outgoing"] is outgoing
    chat = Chat.from_dict(conversation(lastMessage=data))
    assert adapter._conversation_summary(chat)["last_message"] == rendered


def delivered_deal(**extra):
    return {
        "id": "deal",
        "direction": "OUT",
        "status": "SENT",
        "isAutomated": True,
        "chat": {"id": CHAT},
        "item": {
            "id": "snapshot",
            "user": {"id": "seller"},
            "dataFields": [
                {"id": "login", "label": "Логин", "value": "private-login"},
                {"id": "password", "label": "Пароль", "value": "private-password"},
            ],
        },
        **extra,
    }


@pytest.mark.parametrize("event", ["ITEM_SENT", "ITEM_PAID"])
async def test_chat_loads_native_playerok_delivery_from_the_matching_deal(adapter, event, caplog):
    requests = []

    def handler(request):
        value = json.loads(request.content)
        requests.append(value)
        op = value["operationName"]
        if op == "Chat":
            data = {"chat": conversation()}
        elif op == "ChatMessages":
            data = {
                "chatMessages": connection(
                    [
                        message(id="event", text="{{" + event + "}}", deal={"id": "deal"}),
                        message(id="normal", text="Привет"),
                    ]
                )
            }
        else:
            assert op == "Deal" and value["variables"] == {"id": "deal"}
            assert "dataFields" in value["query"]
            data = {"deal": delivered_deal()}
        return httpx.Response(200, json={"data": data})

    client, original = wire(adapter, handler)
    try:
        result = await adapter.conversation(CHAT)
        event_message = next(m for m in result["messages"] if m["id"] == "event")
        assert event_message["delivery"]["fields"] == [
            {"label": "Логин", "value": "private-login"},
            {"label": "Пароль", "value": "private-password"},
        ]
        assert "delivery" not in next(m for m in result["messages"] if m["id"] == "normal")
        assert "private-login" not in caplog.text and "private-password" not in caplog.text
        assert len(requests) == 3
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


@pytest.mark.parametrize("status", ["PAID", "SENT", "CONFIRMED"])
async def test_paid_message_alone_shows_instruction_when_automated_flag_is_false(adapter, status):
    instruction = "Спасибо за покупку! Инструкция:\nhttps://example.test/setup"
    operations = []

    def handler(request):
        body = json.loads(request.content)
        op = body["operationName"]
        operations.append(op)
        if op == "Chat":
            data = {"chat": conversation()}
        elif op == "ChatMessages":
            data = {
                "chatMessages": connection(
                    [
                        message(id="paid", text="{{ITEM_PAID}}", user=None, deal={"id": "deal"}),
                    ]
                )
            }
        else:
            assert op == "Deal"
            assert "isAutomated" not in body["query"]
            data = {
                "deal": delivered_deal(
                    status=status,
                    isAutomated=False,
                    item={
                        "id": "snapshot",
                        "user": {"id": "seller"},
                        "dataFields": [
                            {"id": "instruction", "label": "Инструкция", "value": instruction},
                        ],
                    },
                )
            }
        return httpx.Response(200, json={"data": data})

    client, original = wire(adapter, handler)
    try:
        result = await adapter.conversation(CHAT)
        assert len(result["messages"]) == 1
        assert result["messages"][0]["delivery"] == {
            "deal_id": "deal",
            "fields": [{"label": "Инструкция", "value": instruction}],
        }
        assert operations == ["Chat", "ChatMessages", "Deal"]
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_native_instruction_in_item_comment_is_loaded_with_empty_data_fields(adapter, caplog):
    instruction = (
        "Благодарим вас за покупку, ваша инструкция по установке:\n"
        "https://docs.google.com/document/d/test-instruction/edit?usp=sharing"
    )

    def handler(request):
        body = json.loads(request.content)
        op = body["operationName"]
        if op == "Chat":
            data = {"chat": conversation()}
        elif op == "ChatMessages":
            data = {
                "chatMessages": connection(
                    [
                        message(id="paid", text="{{ITEM_PAID}}", user=None, deal={"id": "deal"}),
                    ]
                )
            }
        else:
            assert op == "Deal" and "id comment user" in body["query"]
            data = {
                "deal": delivered_deal(
                    status="CONFIRMED",
                    isAutomated=False,
                    item={
                        "id": "snapshot",
                        "user": {"id": "seller"},
                        "dataFields": [],
                        "comment": instruction,
                    },
                )
            }
        return httpx.Response(200, json={"data": data})

    client, original = wire(adapter, handler)
    try:
        result = await adapter.conversation(CHAT)
        assert result["messages"][0]["delivery"]["fields"] == [
            {"label": "Информация от продавца", "value": instruction},
        ]
        assert instruction not in caplog.text
        assert "docs.google.com" not in caplog.text
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


@pytest.mark.parametrize("oldest_first", [False, True])
async def test_instruction_is_attached_to_first_payment_before_sent_and_confirmed(
    adapter, oldest_first
):
    instruction = "Инструкция по установке:\nhttps://docs.google.com/document/d/test/edit"
    nodes = [
        message(
            id="paid",
            text="{{ITEM_PAID}}",
            user=None,
            deal={"id": "deal"},
            createdAt="2026-10-16T01:22:00Z",
        ),
        message(
            id="sent",
            text="{{ITEM_SENT}}",
            user={"id": "seller"},
            deal={"id": "deal"},
            createdAt="2026-10-16T01:24:00Z",
        ),
        message(
            id="confirmed",
            text="{{DEAL_CONFIRMED}}",
            deal={"id": "deal"},
            createdAt="2026-10-16T01:25:00Z",
        ),
    ]
    if not oldest_first:
        nodes.reverse()
    deal_queries = []

    def handler(request):
        body = json.loads(request.content)
        if body["operationName"] == "Chat":
            data = {"chat": conversation()}
        elif body["operationName"] == "ChatMessages":
            data = {"chatMessages": connection(nodes)}
        else:
            deal_queries.append(body["variables"])
            item = {
                "id": "snapshot",
                "user": {"id": "seller"},
                "dataFields": [],
                "comment": instruction,
            }
            data = {"deal": delivered_deal(status="CONFIRMED", isAutomated=False, item=item)}
        return httpx.Response(200, json={"data": data})

    client, original = wire(adapter, handler)
    try:
        result = await adapter.conversation(CHAT)
        paid, sent, confirmed = result["messages"]
        assert paid["id"] == "paid" and paid["event"] == "ITEM_PAID"
        assert paid["deal_id"] == "deal"
        assert paid["delivery"]["fields"][0]["value"] == instruction
        assert "delivery" not in sent and "delivery" not in confirmed
        assert deal_queries == [{"id": "deal"}]
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


@pytest.mark.parametrize(
    "comment,expected_count",
    [
        ("Инструкция от продавца", 3),
        ("private-login", 2),
        ("", 2),
        (None, 2),
        ("   ", 2),
    ],
)
async def test_item_comment_complements_structured_fields_without_duplicates(
    adapter, comment, expected_count
):
    item = delivered_deal()["item"]
    item["comment"] = comment
    client, original = wire(
        adapter,
        lambda request: httpx.Response(200, json={"data": {"deal": delivered_deal(item=item)}}),
    )
    try:
        result = await adapter._chat_delivery(CHAT, "deal")
        assert len(result["fields"]) == expected_count
        if expected_count == 3:
            assert result["fields"][-1] == {"label": "Информация от продавца", "value": comment}
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


@pytest.mark.parametrize(
    "override",
    [
        {"chat": {"id": "another-chat"}},
        {"direction": "IN"},
        {"id": "another-deal"},
        {
            "item": {
                "id": "snapshot",
                "user": {"id": "another-seller"},
                "dataFields": [{"id": "secret", "value": "foreign-secret"}],
            }
        },
        {"status": "ROLLED_BACK"},
        {"status": "PENDING"},
        {"status": "FAILED"},
    ],
)
async def test_delivery_data_from_other_chats_shops_and_unpaid_sales_is_rejected(adapter, override):
    client, original = wire(
        adapter,
        lambda request: httpx.Response(200, json={"data": {"deal": delivered_deal(**override)}}),
    )
    try:
        with pytest.raises(ValueError, match="недоступны"):
            await adapter._chat_delivery(CHAT, "deal")
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


@pytest.mark.parametrize(
    "extra,expected",
    [
        (
            {"item": {"id": "snapshot", "user": {"id": "seller"}}, "obtaining": "private-key"},
            [{"label": "Данные товара", "value": "private-key"}],
        ),
        (
            {
                "obtainingFields": [
                    {"id": "login", "label": "Логин", "value": "private-login"},
                    {"id": "key", "label": "Ключ", "value": "private-key"},
                ]
            },
            [
                {"label": "Логин", "value": "private-login"},
                {"label": "Пароль", "value": "private-password"},
                {"label": "Ключ", "value": "private-key"},
            ],
        ),
    ],
)
async def test_obtaining_fields_and_plain_text_are_supported_without_duplicates(
    adapter, extra, expected
):
    client, original = wire(
        adapter,
        lambda request: httpx.Response(200, json={"data": {"deal": delivered_deal(**extra)}}),
    )
    try:
        result = await adapter._chat_delivery(CHAT, "deal")
        assert result["fields"] == expected
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_failed_delivery_fetch_preserves_chat_history(adapter, caplog):
    def handler(request):
        op = json.loads(request.content)["operationName"]
        if op == "Chat":
            data = {"chat": conversation()}
        elif op == "ChatMessages":
            data = {
                "chatMessages": connection(
                    [
                        message(id="event", text="{{ITEM_SENT}}", deal={"id": "deal"}),
                        message(id="normal", text="Привет"),
                    ]
                )
            }
        else:
            return httpx.Response(403, json={"message": "private-secret"})
        return httpx.Response(200, json={"data": data})

    client, original = wire(adapter, handler)
    try:
        result = await adapter.conversation(CHAT)
        event = next(m for m in result["messages"] if m["id"] == "event")
        assert "delivery_error" in event and "delivery" not in event
        assert len(result["messages"]) == 2
        assert "private-secret" not in repr(result) and "private-secret" not in caplog.text
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_installed_sdk_chat_list_history_reply_and_read(adapter):
    requests = []

    def handler(request):
        value = json.loads(request.content)
        requests.append(value)
        operation = value["operationName"]
        if operation == "Chats":
            assert value["variables"]["pagination"] == {"first": 30, "after": "page"}
            data = {
                "chats": connection(
                    [
                        conversation(),
                        conversation(type="SUPPORT"),
                        conversation(participants=[{"id": "other"}, {"id": "buyer"}]),
                        conversation(deals=[{"id": "purchase", "direction": "IN"}]),
                    ],
                    True,
                )
            }
        elif operation == "Chat":
            assert value["variables"] == {"id": CHAT}
            data = {"chat": conversation()}
        elif operation == "ChatMessages":
            assert value["variables"]["filter"] == {"chatId": CHAT}
            assert value["variables"]["pagination"] == {"first": 24, "after": "page"}
            data = {
                "chatMessages": connection(
                    [
                        message(),
                        message(
                            id="message-1",
                            createdAt="2026-10-16T09:00:00Z",
                            user={"id": "seller"},
                            images=[{"id": "image"}],
                        ),
                        message(id="deleted", deletedAt="2026-10-16T11:00:00Z", text="secret"),
                    ],
                    True,
                )
            }
        elif operation == "CreateChatMessage":
            assert value["variables"]["input"] == {"chatId": CHAT, "text": "Reply"}
            data = {"createChatMessage": message(id="reply", user={"id": "seller"}, text="Reply")}
        elif operation == "MarkChatAsRead":
            assert value["variables"]["input"] == {"chatId": CHAT}
            data = {"markChatAsRead": conversation(unreadMessagesCounter=0)}
        else:
            raise AssertionError(operation)
        return httpx.Response(200, json={"data": data})

    client, original = wire(adapter, handler)
    try:
        chats = await adapter.conversations("page")
        assert len(chats["chats"]) == 1
        assert chats["chats"][0]["unread"] == 2 and chats["next_cursor"] == "older"
        history = await adapter.conversation(CHAT, "page")
        assert history["messages"][0]["outgoing"] and history["messages"][0]["attachment"]
        assert (
            next(m for m in history["messages"] if m["id"] == "deleted")["text"]
            == "Сообщение удалено"
        )
        assert "secret" not in repr(history)
        assert history["next_cursor"] == "older"
        assert (await adapter.reply(CHAT, " Reply "))["id"] == "reply"
        await adapter.read_conversation(CHAT)
        assert sum(r["operationName"] == "CreateChatMessage" for r in requests) == 1
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


@pytest.mark.parametrize(
    "extra",
    [
        {"participants": [{"id": "stranger"}, {"id": "buyer"}]},
        {"type": "SUPPORT"},
        {"deals": [{"id": "purchase", "direction": "IN"}]},
    ],
)
async def test_foreign_support_and_purchase_chats_cannot_be_read_or_written(adapter, extra):
    operations = []

    def handler(request):
        operation = json.loads(request.content)["operationName"]
        operations.append(operation)
        assert operation == "Chat"
        return httpx.Response(200, json={"data": {"chat": conversation(**extra)}})

    client, original = wire(adapter, handler)
    try:
        for action in [
            adapter.conversation(CHAT),
            adapter.reply(CHAT, "Reply"),
            adapter.read_conversation(CHAT),
        ]:
            with pytest.raises(ValueError, match="недоступна"):
                await action
        assert operations == ["Chat"] * 3
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_send_timeout_is_unknown_and_never_retried(adapter):
    sends = []

    def handler(request):
        operation = json.loads(request.content)["operationName"]
        if operation == "Chat":
            return httpx.Response(200, json={"data": {"chat": conversation()}})
        sends.append(operation)
        raise httpx.ReadTimeout("response lost", request=request)

    client, original = wire(adapter, handler)
    try:
        with pytest.raises(ResultUnknown) as caught:
            await adapter.reply(CHAT, "Reply")
        payload = error_payload(caught.value)
        assert payload == {"code": "ResultUnknown"}
        with pytest.raises(ResultUnknown):
            raise_remote_error(payload)
        assert sends == ["CreateChatMessage"]
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_texting_disabled_rejects_reply(adapter):
    client, original = wire(
        adapter,
        lambda request: httpx.Response(
            200, json={"data": {"chat": conversation(isTextingAllowed=False)}}
        ),
    )
    try:
        with pytest.raises(ValueError, match="запретил"):
            await adapter.reply(CHAT, "Reply")
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_chat_http_auth_validation_and_no_retry(panel):
    client, platform = panel
    service = platform.service
    service.chats = AsyncMock(return_value={"chats": [], "next_cursor": None})
    service.chat_history = AsyncMock(return_value={"messages": [], "chat": {"id": CHAT}})
    service.reply = AsyncMock(return_value={"id": "sent"})
    service.read_chat = AsyncMock()
    base = f"/api/shops/1/chats/{CHAT}"
    for actor, shop in [(456, 1), (123, 2)]:
        path = f"/api/shops/{shop}/chats/{CHAT}"
        assert (await client.get(path, headers=headers(actor))).status == 403
        assert (
            await client.post(path + "/messages", json={"text": "Hello"}, headers=headers(actor))
        ).status == 403
    assert not service.reply.called and not service.chat_history.called
    assert (await client.get("/api/shops/1/chats?cursor=page", headers=headers())).status == 200
    service.chats.assert_awaited_once_with(cursor="page")
    assert (await client.get(base + "?cursor=older", headers=headers())).status == 200
    service.chat_history.assert_awaited_once_with(CHAT, cursor="older")
    for text in [None, "", "  ", 123, "x" * 4001]:
        assert (
            await client.post(base + "/messages", json={"text": text}, headers=headers())
        ).status == 400
    assert (await client.get("/api/shops/1/chats/bad-id", headers=headers())).status == 400
    assert (await client.get(base + "?cursor=", headers=headers())).status == 400
    assert (
        await client.post(base + "/messages", json={"text": " Reply "}, headers=headers())
    ).status == 201
    service.reply.assert_awaited_once_with(CHAT, "Reply")
    assert (await client.post(base + "/read", json={}, headers=headers())).status == 200
    service.read_chat.assert_awaited_once_with(CHAT)
    service.reply.side_effect = ResultUnknown("response lost")
    response = await client.post(base + "/messages", json={"text": "Hello"}, headers=headers())
    assert response.status == 503
    assert "неизвестен" in (await response.json())["error"]


@pytest.mark.parametrize(
    "operation,method",
    [
        ("shop.chats", "chats"),
        ("shop.chat", "chat_history"),
        ("shop.reply", "reply"),
        ("shop.chat_read", "read_chat"),
        ("shop.chat_deal", "chat_deal"),
        ("shop.chat_deal_action", "chat_deal_action"),
        ("shop.account_snapshot", "account_snapshot"),
        ("shop.seller_reviews", "seller_reviews"),
    ],
)
async def test_chat_worker_rechecks_actor_access_after_waiting_for_control_lock(operation, method):
    remote = AsyncMock(return_value={"ok": True})
    service = SimpleNamespace(active=True, control_lock=ReadWriteLock())
    setattr(service, method, remote)
    platform = SimpleNamespace(
        service_for=AsyncMock(return_value=service), registry=SimpleNamespace(managed=AsyncMock())
    )
    queue = SimpleNamespace(payload=lambda row: {}, begin=lambda request: True)
    worker = CommandWorker(platform, queue)
    row = {"id": "request", "owner_id": 123, "store_id": 1, "operation": operation}
    assert await worker.execute(row) == {"ok": True}
    platform.service_for.assert_awaited_once_with(123, 1)
    platform.registry.managed.assert_awaited_once_with(123, 1)
    remote.reset_mock()
    await service.control_lock.acquire()
    task = asyncio.create_task(worker.execute(row))
    await asyncio.sleep(0)
    platform.registry.managed.side_effect = ValueError("Доступ отозван")
    service.control_lock.release()
    with pytest.raises(ValueError, match="отозван"):
        await task
    remote.assert_not_awaited()


async def test_history_only_loads_annotations_for_visible_messages(shop, monkeypatch):
    store, market, service = shop
    market.conversation = AsyncMock(
        return_value={
            "chat": {"id": CHAT},
            "messages": [{"id": "visible", "text": "Reply"}],
            "next_cursor": "older",
        }
    )
    annotations = AsyncMock(return_value={"visible": "Greeting"})
    monkeypatch.setattr(service.store, "reply_annotations", annotations)
    result = await service.chat_history(CHAT)
    annotations.assert_awaited_once_with(CHAT, ["visible"])
    assert result["messages"][0]["automation_rule"] == "Greeting"


def test_empty_history_does_not_query_annotations(shop):
    store, _, _ = shop
    queries = []
    store.db.set_trace_callback(queries.append)
    try:
        assert store.reply_annotations(CHAT, []) == {}
    finally:
        store.db.set_trace_callback(None)
    assert queries == []


async def test_chat_list_query_only_loads_current_page_without_total_count(adapter):
    def handler(request):
        body = json.loads(request.content)
        assert body["operationName"] == "Chats"
        assert "totalCount" not in body["query"]
        assert "avatarURL" not in body["query"]
        assert body["variables"]["pagination"] == {"first": 30, "after": "page"}
        return httpx.Response(200, json={"data": {"chats": connection([conversation()])}})

    client, original = wire(adapter, handler)
    try:
        data = await adapter.conversations("page")
        assert data["chats"][0]["buyer"] == "Buyer"
        assert data["chats"][0]["unread"] == 2
        assert data["next_cursor"] is None
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()
