import pytest

from shopbot.catalog import CatalogConflict
from shopbot.delivery import delivery_schema
from shopbot.store import Store
from tests.conftest import stocked


def test_atomic_template_and_schema_configuration(shop):
    store, *_ = shop
    product = store.create_product("Keys", "account")
    original = store.catalog_product(product)
    schema = {"fields": ["key"], "format": "delimited", "delimiter": "|"}
    store.catalog_save(
        product, {"schema": schema, "template": "Ваш ключ: {key}"}, original["revision"], 123
    )
    saved = store.catalog_product(product)
    assert saved["schema"] == schema and saved["template"] == "Ваш ключ: {key}"
    with pytest.raises(CatalogConflict):
        store.catalog_save(product, {"name": "Overwritten"}, original["revision"], 456)
    assert saved == store.catalog_product(product)
    assert store.one("SELECT actor FROM audit ORDER BY id DESC LIMIT 1")["actor"] == 123


def test_invalid_edit_rolls_back_every_field(shop):
    store, *_ = shop
    product = store.create_product("Keys", "account")
    original = store.catalog_product(product)
    with pytest.raises(ValueError):
        store.catalog_save(
            product, {"name": "New", "template": "Missing data"}, original["revision"], 123
        )
    assert original == store.catalog_product(product)


@pytest.mark.parametrize(
    "changes",
    [
        {"enabled": "false"},
        {"low_stock": True},
        {"low_stock": -1},
        {"low_stock": 1001},
        {"name": ""},
        {"name": 15},
        {"template": None},
        {"schema": []},
        {"republication_mode": "vip"},
        {"republication_mode": []},
        {"republication_mode": "premium"},
        {"republication_max_cost": True},
        {"republication_max_cost": -1},
        {"republication_max_cost": 100001},
        {"kind": "link"},
        {},
    ],
)
def test_catalog_edits_are_strictly_validated(shop, changes):
    store, *_ = shop
    product = store.create_product("Keys", "account")
    original = store.catalog_product(product)
    with pytest.raises(ValueError):
        store.catalog_save(product, changes, original["revision"], 123)
    assert original == store.catalog_product(product)


def test_schema_change_with_live_inventory_is_rejected(shop):
    store, *_ = shop
    product = store.create_product("Keys", "account")
    store.add_stock(product, ["KEY-001"], 123)
    original = store.catalog_product(product)
    with pytest.raises(ValueError, match="склад"):
        store.catalog_save(
            product,
            {"schema": {"fields": ["key"], "format": "json"}, "template": "{key}"},
            original["revision"],
            123,
        )
    assert delivery_schema(store.product(product)) == {}


def test_republication_policy_is_per_product_and_part_of_revision(shop):
    store, *_ = shop
    first = store.create_product("Premium keys", "account")
    second = store.create_product("Free keys", "account")
    original = store.catalog_product(first)
    assert original["republication_mode"] == "free"
    assert original["republication_max_cost"] == 0
    store.catalog_save(
        first,
        {"republication_mode": "premium", "republication_max_cost": 2500},
        original["revision"],
        123,
    )
    saved = store.catalog_product(first)
    assert saved["republication_mode"] == "premium"
    assert saved["republication_max_cost"] == 2500
    assert saved["revision"] != original["revision"]
    assert store.catalog_product(second)["republication_mode"] == "free"
    with pytest.raises(CatalogConflict):
        store.catalog_save(first, {"republication_mode": "free"}, original["revision"], 123)
    store.catalog_save(first, {"republication_mode": "free"}, saved["revision"], 123)
    assert store.catalog_product(first)["republication_mode"] == "free"


def test_existing_sqlite_products_default_to_free_and_persist_premium_after_restart(shop, tmp_path):
    store, *_ = shop
    path = tmp_path / "legacy.sqlite3"
    legacy = Store(path, store.vault, (123,))
    try:
        product = legacy.create_product("Existing keys", "account")
        legacy.db.execute("ALTER TABLE products DROP COLUMN republication_mode")
        legacy.db.execute("ALTER TABLE products DROP COLUMN republication_max_cost")
    finally:
        legacy.close()
    upgraded = Store(path, store.vault, (123,))
    try:
        current = upgraded.catalog_product(product)
        assert current["republication_mode"] == "free"
        assert current["republication_max_cost"] == 0
        upgraded.catalog_save(
            product,
            {
                "republication_mode": "premium",
                "republication_max_cost": 2500,
            },
            current["revision"],
            123,
        )
    finally:
        upgraded.close()
    restarted = Store(path, store.vault, (123,))
    try:
        current = restarted.catalog_product(product)
        assert current["republication_mode"] == "premium"
        assert current["republication_max_cost"] == 2500
    finally:
        restarted.close()


def test_preview_uses_available_data_without_reserving_or_auditing(shop):
    store, *_ = shop
    product = store.create_product("Keys", "account")
    store.add_stock(product, ["REAL-KEY-001"], 123)
    audit = store.all("SELECT * FROM audit")
    preview = store.catalog_preview(product, "Ключ: {payload}", {})
    assert preview == {"text": "Ключ: REAL-KEY-001", "real": True}
    assert store.stock_count(product) == 1 and store.all("SELECT * FROM audit") == audit
    assert store.catalog_product(product)["template"] != "Ключ: {payload}"


async def test_stock_pagination_and_clear_preserve_sold_history(shop):
    store, _, service = shop
    product, sale = await stocked(shop, values=[f"KEY-{i:03}" for i in range(23)])
    await service.process(sale.id)
    first = store.catalog_inventory(product)
    assert first["total"] == 22 and len(first["units"]) == 20 and first["next_offset"] == 20
    second = store.catalog_inventory(product, 20)
    assert len(second["units"]) == 2 and second["next_offset"] is None
    stock_id = store.order(sale.id)["stock_id"]
    assert stock_id not in [row["id"] for row in first["units"] + second["units"]]
    assert store.clear_stock(product, 123, revision=first["revision"]) == 22
    assert store.one("SELECT state FROM stock WHERE id=?", (stock_id,))["state"] == "sold"
    assert store.order(sale.id)["delivery_cipher"]


def test_stale_clear_cannot_remove_newly_imported_stock(shop):
    store, *_ = shop
    product = store.create_product("Keys", "account")
    store.add_stock(product, ["FIRST"], 123)
    revision = store.catalog_inventory(product)["revision"]
    store.add_stock(product, ["SECOND"], 456)
    with pytest.raises(CatalogConflict):
        store.clear_stock(product, 123, revision=revision)
    assert store.stock_count(product) == 2


def test_link_validation_preview_and_revision(shop):
    store, *_ = shop
    product = store.create_product("Program", "link")
    original = store.catalog_product(product)
    with pytest.raises(ValueError):
        store.catalog_link(product, "http://example.com/app", original["revision"], 123)
    store.catalog_link(product, "https://example.com/app", original["revision"], 123)
    saved = store.catalog_product(product)
    assert saved["download_payload"] == "https://example.com/app"
    assert store.catalog_preview(product, "{payload}", {})["real"]
    with pytest.raises(CatalogConflict):
        store.catalog_link(product, "", original["revision"], 123)
    store.catalog_link(product, "", saved["revision"], 123)
    assert store.catalog_product(product)["download_payload"] == ""


def test_catalog_projections_do_not_expose_ciphers(shop):
    store, *_ = shop
    product = store.create_product("Keys", "account")
    store.add_stock(product, ["SECRET"], 123)
    assert "cipher" not in repr(store.catalog_products())
    assert "cipher" not in repr(store.catalog_product(product))
    assert "fingerprint" not in repr(store.catalog_inventory(product))


def test_catalog_shows_bonus_inventory_separately_from_empty_main_stock(shop):
    store, *_ = shop
    product = store.create_product("Review gifts", "account")
    other = store.create_product("Other", "account")
    store.bonus_import(product, ["gift-one:secret", "gift-two:secret"], 123)
    details = store.catalog_product(product)
    assert details["available"] == 0
    assert details["bonus_available"] == 2
    products = {item["id"]: item for item in store.catalog_products()}
    assert products[product]["bonus_available"] == 2
    assert products[other]["bonus_available"] == 0
    assert "secret" not in repr(products)

    unit = store.bonus_inventory(product)["units"][0]
    store.db.execute("UPDATE bonus_stock SET state='reserved' WHERE id=?", (unit["id"],))
    assert store.catalog_product(product)["bonus_available"] == 1
    assert store.catalog_products()[1]["bonus_available"] == 1


def test_listing_full_configuration_is_atomic_and_cost_edit_preserves_schedule(shop):
    store, *_ = shop
    product = store.create_product("Keys", "account")
    store.bind(product, "demo:item", "Listing", 123)
    listing = store.listings(product)[0]["id"]
    row = store.management_listing(listing)
    store.management_save_listing(
        listing, {"enabled": True, "interval": 60, "cost": 100}, row["revision"], 123
    )
    store.db.execute("UPDATE listings SET next_bump_at=? WHERE id=?", ("2099-01-01", listing))
    row = store.management_listing(listing)
    store.management_save_listing(
        listing, {"enabled": True, "interval": 60, "cost": 200}, row["revision"], 123
    )
    assert store.management_listing(listing)["next_bump_at"] == "2099-01-01"
    with pytest.raises(ValueError):
        store.management_save_listing(
            listing, {"enabled": False, "interval": 2, "cost": 200}, row["revision"], 123
        )
    assert store.management_listing(listing)["enabled"]
