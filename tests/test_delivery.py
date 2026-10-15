import pytest

from shopbot.delivery import (
    LEGACY_ACCOUNT_SCHEMA,
    delivery_text,
    render_delivery,
    validate_template,
)
from tests.conftest import stocked

TEMPLATE = (
    "Спасибо за покупку «{title}»!\n\n"
    "Rockstar: {email}\nПароль Rockstar: {account_pass}\n\n"
    "Outlook: {email}\nПароль почты: {email_pass}\n\n{instructions}"
)


@pytest.mark.parametrize(
    "template",
    [
        "{title}\n{payload}\n{instructions}",
        "{{instructions}}\n{payload}",
        "{{{instructions}}}\n{payload}\n{instructions}",
    ],
)
def test_unified_text_preserves_legacy_output_and_literal_braces(template):
    product = {
        "name": "Account",
        "kind": "account",
        "template": template,
        "instructions": 'Сохраните {payload} и {title}. Пример JSON: {"key":"value"}.\nЕщё строка.',
    }
    original = render_delivery(product, "login:password", "Buyer", "order-1")
    text = delivery_text(product)
    flattened = {**product, "template": text, "instructions": "Other legacy instruction"}
    assert render_delivery(flattened, "login:password", "Buyer", "order-1") == original
    assert delivery_text(flattened) == text


def test_saving_unified_text_preserves_long_legacy_notes_and_rejects_invalid_changes(shop):
    store, _, _ = shop
    product = store.create_product("Account", "account")
    store.change_product(product, "template", "x" * 1500 + "\n{payload}\n{instructions}")
    store.change_product(product, "instructions", "n" * 700)
    before = store.product(product)
    expected = render_delivery(before, "login:password", "Buyer", "order-1")
    store.save_delivery_text(product, delivery_text(before), 123)
    saved = store.product(product)
    assert render_delivery(saved, "login:password", "Buyer", "order-1") == expected
    assert saved["instructions"] == before["instructions"]  # Retained for legacy imports.
    with pytest.raises(ValueError):
        store.save_delivery_text(product, "Текст без данных товара", 123)
    assert store.product(product)["template"] == saved["template"]


async def test_changing_unified_text_does_not_change_reserved_delivery(shop):
    store, _, _ = shop
    product, sale = await stocked(shop)
    store.change_product(product, "template", "{payload}\n{instructions}")
    store.change_product(product, "instructions", "Original instructions")
    reserved = store.reserve(sale)
    store.save_delivery_text(product, "Новый текст: {payload}\nНовая инструкция", 123)
    assert store.order(sale.id)["delivery_cipher"] == reserved["delivery_cipher"]
    assert "Original instructions" in store.vault.decrypt(reserved["delivery_cipher"])


@pytest.mark.parametrize(
    "payload,account_pass,email_pass",
    [
        (
            "account@example.com:rockstar-password:mail-password",
            "rockstar-password",
            "mail-password",
        ),
        (
            "account@example.com|rockstar:password|mail:password",
            "rockstar:password",
            "mail:password",
        ),
    ],
)
def test_structured_account_template_renders_separate_passwords(payload, account_pass, email_pass):
    product = {
        "name": "Rockstar Games",
        "kind": "account",
        "template": TEMPLATE,
        "instructions": "Outlook login note",
        "delivery_schema": LEGACY_ACCOUNT_SCHEMA,
    }
    result = render_delivery(product, payload, "Buyer", "order-123")
    assert result == (
        "Спасибо за покупку «Rockstar Games»!\n\n"
        f"Rockstar: account@example.com\nПароль Rockstar: {account_pass}\n\n"
        f"Outlook: account@example.com\nПароль почты: {email_pass}\n\n"
        "Outlook login note"
    )


def test_structured_template_rejects_links_and_missing_delivery_fields():
    with pytest.raises(ValueError):
        validate_template(TEMPLATE, "link")
    with pytest.raises(ValueError):
        validate_template("{title}: {email}", "account")
    with pytest.raises(ValueError):
        validate_template("{email.__class__}{account_pass}{email_pass}", "account")


def test_bad_structured_inventory_import_is_atomic(shop):
    store, _, _ = shop
    product = store.create_product("Rockstar", "account")
    store.configure_delivery_schema(product, LEGACY_ACCOUNT_SCHEMA, 123)
    store.change_product(product, "template", TEMPLATE)
    with pytest.raises(ValueError):
        store.add_stock(product, ["a@example.com:rockstar:mail", "b@example.com:rockstar"], 123)
    assert store.stock_count(product) == 0


async def test_incompatible_old_inventory_is_not_reserved_or_sent(shop):
    store, market, _ = shop
    product, sale = await stocked(shop, values=["a@example.com:rockstar-password"])
    # Simulate data retained from the previous version's automatic schema migration.
    import json

    store.db.execute(
        "UPDATE products SET delivery_schema=? WHERE id=?",
        (json.dumps(LEGACY_ACCOUNT_SCHEMA), product),
    )
    store.change_product(product, "template", TEMPLATE)
    with pytest.raises(ValueError):
        store.reserve(sale)
    assert store.stock_count(product) == 1
    assert store.order(sale.id)["delivery_cipher"] is None
    assert not store.order(sale.id)["stock_id"]
    assert not store.setting(f"mock:message:{sale.id}")
