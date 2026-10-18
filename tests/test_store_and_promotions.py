import pytest
from cryptography.fernet import Fernet, InvalidToken

from shopbot.delivery import KINDS, validate_template
from shopbot.domain import Promotion
from shopbot.security import Vault
from shopbot.store import Store

from .conftest import stocked


async def test_credentials_are_encrypted_and_deduplicated_globally(shop):
    store, market, service = shop
    product, sale = await stocked(shop)
    other = store.create_product("CCD", "account")
    assert store.add_stock(other, ["login-1:secret-1", "login-1:secret-1"], 123) == (0, 2)
    await service.process(sale.id)
    assert store.add_stock(product, ["login-1:secret-1"], 123) == (0, 1)
    assert "secret-1" not in repr(store.all("SELECT * FROM stock"))
    assert "secret-1" not in repr(store.all("SELECT * FROM orders"))
    assert "secret-1" not in repr(store.all("SELECT * FROM outbox"))


def test_import_is_all_or_nothing(shop):
    store, _, _ = shop
    product = store.create_product("Test", "account")
    with pytest.raises(ValueError):
        store.add_stock(product, ["valid", "a" * 1501], 123)
    assert store.stock_count(product) == 0


async def test_reserved_stock_cannot_be_deleted(shop):
    store, market, service = shop
    product, sale = await stocked(shop)
    reserved = store.reserve(sale)
    with pytest.raises(ValueError):
        store.remove_stock(product, reserved["stock_id"], 123)


@pytest.mark.parametrize(
    "value",
    ["http://example.com", "file:///tmp/secret", "not-url", "https://user:pass@example.com"],
)
def test_download_link_validation(value):
    with pytest.raises(ValueError):
        KINDS["link"].validate(value)


@pytest.mark.parametrize(
    "value",
    [
        "{payload.__class__}",
        "{payload!r}",
        "{payload:1000000}",
        "{unknown}",
        "no payload",
        "{payload}{",
    ],
)
def test_template_rejects_attribute_access_and_invalid_fields(value):
    with pytest.raises(ValueError):
        validate_template(value)


def test_wrong_encryption_key_fails_before_using_inventory(shop, tmp_path):
    with pytest.raises(InvalidToken):
        Store(tmp_path / "shop.sqlite3", Vault(Fernet.generate_key().decode()), ())


async def test_premium_diagnostics_does_not_purchase_or_record_promotions(shop):
    store, _, service = shop
    product, _ = await stocked(shop)
    listing = store.listings(product)[0]
    result = await service.promotion_diagnostics(listing["id"])
    assert result["item_id"] == listing["item_id"]
    assert result["priority"] == "PREMIUM"
    assert result["priority_position"] == 3
    assert store.all("SELECT * FROM promotions") == []


async def test_paid_promotion_needs_both_limits(shop, monkeypatch):
    store, market, service = shop
    product, _ = await stocked(shop)
    listing = store.listings(product)[0]

    async def paid(item_id, max_cost):
        return Promotion("paid", 5000)

    monkeypatch.setattr(market, "promotion", paid)
    with pytest.raises(ValueError, match="лимита"):
        await service.bump(listing["id"], manual=True)
    store.set_bump_cost(listing["id"], 5000, 123)
    with pytest.raises(ValueError, match="бюджет"):
        await service.bump(listing["id"], manual=True)
    store.setting("daily_bump_budget", "5000")
    assert "50 ₽" in await service.bump(listing["id"], manual=True)
    with pytest.raises(ValueError, match="бюджет"):
        await service.bump(listing["id"], manual=True)


async def test_ambiguous_promotion_blocks_retries_and_holds_budget(shop, monkeypatch):
    store, market, service = shop
    product, _ = await stocked(shop)
    listing = store.listings(product)[0]
    store.set_bump_cost(listing["id"], 5000, 123)
    store.setting("daily_bump_budget", "5000")

    async def paid(item_id, max_cost):
        return Promotion("paid", 5000)

    async def fail(item_id, promotion):
        raise TimeoutError

    monkeypatch.setattr(market, "promotion", paid)
    monkeypatch.setattr(market, "promote", fail)
    with pytest.raises(TimeoutError):
        await service.bump(listing["id"], manual=True)
    with pytest.raises(ValueError, match="неизвестен"):
        await service.bump(listing["id"], manual=True)
    store.review_promotions(listing["id"], True, 123)
    with pytest.raises(ValueError, match="бюджет"):
        await service.bump(listing["id"], manual=True)


async def test_bumps_skip_empty_stock_and_respect_pauses(shop):
    store, market, service = shop
    product = store.create_product("Empty", "account")
    await service.bind(product, "demo:empty", 123)
    listing = store.listings(product)[0]
    store.change_listing(listing["id"], bump_minutes=30)
    assert "нет товара" in await service.bump(listing["id"], manual=True)
    assert not store.all("SELECT * FROM promotions")
    store.change_product(product, "enabled", 0)
    with pytest.raises(ValueError):
        await service.bump(listing["id"], manual=True)


async def test_outbox_durable_and_backoff_does_not_block_other_admin(shop):
    store, _, _ = shop
    store.notify("test", "Purchase")
    store.notify("test", "Purchase")
    rows = store.due_notifications()
    assert len(rows) == 2
    store.notification_result(rows[0], False)
    store.notification_result(rows[1], True)
    assert store.due_notifications() == []
    assert store.one("SELECT * FROM outbox WHERE id=?", (rows[0]["id"],))["attempts"] == 1


async def test_repeated_confirmation_does_not_pay_twice(shop):
    store, market, service = shop
    product, _ = await stocked(shop)
    listing = store.listings(product)[0]
    await service.bump(listing["id"], manual=True)
    with pytest.raises(ValueError, match="уже поднят"):
        await service.bump(listing["id"], manual=True)
    assert len(store.all("SELECT * FROM promotions")) == 1


async def test_product_paused_during_tariff_fetch_prevents_promotion(shop, monkeypatch):
    store, market, service = shop
    product, _ = await stocked(shop)
    listing = store.listings(product)[0]

    async def tariff(item_id, max_cost):
        store.change_product(product, "enabled", 0)
        return Promotion("free", 0)

    monkeypatch.setattr(market, "promotion", tariff)
    with pytest.raises(ValueError, match="приостановлен"):
        await service.bump(listing["id"], manual=True)
    assert store.all("SELECT * FROM promotions") == []


async def test_manual_promotion_cannot_exceed_confirmed_price_after_settings_change(
    shop, monkeypatch
):
    store, market, service = shop
    product, _ = await stocked(shop)
    listing = store.listings(product)[0]["id"]
    store.set_bump_cost(listing, 10000, 123)
    store.setting("daily_bump_budget", "10000")
    quoted = []
    promoted = []

    async def promotion(item, maximum):
        quoted.append(maximum)
        return Promotion("unexpected-expensive", 200)

    async def promote(*args):
        promoted.append(args)

    monkeypatch.setattr(market, "promotion", promotion)
    monkeypatch.setattr(market, "promote", promote)
    with pytest.raises(ValueError, match="подтверждённого"):
        await service.bump(listing, manual=True, max_cost=100)
    assert quoted == [100] and not promoted
    assert not store.all("SELECT * FROM promotions")
