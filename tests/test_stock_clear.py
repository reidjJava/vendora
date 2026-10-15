import pytest

from tests.conftest import stocked
from tests.test_miniapp_http import headers
from tests.test_miniapp_http import panel as panel


async def test_clear_stock_purges_only_unused_units_and_preserves_sales_and_other_products(shop):
    store, market, service = shop
    product, first_sale = await stocked(
        shop, values=["reserved-key", "sold-key", "removed-key", "linked-key", "available-key"]
    )
    reserved = store.reserve(first_sale)
    second_sale = await market.create_sale(f"demo:product-{product}")
    store.observe(second_sale)
    await service.process(second_sale.id)
    removed = store.one(
        "SELECT id FROM stock WHERE product_id=? AND state='available' ORDER BY id LIMIT 1",
        (product,),
    )
    store.remove_stock(product, removed["id"], 123)
    linked_sale = await market.create_sale(f"demo:product-{product}")
    store.observe(linked_sale)
    linked = store.reserve(linked_sale)
    # Even a legacy row with an incorrect state must survive while an order references it.
    store.db.execute("UPDATE stock SET state='available' WHERE id=?", (linked["stock_id"],))
    other = store.create_product("Other product", "account")
    store.add_stock(other, ["other-key"], 123)
    before = {
        "orders": store.all("SELECT * FROM orders"),
        "outbox": store.all("SELECT * FROM outbox"),
        "product": store.product(product),
        "listings": store.listings(product),
    }
    assert store.clear_stock(product, 123) == 2
    assert {r["id"] for r in store.all("SELECT id FROM stock WHERE product_id=?", (product,))} == {
        reserved["stock_id"],
        store.order(second_sale.id)["stock_id"],
        linked["stock_id"],
    }
    assert store.all("SELECT * FROM orders") == before["orders"]
    assert store.all("SELECT * FROM outbox") == before["outbox"]
    assert store.product(product) == before["product"]
    assert store.listings(product) == before["listings"]
    assert store.stock_count(other) == 1
    assert store.clear_stock(product, 123) == 0
    assert store.add_stock(other, ["removed-key", "available-key"], 123) == (2, 0)


def test_clear_stock_rejects_programs_without_removing_download_link(shop):
    store, _, _ = shop
    product = store.create_product("Program", "link")
    cipher = store.vault.encrypt("https://example.com/app")
    store.change_product(product, "link_cipher", cipher, 123)
    with pytest.raises(ValueError, match="ссылку"):
        store.clear_stock(product, 123)
    assert store.product(product)["link_cipher"] == cipher


async def test_stock_clear_requires_fresh_revision_for_exact_product(panel):
    client, platform = panel
    first = platform.backend.create_product("Account", "account", 123)
    other = platform.backend.create_product("Other", "account", 123)
    platform.backend.add_stock(first, ["first-key", "second-key"], 123)
    platform.backend.add_stock(other, ["other-key"], 123)
    path = f"/api/shops/1/products/{first}/stock"
    state = await (await client.get(path, headers=headers())).json()
    revision = state["revision"]
    # Inspecting a confirmation does not remove data.
    assert platform.backend.stock_count(first) == 2
    forged = await client.post(
        f"/api/shops/1/products/{other}/stock/clear",
        headers=headers(),
        json={"revision": revision},
    )
    assert forged.status == 409
    assert platform.backend.stock_count(other) == 1
    response = await client.post(path + "/clear", headers=headers(), json={"revision": revision})
    assert response.status == 200
    assert platform.backend.stock_count(first) == 0
    platform.backend.add_stock(first, ["new-key"], 123)
    response = await client.post(path + "/clear", headers=headers(), json={"revision": revision})
    assert response.status == 409
    assert platform.backend.stock_count(first) == 1
    assert len(platform.backend.products()) == 2
