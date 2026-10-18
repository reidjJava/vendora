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
from tests.test_chats import CHAT, connection, conversation, message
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


@pytest.mark.parametrize("finished", [False, True])
async def test_deal_card_reads_problem_types_in_small_complete_pages(adapter, finished):
    pages = []

    def handler(request):
        body = json.loads(request.content)
        op = body["operationName"]
        if op == "Chat":
            data = {"chat": conversation()}
        elif op == "Deal":
            data = {"deal": deal_node(status="CONFIRMED" if finished else "PAID")}
        else:
            assert op == "MessageTemplates"
            variables = body["variables"]
            assert variables["filter"] == {
                "type": "FINISHED_DEAL_PROBLEM" if finished else "ACTIVE_DEAL_PROBLEM"
            }
            pages.append(variables["pagination"])
            if variables["pagination"]["first"] > 24:
                return httpx.Response(403, json={"message": "Forbidden"})
            older = "after" in variables["pagination"]
            data = {
                "messageTemplates": connection(
                    [{"id": "second" if older else "first", "title": "Причина"}], not older
                )
            }
        return httpx.Response(200, json={"data": data})

    client, original = wire(adapter, handler)
    try:
        result = await adapter.chat_deal(CHAT, DEAL)
        assert [row["id"] for row in result["problem_types"]] == ["first", "second"]
        assert "problem" in result["actions"]
        assert pages == [{"first": 24}, {"first": 24, "after": "older"}]
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_forbidden_problem_types_do_not_block_deal_card(adapter):
    def handler(request):
        op = json.loads(request.content)["operationName"]
        if op == "MessageTemplates":
            return httpx.Response(403, json={"message": "Forbidden"})
        data = {"chat": conversation()} if op == "Chat" else {"deal": deal_node()}
        return httpx.Response(200, json={"data": data})

    client, original = wire(adapter, handler)
    try:
        result = await adapter.chat_deal(CHAT, DEAL)
        assert result["id"] == DEAL
        assert result["actions"] == ["sent", "refund"]
        assert "notice" in result and "problem_types" not in result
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
            if "reportProblemEnabled" in body["query"] or access == "denied":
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


@pytest.mark.parametrize("action", ["sent", "refund", "problem"])
@pytest.mark.parametrize("timeout", [False, True])
async def test_deal_actions_check_live_ownership_and_never_retry_mutations(
    adapter, action, timeout
):
    mutations = []
    reason = "44444444-4444-4444-8444-444444444444"

    def handler(request):
        body = json.loads(request.content)
        op = body["operationName"]
        if op == "Chat":
            data = {"chat": conversation()}
        elif op == "Deal":
            data = {"deal": deal_node()}
        elif op == "MessageTemplates":
            data = {"messageTemplates": connection([{"id": reason, "title": "Причина"}])}
        else:
            mutations.append(body)
            if timeout:
                raise httpx.ReadTimeout("response lost", request=request)
            if action == "problem":
                assert body["variables"]["input"] == {
                    "dealId": DEAL,
                    "problemTypeId": reason,
                    "description": "Problem",
                }
                data = {"reportDealProblem": deal_node(hasProblem=True)}
            else:
                status = "SENT" if action == "sent" else "ROLLED_BACK"
                assert body["variables"]["input"] == {"id": DEAL, "status": status}
                data = {"updateDeal": deal_node(status=status)}
        return httpx.Response(200, json={"data": data})

    client, original = wire(adapter, handler)
    try:
        call = adapter.chat_deal_action(CHAT, DEAL, action, problem_type=reason, text="Problem")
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
