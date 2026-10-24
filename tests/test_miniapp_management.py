from unittest.mock import AsyncMock

import pytest
from aiohttp.test_utils import TestClient, TestServer

from shopbot.domain import Sale, utcnow
from shopbot.miniapp.app import create_app
from tests.miniapp_support import signed
from tests.test_memberships import join
from tests.test_memberships import team as team
from tests.test_postgres import URL
from tests.test_postgres import database as database

pytestmark = pytest.mark.skipif(not URL, reason="Use disposable PostgreSQL")


def auth(platform, actor):
    return {"Authorization": "tma " + signed(actor, token=platform.settings.telegram_token)}


@pytest.fixture
async def panel(team):
    platform, owner, *_ = team
    async with TestClient(TestServer(create_app(platform.settings, platform))) as client:
        yield client, team


async def quote(client, platform, actor, shop, action, target=None, parameters=None):
    value = {"action": action, "target": target, "parameters": parameters or {}}
    response = await client.post(
        f"/api/shops/{shop}/confirmations", headers=auth(platform, actor), json=value
    )
    return response, value


async def execute(client, platform, actor, shop, value, token):
    return await client.post(
        f"/api/shops/{shop}/actions",
        headers=auth(platform, actor),
        json={**value, "confirmation": token},
    )


async def test_bonus_config_and_stock_are_tenant_isolated(panel):
    client, team = panel
    platform, owner, manager, shop, other, service, product, private_product = team
    await join(team)
    url = f"/api/shops/{shop}/products/{product}/bonus"
    response = await client.get(url, headers=auth(platform, manager))
    assert response.status == 200
    initial = await response.json()
    assert initial["enabled"] is False
    assert initial["available"] == 0
    config = {
        "enabled": True,
        "trigger": "review",
        "kind": "unique",
        "template": "Спасибо! 🎁 {bonus}",
        "payload": "",
        "revision": initial["revision"],
    }
    response = await client.patch(url, headers=auth(platform, manager), json=config)
    assert response.status == 200
    assert (await response.json())["trigger"] == "review"
    response = await client.post(
        url + "/stock",
        headers=auth(platform, manager),
        json={"text": "bonus@mail:secret\nbonus2@mail:secret"},
    )
    assert response.status == 200
    assert (await response.json())["added"] == 2
    response = await client.get(url, headers=auth(platform, owner))
    details = await response.json()
    assert details["available"] == 2
    assert "secret" not in str(details)
    assert details["history"] == []
    # Manager of the first shop cannot inspect the owner's second private shop.
    response = await client.get(
        f"/api/shops/{other}/products/{private_product}/bonus",
        headers=auth(platform, manager),
    )
    assert response.status == 403
    response = await client.post(
        url + "/stock/clear",
        headers=auth(platform, owner),
        json={},
    )
    assert response.status == 200
    assert (await response.json())["removed"] == 2
    assert (await service.store.bonus_details(product))["available"] == 0


async def test_bonus_inventory_is_independent_and_authenticated(panel):
    client, team = panel
    platform, owner, manager, shop, other, service, product, private_product = team
    await join(team)
    await service.store.add_stock(product, ["main-only:secret"], owner)
    before = await service.store.stock_count(product)
    path = f"/api/shops/{shop}/products/{product}/bonus/stock"
    response = await client.post(
        path, headers=auth(platform, owner), json={"text": "main-only:secret"}
    )
    assert response.status == 200
    result = await response.json()
    assert result["added"] == 1 and result["duplicates"] == 0
    assert await service.store.stock_count(product) == before
    response = await client.get(path, headers=auth(platform, manager))
    assert response.status == 200
    payload = await response.json()
    assert payload["total"] == 1 and payload["units"][0]["payload"] == "main-only:secret"
    unit_id = payload["units"][0]["id"]
    response = await client.post(
        path,
        headers=auth(platform, owner),
        json={"text": "main-only:secret", "transfer_available": True},
    )
    assert response.status == 400
    response = await client.get(
        f"/api/shops/{other}/products/{private_product}/bonus/stock",
        headers=auth(platform, manager),
    )
    assert response.status == 403
    response = await client.delete(path + f"/{unit_id}", headers=auth(platform, owner))
    assert response.status == 200
    assert (await service.store.bonus_inventory(product))["total"] == 0
    assert await service.store.stock_count(product) == before


async def test_seller_balance_and_reviews_are_owner_only(panel, monkeypatch):
    from shopbot.control import ControlService

    client, team = panel
    platform, owner, manager, shop, other, *_ = team
    await join(team)
    account = AsyncMock(
        return_value={
            "username": "ElysiumStore",
            "rating": 4.9,
            "reviews_count": 10,
            "balance": {"available": 12345, "frozen": 0, "pending_income": 100},
        }
    )
    reviews = AsyncMock(
        return_value={"total": 1, "reviews": [{"id": "one", "rating": 5}], "next_cursor": None}
    )
    monkeypatch.setattr(ControlService, "account_snapshot", account)
    monkeypatch.setattr(ControlService, "seller_reviews", reviews)

    base = f"/api/shops/{shop}"
    assert (await client.get(base + "/profile", headers=auth(platform, manager))).status == 403
    assert (await client.get(base + "/reviews", headers=auth(platform, manager))).status == 403
    response = await client.get(f"/api/shops/{other}/profile", headers=auth(platform, manager))
    assert response.status == 403

    response = await client.get(base + "/profile", headers=auth(platform, owner))
    assert response.status == 200
    assert (await response.json())["balance"]["available"] == 12345
    response = await client.get(base + "/reviews", headers=auth(platform, owner))
    assert response.status == 200
    assert (await response.json())["reviews"][0]["id"] == "one"
    account.assert_awaited_once()
    reviews.assert_awaited_once_with(None)


async def test_members_owner_only_invites_and_immediate_revocation(panel):
    client, team = panel
    platform, owner, manager, shop, _, service, *_ = team
    await join(team)
    await platform.registry.set_bot_username(98765, "test_shop_bot")
    response = await client.get(f"/api/shops/{shop}/members", headers=auth(platform, manager))
    assert response.status == 403
    response, _ = await quote(client, platform, manager, shop, "delete")
    assert response.status == 403
    response = await client.post(
        f"/api/shops/{shop}/invitations", headers=auth(platform, manager), json={}
    )
    assert response.status == 403
    response = await client.post(
        f"/api/shops/{shop}/invitations", headers=auth(platform, owner), json={}
    )
    assert response.status == 200
    token = (await response.json())["url"].split("join_")[1]
    response = await client.post(
        "/api/invitations/accept", headers=auth(platform, manager + 1), json={"token": token}
    )
    assert response.status == 200
    response = await client.post(
        "/api/invitations/accept", headers=auth(platform, manager + 2), json={"token": token}
    )
    assert response.status == 400
    response, value = await quote(client, platform, owner, shop, "member_revoke", manager)
    confirmation = (await response.json())["confirmation"]
    assert (await execute(client, platform, owner, shop, value, confirmation)).status == 200
    assert (
        await client.get(f"/api/shops/{shop}/products", headers=auth(platform, manager))
    ).status == 403


async def test_confirmation_is_bound_to_actor_shop_parameters_and_single_use(panel):
    client, team = panel
    platform, owner, manager, shop, other, service, product, *_ = team
    await join(team)
    budget = await service.store.management_budget()
    response, value = await quote(
        client,
        platform,
        owner,
        shop,
        "budget",
        parameters={"cents": 1234, "revision": budget["revision"]},
    )
    assert response.status == 200
    token = (await response.json())["confirmation"]
    assert (await execute(client, platform, manager, shop, value, token)).status == 409
    assert (await execute(client, platform, owner, other, value, token)).status == 409
    changed = {**value, "parameters": {**value["parameters"], "cents": 9999}}
    assert (await execute(client, platform, owner, shop, changed, token)).status == 409
    assert (await execute(client, platform, owner, shop, value, token)).status == 200
    assert await service.store.setting("daily_bump_budget") == "1234"
    assert (await execute(client, platform, owner, shop, value, token)).status == 409


async def test_listing_settings_are_atomic_and_paid_action_has_approved_ceiling(panel):
    client, team = panel
    platform, owner, _, shop, _, service, product, *_ = team
    await service.store.bind(product, "demo:item", "Listing", owner)
    listing = (await service.store.listings(product))[0]["id"]
    original = await service.store.management_listing(listing)
    parameters = {"enabled": True, "interval": 60, "cost": 250, "revision": original["revision"]}
    response, value = await quote(
        client, platform, owner, shop, "listing_save", listing, parameters
    )
    token = (await response.json())["confirmation"]
    assert (await execute(client, platform, owner, shop, value, token)).status == 200
    row = await service.store.management_listing(listing)
    assert row["bump_minutes"] == 60 and row["bump_max_cost"] == 250
    response, value = await quote(client, platform, owner, shop, "bump", listing, {"max_cost": 250})
    token = (await response.json())["confirmation"]
    platform.client.call = AsyncMock(return_value="Поднят")
    assert (await execute(client, platform, owner, shop, value, token)).status == 200
    platform.client.call.assert_awaited_once_with(
        owner, shop, "shop.bump", listing_id=listing, manual=True, max_cost=250
    )
    assert (await execute(client, platform, owner, shop, value, token)).status == 409
    response, value = await quote(
        client, platform, owner, shop, "listing_save", listing, parameters
    )
    assert response.status == 409


async def test_position_schedule_requires_confirmation_and_explains_paid_renewal(panel):
    client, team = panel
    platform, owner, _, shop, _, service, product, *_ = team
    await service.store.bind(product, "demo:rockstar", "Rockstar", owner)
    listing = (await service.store.listings(product))[0]["id"]
    revision = (await service.store.management_listing(listing))["revision"]
    data = {
        "enabled": True,
        "mode": "position",
        "interval": 240,
        "cost": 1500,
        "threshold": 5,
        "renewal_tariff_id": "demo-premium",
        "confirmed": False,
        "revision": revision,
    }
    response, _ = await quote(client, platform, owner, shop, "listing_save", listing, data)
    assert response.status == 400
    data["confirmed"] = True
    response, action = await quote(client, platform, owner, shop, "listing_save", listing, data)
    assert response.status == 200
    result = await response.json()
    assert "каждые 10 мин" in result["summary"]
    assert "Обновить Премиум" in result["summary"]
    response = await execute(client, platform, owner, shop, action, result["confirmation"])
    assert response.status == 200
    saved = await service.store.management_listing(listing)
    assert saved["bump_mode"] == "position"
    assert saved["bump_position_threshold"] == 5
    assert saved["bump_renewal_tariff_id"] == "demo-premium"
    assert saved["bump_enabled"] == 1


async def test_premium_diagnostics_endpoint_is_read_only_and_authorized(panel):
    client, team = panel
    platform, owner, manager, shop, _, service, product, *_ = team
    await service.store.bind(product, "demo:rockstar", "Listing", owner)
    listing = (await service.store.listings(product))[0]["id"]
    result = {"item_id": "demo:rockstar", "priority": "PREMIUM", "tariffs": []}
    platform.client.call = AsyncMock(return_value=result)
    path = f"/api/shops/{shop}/listings/{listing}/promotion-diagnostics"

    response = await client.get(path, headers=auth(platform, owner))
    assert response.status == 200
    assert (await response.json()) == result
    platform.client.call.assert_awaited_once_with(
        owner, shop, "shop.promotion_diagnostics", listing_id=listing
    )

    response = await client.get(path, headers=auth(platform, manager))
    assert response.status == 403
    assert platform.client.call.await_count == 1

    response = await client.get(
        f"/api/shops/{shop}/listings/{listing + 999}/promotion-diagnostics",
        headers=auth(platform, owner),
    )
    assert response.status == 400
    assert platform.client.call.await_count == 1


async def test_stale_paid_quote_is_rejected_after_limit_change(panel):
    client, team = panel
    platform, owner, _, shop, _, service, product, *_ = team
    await service.store.bind(product, "demo:item", "Listing", owner)
    listing = (await service.store.listings(product))[0]["id"]
    response, value = await quote(client, platform, owner, shop, "bump", listing, {"max_cost": 0})
    token = (await response.json())["confirmation"]
    await service.store.set_bump_cost(listing, 200, owner)
    platform.client.call = AsyncMock()
    assert (await execute(client, platform, owner, shop, value, token)).status == 409
    platform.client.call.assert_not_awaited()


async def test_order_projection_and_retry_require_saved_delivery(panel):
    client, team = panel
    platform, owner, _, shop, _, service, product, *_ = team
    store = service.store
    await store.bind(product, "demo:item", "Listing", owner)
    sale = Sale("web-order", "demo:item", "chat", "Buyer", 120, "PAID", utcnow(), True)
    await store.observe(sale)
    response, value = await quote(client, platform, owner, shop, "retry", sale.id)
    assert response.status == 409
    await store.add_stock(product, ["PRIVATE-KEY"], owner)
    await store.reserve(sale)
    await store.state(sale.id, "uncertain", "Check chat")
    response = await client.get(
        f"/api/shops/{shop}/orders/{sale.id}", headers=auth(platform, owner)
    )
    data = await response.json()
    assert data["delivery_text"] and data["can_retry"] and "cipher" not in repr(data)
    for invalid in ({}, {"reviewed": False}, {"reviewed": 1}, {"reviewed": True, "extra": True}):
        response, _ = await quote(client, platform, owner, shop, "retry", sale.id, invalid)
        assert response.status == 409
    response, value = await quote(
        client, platform, owner, shop, "retry", sale.id, {"reviewed": True}
    )
    token = (await response.json())["confirmation"]
    platform.client.call = AsyncMock()
    assert (await execute(client, platform, owner, shop, value, token)).status == 200
    platform.client.call.assert_awaited_once_with(
        owner, shop, "shop.process", deal_id=sale.id, manual_retry=True
    )


async def test_disabled_shop_settings_restore_and_owner_delete_authorization(panel):
    client, team = panel
    platform, owner, manager, shop, _, service, *_ = team
    await join(team)
    await platform.registry.disable(owner, shop)
    response = await client.get(f"/api/shops/{shop}", headers=auth(platform, manager))
    assert response.status == 200 and not (await response.json())["enabled"]
    response = await client.post(
        f"/api/shops/{shop}/restore", headers=auth(platform, manager), json={}
    )
    assert response.status == 200
    response, _ = await quote(client, platform, manager, shop, "delete")
    assert response.status == 403
    response, value = await quote(client, platform, owner, shop, "delete")
    token = (await response.json())["confirmation"]
    platform.delete = AsyncMock(side_effect=platform.registry.delete)
    assert (await execute(client, platform, owner, shop, value, token)).status == 200
    assert (await client.get(f"/api/shops/{shop}", headers=auth(platform, owner))).status == 403
