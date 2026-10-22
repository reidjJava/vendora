"""Raw Playerok wallet evidence is visible to owners, never posted as revenue."""

from types import SimpleNamespace

import pytest

from shopbot.playerok.finance_transactions import project_transaction
from shopbot.playerok.marketplace import PlayerokMarketplace


def transaction(
    *,
    value="125.25",
    fee="5.05",
    operation="SELL",
    status="CONFIRMED",
    identifier="txn-01",
):
    return SimpleNamespace(
        id=identifier,
        raw={
            "value": value,
            "fee": fee,
            "createdAt": "2026-10-20T09:00:00Z",
            "completedAt": "2026-10-20T09:01:00Z",
            "user": {"email": "private@example.com", "token": "NEVER_LEAK"},
            "paymentAccount": {"number": "12345678"},
        },
        operation=SimpleNamespace(value=operation),
        status=SimpleNamespace(value=status),
        direction=SimpleNamespace(value="IN"),
        user=SimpleNamespace(email="private@example.com"),
    )


def test_wallet_projection_uses_raw_decimal_precision_without_private_metadata():
    result = project_transaction(transaction())
    assert result == {
        "id": "txn-01",
        "operation": "SELL",
        "direction": "IN",
        "status": "CONFIRMED",
        "value_cents": 12525,
        "fee_cents": 505,
        "created_at": "2026-10-20T09:00:00Z",
        "completed_at": "2026-10-20T09:01:00Z",
        "item_id": None,
        "settlement_verified": False,
    }
    assert "private@" not in str(result)
    assert "NEVER_LEAK" not in str(result)
    assert "12345678" not in str(result)


@pytest.mark.parametrize("invalid", ["1.001", -1, float("nan"), True, None, {}, "Infinity"])
def test_wallet_projection_does_not_forge_unknown_monetary_values(invalid):
    result = project_transaction(transaction(value=invalid, fee=invalid))
    assert result["value_cents"] is None
    assert result["fee_cents"] is None
    assert result["settlement_verified"] is False


def test_wallet_projection_distinguishes_zero_from_missing_fee():
    assert project_transaction(transaction(value="0", fee="0"))["fee_cents"] == 0
    assert project_transaction(transaction(fee=None))["fee_cents"] is None


@pytest.mark.asyncio
async def test_wallet_fetch_is_read_only_and_cursor_is_not_invented():
    calls = []

    async def execute(query, variables, *, operation_name, auth):
        assert operation_name == "FinanceTransactions" and auth is True
        assert "itemId" in query
        calls.append(
            (
                variables["filter"],
                variables["pagination"]["first"],
                variables["pagination"].get("after"),
            )
        )
        item = transaction()
        return {
            "transactions": {
                "edges": [
                    {
                        "node": {
                            "id": item.id,
                            "operation": "SELL",
                            "status": "CONFIRMED",
                            "direction": "IN",
                            **item.raw,
                            "itemId": "original-listing",
                        }
                    }
                ],
                "pageInfo": {"hasNextPage": True, "endCursor": "opaque-next"},
            }
        }

    async def read(stage, operation, *args, **kwargs):
        assert stage == "finance-transactions"
        return await operation(*args, **kwargs)

    client = object.__new__(PlayerokMarketplace)
    client.seller_id = "owner-id"
    client.account = SimpleNamespace(graphql=SimpleNamespace(execute=execute))
    client._read = read

    result = await client.finance_transactions("page-1")
    assert calls == [({"userId": "owner-id"}, 20, "page-1")]
    assert result["transactions"][0]["value_cents"] == 12525
    assert result["transactions"][0]["item_id"] == "original-listing"
    assert result["next_cursor"] == "opaque-next"
    assert result["reconciliation"] == "not_imported"
    with pytest.raises(ValueError):
        await client.finance_transactions("x" * 600)
    assert calls == [({"userId": "owner-id"}, 20, "page-1")]


@pytest.mark.asyncio
async def test_playerok_wallet_link_is_derived_from_deal_transaction_not_matching_amount():
    client = object.__new__(PlayerokMarketplace)
    client.seller_id = "seller-1"
    calls = []

    async def sale(deal_id):
        calls.append(("sale", deal_id))
        return SimpleNamespace(seller_owned=True, item_id="local-lot")

    async def query(*args, **kwargs):
        return {
            "deal": {
                "id": "deal-1",
                "direction": "OUT",
                "status": "CONFIRMED",
                "completedAt": "2026-10-20T13:29:35.792Z",
                "item": {"user": {"id": "seller-1"}},
                "transaction": {"id": "txn-1"},
            }
        }

    async def read(stage, operation, *args, **kwargs):
        calls.append(("read", stage))
        return await operation(*args, **kwargs)

    client.sale = sale
    client.account = SimpleNamespace(graphql=SimpleNamespace(execute=query))
    client._read = read
    result = await client.finance_verified_deal_transaction("deal-1")
    assert result == {
        "deal_id": "deal-1",
        "transaction_id": "txn-1",
        "item_id": "local-lot",
        "deal_status": "CONFIRMED",
        "deal_completed_at": "2026-10-20T13:29:35.792Z",
    }
    assert calls == [("sale", "deal-1"), ("read", "finance-deal-transaction")]

    async def foreign(*args, **kwargs):
        return {
            "deal": {
                "id": "deal-1",
                "direction": "OUT",
                "item": {"user": {"id": "another-seller"}},
                "transaction": {"id": "txn-1"},
            }
        }

    client.account = SimpleNamespace(graphql=SimpleNamespace(execute=foreign))
    with pytest.raises(ValueError, match="не принадлежит"):
        await client.finance_verified_deal_transaction("deal-1")
