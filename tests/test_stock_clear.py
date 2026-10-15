import pytest

from tests.conftest import stocked
from tests.test_telegram import console as console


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


async def test_stock_clear_requires_fresh_confirmation_for_exact_product(console):
    store, session, update = console
    product = store.create_product("Account", "account")
    other = store.create_product("Other", "account")
    store.add_stock(product, ["first-key", "second-key"], 123)
    store.add_stock(other, ["other-key"], 123)
    await update(callback=f"stock:{product}:0")
    assert any(
        button.callback_data == f"stockclear:{product}"
        for row in session.calls[-1].reply_markup.inline_keyboard
        for button in row
    )

    async def confirmation():
        await update(callback=f"stockclear:{product}")
        assert store.stock_count(product) == 2
        return session.calls[-1].reply_markup.inline_keyboard[0][0].callback_data

    cancelled = await confirmation()
    await update(callback=f"stock:{product}:0")
    await update(callback=cancelled)
    assert store.stock_count(product) == 2
    forged = (await confirmation()).replace(f":{product}:", f":{other}:")
    await update(callback=forged)
    assert store.stock_count(other) == 1 and store.stock_count(product) == 2
    confirmed = await confirmation()
    await update(callback=confirmed)
    assert store.stock_count(product) == 0 and store.stock_count(other) == 1
    assert len(store.products()) == 2
    store.add_stock(product, ["new-key"], 123)
    await update(callback=confirmed)
    assert store.stock_count(product) == 1
    assert "устарело" in session.calls[-1].text
