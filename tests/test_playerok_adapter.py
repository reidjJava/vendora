import json
from types import SimpleNamespace

import httpx
import pytest
from PlayerokAPI import Account
from PlayerokAPI.exceptions import ForbiddenError, RequestTimeoutError

from shopbot.config import Settings
from shopbot.domain import Promotion, Sale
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
                    "item": {"id": "item", "price": 350},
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
        assert len([r for r in requests if r["operationName"] == "Deals"]) == 2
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


@pytest.mark.parametrize("failure", ["timeout", "network", "server"])
async def test_sales_read_retries_once_after_transient_error(adapter, monkeypatch, caplog, failure):
    requests, sleeps = [], []

    def handler(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            if failure == "timeout":
                raise httpx.ReadTimeout("private-token", request=request)
            if failure == "network":
                raise httpx.ConnectError("private-token", request=request)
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


async def test_persistent_sales_timeout_stops_after_two_attempts(adapter, monkeypatch):
    requests = []

    def handler(request):
        requests.append(request)
        raise httpx.ReadTimeout("private-data", request=request)

    async def sleep(delay):
        pass

    monkeypatch.setattr("shopbot.playerok.marketplace.asyncio.sleep", sleep)
    client, original = wire(adapter, handler)
    try:
        with pytest.raises(RequestTimeoutError) as error:
            await adapter.sales()
        assert len(requests) == 2 and error.value.shopbot_operation == "sales"
    finally:
        await client.aclose()
        await original.aclose()
        await adapter.close()


@pytest.mark.parametrize("operation", ["delivery", "status", "promotion"])
async def test_write_timeout_is_never_retried_by_read_recovery(adapter, operation):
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
        raise httpx.ReadTimeout("private-credentials", request=request)

    client, original = wire(adapter, handler)
    sale = Sale("deal", "item", "chat", "buyer", 10, "PAID", "", True)
    try:
        with pytest.raises(RequestTimeoutError):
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
