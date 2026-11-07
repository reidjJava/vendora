import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from PlayerokAPI import Account
from PlayerokAPI.exceptions import ForbiddenError, NotFoundError, RequestTimeoutError

from shopbot.config import Settings
from shopbot.domain import BuyerChat, Promotion, Sale
from shopbot.playerok.http import install_playerok_trace
from shopbot.playerok.marketplace import PlayerokMarketplace


@pytest.fixture
def adapter():
    settings = Settings("123:fake", (123,), "fake-playerok-token", "unused", mode="live")
    market = PlayerokMarketplace(settings)
    market.seller_id = "seller"
    return market


def wire(market, handler):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    old_account = market.account
    market.account = Account(token="fake-playerok-token", client=client, retries=0)
    install_playerok_trace(client, context="marketplace", store_id=market.store_id)
    return client, old_account



async def test_delivery_messages_to_same_chat_are_paced(adapter, monkeypatch):
    monkeypatch.setattr(
        "shopbot.playerok.marketplace.CHAT_DELIVERY_SEND_GAP_SECONDS", 0.05
    )
    sent_at = []

    async def send_message(chat_id, text):
        sent_at.append((chat_id, text, asyncio.get_running_loop().time()))
        return SimpleNamespace(id=f"message-{len(sent_at)}")

    monkeypatch.setattr(adapter.account, "send_message", send_message)
    sale = Sale("deal-1", "item-1", "chat-1", "buyer", 100, "PAID", "", True)
    first, second = await asyncio.gather(
        adapter.send_delivery(sale, "part 1"), adapter.send_delivery(sale, "part 2")
    )
    assert (first, second) == ("message-1", "message-2")
    assert [text for _, text, _ in sent_at] == ["part 1", "part 2"]
    assert sent_at[1][2] - sent_at[0][2] >= 0.045


async def test_delivery_pacing_does_not_block_other_chats(adapter, monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()

    async def send_message(chat_id, text):
        if chat_id == "chat-a":
            entered.set()
            await release.wait()
        return SimpleNamespace(id=f"message-{chat_id}")

    monkeypatch.setattr(adapter.account, "send_message", send_message)
    first = Sale("deal-a", "item", "chat-a", "buyer", 100, "PAID", "", True)
    second = Sale("deal-b", "item", "chat-b", "buyer", 100, "PAID", "", True)
    ongoing = asyncio.create_task(adapter.send_delivery(first, "first"))
    try:
        await asyncio.wait_for(entered.wait(), timeout=1)
        result = await asyncio.wait_for(adapter.send_delivery(second, "second"), timeout=1)
        assert result == "message-chat-b"
    finally:
        release.set()
        assert await asyncio.wait_for(ongoing, timeout=1) == "message-chat-a"


async def test_delivery_not_found_is_not_replayed(adapter, monkeypatch):
    attempts = 0

    async def send_message(chat_id, text):
        nonlocal attempts
        attempts += 1
        raise NotFoundError("temporary chat not found")

    monkeypatch.setattr(adapter.account, "send_message", send_message)
    sale = Sale("deal-1", "item-1", "chat-1", "buyer", 100, "PAID", "", True)
    with pytest.raises(NotFoundError):
        await adapter.send_delivery(sale, "private delivery")
    assert attempts == 1


@pytest.mark.parametrize(
    "review_status,original_owner,expected",
    [
        ("APPROVED", "seller", True),
        ("REJECTED", "seller", False),
        ("APPROVED", "another-seller", False),
    ],
)
async def test_bonus_review_matches_original_owned_listing_not_snapshot_id(
    adapter, review_status, original_owner, expected
):
    operations = []

    def handler(request):
        body = json.loads(request.content)
        op = body["operationName"]
        operations.append(op)
        if op == "BonusReview":
            assert "testimonial" in body["query"]
            data = {
                "deal": {
                    "id": "deal-1",
                    "direction": "OUT",
                    "status": "CONFIRMED",
                    "createdAt": "2026-10-18T12:00:00Z",
                    "item": {
                        "id": "snapshot-which-is-not-original",
                        "slug": "original-listing",
                        "user": {"id": "seller"},
                    },
                    "user": {"id": "buyer-id", "username": "Buyer"},
                    "chat": {"id": "chat-1"},
                    "testimonial": {"id": "review-1", "status": review_status},
                }
            }
        elif op == "Item":
            assert body["variables"]["slug"] == "original-listing"
            data = {
                "item": {
                    "id": "original-id",
                    "status": "APPROVED",
                    "user": {"id": original_owner},
                }
            }
        else:
            raise AssertionError(op)
        return httpx.Response(200, json={"data": data})

    client, original = wire(adapter, handler)
    try:
        sale = Sale(
            "deal-1",
            "original-id",
            "chat-1",
            "Buyer",
            350,
            "CONFIRMED",
            "2026-10-18T12:00:00+00:00",
            True,
        )
        assert await adapter.review_confirmed_for_bonus(sale) is expected
        assert operations == ["BonusReview", "Item"]
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_deal_mapping_and_all_pages_use_installed_sdk(adapter):
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        op = body["operationName"]
        if op == "Deals":
            assert body["variables"]["filter"] == {"userId": "seller", "direction": "OUT"}
            after = body["variables"]["pagination"].get("after")
            deals = [
                {"id": "buy", "direction": "IN", "status": "PAID"},
                {
                    "id": "sale-1" if not after else "sale-2",
                    "direction": "OUT",
                    "status": "PAID",
                    "createdAt": "2026-10-14T00:00:00Z",
                    "item": {
                        "id": "snapshot-1" if not after else "snapshot-2",
                        "slug": "original-listing",
                        "price": 350,
                        "user": {"id": "seller"},
                    },
                    "user": {"username": "Buyer"},
                    "chat": {"id": "chat"},
                },
            ]
            data = {
                "deals": {
                    "edges": [{"node": d} for d in deals],
                    "pageInfo": {"hasNextPage": not after, "endCursor": "cursor-2"},
                }
            }
        elif op == "Item":
            assert body["variables"]["slug"] == "original-listing"
            assert body["variables"].get("id") is None
            data = {
                "item": {
                    "id": "item",
                    "name": "Rockstar",
                    "price": 350,
                    "status": "APPROVED",
                    "user": {"id": "seller"},
                }
            }
        else:
            raise AssertionError(op)
        return httpx.Response(200, json={"data": data})

    client, original = wire(adapter, handler)
    try:
        sales = await adapter.sales()
        assert [s.id for s in sales] == ["sale-1", "sale-2"]
        assert all(s.seller_owned and s.chat_id == "chat" and s.amount == 350 for s in sales)
        assert all(s.item_id == "item" for s in sales)
        assert all(s.item_name == "Rockstar" for s in sales)
        assert len([r for r in requests if r["operationName"] == "Deals"]) == 2
        assert len([r for r in requests if r["operationName"] == "Item"]) == 1
        # Poll-local reuse must never turn into a stale cross-poll ownership cache.
        await adapter.sales()
        assert len([r for r in requests if r["operationName"] == "Item"]) == 2
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


@pytest.mark.parametrize("original_available", [True, False])
async def test_paid_snapshot_is_not_looked_up_by_id_and_purchase_is_observed(
    adapter, shop, original_available
):
    from shopbot.domain import utcnow
    from shopbot.playerok.service import ShopService

    store, _, _ = shop
    product = store.create_product("Test account", "account")
    store.bind(product, "original-id", "Original listing", 123)
    store.add_stock(product, ["test-login:test-password", "second-login:second-password"], 123)
    created_at = utcnow()
    status, sends = "PAID", []

    def node():
        return {
            "id": "test-deal",
            "direction": "OUT",
            "status": status,
            "createdAt": created_at,
            "item": {
                "id": "purchased-copy-id",
                "name": "Название купленного товара",
                "slug": "original-slug",
                "price": 50,
                "user": {"id": "seller"},
            },
            "user": {"id": "buyer", "username": "Buyer"},
            "chat": {"id": "chat"},
            "transaction": {"id": "paid-sale-payment", "itemId": "original-id"},
        }

    def handler(request):
        nonlocal status
        body = json.loads(request.content)
        op = body["operationName"]
        if op == "Deals":
            # These two fields are missing from the SDK's default selection.
            assert "slug" in body["query"] and "user { id }" in body["query"]
            data = {"deals": {"edges": [{"node": node()}], "pageInfo": {"hasNextPage": False}}}
        elif op == "Deal":
            data = {"deal": node()}
        elif op == "Item":
            assert (
                body["variables"].get("slug") == "original-slug"
                or body["variables"].get("id") == "original-id"
            )
            if not original_available:
                return httpx.Response(404, json={"errors": [{"message": "Item not found"}]})
            data = {"item": {"id": "original-id", "user": {"id": "seller"}}}
        elif op == "ChatMessages":
            data = {"chatMessages": {"edges": [], "pageInfo": {"hasNextPage": False}}}
        elif op == "CreateChatMessage":
            sends.append(body["variables"]["input"]["text"])
            data = {"createChatMessage": {"id": "delivery-id"}}
        elif op == "UpdateDeal":
            status = "SENT"
            data = {"updateDeal": {"id": "test-deal", "status": status}}
        else:
            raise AssertionError(op)
        return httpx.Response(200, json={"data": data})

    client, original = wire(adapter, handler)
    try:
        service = ShopService(store, adapter)
        await service.tick()
        order = store.order("test-deal")
        assert len(store.all("SELECT * FROM outbox WHERE event_key='sale:test-deal'")) == 2
        notifications = store.all("SELECT text FROM outbox WHERE event_key='sale:test-deal'")
        assert all("Лот: Название купленного товара\n" in row["text"] for row in notifications)
        assert all("Сделка: test-deal" in row["text"] for row in notifications)
        if original_available:
            assert order["item_id"] == "original-id" and order["state"] == "delivered"
            assert len(sends) == 1 and "test-login" in sends[0]
            assert store.stock_count(product) == 1
        else:
            assert order["state"] == "unmapped" and order["stock_id"] is None
            assert sends == [] and store.stock_count(product) == 2
        await service.tick()
        assert len(sends) == (1 if original_available else 0)
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


@pytest.mark.parametrize(
    "snapshot_owner,live_owner",
    [
        (None, "seller"),
        ("other-seller", "seller"),
        ("seller", "other-seller"),
    ],
)
async def test_snapshot_resolution_never_bypasses_owner_verification(
    adapter, snapshot_owner, live_owner
):
    operations = []

    def handler(request):
        body = json.loads(request.content)
        op = body["operationName"]
        operations.append(op)
        if op == "Deal":
            data = {
                "deal": {
                    "id": "deal",
                    "direction": "OUT",
                    "status": "PAID",
                    "item": {
                        "id": "copy",
                        "slug": "original",
                        "user": {"id": snapshot_owner} if snapshot_owner else None,
                    },
                    "chat": {"id": "chat"},
                }
            }
        elif op == "Item":
            data = {"item": {"id": "original", "user": {"id": live_owner}}}
        else:
            raise AssertionError(op)
        return httpx.Response(200, json={"data": data})

    client, original = wire(adapter, handler)
    try:
        sale = await adapter.sale("deal")
        assert not sale.seller_owned
        assert operations == (["Deal", "Item"] if snapshot_owner == "seller" else ["Deal"])
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_buyer_chat_discovery_reads_all_pages_and_excludes_non_sales_chats(adapter):
    requests = []

    def conversation(chat_id, kind="PM", direction=None):
        return {
            "id": chat_id,
            "type": kind,
            "participants": [{"id": "seller"}, {"id": "buyer", "username": "Buyer"}],
            "deals": [{"id": "deal", "direction": direction}] if direction else [],
            "lastMessage": {"id": "last", "createdAt": "2026-10-16T09:01:00Z"},
        }

    def handler(request):
        body = json.loads(request.content)
        assert body["operationName"] == "Chats"
        requests.append(body)
        after = body["variables"]["pagination"].get("after")
        nodes = (
            [conversation("sale", direction="OUT")]
            if after
            else [
                conversation("presale"),
                conversation("support", "SUPPORT"),
                conversation("group", "GROUP"),
                conversation("own-purchase", direction="IN"),
            ]
        )
        return httpx.Response(
            200,
            json={
                "data": {
                    "chats": {
                        "edges": [{"node": node} for node in nodes],
                        "pageInfo": {"hasNextPage": not after, "endCursor": "next"},
                    }
                }
            },
        )

    client, original = wire(adapter, handler)
    try:
        chats = await adapter.buyer_chats()
        assert [chat.id for chat in chats] == ["presale", "sale"]
        assert all(chat.buyer_id == "buyer" and chat.buyer == "Buyer" for chat in chats)
        assert len(requests) == 2
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_buyer_messages_filter_history_outgoing_system_and_deleted_with_attachments(adapter):
    requests = []

    def msg(message_id, author="buyer", date="2026-10-16T09:01:00Z", **extra):
        return {
            "id": message_id,
            "text": message_id,
            "user": {"id": author},
            "createdAt": date,
            **extra,
        }

    def handler(request):
        body = json.loads(request.content)
        assert body["operationName"] == "ChatMessages"  # No mark-read or send mutations.
        assert body["variables"]["pagination"]["first"] == 24
        assert body["variables"]["filter"]["chatId"] == "chat"
        after = body["variables"]["pagination"].get("after")
        requests.append(after)
        if after is None:
            nodes = [
                msg("latest", "seller"),
                msg("second", images=[{"id": "image"}]),
                msg("system", event="CHAT_STARTED"),
                msg("auto", isAutoResponse=True),
                msg("bulk", isBulkMessaging=True),
                msg("foreign", "other-user"),
                msg("deleted", deletedAt="2026-10-16T09:02:00Z"),
                # Playerok's deal events may have an author and no event field.
                msg("paid-event", text="{{ITEM_PAID}}"),
                msg("sent-event", "seller", text="{{ITEM_SENT}}"),
                msg("confirmed-event", text="{{DEAL_CONFIRMED}}"),
                msg("unknown-event", text="{{NEW_PLATFORM_EVENT}}"),
            ]
            next_cursor = "page-2"
        elif after == "page-2":
            nodes = [msg("first", date="2026-10-16T09:00:00Z", text=None, file={"id": "file"})]
            next_cursor = "page-3"
        else:
            assert after == "page-3"
            nodes = [msg("old", date="2026-10-15T09:00:00Z")]
            next_cursor = "more-old-history"
        return httpx.Response(
            200,
            json={
                "data": {
                    "chatMessages": {
                        "edges": [{"node": node} for node in nodes],
                        "pageInfo": {"hasNextPage": True, "endCursor": next_cursor},
                    }
                }
            },
        )

    client, original = wire(adapter, handler)
    chat = BuyerChat("chat", "buyer", "Buyer", "latest", "2026-10-16T09:01:00+00:00")
    try:
        messages = await adapter.buyer_messages(chat, "2026-10-16T09:00:00+00:00")
        assert [message.id for message in messages] == ["first", "second"]
        assert "📎 Файл" in messages[0].text and "📷 Изображение" in messages[1].text
        assert requests == [None, "page-2", "page-3"]
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


@pytest.mark.parametrize("missing_snapshot", [False, True])
async def test_incomplete_buyer_history_is_retried_without_silently_skipping_messages(
    adapter, missing_snapshot
):
    def handler(request):
        return httpx.Response(
            200,
            json={
                "data": {
                    "chatMessages": {
                        "edges": [
                            {
                                "node": {
                                    "id": "different" if missing_snapshot else "latest",
                                    "createdAt": "2026-10-16T09:01:00Z",
                                    "user": {"id": "buyer"},
                                    "text": "new",
                                }
                            }
                        ],
                        "pageInfo": {"hasNextPage": not missing_snapshot, "endCursor": None},
                    }
                }
            },
        )

    client, original = wire(adapter, handler)
    try:
        with pytest.raises(ValueError):
            await adapter.buyer_messages(
                BuyerChat("chat", "buyer", "Buyer", "latest", "2026-10-16T09:01:00+00:00"),
                "2026-10-16T09:00:00+00:00",
            )
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_send_and_status_update_match_sdk_without_transport_retry(adapter):
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        if body["operationName"] == "CreateChatMessage":
            assert body["variables"]["input"] == {"chatId": "chat", "text": "delivery"}
            return httpx.Response(200, json={"data": {"createChatMessage": {"id": "message"}}})
        assert body["variables"]["input"] == {"id": "deal", "status": "SENT"}
        return httpx.Response(200, json={"data": {"updateDeal": {"id": "deal", "status": "SENT"}}})

    client, original = wire(adapter, handler)
    sale = Sale("deal", "item", "chat", "buyer", 10, "PAID", "", True)
    try:
        assert await adapter.send_delivery(sale, "delivery") == "message"
        await adapter.mark_sent(sale)
        assert len(requests) == 2
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_chat_reconciliation_rejects_buyer_spoof_and_reads_every_page(adapter):
    def handler(request):
        body = json.loads(request.content)
        assert body["variables"]["pagination"]["first"] == 24
        after = body["variables"]["pagination"].get("after")
        data = {
            "chatMessages": {
                "edges": [
                    {
                        "node": {
                            "id": "2" if after else "1",
                            "text": "exact delivery",
                            "user": {"id": "seller" if after else "buyer"},
                        }
                    }
                ],
                "pageInfo": {"hasNextPage": not after, "endCursor": "next"},
            }
        }
        return httpx.Response(200, json={"data": data})

    client, original = wire(adapter, handler)
    sale = Sale("deal", "item", "chat", "buyer", 10, "PAID", "", True)
    try:
        assert await adapter.delivery_message_ids(sale, "exact delivery") == ["2"]
        assert await adapter.delivery_message_ids(sale, "different delivery") == []
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


@pytest.mark.parametrize(
    "tariffs,expected",
    [
        ([{"id": "default", "type": "DEFAULT", "price": 0}], None),
        ([{"id": "bad", "type": "PREMIUM"}], None),
        ([{"id": "bad", "type": "PREMIUM", "price": None}], None),
        ([{"id": "paid", "type": "PREMIUM", "price": 10}], None),
        ([{"id": "free", "type": "PREMIUM", "price": 0}], "free"),
    ],
)
async def test_missing_price_and_default_do_not_count_as_free_promotion(adapter, tariffs, expected):
    def handler(request):
        op = json.loads(request.content)["operationName"]
        data = (
            {"item": {"id": "item", "status": "APPROVED", "price": 100, "user": {"id": "seller"}}}
            if op == "Item"
            else {"itemPriorityStatuses": tariffs}
        )
        return httpx.Response(200, json={"data": data})

    client, original = wire(adapter, handler)
    try:
        result = await adapter.promotion("item", 0)
        assert (result.tariff_id if result else None) == expected
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_premium_diagnostics_reads_status_position_and_tariffs_without_mutations(adapter):
    requests = []

    def handler(request):
        body = json.loads(request.content)
        operation = body["operationName"]
        requests.append(operation)
        if operation == "ItemPromotionDiagnostics":
            assert body["variables"]["id"] == "item"
            assert "priorityPosition" in body["query"]
            assert "statusExpirationDate" in body["query"]
            result = {
                "item": {
                    "id": "item",
                    "price": 100,
                    "status": "APPROVED",
                    "priority": "PREMIUM",
                    "priorityPosition": 7,
                    "sequence": 45,
                    "statusExpirationDate": None,
                    "user": {"id": "seller"},
                }
            }
        elif operation == "ItemPriorityStatuses":
            assert body["variables"]["itemId"] == "item"
            result = {
                "itemPriorityStatuses": [
                    {
                        "id": "renew",
                        "name": "Обновить Premium",
                        "type": "PREMIUM",
                        "price": 8,
                        "period": None,
                        "boosterType": "POSITION",
                    },
                    {
                        "id": "new",
                        "name": "Premium",
                        "type": "PREMIUM",
                        "price": 15,
                        "period": 1,
                        "boosterType": "PERIOD",
                    },
                ]
            }
        else:
            raise AssertionError("Unexpected or paid request: " + operation)
        return httpx.Response(200, json={"data": result})

    client, original = wire(adapter, handler)
    try:
        details = await adapter.promotion_diagnostics("item")
        assert requests == ["ItemPromotionDiagnostics", "ItemPriorityStatuses"]
        assert details["status"] == "APPROVED"
        assert details["priority"] == "PREMIUM"
        assert details["priority_position"] == 7
        assert details["sequence"] == 45
        assert details["status_expiration_date"] is None
        assert [t["cost"] for t in details["tariffs"]] == [800, 1500]
        assert [t["booster_type"] for t in details["tariffs"]] == ["POSITION", "PERIOD"]
        assert [t["period"] for t in details["tariffs"]] == [None, 1]
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_premium_diagnostics_falls_back_for_unsupported_position_fields(adapter, caplog):
    operations = []

    def handler(request):
        body = json.loads(request.content)
        op = body["operationName"]
        operations.append(op)
        if op in {"ItemPromotionDiagnostics", "ItemPromotionDiagnosticsPosition"}:
            return httpx.Response(
                200,
                json={
                    "errors": [
                        {
                            "message": "Cannot query field 'priorityPosition' on type 'Item'",
                            "extensions": {"code": "GRAPHQL_VALIDATION_FAILED"},
                        }
                    ]
                },
            )
        if op == "ItemPromotionDiagnosticsFallback":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "item": {
                            "id": "item",
                            "price": 100,
                            "status": "APPROVED",
                            "priority": "PREMIUM",
                            "user": {"id": "seller"},
                        }
                    }
                },
            )
        if op == "ItemPriorityStatuses":
            return httpx.Response(200, json={"data": {"itemPriorityStatuses": []}})
        raise AssertionError("Unexpected or paid request: " + op)

    client, original = wire(adapter, handler)
    try:
        details = await adapter.promotion_diagnostics("item")
        assert details["priority"] == "PREMIUM"
        assert details["priority_position"] is None
        assert details["position_fields_available"] is False
        assert details["tariffs_available"] is True
        assert "diagnostics snapshot failed" in caplog.text
        assert "ItemPromotionDiagnostics" in caplog.text
        assert operations == [
            "ItemPromotionDiagnostics",
            "ItemPromotionDiagnosticsPosition",
            "ItemPromotionDiagnosticsFallback",
            "ItemPriorityStatuses",
        ]
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_premium_diagnostics_server_error_recovers_position_without_charging(
    adapter, monkeypatch, caplog
):
    caplog.set_level("INFO", logger="shopbot.playerok.marketplace")
    operations = []

    async def sleep(_):
        pass

    monkeypatch.setattr("shopbot.playerok.marketplace.asyncio.sleep", sleep)

    def handler(request):
        body = json.loads(request.content)
        op = body["operationName"]
        operations.append(op)
        if op == "ItemPromotionDiagnostics":
            return httpx.Response(500, json={"message": "internal schema error"})
        if op == "ItemPromotionDiagnosticsPosition":
            assert "statusExpirationDate" not in body["query"]
            return httpx.Response(
                200,
                json={
                    "data": {
                        "item": {
                            "id": "item",
                            "price": 120,
                            "status": "APPROVED",
                            "priority": "PREMIUM",
                            "priorityPosition": 12,
                            "user": {"id": "seller"},
                        }
                    }
                },
            )
        if op == "ItemPriorityStatuses":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "itemPriorityStatuses": [
                            {
                                "id": "upgrade",
                                "name": "Renew Premium",
                                "type": "PREMIUM",
                                "price": 10,
                                "boosterType": "POSITION",
                            }
                        ]
                    }
                },
            )
        raise AssertionError("Unexpected / paid mutation: " + op)

    client, original = wire(adapter, handler)
    try:
        result = await adapter.promotion_diagnostics("item")
        assert result["priority"] == "PREMIUM"
        assert result["priority_position"] == 12
        assert result["tariffs_available"] is True
        assert "stage=promotion-diagnostics" in caplog.text
        assert "http_status=500" in caplog.text
        assert operations == [
            "ItemPromotionDiagnostics",
            "ItemPromotionDiagnostics",
            "ItemPromotionDiagnosticsPosition",
            "ItemPriorityStatuses",
        ]
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_premium_diagnostics_server_error_recovers_base_and_missing_prices(
    adapter, monkeypatch, caplog
):
    operations = []

    async def sleep(_):
        pass

    monkeypatch.setattr("shopbot.playerok.marketplace.asyncio.sleep", sleep)

    def handler(request):
        body = json.loads(request.content)
        op = body["operationName"]
        operations.append(op)
        if op in {"ItemPromotionDiagnostics", "ItemPromotionDiagnosticsPosition"}:
            return httpx.Response(500, json={"message": "unsupported optional field"})
        if op == "ItemPromotionDiagnosticsFallback":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "item": {
                            "id": "item",
                            "price": 120,
                            "status": "APPROVED",
                            "priority": "PREMIUM",
                            "user": {"id": "seller"},
                        }
                    }
                },
            )
        if op == "ItemPriorityStatuses":
            return httpx.Response(503, json={"message": "private-token-do-not-log"})
        raise AssertionError("Unexpected / paid mutation: " + op)

    client, original = wire(adapter, handler)
    try:
        result = await adapter.promotion_diagnostics("item")
        assert result["priority"] == "PREMIUM"
        assert result["priority_position"] is None
        assert result["position_fields_available"] is False
        assert result["tariffs_available"] is False
        assert result["tariffs"] == []
        assert "stage=promotion-prices" in caplog.text
        assert "http_status=503" in caplog.text
        assert "private-token-do-not-log" not in caplog.text
        assert operations == [
            "ItemPromotionDiagnostics",
            "ItemPromotionDiagnostics",
            "ItemPromotionDiagnosticsPosition",
            "ItemPromotionDiagnosticsPosition",
            "ItemPromotionDiagnosticsFallback",
            "ItemPriorityStatuses",
            "ItemPriorityStatuses",
        ]
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_premium_diagnostics_rejects_foreign_lots_before_tariff_lookup(adapter):
    operations = []

    def handler(request):
        body = json.loads(request.content)
        operations.append(body["operationName"])
        return httpx.Response(
            200,
            json={
                "data": {
                    "item": {
                        "id": "item",
                        "price": 100,
                        "status": "APPROVED",
                        "user": {"id": "another-seller"},
                    }
                }
            },
        )

    client, original = wire(adapter, handler)
    try:
        with pytest.raises(ValueError, match="не принадлежит"):
            await adapter.promotion_diagnostics("item")
        assert operations == ["ItemPromotionDiagnostics"]
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


@pytest.mark.parametrize(
    "priority,status,position,threshold,tariff_type,booster,cost,expected",
    [
        ("PREMIUM", "APPROVED", 10, 5, "PREMIUM", None, 1300, True),
        ("PREMIUM", "APPROVED", 5, 5, "PREMIUM", None, 1300, False),
        ("DEFAULT", "APPROVED", 10, 5, "PREMIUM", None, 1300, False),
        ("PREMIUM", "SOLD", 10, 5, "PREMIUM", None, 1300, False),
        ("PREMIUM", "APPROVED", None, 5, "PREMIUM", None, 1300, False),
        ("PREMIUM", "APPROVED", 10, 5, "DEFAULT", None, 1300, False),
        ("PREMIUM", "APPROVED", 10, 5, "PREMIUM", "PERIOD", 1300, False),
        ("PREMIUM", "APPROVED", 10, 5, "PREMIUM", None, 3000, False),
    ],
)
async def test_position_renewal_requires_premium_and_matching_verified_offer(
    adapter,
    monkeypatch,
    priority,
    status,
    position,
    threshold,
    tariff_type,
    booster,
    cost,
    expected,
):
    snapshot = {
        "item_id": "item",
        "status": status,
        "priority": priority,
        "priority_position": position,
        "tariffs_available": True,
        "tariffs": [{"id": "selected", "type": tariff_type, "booster_type": booster, "cost": cost}],
    }

    async def details(item_id):
        assert item_id == "item"
        return snapshot

    monkeypatch.setattr(adapter, "promotion_diagnostics", details)
    try:
        offer = await adapter.position_renewal("item", "selected", threshold, 1300)
        assert bool(offer) is expected
        if offer:
            assert offer.cost == 1300 and offer.tariff_id == "selected"
            assert offer.position_before == 10
        assert await adapter.position_renewal("item", "wrong", threshold, 1300) is None
    finally:
        await adapter.close()


async def test_foreign_lot_rejected_before_binding(adapter):
    async def get(**kwargs):
        return SimpleNamespace(
            id="id", name="name", price=100, status=None, user=SimpleNamespace(id="other-seller")
        )

    adapter.account.items.get = get
    try:
        lot = await adapter.resolve_lot("https://playerok.com/products/test-slug")
        assert not lot.owned
        with pytest.raises(ValueError):
            await adapter.resolve_lot("https://attacker.example/products/secret")
    finally:
        await adapter.close()


@pytest.mark.parametrize("status", [200, 403])
async def test_connection_check_requires_access_to_own_sales(adapter, status):
    operations = []

    def handler(request):
        body = json.loads(request.content)
        operations.append(body["operationName"])
        assert body["variables"]["filter"] == {"userId": "seller", "direction": "OUT"}
        assert body["variables"]["pagination"] == {"first": 1}
        if status == 403:
            return httpx.Response(403, json={"message": "Forbidden"})
        return httpx.Response(
            200, json={"data": {"deals": {"edges": [], "pageInfo": {"hasNextPage": False}}}}
        )

    async def get_me():
        return SimpleNamespace(id="seller", username="Shop")

    client, original = wire(adapter, handler)
    adapter.account.get_me = get_me
    try:
        if status == 403:
            with pytest.raises(ForbiddenError):
                await adapter.check_connection()
        else:
            assert await adapter.check_connection() == "Shop"
        assert operations == ["Deals"]
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


@pytest.mark.parametrize("failure", ["timeout", "network", "server", "not_found"])
async def test_sales_read_retries_once_after_transient_error(adapter, monkeypatch, caplog, failure):
    requests, sleeps = [], []

    def handler(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            if failure == "timeout":
                raise httpx.ReadTimeout("private-token", request=request)
            if failure == "network":
                raise httpx.ConnectError("private-token", request=request)
            if failure == "not_found":
                return httpx.Response(
                    404,
                    json={
                        "errors": [
                            {"message": "private-token", "extensions": {"code": "NOT_FOUND"}}
                        ]
                    },
                )
            return httpx.Response(503, json={"message": "private-token"})
        return httpx.Response(
            200,
            json={
                "data": {
                    "deals": {
                        "edges": [],
                        "pageInfo": {"hasNextPage": False},
                    }
                }
            },
        )

    async def sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr("shopbot.playerok.marketplace.asyncio.sleep", sleep)
    client, original = wire(adapter, handler)
    try:
        assert await adapter.sales() == []
        assert len(requests) == 2 and requests[0] == requests[1]
        assert sleeps == [1] and "stage=sales" in caplog.text
        assert "private-token" not in caplog.text
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


@pytest.mark.parametrize("failure", ["timeout", "not_found"])
async def test_persistent_sales_error_stops_after_two_attempts(adapter, monkeypatch, failure):
    requests = []

    def handler(request):
        requests.append(request)
        if failure == "not_found":
            return httpx.Response(404, json={"message": "private-data"})
        raise httpx.ReadTimeout("private-data", request=request)

    async def sleep(delay):
        pass

    monkeypatch.setattr("shopbot.playerok.marketplace.asyncio.sleep", sleep)
    client, original = wire(adapter, handler)
    try:
        with pytest.raises(RequestTimeoutError if failure == "timeout" else NotFoundError) as error:
            await adapter.sales()
        assert len(requests) == 2 and error.value.shopbot_operation == "sales"
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


@pytest.mark.parametrize("failure", ["timeout", "not_found"])
@pytest.mark.parametrize("operation", ["delivery", "status", "promotion"])
async def test_write_error_is_never_retried_by_read_recovery(adapter, operation, failure):
    reads, writes = [], []

    def handler(request):
        body = json.loads(request.content)
        name = body["operationName"]
        if name == "Item":
            reads.append(name)
            return httpx.Response(
                200,
                json={
                    "data": {
                        "item": {
                            "id": "item",
                            "price": 100,
                            "status": "APPROVED",
                            "user": {"id": "seller"},
                        }
                    }
                },
            )
        if name == "ItemPriorityStatuses":
            reads.append(name)
            return httpx.Response(
                200,
                json={
                    "data": {
                        "itemPriorityStatuses": [
                            {"id": "free", "type": "PREMIUM", "price": 0},
                        ]
                    }
                },
            )
        writes.append(name)
        if failure == "not_found":
            return httpx.Response(
                404,
                json={
                    "errors": [
                        {"message": "private-credentials", "extensions": {"code": "NOT_FOUND"}}
                    ]
                },
            )
        raise httpx.ReadTimeout("private-credentials", request=request)

    client, original = wire(adapter, handler)
    sale = Sale("deal", "item", "chat", "buyer", 10, "PAID", "", True)
    try:
        with pytest.raises(RequestTimeoutError if failure == "timeout" else NotFoundError):
            if operation == "delivery":
                await adapter.send_delivery(sale, "private-delivery")
            elif operation == "status":
                await adapter.mark_sent(sale)
            else:
                await adapter.promote("item", Promotion("free", 0))
        assert len(writes) == 1
        assert len(reads) == (2 if operation == "promotion" else 0)
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


@pytest.mark.parametrize("reader", ["panel", "notifications", "reconciliation"])
async def test_chat_history_respects_playerok_limit_and_reads_remaining_pages(adapter, reader):
    target = "11111111-1111-4111-8111-111111111111"
    pages = []
    nodes = [
        {
            "id": f"message-{index:02}",
            "text": "delivery",
            "createdAt": "2026-10-16T09:00:00Z",
            "user": {"id": "seller" if reader == "reconciliation" else "buyer"},
        }
        for index in reversed(range(26))
    ]

    def handler(request):
        body = json.loads(request.content)
        if body["operationName"] == "Chat":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "chat": {
                            "id": target,
                            "type": "PM",
                            "participants": [
                                {"id": "seller"},
                                {"id": "buyer", "username": "Buyer"},
                            ],
                        }
                    }
                },
            )
        assert body["operationName"] == "ChatMessages"
        pagination = body["variables"]["pagination"]
        # Reproduce Playerok's real response for an oversized request.
        if pagination["first"] > 24:
            return httpx.Response(403, json={"errors": [{"extensions": {"code": "FORBIDDEN"}}]})
        after = pagination.get("after")
        pages.append(after)
        return httpx.Response(
            200,
            json={
                "data": {
                    "chatMessages": {
                        "edges": [{"node": node} for node in (nodes[24:] if after else nodes[:24])],
                        "pageInfo": {"hasNextPage": not after, "endCursor": "older"},
                    }
                }
            },
        )

    client, original = wire(adapter, handler)
    try:
        if reader == "panel":
            first = await adapter.conversation(target)
            second = await adapter.conversation(target, first["next_cursor"])
            assert len(first["messages"]) + len(second["messages"]) == 26
            assert second["next_cursor"] is None
        elif reader == "notifications":
            chat = BuyerChat(target, "buyer", "Buyer", "message-25", "2026-10-16T09:00:00+00:00")
            assert len(await adapter.buyer_messages(chat, "2026-10-16T09:00:00+00:00")) == 26
        else:
            sale = Sale("deal", "item", target, "Buyer", 10, "PAID", "", True)
            assert len(await adapter.delivery_message_ids(sale, "delivery")) == 26
        assert pages == [None, "older"]
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_seller_wallet_and_reviews_use_verified_playerok_account(adapter):
    requests = []

    def handler(request):
        path = request.url.path
        if path == "/rest-api/public/viewer":
            return httpx.Response(
                200,
                json={
                    "id": "seller",
                    "username": "ElysiumStore",
                    "profile": {"rating": 4.8, "testimonialCounter": 2},
                    "balance": {"available": 1, "frozen": 0},
                },
            )
        if path == "/rest-api/public/viewer/balance":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "balance": {
                            "value": 150,
                            "available": 108.5,
                            "frozen": 12.0,
                            "pendingIncome": 29.5,
                            "withdrawable": 80,
                        }
                    }
                },
            )
        if path == "/rest-api/public/users/ElysiumStore":
            return httpx.Response(200, json={"username": "ElysiumStore", "rating": 4.9})
        if path == "/graphql":
            body = json.loads(request.content)
            requests.append(body)
            assert body["operationName"] == "Testimonials"
            assert body["variables"]["filter"]["userId"] == "seller"
            return httpx.Response(
                200,
                json={
                    "data": {
                        "testimonials": {
                            "edges": [
                                {
                                    "node": {
                                        "id": "review-owned",
                                        "status": "APPROVED",
                                        "rating": 5,
                                        "text": "Спасибо!",
                                        "user": {"id": "seller"},
                                        "creator": {"id": "buyer", "username": "Покупатель"},
                                        "createdAt": "2026-10-18T12:00:00Z",
                                    }
                                },
                                {
                                    "node": {
                                        "id": "review-foreign",
                                        "status": "APPROVED",
                                        "rating": 5,
                                        "text": "Чужой отзыв",
                                        "user": {"id": "other-seller"},
                                    }
                                },
                            ],
                            "totalCount": 2,
                            "pageInfo": {"hasNextPage": False, "endCursor": "last"},
                        }
                    }
                },
            )
        raise AssertionError(f"Unexpected request path {path}")

    client, original = wire(adapter, handler)
    try:
        profile = await adapter.seller_account_snapshot()
        assert profile["username"] == "ElysiumStore"
        assert profile["rating"] == 4.9
        assert profile["balance_verified"] is True
        assert profile["balance"] == {
            "total": 15000,
            "available": 10850,
            "frozen": 1200,
            "pending_income": 2950,
            "withdrawable": 8000,
            "on_hold": 4150,
        }
        reviews = await adapter.seller_reviews()
        assert reviews["total"] == 2
        assert reviews["next_cursor"] is None
        assert len(reviews["reviews"]) == 1
        assert reviews["reviews"][0]["buyer"] == "Покупатель"
        assert "Чужой отзыв" not in str(reviews)
        assert len(requests) == 1
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_missing_wallet_fields_are_not_reported_as_zero(adapter):
    def handler(request):
        if request.url.path == "/rest-api/public/viewer":
            return httpx.Response(
                200,
                json={"id": "seller", "username": "Shop", "profile": {"testimonialCounter": 8}},
            )
        if request.url.path == "/rest-api/public/viewer/balance":
            return httpx.Response(200, json={"unknownBalanceData": "unavailable"})
        if request.url.path == "/rest-api/public/users/Shop":
            return httpx.Response(200, json={"username": "Shop", "rating": 5.0})
        if request.url.path == "/graphql":
            operation = json.loads(request.content)["operationName"]
            if operation == "viewerBalance":
                return httpx.Response(
                    200,
                    json={"data": {"viewer": {"id": "seller", "balance": None}}},
                )
            return httpx.Response(200, json={"data": {"user": None}})
        raise AssertionError(f"Unexpected request path {request.url.path}")

    client, original = wire(adapter, handler)
    try:
        result = await adapter.seller_account_snapshot()
        assert result["balance_verified"] is False
        assert result["balance"] == {
            "total": None,
            "available": None,
            "frozen": None,
            "pending_income": None,
            "withdrawable": None,
            "on_hold": None,
        }
        assert result["rating"] == 5
        assert result["reviews_count"] == 8
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_profile_wallet_fallback_preserves_real_zero_and_nonzero_funds(adapter):
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/rest-api/public/viewer":
            return httpx.Response(
                200,
                json={
                    "id": "seller",
                    "username": "Shop",
                    "balance": {"value": 42.5, "available": 40, "frozen": 0},
                },
            )
        if request.url.path == "/rest-api/public/viewer/balance":
            return httpx.Response(200, json={})
        if request.url.path == "/rest-api/public/users/Shop":
            return httpx.Response(200, json={"username": "Shop", "rating": 4.9})
        raise AssertionError(f"Unexpected request path {request.url.path}")

    client, original = wire(adapter, handler)
    try:
        result = await adapter.seller_account_snapshot()
        assert result["balance"]["total"] == 4250
        assert result["balance"]["available"] == 4000
        assert result["balance"]["frozen"] == 0
        assert result["balance"]["on_hold"] == 250
        assert result["balance"]["withdrawable"] is None
        assert calls.count("/rest-api/public/viewer/balance") == 0
        assert "/graphql" not in calls
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_graphql_seller_wallet_fallback_when_rest_balance_is_missing(adapter):
    operations = []

    def handler(request):
        path = request.url.path
        if path == "/rest-api/public/viewer":
            return httpx.Response(200, json={"id": "seller", "username": "Shop", "balance": {}})
        if path == "/rest-api/public/viewer/balance":
            return httpx.Response(200, json={"status": "empty"})
        if path == "/rest-api/public/users/Shop":
            return httpx.Response(200, json={"username": "Shop", "rating": 5})
        if path == "/graphql":
            body = json.loads(request.content)
            operations.append(body["operationName"])
            if body["operationName"] == "viewerBalance":
                return httpx.Response(
                    200,
                    json={"data": {"viewer": {"id": "seller", "balance": None}}},
                )
            assert body["operationName"] == "VendoraSellerWallet"
            assert body["variables"] == {"username": "Shop"}
            assert "balance" in body["query"]
            return httpx.Response(
                200,
                json={
                    "data": {
                        "user": {
                            "__typename": "User",
                            "id": "seller",
                            "balance": {
                                "value": 152.5,
                                "available": 120.25,
                                "frozen": 0,
                                "pendingIncome": 32.25,
                                "withdrawable": 95,
                            },
                        }
                    }
                },
            )
        raise AssertionError(f"Unexpected request path {path}")

    client, original = wire(adapter, handler)
    try:
        profile = await adapter.seller_account_snapshot()
        assert profile["balance_verified"] is True
        assert profile["balance"] == {
            "total": 15250,
            "available": 12025,
            "frozen": 0,
            "pending_income": 3225,
            "withdrawable": 9500,
            "on_hold": 3225,
        }
        assert operations == ["viewerBalance", "VendoraSellerWallet"]
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_graphql_wallet_rejects_account_id_mismatch(adapter):
    def handler(request):
        path = request.url.path
        if path == "/rest-api/public/viewer":
            return httpx.Response(200, json={"id": "seller", "username": "Shop", "balance": {}})
        if path == "/rest-api/public/viewer/balance":
            return httpx.Response(200, json={})
        if path == "/rest-api/public/users/Shop":
            return httpx.Response(200, json={"username": "Shop", "rating": 4.8})
        if path == "/graphql":
            body = json.loads(request.content)
            if body["operationName"] == "viewerBalance":
                return httpx.Response(
                    200,
                    json={"data": {"viewer": {"id": "seller", "balance": None}}},
                )
            return httpx.Response(
                200,
                json={
                    "data": {
                        "user": {
                            "__typename": "User",
                            "id": "foreign-seller",
                            "balance": {"available": 8500},
                        }
                    }
                },
            )
        raise AssertionError(f"Unexpected request path {path}")

    client, original = wire(adapter, handler)
    try:
        profile = await adapter.seller_account_snapshot()
        assert profile["balance_verified"] is False
        assert all(value is None for value in profile["balance"].values())
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_viewer_balance_rejects_unrelated_account(adapter):
    """Even valid-looking monetary values must not belong to another user."""

    def handler(request):
        path = request.url.path
        if path == "/rest-api/public/viewer":
            return httpx.Response(
                200, json={"id": "seller", "username": "Shop", "balance": {"value": 354}}
            )
        if path == "/rest-api/public/viewer/balance":
            return httpx.Response(200, json={"value": 354})
        if path == "/rest-api/public/users/Shop":
            return httpx.Response(200, json={"username": "Shop", "rating": 5})
        if path == "/graphql":
            body = json.loads(request.content)
            if body["operationName"] == "viewerBalance":
                return httpx.Response(
                    200,
                    json={
                        "data": {
                            "viewer": {
                                "id": "different-user",
                                "balance": {"available": 141, "frozen": 213},
                            }
                        }
                    },
                )
            return httpx.Response(200, json={"data": {"user": None}})
        raise AssertionError(f"Unexpected request path {path}")

    client, original = wire(adapter, handler)
    try:
        profile = await adapter.seller_account_snapshot()
        assert profile["balance"]["total"] == 35400
        assert profile["balance"]["available"] is None
        assert profile["balance"]["frozen"] is None
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_on_hold_funds_are_unknown_when_total_is_less_than_available(adapter):
    def handler(request):
        path = request.url.path
        if path == "/rest-api/public/viewer":
            return httpx.Response(200, json={"id": "seller", "username": "Shop"})
        if path == "/rest-api/public/viewer/balance":
            return httpx.Response(200, json={"value": 100, "available": 150, "frozen": 0})
        if path == "/rest-api/public/users/Shop":
            return httpx.Response(200, json={"username": "Shop", "rating": 4.9})
        raise AssertionError(f"Unexpected request path {path}")

    client, original = wire(adapter, handler)
    try:
        result = await adapter.seller_account_snapshot()
        assert result["balance"]["total"] == 10000
        assert result["balance"]["available"] == 15000
        assert result["balance"]["on_hold"] is None
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_wallet_and_rating_fetch_run_concurrently(adapter):
    """An independent rating API call must not add a second serial wait."""
    import asyncio

    wallet_started = asyncio.Event()
    rating_started = asyncio.Event()

    async def handler(request):
        path = request.url.path
        if path == "/rest-api/public/viewer":
            return httpx.Response(
                200, json={"id": "seller", "username": "Shop", "balance": {"value": 354}}
            )
        if path == "/graphql":
            wallet_started.set()
            await rating_started.wait()
            return httpx.Response(
                200,
                json={
                    "data": {
                        "viewer": {
                            "id": "seller",
                            "balance": {"value": 354, "available": 141, "frozen": 0},
                        }
                    }
                },
            )
        if path == "/rest-api/public/users/Shop":
            rating_started.set()
            await wallet_started.wait()
            return httpx.Response(200, json={"username": "Shop", "rating": 4.9})
        raise AssertionError(f"Unexpected request path {path}")

    client, original = wire(adapter, handler)
    try:
        async with asyncio.timeout(2):
            profile = await adapter.seller_account_snapshot()
        assert profile["rating"] == 4.9
        assert profile["balance"]["available"] == 14100
        assert profile["balance"]["on_hold"] == 21300
        assert wallet_started.is_set() and rating_started.is_set()
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_viewer_balance_matches_two_playerok_wallet_cards(adapter):
    operations = []
    paths = []

    def handler(request):
        path = request.url.path
        paths.append(path)
        if path == "/rest-api/public/viewer":
            return httpx.Response(
                200, json={"id": "seller", "username": "Shop", "balance": {"value": 354}}
            )
        if path == "/rest-api/public/viewer/balance":
            return httpx.Response(200, json={})
        if path == "/rest-api/public/users/Shop":
            return httpx.Response(200, json={"username": "Shop", "rating": 5})
        if path == "/graphql":
            data = json.loads(request.content)
            operations.append(data["operationName"])
            assert data["operationName"] == "viewerBalance"
            assert "viewer {" in data["query"]
            assert "fragment RegularUserBalance on UserBalance" in data["query"]
            return httpx.Response(
                200,
                json={
                    "data": {
                        "viewer": {
                            "id": "seller",
                            "balance": {"available": 141, "frozen": 0, "pendingIncome": 213},
                        }
                    }
                },
            )
        raise AssertionError(f"Unexpected request path {path}")

    client, original = wire(adapter, handler)
    try:
        result = await adapter.seller_account_snapshot()
        assert result["balance_verified"] is True
        assert result["balance"]["total"] == 35400
        assert result["balance"]["available"] == 14100
        assert result["balance"]["frozen"] == 0
        assert result["balance"]["pending_income"] == 21300
        assert result["balance"]["on_hold"] == 21300
        assert operations == ["viewerBalance"]
        assert paths.count("/rest-api/public/viewer/balance") == 0
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


def test_wallet_parser_keeps_parent_and_nested_balance_values():
    payload = {
        "total": "354.00",
        "data": {
            "balance": {
                "available": "141.00",
                "frozen": 213,
            }
        },
    }
    wallet = PlayerokMarketplace._money_fields(payload)
    assert wallet["total"] == 35400
    assert wallet["available"] == 14100
    assert wallet["frozen"] == 21300
    assert wallet["pending_income"] is None
    # Diagnostic must contain only schema keys, never amounts or user data.
    fields = PlayerokMarketplace._wallet_source_fields(payload)
    assert "value" not in fields
    assert "total" in fields
    assert "available" in fields
    assert "frozen" in fields
    assert "354" not in fields
    assert "141" not in fields
    assert "213" not in fields


def test_wallet_parser_does_not_invent_zero_for_missing_fields():
    payload = {"data": {"balance": {"value": 354, "account": "secret"}}}
    wallet = PlayerokMarketplace._money_fields(payload)
    assert wallet["total"] == 35400
    assert wallet["available"] is None
    assert wallet["frozen"] is None
    diagnostic = PlayerokMarketplace._wallet_source_fields(payload)
    assert "account" not in diagnostic
    assert "secret" not in diagnostic


def test_wallet_response_schema_is_bounded_and_never_exposes_values():
    payload = {
        "data": {
            "wallet": {
                "availableAmount": 141,
                "heldAmount": "213",
                "accessToken": "private-session-token",
                "email": "private@example.com",
                "balance": [{"amount": 354, "secretKey": "abc"}],
            }
        },
        "authorization": "Bearer private",
    }
    schema = PlayerokMarketplace._wallet_response_shape(payload)
    assert "data:object" in schema
    assert "data.wallet.availableAmount:number" in schema
    assert "data.wallet.heldAmount:text" in schema
    assert "secretKey" not in schema
    assert "accessToken" not in schema
    assert "authorization" not in schema
    for private in ("141", "213", "354", "private", "example.com", "abc"):
        assert private not in schema
    assert len(schema) < 1000


async def test_missing_sdk_balance_does_not_delay_wallet_and_rating(adapter):
    import asyncio

    rating_started = asyncio.Event()
    requests = []

    async def handler(request):
        path = request.url.path
        requests.append(path)
        if path == "/rest-api/public/viewer":
            return httpx.Response(200, json={"id": "seller", "username": "Shop"})
        if path == "/graphql":
            await rating_started.wait()
            return httpx.Response(
                200,
                json={
                    "data": {
                        "viewer": {
                            "id": "seller",
                            "balance": {"value": 354, "available": 141},
                        }
                    }
                },
            )
        if path == "/rest-api/public/users/Shop":
            rating_started.set()
            return httpx.Response(200, json={"username": "Shop", "rating": 4.9})
        raise AssertionError(f"Unnecessary sequential request: {path}")

    client, original = wire(adapter, handler)
    try:
        async with asyncio.timeout(1):
            profile = await adapter.seller_account_snapshot()
        assert profile["rating"] == 4.9
        assert profile["balance"]["available"] == 14100
        assert "/rest-api/public/viewer/balance" not in requests
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_slow_rating_does_not_hold_up_available_balance(adapter, monkeypatch):
    import asyncio

    monkeypatch.setattr("shopbot.playerok.marketplace.ACCOUNT_SOURCE_TIMEOUT", 0.01)
    cancelled = asyncio.Event()

    async def handler(request):
        if request.url.path == "/rest-api/public/viewer":
            return httpx.Response(
                200,
                json={
                    "id": "seller",
                    "username": "Shop",
                    "rating": 4.8,
                    "balance": {"value": 354, "available": 141},
                },
            )
        if request.url.path == "/rest-api/public/users/Shop":
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        raise AssertionError(request.url.path)

    client, original = wire(adapter, handler)
    try:
        async with asyncio.timeout(1):
            profile = await adapter.seller_account_snapshot()
        assert cancelled.is_set()
        assert profile["rating"] is None
        assert profile["balance"]["available"] == 14100
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_rating_and_balance_sections_share_identity_without_waiting_for_wallet(adapter):
    import asyncio
    from unittest.mock import AsyncMock

    release = asyncio.Event()
    wallet_started = asyncio.Event()
    identity_calls = []

    def handler(request):
        identity_calls.append(request.url.path)
        return httpx.Response(200, json={"id": "seller", "username": "Shop"})

    async def wallet(*args):
        wallet_started.set()
        await release.wait()
        return {"total": 10000, "available": 9000}

    adapter._read_verified_wallet = wallet
    adapter._read_seller_rating = AsyncMock(return_value=4.9)
    client, original = wire(adapter, handler)
    balance = asyncio.create_task(adapter.seller_account_snapshot("balance"))
    try:
        await asyncio.wait_for(wallet_started.wait(), 1)
        rating = await asyncio.wait_for(adapter.seller_account_snapshot("rating"), 1)
        assert rating["rating"] == 4.9
        assert not balance.done()
        assert identity_calls == ["/rest-api/public/viewer"]
        release.set()
        assert (await balance)["balance"]["available"] == 9000
    finally:
        release.set()
        await asyncio.gather(balance, return_exceptions=True)
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_account_deadline_cancels_stalled_identity_and_releases_lock(adapter, monkeypatch):
    import asyncio

    monkeypatch.setattr("shopbot.playerok.marketplace.ACCOUNT_SNAPSHOT_TIMEOUT", 0.01)
    cancelled = asyncio.Event()

    async def handler(request):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    client, original = wire(adapter, handler)
    try:
        with pytest.raises(TimeoutError):
            await adapter.seller_account_snapshot("balance")
        assert cancelled.is_set()
        assert not adapter._identity_lock.locked()
        assert adapter._identity_cache is None
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


async def test_wallet_fallback_budget_preserves_known_partial_amounts(adapter, monkeypatch):
    import asyncio

    from PlayerokAPI.types import User

    monkeypatch.setattr("shopbot.playerok.marketplace.ACCOUNT_SOURCE_TIMEOUT", 0.01)
    monkeypatch.setattr("shopbot.playerok.marketplace.ACCOUNT_WALLET_TIMEOUT", 0.015)

    async def stalled(*args, **kwargs):
        await asyncio.Event().wait()

    adapter._graphql_viewer_balance = stalled
    adapter._graphql_seller_wallet = stalled
    adapter.account.rest.get = stalled
    try:
        async with asyncio.timeout(1):
            wallet = await adapter._read_verified_wallet(
                User.from_dict({"id": "seller", "balance": {"value": 354}}), "Shop"
            )
        assert wallet["total"] == 35400
        assert wallet["available"] is None
        assert wallet["on_hold"] is None
    finally:
        await adapter.close()


async def test_profile_retries_stalled_read_without_blocking_concurrent_sections(
    adapter, monkeypatch
):
    import asyncio

    monkeypatch.setattr("shopbot.playerok.marketplace.ACCOUNT_SOURCE_TIMEOUT", 0.02)
    attempts = 0

    async def handler(request):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            await asyncio.sleep(10)
        return httpx.Response(200, json={"id": "seller", "username": "Seller"})

    client, original = wire(adapter, handler)
    try:
        first, second = await asyncio.gather(
            adapter._account_identity(), adapter._account_identity()
        )
        assert first.id == second.id == "seller"
        assert attempts == 2
    finally:
        await client.aclose()
        await original.aclose()
