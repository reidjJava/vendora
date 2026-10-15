import sqlite3

import pytest
from cryptography.fernet import Fernet, InvalidToken

from shopbot.playerok.service import ShopService
from shopbot.security import Vault
from shopbot.store import Store
from tests.conftest import stocked
from tests.fakes import MockMarketplace


def test_product_deletion_removes_available_and_removed_stock(shop):
    store, _, _ = shop
    product = store.create_product("Account", "account")
    store.add_stock(product, ["available-key", "removed-key"], 123)
    sid = store.one("SELECT id FROM stock ORDER BY id DESC")["id"]
    store.remove_stock(product, sid, 123)
    assert store.archive_product(product, 123) == 2
    assert store.all("SELECT * FROM stock") == []
    with pytest.raises(ValueError):
        store.product(product)


@pytest.mark.parametrize("deliver", [False, True])
async def test_deletion_keeps_order_inventory_and_exact_prepared_delivery(shop, deliver):
    store, _, service = shop
    product, sale = await stocked(shop)
    if deliver:
        await service.process(sale.id)
    else:
        store.reserve(sale)
    before = store.order(sale.id)
    assert store.archive_product(product, 123) == 1
    assert store.order(sale.id) == before
    stock = store.all("SELECT * FROM stock")
    assert len(stock) == 1 and stock[0]["id"] == before["stock_id"]
    assert stock[0]["state"] == ("sold" if deliver else "reserved")
    assert not store.due_bumps()


async def test_deletion_clears_link_but_preserves_prepared_order(shop):
    store, _, _ = shop
    product, sale = await stocked(shop, kind="link")
    order = store.reserve(sale)
    assert order["delivery_cipher"]
    assert store.archive_product(product, 123) == 0
    assert (
        store.one("SELECT link_cipher FROM products WHERE id=?", (product,))["link_cipher"] is None
    )
    assert store.order(sale.id) == order


@pytest.mark.parametrize("wrong_key", [False, True])
async def test_sqlite_upgrade_cleans_legacy_deleted_inventory_after_key_check(tmp_path, wrong_key):
    path = tmp_path / "legacy.sqlite3"
    vault = Vault(Fernet.generate_key().decode())
    store = Store(path, vault, (123,))
    market = MockMarketplace(store)
    product, sale = await stocked((store, market, ShopService(store, market)))
    order = store.reserve(sale)
    active = store.create_product("Active", "account")
    store.add_stock(active, ["active-key"], 123)
    link = store.create_product("Link", "link")
    store.change_product(link, "link_cipher", vault.encrypt("https://example.com/file"))
    store.db.execute("UPDATE products SET archived=1,enabled=0 WHERE id IN (?,?)", (product, link))
    store.db.execute("PRAGMA user_version=2")
    store.close()
    if wrong_key:
        with pytest.raises(InvalidToken):
            Store(path, Vault(Fernet.generate_key().decode()), (123,))
        with sqlite3.connect(path) as check:
            assert check.execute("SELECT COUNT(*) FROM stock").fetchone()[0] == 3
            assert check.execute("PRAGMA user_version").fetchone()[0] == 2
    else:
        reopened = Store(path, vault, (123,))
        try:
            assert reopened.stock_count(active) == 1
            rows = reopened.all("SELECT * FROM stock WHERE product_id=?", (product,))
            assert len(rows) == 1 and rows[0]["id"] == order["stock_id"]
            assert reopened.order(sale.id) == order
            assert (
                reopened.one("SELECT link_cipher FROM products WHERE id=?", (link,))["link_cipher"]
                is None
            )
            assert reopened.db.execute("PRAGMA user_version").fetchone()[0] == 4
        finally:
            reopened.close()
