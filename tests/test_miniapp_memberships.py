import pytest
from aiohttp.test_utils import TestClient, TestServer

from shopbot.miniapp.app import create_app
from tests.miniapp_support import signed
from tests.test_memberships import join
from tests.test_memberships import team as team
from tests.test_postgres import URL
from tests.test_postgres import database as database

pytestmark = pytest.mark.skipif(not URL, reason="Set TEST_DATABASE_URL to disposable PostgreSQL")


def auth(platform, actor):
    return {"Authorization": "tma " + signed(actor, token=platform.settings.telegram_token)}


async def test_http_manager_isolation_and_immediate_revocation(team):
    platform, owner, manager, shop, other, service, product, private_product = team
    await join(team)
    async with TestClient(TestServer(create_app(platform.settings, platform))) as client:
        headers = auth(platform, manager)
        prefix = f"/api/shops/{shop}/products"
        response = await client.get("/api/session", headers=headers)
        assert [row["id"] for row in (await response.json())["shops"]] == [shop]
        response = await client.get(f"{prefix}/{product}", headers=headers)
        assert response.status == 200
        original = await response.json()
        response = await client.patch(
            f"{prefix}/{product}",
            headers=headers,
            json={"revision": original["revision"], "name": "Manager edit"},
        )
        assert response.status == 200
        response = await client.post(
            f"{prefix}/{product}/stock", headers=headers, json={"text": "MANAGER-KEY"}
        )
        assert response.status == 200
        response = await client.get(f"/api/shops/{other}/products", headers=headers)
        assert response.status == 403
        response = await client.get(f"{prefix}/{private_product}", headers=headers)
        assert response.status == 400
        assert (await client.delete(f"/api/shops/{shop}", headers=headers)).status == 405
        assert (await client.get(f"/api/shops/{shop}/members", headers=headers)).status == 403
        await platform.registry.revoke_member(owner, shop, manager)
        response = await client.post(
            f"{prefix}/{product}/stock", headers=headers, json={"text": "AFTER-REVOKE"}
        )
        assert response.status == 403
        assert await service.store.stock_count(product) == 1
        audits = await service.store.all("SELECT actor FROM audit WHERE action='product.configure'")
        assert audits[-1]["actor"] == manager


async def test_postgres_catalog_conflicts_across_two_panels(team):
    platform, owner, manager, shop, _, service, product, _ = team
    await join(team)
    first = await platform.service_for(owner, shop)
    second = await platform.service_for(manager, shop)
    original = await first.store.catalog_product(product)
    await second.store.catalog_save(product, {"name": "Updated"}, original["revision"], owner)
    # The actual authenticated actor replaces a forged actor argument.
    audits = await first.store.all("SELECT actor FROM audit WHERE action='product.configure'")
    assert audits[-1]["actor"] == manager
    from shopbot.catalog import CatalogConflict

    with pytest.raises(CatalogConflict):
        await first.store.catalog_save(product, {"name": "Stale"}, original["revision"], owner)
    await first.store.add_stock(product, ["FIRST"], owner)
    inventory = await first.store.catalog_inventory(product)
    await second.store.add_stock(product, ["SECOND"], owner)
    with pytest.raises(CatalogConflict):
        await first.store.clear_stock(product, owner, revision=inventory["revision"])
    assert await service.store.stock_count(product) == 2
