from pathlib import Path

import pytest

from shopbot.bonuses import DEFAULT_BONUS_TEMPLATE
from shopbot.store import Store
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
    assert store.vault.decrypt(delivery["message_cipher"]) == (
        "🎁 Спасибо за покупку!\nВаш подарок: gift@mail:gift-pass"
    )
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


def test_bonus_warehouse_ignores_main_product_stock_and_keeps_inventory_unchanged(shop):
    store, _, _ = shop
    product = store.create_product("Accounts", "account")
    store.add_stock(product, ["same:secret", "second:secret"], 123)
    before = store.stock_count(product)
    result = store.bonus_import(product, ["same:secret", "second:secret"], 123)
    assert result["added"] == 2
    assert result["duplicates"] == 0
    assert store.stock_count(product) == before
    assert store.bonus_details(product)["available"] == 2
    listing = store.bonus_inventory(product)
    assert [row["payload"] for row in listing["units"]] == ["same:secret", "second:secret"]
    assert "secret" not in repr(store.all("SELECT * FROM bonus_stock"))


def test_review_bonus_stock_survives_reopening_and_recovery(shop):
    store, _, _ = shop
    product = store.create_product("Review gifts", "account")
    configure(store, product, trigger="review")
    payloads = ["first-gift:secret", "second-gift:secret"]
    assert store.bonus_import(product, payloads, 123)["added"] == 2
    path = store.one("PRAGMA database_list")["file"]
    store.close()

    reopened = Store(Path(path), store.vault, store.admins)
    try:
        reopened.recover()
        details = reopened.bonus_details(product)
        assert details["trigger"] == "review"
        assert details["available"] == 2
        assert details["history"] == []
        assert [unit["payload"] for unit in reopened.bonus_inventory(product)["units"]] == payloads
    finally:
        reopened.close()


def test_bonus_warehouse_checks_its_own_duplicates_not_other_types_of_stock(shop):
    store, _, _ = shop
    one = store.create_product("One", "account")
    another = store.create_product("Another", "account")
    store.add_stock(another, ["shared:secret"], 123)
    result = store.bonus_import(one, ["shared:secret", "shared:secret", "fresh:bonus"], 123)
    assert result == {
        "added": 2,
        "duplicates": 1,
        "already_bonus": 0,
        "repeated_lines": 1,
        "available": 2,
    }
    assert store.stock_count(another) == 1
    again = store.bonus_import(another, ["shared:secret"], 123)
    assert again["added"] == 0
    assert again["already_bonus"] == 1
    assert again["duplicates"] == 1
    assert store.bonus_details(one)["available"] == 2
    assert store.bonus_details(another)["available"] == 0


def test_bonus_inventory_pages_and_delete_affects_only_unused_gifts(shop):
    store, _, _ = shop
    product = store.create_product("Accounts", "account")
    other = store.create_product("Other", "account")
    store.bonus_import(product, [f"gift-{i}:secret" for i in range(24)], 123)
    store.bonus_import(other, ["other:secret"], 123)
    first = store.bonus_inventory(product, 0)
    assert first["total"] == 24
    assert len(first["units"]) == 20
    assert first["next_offset"] == 20
    assert len(store.bonus_inventory(product, 20)["units"]) == 4
    with pytest.raises(ValueError):
        store.bonus_inventory(product, -1)
    with pytest.raises(ValueError):
        store.bonus_inventory(product, True)
    with pytest.raises(ValueError):
        store.bonus_remove(product, store.bonus_inventory(other)["units"][0]["id"], 123)
    unit = first["units"][0]
    store.bonus_remove(product, unit["id"], 123)
    assert store.bonus_details(product)["available"] == 23
    assert store.bonus_details(other)["available"] == 1
    with pytest.raises(ValueError):
        store.bonus_remove(product, unit["id"], 123)


@pytest.mark.asyncio
async def test_reserved_bonus_cannot_be_removed(shop):
    store, _, service = shop
    product, _ = await stocked(shop)
    configure(store, product)
    store.bonus_import(product, ["reserved:secret"], 123)
    sale = await make_purchase(shop, product)
    await service.process(sale.id)
    prepared = store.bonus_prepare(
        sale.id,
        store.one("SELECT updated_at FROM bonus_rules WHERE product_id=?", (product,))[
            "updated_at"
        ],
    )
    assert prepared
    row = store.one("SELECT id FROM bonus_stock WHERE product_id=?", (product,))
    with pytest.raises(ValueError):
        store.bonus_remove(product, row["id"], 123)
    assert store.bonus_inventory(product)["total"] == 0


@pytest.mark.parametrize(
    "template",
    ["{bonus.__class__}", "{buyer}", "without bonus", "{bonus!r}", "{bonus}{"],
)
def test_rejects_unsafe_bonus_templates(shop, template):
    store, _, _ = shop
    product = store.create_product("Keys", "account")
    with pytest.raises(ValueError):
        configure(store, product, template=template)
