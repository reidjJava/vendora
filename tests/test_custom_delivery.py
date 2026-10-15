import pytest

from shopbot.delivery import (
    DEFAULT_TEMPLATE,
    delivery_schema,
    parse_schema_form,
    preview_delivery,
    render_delivery,
    validate_schema,
    validate_template,
)
from shopbot.store import Store


def product(fields, template, kind="account", mode="delimited", delimiter="|"):
    schema = {"fields": fields, "format": mode}
    if mode == "delimited":
        schema["delimiter"] = delimiter
    return {
        "name": "Any product",
        "kind": kind,
        "template": template,
        "instructions": "",
        "delivery_schema": schema,
    }


def test_two_field_accounts_and_quoted_delimiters():
    p = product(["login", "password"], "Login: {login}\nPassword: {password}")
    result = render_delivery(p, 'user|"password|with separator"', "Buyer", "id")
    assert result == "Login: user\nPassword: password|with separator"


def test_json_license_key_can_contain_braces_and_special_characters():
    p = product(["license_key"], "Your key: {license_key}", mode="json")
    result = render_delivery(p, '{"license_key":"{not_executed}:a|b"}', "Buyer", "id")
    assert result.startswith("Your key: {not_executed}:a|b")


def test_repeatable_program_supports_url_and_activation_code():
    p = product(
        ["download_url", "activation_code"],
        "Download: {download_url}\nCode: {activation_code}",
        kind="link",
        mode="json",
    )
    result = render_delivery(
        p, '{"download_url":"https://example.com/app","activation_code":"ABCD"}', "Buyer", "id"
    )
    assert "Download: https://example.com/app\nCode: ABCD" in result
    with pytest.raises(ValueError):
        render_delivery(
            p, '{"download_url":"http://example.com/app","activation_code":"ABCD"}', "Buyer", "id"
        )


def test_owner_can_omit_private_supplier_fields_from_delivery():
    p = product(["license_key", "supplier_reference"], "Key: {license_key}", mode="json")
    result = render_delivery(
        p, '{"license_key":"public","supplier_reference":"private"}', "B", "id"
    )
    assert "Key: public" in result and "private" not in result


@pytest.mark.parametrize(
    "fields", [[], ["payload"], ["login", "login"], ["x.y"], ["x[0]"], ["_private"]]
)
def test_custom_field_names_are_safe_and_do_not_override_builtin_fields(fields):
    with pytest.raises(ValueError):
        validate_schema({"fields": fields, "format": "json"})


@pytest.mark.parametrize(
    "payload",
    [
        '{"key":"first","key":"second"}',
        '{"key":null}',
        '{"key":123}',
        '{"key":"value","extra":"unexpected"}',
        "[]",
        "{}",
        '{"key":""}',
    ],
)
def test_bad_json_data_is_rejected_without_echoing_secret_values(payload):
    p = product(["key"], "{key}", mode="json")
    with pytest.raises(ValueError) as exc:
        render_delivery(p, payload, "B", "id")
    assert "first" not in str(exc.value) and "unexpected" not in str(exc.value)


def test_template_only_accepts_declared_variables():
    with pytest.raises(ValueError):
        validate_template("{key}", "account", {"fields": ["login"], "format": "json"})
    with pytest.raises(ValueError):
        validate_template("{login.__class__}", "account", {"fields": ["login"], "format": "json"})


def test_changing_field_order_cannot_reinterpret_available_stock(shop):
    store, _, _ = shop
    pid = store.create_product("Account", "account")
    schema = parse_schema_form("login,password\n|")
    store.configure_delivery_schema(pid, schema, 123)
    store.add_stock(pid, ["user|secret"], 123)
    with pytest.raises(ValueError):
        store.configure_delivery_schema(pid, parse_schema_form("password,login\n|"), 123)
    assert delivery_schema(store.product(pid)) == schema
    assert store.stock_count(pid) == 1


def test_preview_without_payload_can_generate_sample_data(shop):
    store, _, _ = shop
    pid = store.create_product("Account", "account")
    store.configure_delivery_schema(pid, parse_schema_form("login,password\n|"), 123)
    store.change_product(pid, "template", "{login}\n{password}")
    store.add_stock(pid, ["private-user|private-password"], 123)
    result = preview_delivery(store.product(pid))
    assert "demo_player\nAccountDemo!482" in result
    assert "private-user" not in result and "private-password" not in result
    assert store.stock_count(pid) == 1


def test_catalog_preview_uses_available_account_without_mutating_inventory(shop):
    store, _, _ = shop
    pid = store.create_product("Account", "account")
    store.configure_delivery_schema(pid, parse_schema_form("login,password\n|"), 123)
    store.save_delivery_text(pid, "Login: {login}\nPassword: {password}", 123)
    store.add_stock(pid, ["removed|old-secret", "actual-user|actual-password"], 123)
    first = store.one("SELECT id FROM stock WHERE product_id=? ORDER BY id LIMIT 1", (pid,))
    store.remove_stock(pid, first["id"], 123)
    before = {
        table: store.all(f"SELECT * FROM {table}")
        for table in ("stock", "orders", "outbox", "audit")
    }
    assert store.delivery_preview(pid) == {
        "real": True,
        "text": "Login: actual-user\nPassword: actual-password",
    }
    assert before == {table: store.all(f"SELECT * FROM {table}") for table in before}
    assert store.stock_count(pid) == 1


@pytest.mark.parametrize("kind", ["account", "link"])
def test_catalog_preview_falls_back_only_when_payload_is_absent(shop, kind):
    store, _, _ = shop
    pid = store.create_product("Empty product", kind)
    result = store.delivery_preview(pid)
    assert not result["real"]
    assert result["text"] == preview_delivery(store.product(pid))


def test_catalog_preview_uses_complete_link_fields_and_does_not_hide_invalid_data(shop):
    store, _, _ = shop
    pid = store.create_product("Program", "link")
    store.configure_delivery_schema(pid, parse_schema_form("download_url,license_key\njson"), 123)
    store.save_delivery_text(pid, "Download: {download_url}\nLicense: {license_key}", 123)
    payload = '{"download_url":"https://example.com/actual.zip","license_key":"actual-key"}'
    store.change_product(pid, "link_cipher", store.vault.encrypt(payload), 123)
    assert store.delivery_preview(pid) == {
        "real": True,
        "text": "Download: https://example.com/actual.zip\nLicense: actual-key",
    }
    store.change_product(pid, "link_cipher", store.vault.encrypt("invalid-legacy-data"), 123)
    with pytest.raises(ValueError):
        store.delivery_preview(pid)


@pytest.mark.parametrize("mode,delimiter", [("json", "|"), ("delimited", ":"), ("delimited", ";")])
def test_preview_shows_readable_account_data_in_configured_format(mode, delimiter):
    p = product(
        ["email", "password", "email_password"],
        "Почта: {email}\nПароль аккаунта: {password}\nПароль почты: {email_password}\n"
        "Покупатель: {buyer}\nСделка: {order_id}",
        mode=mode,
        delimiter=delimiter,
    )
    assert preview_delivery(p) == (
        "Почта: player@example.com\nПароль аккаунта: AccountDemo!482\n"
        "Пароль почты: MailDemo!739\nПокупатель: Алексей\nСделка: DEMO-12345"
    )


def test_preview_supports_arbitrary_fields_and_download_field_names():
    p = product(
        ["file", "activation_code", "supplier_reference"],
        "Скачать: {file}\nКлюч: {activation_code}\nПримечание: {supplier_reference}",
        kind="link",
    )
    assert preview_delivery(p).startswith(
        "Скачать: https://example.com/download/program.zip\nКлюч: DEMO-1234-ABCD-5678\n"
        "Примечание: Пример значения для supplier_reference"
    )


def test_sqlite_upgrade_preserves_previously_saved_templates(shop, tmp_path):
    base, _, _ = shop
    path = tmp_path / "legacy.sqlite3"
    old = Store(path, base.vault, (123,))
    pid = old.create_product("Old account", "account")
    template = "{email}\n{account_pass}\n{email_pass}"
    old.change_product(pid, "template", template)
    old.db.execute("ALTER TABLE products DROP COLUMN delivery_schema")
    old.db.execute("PRAGMA user_version=1")
    old.close()
    reopened = Store(path, base.vault, (123,))
    try:
        assert reopened.product(pid)["template"] == template
        result = render_delivery(reopened.product(pid), "user:account:mail", "B", "id")
        assert result.startswith("user\naccount\nmail")
    finally:
        reopened.close()


def test_default_raw_data_format_does_not_split_passwords_or_keys():
    p = {"name": "Key", "kind": "account", "template": DEFAULT_TEMPLATE, "instructions": ""}
    assert "raw:key|with;separators" in render_delivery(p, "raw:key|with;separators", "B", "id")
