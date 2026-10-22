from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from shopbot.playerok.service import ShopService
from shopbot.security import Vault
from shopbot.store import Store
from tests.fakes import MockMarketplace


@pytest.fixture
def shop(tmp_path: Path):
    store = Store(tmp_path / "shop.sqlite3", Vault(Fernet.generate_key().decode()), (123, 456))
    market = MockMarketplace(store)
    # The mock and the service share one SQLite connection. Reuse the same
    # AsyncStore lock so parallel buyers never execute that connection on
    # different worker threads at the same time.
    service = ShopService(market.store, market)
    yield (store, market, service)
    store.close()


async def stocked(shop, kind="account", values=None):
    store, market, service = shop
    product_id = store.create_product("Rockstar", kind)
    await service.bind(product_id, f"demo:product-{product_id}", 123)
    if kind == "account":
        store.add_stock(product_id, values or ["login-1:secret-1", "login-2:secret-2"], 123)
    else:
        store.change_product(
            product_id, "link_cipher", store.vault.encrypt("https://example.com/app")
        )
    sale = await market.create_sale(f"demo:product-{product_id}")
    store.observe(sale)
    return (product_id, sale)
