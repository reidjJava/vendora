import pytest

from shopbot.delivery import parse_schema_form
from tests.conftest import stocked


def test_deleting_product_purges_unused_stock_and_allows_fresh_import(shop):
    store, _, _ = shop
    source = store.create_product("Old account", "account")
    store.add_stock(source, ["login:password"], 123)
    assert store.archive_product(source, 123) == 1
    assert store.all("SELECT * FROM stock WHERE product_id=?", (source,)) == []
    target = store.create_product("New account", "account")
    store.configure_delivery_schema(target, parse_schema_form("login,password\n:"), 123)
    result = store.import_stock(target, ["login:password"], 123)
    assert result["added"] == 1 and result["duplicates"] == 0
    row = store.one("SELECT * FROM stock WHERE product_id=?", (target,))
    assert row["product_id"] == target and row["state"] == "available"
    assert store.vault.decrypt(row["cipher"]) == "login:password"
    assert store.stock_count(target) == 1 and store.stock_count(source) == 0
    assert len(store.all("SELECT * FROM stock")) == 1


def test_reimport_can_restore_removed_unused_stock_without_creating_extra_rows(shop):
    store, _, _ = shop
    product = store.create_product("Key", "account")
    store.add_stock(product, ["license-key"], 123)
    sid = store.one("SELECT id FROM stock WHERE product_id=?", (product,))["id"]
    store.remove_stock(product, sid, 123)
    result = store.import_stock(product, ["license-key", "license-key"], 123)
    assert result["restored"] == 1 and result["already_available"] == 1
    assert result["duplicates"] == 1 and store.stock_count(product) == 1
    assert len(store.all("SELECT * FROM stock")) == 1


def test_stock_in_another_active_product_is_not_moved(shop):
    store, _, _ = shop
    source = store.create_product("Active source", "account")
    target = store.create_product("Target", "account")
    store.add_stock(source, ["same-key"], 123)
    result = store.import_stock(target, ["same-key"], 123)
    assert result["other_product"] == 1 and result["duplicates"] == 1
    assert store.stock_count(source) == 1 and store.stock_count(target) == 0


@pytest.mark.parametrize("state", ["reserved", "sold", "available", "removed"])
async def test_inventory_with_order_history_cannot_be_moved_even_if_its_state_is_changed(
    shop, state
):
    store, _, _ = shop
    source, sale = await stocked(shop, values=["login:password"])
    order = store.reserve(sale)
    store.archive_product(source, 123)
    store.db.execute("UPDATE stock SET state=? WHERE id=?", (state, order["stock_id"]))
    target = store.create_product("Target", "account")
    result = store.import_stock(target, ["login:password"], 123)
    assert result["unavailable"] == 1 and result["duplicates"] == 1
    assert store.stock_count(target) == 0
    assert (
        store.one("SELECT product_id FROM stock WHERE id=?", (order["stock_id"],))["product_id"]
        == source
    )


def test_bad_import_is_atomic_after_old_product_was_deleted(shop):
    store, _, _ = shop
    source = store.create_product("Old", "account")
    store.add_stock(source, ["key"], 123)
    store.archive_product(source, 123)
    target = store.create_product("New", "account")
    with pytest.raises(ValueError):
        store.import_stock(target, ["key", "x" * 1501], 123)
    assert store.all("SELECT * FROM stock") == []
    assert store.stock_count(source) == 0 and store.stock_count(target) == 0
