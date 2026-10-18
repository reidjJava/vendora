import pytest

from shopbot.bonuses import DEFAULT_BONUS_TEMPLATE
from tests.conftest import stocked


def configure(store, product, **changes):
    old = store.bonus_details(product)
    values = {
        "enabled": True,
        "trigger": "purchase",
        "kind": "unique",
        "template": DEFAULT_BONUS_TEMPLATE,
        "payload": "",
    }
    values.update(changes)
    return store.bonus_configure(product, values, old["revision"], 123)


async def make_purchase(shop, product):
    store, market, _ = shop
    sale = await market.create_sale(f"demo:product-{product}")
    store.observe(sale)
    return sale


@pytest.mark.asyncio
async def test_unique_bonus_after_delivery_only_once_and_separate_from_product_stock(shop):
    store, market, service = shop
    product, original = await stocked(shop)
    configure(store, product)
    imported = store.bonus_import(product, ["gift@mail:gift-pass", "gift2@mail:gift-pass"], 123)
    assert imported["added"] == 2
    assert store.bonus_details(product)["available"] == 2
    assert "gift-pass" not in repr(store.all("SELECT * FROM bonus_stock"))
    assert "gift-pass" not in repr(store.all("SELECT * FROM bonus_deliveries"))
    await service.process(original.id)
    assert store.bonus_candidates() == []
    sale = await make_purchase(shop, product)
    await service.process(sale.id)
    await service.bonus_tick()
    delivery = store.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (sale.id,))
    assert delivery["state"] == "sent"
    assert delivery["message_id"] == f"bonus-message-{sale.id}"
    assert store.bonus_details(product)["available"] == 1
    assert "gift-pass" in store.vault.decrypt(delivery["message_cipher"])
    await service.bonus_tick()
    assert len(store.all("SELECT * FROM bonus_deliveries")) == 1
    assert store.bonus_details(product)["available"] == 1


@pytest.mark.asyncio
async def test_review_bonus_ignores_rating_and_waits_for_verified_review(shop):
    store, market, service = shop
    product, _ = await stocked(shop)
    configure(store, product, trigger="review", kind="text", payload="Дополнительный материал")
    sale = await make_purchase(shop, product)
    await service.process(sale.id)
    await service.bonus_tick()
    assert store.bonus_details(product)["history"] == []
    store.setting(f"mock:review:{sale.id}", "1")
    store.db.execute(
        "UPDATE bonus_review_checks SET checked_at=? WHERE order_id=?",
        ("2020-01-01T00:00:00+00:00", sale.id),
    )
    await service.bonus_tick()
    assert store.bonus_details(product)["history"][0]["state"] == "sent"
    assert store.bonus_details(product)["available"] == 0


@pytest.mark.asyncio
async def test_bonus_stock_exhaustion_defers_delivery_until_refilled(shop):
    store, _, service = shop
    product, _ = await stocked(shop)
    configure(store, product)
    sale = await make_purchase(shop, product)
    await service.process(sale.id)
    await service.bonus_tick()
    assert store.bonus_details(product)["history"] == []
    assert store.all("SELECT * FROM bonus_deliveries") == []
    store.bonus_import(product, ["one-time-gift"], 123)
    await service.bonus_tick()
    assert store.bonus_details(product)["history"][0]["state"] == "sent"


@pytest.mark.asyncio
async def test_bonus_unknown_send_reconciles_exact_message(shop, monkeypatch):
    store, market, service = shop
    product, _ = await stocked(shop)
    configure(store, product, kind="text", payload="Секретный бонус")
    sale = await make_purchase(shop, product)
    await service.process(sale.id)
    real_send = market.send_delivery

    async def sends_then_raises(*args):
        await real_send(*args)
        raise ConnectionError("unknown-send")

    monkeypatch.setattr(market, "send_delivery", sends_then_raises)
    await service.bonus_tick()
    row = store.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (sale.id,))
    assert row["state"] == "uncertain"
    monkeypatch.setattr(market, "send_delivery", real_send)
    await service.bonus_tick()
    row = store.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (sale.id,))
    assert row["state"] == "sent"
    assert len(store.all("SELECT * FROM bonus_deliveries")) == 1


@pytest.mark.asyncio
async def test_bonus_unknown_result_cannot_be_resent_if_absent(shop, monkeypatch):
    store, market, service = shop
    product, _ = await stocked(shop)
    configure(store, product, kind="text", payload="Чек-лист")
    sale = await make_purchase(shop, product)
    await service.process(sale.id)
    calls = 0

    async def unavailable(*args):
        nonlocal calls
        calls += 1
        raise ConnectionError("maybe accepted")

    monkeypatch.setattr(market, "send_delivery", unavailable)
    await service.bonus_tick()
    await service.bonus_tick()
    assert calls == 1
    state = store.one("SELECT state FROM bonus_deliveries WHERE order_id=?", (sale.id,))
    assert state["state"] == "uncertain"


@pytest.mark.asyncio
async def test_manual_bonus_creates_task_and_can_be_confirmed(shop):
    store, _, service = shop
    product, _ = await stocked(shop)
    configure(store, product, kind="manual", payload="Начислить 10 монет")
    sale = await make_purchase(shop, product)
    await service.process(sale.id)
    await service.bonus_tick()
    row = store.bonus_details(product)["history"][0]
    assert row["state"] == "manual"
    store.bonus_complete_manual(product, sale.id, 123)
    assert store.bonus_details(product)["history"][0]["state"] == "sent"
    with pytest.raises(ValueError):
        store.bonus_complete_manual(product, sale.id, 123)


def test_bonus_rules_no_retroactive_gifts_and_no_stored_credentials_in_plaintext(shop):
    store, _, _ = shop
    product = store.create_product("Keys", "account")
    current = configure(store, product, kind="text", payload="Confidential promo string")
    assert current["payload"] == "Confidential promo string"
    assert "Confidential promo string" not in repr(store.all("SELECT * FROM bonus_rules"))
    with pytest.raises(ValueError):
        store.bonus_configure(
            product,
            {
                "enabled": True,
                "trigger": "review",
                "kind": "text",
                "template": DEFAULT_BONUS_TEMPLATE,
                "payload": "changed",
            },
            "stale",
            123,
        )


def test_bonus_deduplicates_regular_and_reward_inventory(shop):
    store, _, _ = shop
    product = store.create_product("Keys", "account")
    store.add_stock(product, ["same:secret"], 123)
    result = store.bonus_import(product, ["same:secret", "different:bonus"], 123)
    assert result["added"] == 1
    assert result["duplicates"] == 1
    assert "secret" not in repr(store.all("SELECT * FROM bonus_stock"))


def test_bonus_import_explains_main_stock_duplicates_and_explicitly_moves_only_unused(shop):
    store, _, _ = shop
    product = store.create_product("One product", "account")
    store.add_stock(product, ["first:secret", "second:secret"], 123)
    before = store.stock_count(product)
    result = store.bonus_import(product, ["first:secret", "second:secret"], 123)
    assert result["added"] == 0
    assert result["duplicates"] == 2
    assert result["in_primary_product"] == 2
    assert result["movable"] == 2
    assert result["in_other_product"] == 0
    assert store.stock_count(product) == before
    assert store.bonus_details(product)["available"] == 0
    moved = store.bonus_import(
        product, ["first:secret", "second:secret"], 123, transfer_available=True
    )
    assert moved["moved"] == 2
    assert moved["added"] == 0
    assert moved["duplicates"] == 0
    assert store.stock_count(product) == 0
    assert store.bonus_details(product)["available"] == 2
    repeated = store.bonus_import(product, ["first:secret", "second:secret"], 123)
    assert repeated["already_bonus"] == 2
    assert repeated["duplicates"] == 2
    assert repeated["movable"] == 0
    assert "secret" not in repr(store.all("SELECT * FROM bonus_stock"))


def test_bonus_import_never_transfers_another_product_or_unavailable_main_stock(shop):
    store, _, _ = shop
    one = store.create_product("One", "account")
    other = store.create_product("Other", "account")
    store.add_stock(one, ["own:secret"], 123)
    store.add_stock(other, ["other:secret"], 123)
    stock = store.one(
        "SELECT id FROM stock WHERE fingerprint=?", (store.vault.fingerprint("own:secret"),)
    )
    store.db.execute("UPDATE stock SET state='removed' WHERE id=?", (stock["id"],))
    result = store.bonus_import(
        one,
        ["own:secret", "other:secret", "fresh:secret", "fresh:secret"],
        123,
        transfer_available=True,
    )
    assert result["added"] == 1
    assert result["moved"] == 0
    assert result["unavailable_primary"] == 1
    assert result["in_other_product"] == 1
    assert result["repeated_lines"] == 1
    assert result["duplicates"] == 3
    assert store.stock_count(other) == 1
    assert store.bonus_details(one)["available"] == 1
    assert store.one("SELECT state FROM stock WHERE id=?", (stock["id"],))["state"] == "removed"


def test_bonus_import_rejects_invalid_transfer_flag(shop):
    store, _, _ = shop
    product = store.create_product("One", "account")
    with pytest.raises(ValueError):
        store.bonus_import(product, ["gift:secret"], 123, transfer_available=1)


@pytest.mark.parametrize(
    "template",
    ["{bonus.__class__}", "{buyer}", "without bonus", "{bonus!r}", "{bonus}{"],
)
def test_rejects_unsafe_bonus_templates(shop, template):
    store, _, _ = shop
    product = store.create_product("Keys", "account")
    with pytest.raises(ValueError):
        configure(store, product, template=template)
