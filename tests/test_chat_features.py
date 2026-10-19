import base64
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from PlayerokAPI.exceptions import ForbiddenError
from PlayerokAPI.types import ChatMessage

from shopbot.chat import chat_reply
from shopbot.contracts import ResultUnknown
from shopbot.playerok.marketplace import PlayerokMarketplace
from tests.test_chats import CHAT, conversation, message
from tests.test_miniapp_http import headers
from tests.test_miniapp_http import panel as panel
from tests.test_playerok_adapter import adapter as adapter
from tests.test_playerok_adapter import wire

MESSAGE = "22222222-2222-4222-8222-222222222222"
DEAL = "33333333-3333-4333-8333-333333333333"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
IMAGE = {"name": "image.png", "data": base64.b64encode(PNG).decode()}


def test_chat_images_do_not_duplicate_legacy_links_with_different_urls():
    images = [
        {"id": "first", "url": "https://cdn.example/first.png", "filename": "first.png"},
        {"id": "second", "url": "https://cdn.example/second.png", "filename": "second.png"},
    ]
    data = message(
        images=images,
        imageLinks=["https://legacy.example/first.png", "https://legacy.example/second.png"],
    )
    result = PlayerokMarketplace._chat_message(ChatMessage.from_dict(data), "seller")
    assert result["attachments"] == [
        {"url": image["url"], "name": image["filename"], "kind": "image"}
        for image in images
    ]


@pytest.mark.parametrize("images", [[], [{"id": "invalid", "url": "javascript:alert(1)"}]])
def test_chat_images_fall_back_to_safe_unique_legacy_links(images):
    data = message(
        images=images,
        imageLinks=[
            "https://cdn.example/screenshot.png",
            "https://cdn.example/screenshot.png",
            "javascript:alert(1)",
        ],
    )
    result = PlayerokMarketplace._chat_message(ChatMessage.from_dict(data), "seller")
    assert result["attachments"] == [
        {"url": "https://cdn.example/screenshot.png", "name": "Вложение", "kind": "image"}
    ]


def test_system_event_preserves_deal_media_buttons_and_removes_deleted_content(adapter):
    data = message(
        text="{{ITEM_SENT_AUTOMATICALLY}}",
        images=[{"id": "image", "url": "https://cdn.example/image.png"}],
        imageLinks=["https://cdn.example/image.png", "javascript:alert(1)"],
        file={"id": "file", "url": "https://cdn.example/file.pdf", "filename": "Инструкция.pdf"},
        buttons=[
            {"text": "Подробнее", "type": "REDIRECT", "url": "https://example.com/help"},
            {"text": "Unsafe", "url": "javascript:alert(1)"},
        ],
        deal={
            "id": DEAL,
            "status": "SENT",
            "item": {"id": "item", "name": "Аккаунт", "price": 100},
        },
    )
    result = PlayerokMarketplace._chat_message(ChatMessage.from_dict(data), "seller")
    assert "автоматически передал" in result["text"]
    assert result["deal"]["name"] == "Аккаунт"
    assert [item["kind"] for item in result["attachments"]] == ["image", "file"]
    assert result["buttons"][1]["url"] is None
    deleted = PlayerokMarketplace._chat_message(
        ChatMessage.from_dict({**data, "deletedAt": "2026-10-18T12:00:00Z"}), "seller"
    )
    assert "cdn.example" not in repr(deleted) and "deal" not in deleted
    assert deleted["text"] == "Сообщение удалено"


@pytest.mark.parametrize(
    "images",
    [
        [{"name": "x", "data": "garbage"}],
        [{"name": "x", "data": base64.b64encode(b"<svg/>").decode()}],
        [IMAGE] * 5,
        {},
        "bad",
    ],
)
def test_invalid_image_payloads_cannot_reach_playerok(images):
    with pytest.raises(ValueError):
        chat_reply("hello", images)


async def test_images_use_sdk_multipart_and_one_send_without_text(adapter, caplog):
    operations = []

    def handler(request):
        if "multipart/form-data" in request.headers.get("content-type", ""):
            operations.append("UploadChatImage")
            assert PNG in request.content
            assert b'"chatId": "' + CHAT.encode() in request.content
            data = {"uploadChatImageIntoTemporaryStore": {"id": "uploaded"}}
        else:
            body = json.loads(request.content)
            operations.append(body["operationName"])
            if body["operationName"] == "Chat":
                data = {"chat": conversation()}
            else:
                assert body["variables"]["input"] == {"chatId": CHAT, "imagesIds": ["uploaded"]}
                data = {
                    "createChatMessage": message(
                        id=MESSAGE,
                        text=None,
                        user={"id": "seller"},
                        images=[{"id": "uploaded", "url": "https://cdn.example/x"}],
                    )
                }
        return httpx.Response(200, json={"data": data})

    client, original = wire(adapter, handler)
    try:
        result = await adapter.reply(CHAT, "", images=[IMAGE])
        assert result["attachments"][0]["url"] == "https://cdn.example/x"
        assert operations == ["Chat", "UploadChatImage", "CreateChatMessage"]
        assert IMAGE["data"] not in caplog.text
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


def deal_node(**extra):
    return {
        "id": DEAL,
        "direction": "OUT",
        "status": "PAID",
        "reportProblemEnabled": True,
        "item": {"id": "item", "name": "Test", "price": 100, "user": {"id": "seller"}},
        "chat": {"id": CHAT},
        **extra,
    }


@pytest.mark.parametrize(
    "status,automated,has_problem,actions",
    [
        ("PAID", False, False, ["sent", "refund"]),
        ("SENT", False, False, ["refund"]),
        ("PAID", True, False, ["refund"]),
        ("CONFIRMED", False, False, []),
        ("ROLLED_BACK", False, False, []),
        ("SENT", False, True, []),
    ],
)
async def test_seller_card_only_offers_seller_actions_without_buyer_problem_requests(
    adapter, status, automated, has_problem, actions
):
    operations = []

    def handler(request):
        body = json.loads(request.content)
        operations.append(body["operationName"])
        if body["operationName"] == "Chat":
            data = {"chat": conversation()}
        else:
            assert body["operationName"] == "Deal"
            assert "reportProblemEnabled" not in body["query"]
            data = {"deal": deal_node(status=status, isAutomated=automated, hasProblem=has_problem)}
        return httpx.Response(200, json={"data": data})

    client, original = wire(adapter, handler)
    try:
        result = await adapter.chat_deal(CHAT, DEAL)
        assert result["actions"] == actions
        assert "problem_types" not in result
        assert operations == ["Chat", "Deal"]
        operations.clear()
        with pytest.raises(ValueError, match="действие продавца"):
            await adapter.chat_deal_action(CHAT, DEAL, "problem")
        assert operations == []
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


@pytest.mark.parametrize("access", ["own", "foreign", "denied"])
async def test_restricted_deal_details_fall_back_to_verified_read_only_core(adapter, access):
    operations = []

    def handler(request):
        body = json.loads(request.content)
        op = body["operationName"]
        operations.append(op)
        if op == "Chat":
            data = {"chat": conversation()}
        elif op == "Deal":
            if "statusDescription" in body["query"] or access == "denied":
                return httpx.Response(403, json={"message": "Forbidden"})
            data = {"deal": deal_node(chat={"id": "foreign" if access == "foreign" else CHAT})}
        else:
            pytest.fail("A limited card must not request reasons or execute mutations")
        return httpx.Response(200, json={"data": data})

    client, original = wire(adapter, handler)
    try:
        if access == "denied":
            with pytest.raises(ForbiddenError):
                await adapter.chat_deal(CHAT, DEAL)
        elif access == "foreign":
            with pytest.raises(ValueError, match="недоступна"):
                await adapter.chat_deal(CHAT, DEAL)
        else:
            result = await adapter.chat_deal(CHAT, DEAL)
            assert result["id"] == DEAL and result["status"] == "PAID"
            assert result["actions"] == [] and "notice" in result
            with pytest.raises(ValueError, match="недоступно"):
                await adapter.chat_deal_action(CHAT, DEAL, "refund")
        assert set(operations) == {"Chat", "Deal"}
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


@pytest.mark.parametrize(
    "action,initial_status", [("sent", "PAID"), ("refund", "PAID"), ("refund", "SENT")]
)
@pytest.mark.parametrize("timeout", [False, True])
async def test_deal_actions_check_live_ownership_and_never_retry_mutations(
    adapter, action, initial_status, timeout
):
    mutations = []

    def handler(request):
        body = json.loads(request.content)
        op = body["operationName"]
        if op == "Chat":
            data = {"chat": conversation()}
        elif op == "Deal":
            data = {"deal": deal_node(status=initial_status)}
        else:
            mutations.append(body)
            if timeout:
                raise httpx.ReadTimeout("response lost", request=request)
            status = "SENT" if action == "sent" else "ROLLED_BACK"
            assert body["variables"]["input"] == {"id": DEAL, "status": status}
            data = {"updateDeal": deal_node(status=status)}
        return httpx.Response(200, json={"data": data})

    client, original = wire(adapter, handler)
    try:
        call = adapter.chat_deal_action(CHAT, DEAL, action)
        if timeout:
            with pytest.raises(ResultUnknown):
                await call
        else:
            result = await call
            assert result["id"] == DEAL
        assert len(mutations) == 1
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


@pytest.mark.parametrize(
    "extra",
    [
        {"chat": {"id": "foreign"}},
        {"direction": "IN"},
        {"item": {"id": "item", "user": {"id": "foreign"}}},
    ],
)
async def test_foreign_deal_in_authorized_chat_is_rejected(adapter, extra):
    def handler(request):
        op = json.loads(request.content)["operationName"]
        assert op in {"Chat", "Deal"}
        data = {"chat": conversation()} if op == "Chat" else {"deal": deal_node(**extra)}
        return httpx.Response(200, json={"data": data})

    client, original = wire(adapter, handler)
    try:
        with pytest.raises(ValueError, match="недоступна"):
            await adapter.chat_deal_action(CHAT, DEAL, "refund")
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


@pytest.mark.parametrize("image_size", [len(PNG), 3 * 1024 * 1024])
async def test_http_chat_features_preserve_auth_and_validate_before_command(panel, image_size):
    client, platform = panel
    service = platform.service
    service.reply = AsyncMock(return_value={"id": MESSAGE})
    service.chat_deal = AsyncMock(return_value={"id": DEAL})
    service.chat_deal_action = AsyncMock(return_value={"id": DEAL})
    image = {"name": "image.png", "data": base64.b64encode(PNG.ljust(image_size, b"\0")).decode()}
    base = f"/api/shops/1/chats/{CHAT}"
    assert (
        await client.post(
            base + "/messages", json={"text": "", "images": [image]}, headers=headers()
        )
    ).status == 201
    service.reply.assert_awaited_once_with(CHAT, "", images=[image])
    assert (
        await client.patch(base + "/messages/" + MESSAGE, json={"text": "Edit"}, headers=headers())
    ).status == 404
    assert (
        await client.delete(base + "/messages/" + MESSAGE, json={}, headers=headers())
    ).status == 404
    assert (await client.get(base + "/deals/" + DEAL, headers=headers(456))).status == 403
    assert (
        await client.post(
            base + "/deals/" + DEAL + "/actions", json={"action": "refund"}, headers=headers(456)
        )
    ).status == 403
    service.chat_deal_action.assert_not_awaited()
    for payload in (
        {"action": "problem"},
        {"action": "problem", "problem_type": DEAL, "text": "Описание"},
        {"action": "refund", "problem_type": DEAL, "text": "Описание"},
    ):
        assert (
            await client.post(base + "/deals/" + DEAL + "/actions", json=payload, headers=headers())
        ).status == 400
    service.chat_deal_action.assert_not_awaited()
    assert (
        await client.post(
            base + "/deals/" + DEAL + "/actions", json={"action": "arbitrary"}, headers=headers()
        )
    ).status == 400
    assert (
        await client.post(
            base + "/messages",
            json={"text": "", "images": [{"name": "bad", "data": "bad"}]},
            headers=headers(),
        )
    ).status == 400


async def test_inflight_delivery_prevents_deal_changes_without_touching_receipts(shop):
    from tests.conftest import stocked

    store, market, service = shop
    _, sale = await stocked(shop)
    store.reserve(sale)
    market.chat_deal_action = AsyncMock()
    with pytest.raises(ValueError, match="незавершённая выдача"):
        await service.chat_deal_action(sale.chat_id, sale.id, "refund", actor=123)
    market.chat_deal_action.assert_not_awaited()
