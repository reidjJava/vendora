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
    assert result["diagnostics"] == [
        {
            "line": 1,
            "source_product_id": source,
            "source_product_name": "Active source",
            "state": "available",
            "has_order": False,
            "order_id": None,
            "order_state": None,
            "order_market_status": None,
            "delivery_attempted": False,
            "has_message_receipt": False,
            "reason": "other_product",
            "can_transfer": True,
        }
    ]


@pytest.mark.parametrize("state", ["available", "removed"])
def test_explicit_transfer_moves_only_order_free_stock_and_preserves_identity(shop, state):
    store, _, _ = shop
    source = store.create_product("Source", "account")
    target = store.create_product("Target", "account")
    store.add_stock(source, ["migrate:secret"], 123)
    unit = store.one("SELECT id FROM stock WHERE product_id=?", (source,))
    if state == "removed":
        store.remove_stock(source, unit["id"], 123)

    result = store.import_stock(target, ["migrate:secret"], 123, transfer_free=True)

    assert result["transferred"] == 1
    assert result["duplicates"] == result["added"] == 0
    assert result["diagnostics"] == []
    assert store.stock_count(source) == 0
    assert store.stock_count(target) == 1
    moved = store.one("SELECT * FROM stock WHERE id=?", (unit["id"],))
    assert moved["product_id"] == target and moved["state"] == "available"
    assert store.vault.decrypt(moved["cipher"]) == "migrate:secret"
    assert len(store.all("SELECT id FROM stock")) == 1
    again = store.import_stock(target, ["migrate:secret"], 123, transfer_free=True)
    assert again["already_available"] == 1


def test_cleared_bonus_stock_can_be_imported_as_regular_stock(shop):
    store, _, _ = shop
    source = store.create_product("Old gift", "account")
    target = store.create_product("New main", "account")
    assert store.bonus_import(source, ["gift:secret"], 123)["added"] == 1
    assert store.bonus_clear(source, 123) == 1
    result = store.import_stock(target, ["gift:secret"], 123)
    assert result["added"] == 1
    assert result["transferred"] == result["duplicates"] == 0
    assert store.stock_count(target) == 1


def test_import_diagnostics_do_not_expose_credentials(shop):
    store, _, _ = shop
    source = store.create_product("Source", "account")
    target = store.create_product("Target", "account")
    store.add_stock(source, ["private@mail.test:my-secret"], 123)
    response = store.import_stock(target, ["private@mail.test:my-secret"], 123)
    assert "private@mail.test" not in repr(response)
    assert "my-secret" not in repr(response)


@pytest.mark.parametrize("state", ["reserved", "sold"])
def test_unlinked_blocked_main_stock_is_reported_but_not_reissued(shop, state):
    store, _, _ = shop
    source = store.create_product("Legacy source", "account")
    target = store.create_product("New listing", "account")
    store.add_stock(source, ["gift-account:secret"], 123)
    unit = store.one("SELECT id FROM stock WHERE product_id=?", (source,))
    store.db.execute("UPDATE stock SET state=? WHERE id=?", (state, unit["id"]))

    report = store.import_stock(target, ["gift-account:secret"], 123, transfer_free=True)

    assert report["transferred"] == 0
    assert report["unavailable"] == report["blocked_state"] == report["duplicates"] == 1
    assert report["linked_to_order"] == 0
    assert report["diagnostics"][0]["state"] == state
    assert report["diagnostics"][0]["has_order"] is False
    assert report["diagnostics"][0]["can_transfer"] is False
    assert store.stock_count(target) == 0
    record = store.one("SELECT product_id FROM stock WHERE id=?", (unit["id"],))
    assert record["product_id"] == source


def test_import_diagnostics_show_sale_receipt_without_leaking_credentials(shop):
    store, _, _ = shop
    source = store.create_product("Old", "account")
    target = store.create_product("New", "account")
    store.add_stock(source, ["login:secret"], 123)
    unit = store.one("SELECT id FROM stock WHERE product_id=?", (source,))
    store.db.execute("UPDATE stock SET state='sold' WHERE id=?", (unit["id"],))
    store.db.execute(
        "INSERT INTO orders(id,item_id,chat_id,buyer,amount,market_status,stock_id,"
        "delivery_message_id,delivery_attempted_at,state,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "order-42",
            "listing-42",
            "chat-42",
            "buyer",
            20,
            "CONFIRMED",
            unit["id"],
            "msg-42",
            "2026-11-01T12:00:00+00:00",
            "delivered",
            "2026-11-01T12:00:00+00:00",
            "2026-11-01T12:00:00+00:00",
        ),
    )

    report = store.import_stock(target, ["login:secret"], 123, transfer_free=True)
    record = report["diagnostics"][0]
    assert record["order_id"] == "order-42"
    assert record["order_state"] == "delivered"
    assert record["order_market_status"] == "CONFIRMED"
    assert record["delivery_attempted"] is True
    assert record["has_message_receipt"] is True
    assert report["transferred"] == 0
    assert "login:secret" not in repr(report)


def test_invalid_transfer_flag_rejected_before_import(shop):
    store, _, _ = shop
    target = store.create_product("Target", "account")
    with pytest.raises(ValueError, match="параметр переноса"):
        store.import_stock(target, ["account:secret"], 123, transfer_free=1)
    assert store.stock_count(target) == 0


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
    result = store.import_stock(target, ["login:password"], 123, transfer_free=True)
    assert result["unavailable"] == 1 and result["duplicates"] == 1
    assert result["linked_to_order"] == 1 and result["blocked_state"] == 0
    assert result["transferred"] == 0
    assert result["diagnostics"][0]["state"] == state
    assert result["diagnostics"][0]["has_order"] is True
    assert result["diagnostics"][0]["order_id"] == sale.id
    assert result["diagnostics"][0]["order_state"] == order["state"]
    assert result["diagnostics"][0]["delivery_attempted"] is False
    assert result["diagnostics"][0]["has_message_receipt"] is False
    assert result["diagnostics"][0]["can_transfer"] is False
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
