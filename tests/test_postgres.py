import asyncio
import os
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from aiogram import Bot
from aiogram.methods import DeleteMessage, SendMessage
from aiogram.types import Update
from cryptography.fernet import Fernet, InvalidToken

from shopbot.async_store import AsyncStore
from shopbot.config import Settings
from shopbot.contracts import BadRequestError, NetworkError, ServerError
from shopbot.delivery import delivery_schema, parse_schema_form
from shopbot.migration import import_sqlite
from shopbot.playerok.login import LoginResult
from shopbot.playerok.platform import ShopPlatform
from shopbot.playerok.service import ShopService
from shopbot.postgres import PostgresDatabase, PostgresStore
from shopbot.registry import ShopRegistry
from shopbot.security import Vault
from shopbot.store import Store
from shopbot.telegram import create_dispatcher
from shopbot.telegram.shops import ConnectShop
from tests.fakes import MockMarketplace
from tests.test_telegram import FakeTelegram

URL = os.getenv("TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not URL, reason="Set TEST_DATABASE_URL to the disposable PostgreSQL"
)


@pytest.fixture
def database():
    db = PostgresDatabase(URL)
    db.migrate()
    yield db
    db.close()


@pytest.fixture
async def tenants(database):
    vault = Vault(Fernet.generate_key().decode())
    registry = ShopRegistry(database, vault)
    # Unique owners keep independent test runs from touching pre-existing test data.
    owner_a = int(uuid4().hex[:12], 16)
    owner_b = owner_a + 1
    shop_a = await registry.create(owner_a, "Alice", "live", str(uuid4()), {"token": "fake"})
    shop_b = await registry.create(owner_b, "Bob", "live", str(uuid4()), {"token": "fake"})
    first = AsyncStore(PostgresStore(database, shop_a, vault.scoped(shop_a), (owner_a,)))
    second = AsyncStore(PostgresStore(database, shop_b, vault.scoped(shop_b), (owner_b,)))
    yield registry, first, second


async def setup_sale(store):
    market = MockMarketplace(store)
    service = ShopService(store, market)
    product = await store.create_product("Rockstar", "account")
    await service.bind(product, "demo:rockstar", store.admins[0])
    await store.add_stock(
        product, ["same-login:same-password", "other-login:secret"], store.admins[0]
    )
    sale = await market.create_sale("demo:rockstar")
    await store.observe(sale)
    return product, market, service, sale


async def test_postgres_fulfillment_and_tenant_isolation(tenants):
    registry, alice, bob = tenants
    pa, ma, sa, sale_a = await setup_sale(alice)
    pb, mb, sb, sale_b = await setup_sale(bob)
    # The same lot identifier and account text are legal in two independent stores.
    await asyncio.gather(sa.process(sale_a.id), sb.process(sale_b.id))
    assert (await alice.order(sale_a.id))["state"] == "delivered"
    assert (await bob.order(sale_b.id))["state"] == "delivered"
    assert await bob.order(sale_a.id) is None
    assert await alice.stock_count(pa) == 1
    assert await bob.stock_count(pb) == 1
    with pytest.raises(ValueError):
        await bob.product(pa)
    with pytest.raises(ValueError):
        await bob.change_product(pa, "name", "stolen")
    assert len(await alice.all("SELECT * FROM products")) == 1
    assert {r["admin_id"] for r in await bob.all("SELECT * FROM outbox")} == {bob.admins[0]}
    await alice.setting("daily_bump_budget", "900")
    assert await bob.setting("daily_bump_budget") is None


async def test_forced_rls_blocks_unscoped_reads_and_cross_tenant_foreign_keys(database, tenants):
    _, alice, bob = tenants
    product = await alice.create_product("Alice Secret", "account")
    with database.platform() as conn:
        assert conn.execute("SELECT * FROM products").fetchall() == []
        policies = conn.execute(
            "SELECT relrowsecurity,relforcerowsecurity FROM pg_class WHERE relname='products'"
        ).fetchone()
        assert policies["relrowsecurity"] and policies["relforcerowsecurity"]
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        await bob.one(
            "INSERT INTO stock(product_id,cipher,fingerprint,created_at) "
            "VALUES (?,?,?,?) RETURNING id",
            (product, "cipher", "foreign", "now"),
        )
    assert await bob.all("SELECT * FROM stock") == []


async def test_registry_rejects_foreign_selection_and_tokens_are_separate(tenants):
    registry, alice, bob = tenants
    with pytest.raises(ValueError):
        await registry.select(bob.admins[0], alice.store_id)
    with pytest.raises(ValueError):
        await registry.disable(bob.admins[0], alice.store_id)
    assert (await registry.selected(bob.admins[0]))["id"] == bob.store_id
    secret = alice.vault.encrypt("secret-for-alice")
    with pytest.raises(InvalidToken):
        bob.vault.decrypt(secret)


async def test_parallel_postgres_reservations_never_share_stock(database, tenants):
    _, first, _ = tenants
    product, market, _, sale_a = await setup_sale(first)
    sale_b = await market.create_sale(sale_a.item_id)
    await first.observe(sale_b)
    second_repository = AsyncStore(
        PostgresStore(database, first.store_id, first.vault, first.admins)
    )
    a, b = await asyncio.gather(first.reserve(sale_a), second_repository.reserve(sale_b))
    assert a["stock_id"] != b["stock_id"]
    assert await first.stock_count(product) == 0
    duplicate = await second_repository.reserve(sale_a)
    assert duplicate["stock_id"] == a["stock_id"]


async def test_transaction_rolls_back_and_duplicate_inventory_is_scoped(tenants):
    _, first, second = tenants
    product = await first.create_product("Accounts", "account")
    assert await first.add_stock(product, ["a:b", "a:b"], first.admins[0]) == (1, 1)
    with pytest.raises(ValueError):
        await first.add_stock(product, ["valid", ""], first.admins[0])
    assert await first.stock_count(product) == 1
    with pytest.raises(ValueError):
        await second.add_stock(product, ["cross-store"], second.admins[0])


async def test_platform_shop_limit_and_live_account_uniqueness(tenants):
    registry, first, second = tenants
    registry.max_shops = 1
    with pytest.raises(ValueError, match="Лимит"):
        await registry.create(first.admins[0], "Second", "live", str(uuid4()), {"token": "fake"})
    registry.max_shops = 5
    seller = str(uuid4())
    shop = await registry.create(
        first.admins[0], "Live", "live", seller, {"token": "private-token"}
    )
    row = await registry.owned(first.admins[0], shop)
    assert "private-token" not in row["credentials_cipher"]
    assert registry.credentials(row)["token"] == "private-token"
    with pytest.raises(ValueError, match="уже подключён"):
        await registry.create(second.admins[0], "Duplicate", "live", seller, {"token": "other"})


async def test_platform_lease_prevents_competing_pollers(database):
    name = f"test-lease:{uuid4()}"
    first = database.lease(name)
    try:
        with pytest.raises(ValueError, match="уже запущен"):
            database.lease(name)
        first.alive()
    finally:
        first.close()
    second = database.lease(name)
    second.close()


async def test_postgres_recovery_keeps_reserved_account(database, tenants):
    _, first, _ = tenants
    product, market, service, sale = await setup_sale(first)
    reserved = await first.reserve(sale)
    text = first.vault.decrypt(reserved["delivery_cipher"])
    await first.prepare_delivery_send(sale.id, await market.delivery_message_ids(sale, text))
    await market.send_delivery(sale, text)
    reopened = AsyncStore(PostgresStore(database, first.store_id, first.vault, first.admins))
    await reopened.recover()
    await ShopService(reopened, market).process(sale.id)
    assert (await reopened.order(sale.id))["state"] == "delivered"
    assert await reopened.stock_count(product) == 1


async def test_delivery_receipts_cannot_be_reused_within_store_but_are_tenant_scoped(tenants):
    _, alice, bob = tenants
    for store in (alice, bob):
        _, market, _, sale = await setup_sale(store)
        sale = replace(sale, chat_id="shared-chat")
        await market._save(sale)
        # observe does not overwrite immutable chat details, so fix only the fresh test row.
        with store.backend.db.operation():
            store.backend.db.execute(
                "UPDATE orders SET chat_id=? WHERE id=?", (sale.chat_id, sale.id)
            )
        await store.reserve(sale)
        await store.commit_delivery(sale.id, "shared-message")
        other = replace(await market.create_sale(sale.item_id), chat_id=sale.chat_id)
        await market._save(other)
        await store.observe(other)
        reserved = await store.reserve(other)
        with pytest.raises(ValueError, match="другой сделкой"):
            await store.commit_delivery(other.id, "shared-message")
        assert await store.order(other.id) == reserved


async def test_credentials_refresh_must_match_original_seller(tenants):
    registry, first, _ = tenants
    seller = str(uuid4())
    shop_id = await registry.create(first.admins[0], "Live", "live", seller, {"token": "original"})
    with pytest.raises(ValueError, match="тому же"):
        await registry.replace_credentials(
            first.admins[0], shop_id, "someone-else", {"token": "new"}
        )
    await registry.replace_credentials(first.admins[0], shop_id, seller, {"token": "new"})
    assert registry.credentials(await registry.owned(first.admins[0], shop_id))["token"] == "new"


async def test_profile_name_sync_requires_matching_owner_and_seller(tenants):
    registry, first, other = tenants
    row = await registry.owned(first.admins[0], first.store_id)
    with pytest.raises(ValueError, match="недоступен"):
        await registry.sync_name(other.admins[0], first.store_id, row["seller_id"], "Spoof")
    with pytest.raises(ValueError, match="тому же"):
        await registry.sync_name(first.admins[0], first.store_id, "another-seller", "Spoof")
    with pytest.raises(ValueError, match="имя аккаунта"):
        await registry.sync_name(first.admins[0], first.store_id, row["seller_id"], " ")
    assert (await registry.owned(first.admins[0], first.store_id))["name"] == "Alice"
    await registry.sync_name(first.admins[0], first.store_id, row["seller_id"], "PlayerokName")
    after = await registry.owned(first.admins[0], first.store_id)
    assert after["name"] == "PlayerokName"
    assert after["credentials_cipher"] == row["credentials_cipher"]
    assert (await registry.owned(other.admins[0], other.store_id))["name"] == "Bob"


async def test_pg_store_without_scope_fails_closed(database, tenants):
    _, first, _ = tenants
    with pytest.raises(ValueError, match="контекста"):
        first.backend.products()


async def test_default_catalog_cleanup_preserves_modified_and_user_products(database, tenants):
    _, store, _ = tenants
    untouched = await store.create_product("Rockstar • аккаунты", "account", 0)
    modified = await store.create_product("City Car Driving • аккаунты", "account", 0)
    stocked = await store.create_product("Rockstar • аккаунты", "account", 0)
    user_product = await store.create_product("Программы • скачивание", "link", store.admins[0])
    for product in (untouched, modified, stocked, user_product):
        await store.change_product(product, "enabled", 0, 0)
    await store.change_product(modified, "instructions", "User instructions", store.admins[0])
    await store.add_stock(stocked, ["user:password"], store.admins[0])

    script = Path("shopbot/migrations/002_live_only_empty_catalog.sql").read_text(encoding="utf-8")
    # Exercise the data cleanup independently of the already applied schema constraint.
    with database.platform() as conn:
        conn.execute("DO $$" + script.split("DO $$", 1)[1], prepare=False)
    assert (await store.one("SELECT archived FROM products WHERE id=?", (untouched,)))[
        "archived"
    ] == 1
    assert {p["id"] for p in await store.products()} == {modified, stocked, user_product}


async def test_training_shops_cannot_be_created_or_reenabled(database, tenants):
    registry, store, _ = tenants
    with pytest.raises(ValueError):
        await registry.create(store.admins[0], "Training", "mock")
    with database.platform() as conn:
        legacy_id = conn.execute(
            "INSERT INTO shops(owner_id,name,mode,enabled) VALUES (%s,'Legacy','mock',false) "
            "RETURNING id",
            (store.admins[0],),
        ).fetchone()["id"]
    assert all(s["id"] != legacy_id for s in await registry.shops(store.admins[0]))
    with pytest.raises(ValueError):
        await registry.restore(store.admins[0], legacy_id)
    with pytest.raises(psycopg.errors.CheckViolation), database.platform() as conn:
        conn.execute("UPDATE shops SET enabled=true WHERE id=%s", (legacy_id,))


async def test_custom_delivery_fields_are_persistent_and_isolated_between_stores(database, tenants):
    _, alice, bob = tenants
    pid = await alice.create_product("License", "account")
    await alice.configure_delivery_schema(
        pid, parse_schema_form("license_key\njson"), alice.admins[0]
    )
    await alice.change_product(pid, "template", "Your license: {license_key}", alice.admins[0])
    await alice.add_stock(pid, ['{"license_key":"unique-license"}'], alice.admins[0])
    with pytest.raises(ValueError):
        await bob.configure_delivery_schema(
            pid, parse_schema_form("login,password\n|"), bob.admins[0]
        )
    assert delivery_schema(await alice.product(pid))["fields"] == ["license_key"]
    market = MockMarketplace(alice)
    service = ShopService(alice, market)
    await service.bind(pid, "demo:license", alice.admins[0])
    sale = await market.create_sale("demo:license")
    await alice.observe(sale)
    await service.process(sale.id)
    order = await alice.order(sale.id)
    assert alice.vault.decrypt(order["delivery_cipher"]).startswith("Your license: unique-license")
    reopened = AsyncStore(PostgresStore(database, alice.store_id, alice.vault, alice.admins))
    assert delivery_schema(await reopened.product(pid))["format"] == "json"
    assert await bob.all("SELECT * FROM products") == []


async def test_pg_upgrade_preserves_legacy_account_template(tenants, database):
    _, store, _ = tenants
    pid = await store.create_product("Old template", "account")
    template = "{email}\n{account_pass}\n{email_pass}"
    await store.change_product(pid, "template", template)
    script = Path("shopbot/migrations/003_configurable_delivery_fields.sql").read_text(
        encoding="utf-8"
    )
    with database.platform() as conn:
        conn.execute("DO $$" + script.split("DO $$", 1)[1], prepare=False)
    p = await store.product(pid)
    assert p["template"] == template
    assert delivery_schema(p)["fields"] == ["email", "account_pass", "email_pass"]


async def test_pg_product_deletion_purges_inventory_in_one_store_only(tenants):
    _, alice, bob = tenants
    source = await alice.create_product("Old", "account")
    await alice.add_stock(source, ["account:password"], alice.admins[0])
    sid = (await alice.one("SELECT id FROM stock WHERE product_id=?", (source,)))["id"]
    assert await alice.archive_product(source, alice.admins[0]) == 1
    assert await alice.one("SELECT id FROM stock WHERE id=?", (sid,)) is None
    target = await alice.create_product("New", "account")
    await alice.configure_delivery_schema(
        target, parse_schema_form("login,password\n:"), alice.admins[0]
    )
    result = await alice.import_stock(target, ["account:password"], alice.admins[0])
    assert result["added"] == 1 and result["duplicates"] == 0
    assert await alice.stock_count(target) == 1
    assert await bob.all("SELECT * FROM stock") == []
    bob_product = await bob.create_product("Bob's stock", "account")
    assert await bob.add_stock(bob_product, ["account:password"], bob.admins[0]) == (1, 0)


async def test_pg_cleanup_migration_preserves_orders_and_active_stock(database, tenants):
    _, alice, bob = tenants
    protected = []
    for store in (alice, bob):
        product, _, _, sale = await setup_sale(store)
        order = await store.reserve(sale)
        active = await store.create_product("Active", "account")
        await store.add_stock(active, ["active-key"], store.admins[0])
        link = await store.create_product("Link", "link")
        await store.change_product(
            link, "link_cipher", store.vault.encrypt("https://example.com/file")
        )
        with database.platform() as conn:
            conn.execute("SELECT set_config('shopbot.store_id',%s,true)", (str(store.store_id),))
            conn.execute(
                "UPDATE products SET archived=1,enabled=0 WHERE id IN (%s,%s)", (product, link)
            )
            # Even a manually changed state must not make order-linked stock disposable.
            conn.execute("UPDATE stock SET state='available' WHERE id=%s", (order["stock_id"],))
        protected.append((store, product, active, link, sale.id, order))
    script = Path("shopbot/migrations/004_purge_deleted_product_inventory.sql").read_text(
        encoding="utf-8"
    )
    with database.platform() as conn:
        conn.execute(script, prepare=False)
    for store, product, active, link, sale_id, order in protected:
        assert await store.stock_count(active) == 1
        stock = await store.all("SELECT * FROM stock WHERE product_id=?", (product,))
        assert len(stock) == 1 and stock[0]["id"] == order["stock_id"]
        assert await store.order(sale_id) == order
        assert (await store.one("SELECT link_cipher FROM products WHERE id=?", (link,)))[
            "link_cipher"
        ] is None


async def test_legacy_sqlite_import_purges_deleted_unused_inventory(database, tmp_path):
    source_vault = Vault(Fernet.generate_key().decode())
    master_vault = Vault(Fernet.generate_key().decode())
    path = tmp_path / "old.sqlite3"
    source = Store(path, source_vault, (123,))
    market = MockMarketplace(source)
    service = ShopService(source, market)
    product = source.create_product("Deleted", "account")
    await service.bind(product, "demo:legacy", 123)
    source.add_stock(product, ["used-key", "unused-key"], 123)
    sale = await market.create_sale("demo:legacy")
    source.observe(sale)
    source.reserve(sale)
    source.db.execute("UPDATE products SET archived=1,enabled=0 WHERE id=?", (product,))
    source.db.execute("PRAGMA user_version=2")
    source.close()
    shop_id, counts = import_sqlite(
        database,
        path,
        int(uuid4().hex[:12], 16),
        "Legacy",
        "live",
        master_vault,
        source_vault,
        str(uuid4()),
        {"token": "fake"},
    )
    assert counts["stock"] == 1
    imported = AsyncStore(PostgresStore(database, shop_id, master_vault.scoped(shop_id), (123,)))
    rows = await imported.all("SELECT * FROM stock")
    order = await imported.order(sale.id)
    assert len(rows) == 1 and rows[0]["id"] == order["stock_id"]
    assert imported.vault.decrypt(rows[0]["cipher"]) == "used-key"
    import sqlite3

    with sqlite3.connect(path) as original:
        assert original.execute("SELECT COUNT(*) FROM stock").fetchone()[0] == 2


async def test_sqlite_import_preserves_inventory_sales_and_encryption(database, tmp_path):
    source_vault = Vault(Fernet.generate_key().decode())
    master_vault = Vault(Fernet.generate_key().decode())
    source_path = tmp_path / "old.sqlite3"
    source = Store(source_path, source_vault, (123, 456))
    market = MockMarketplace(source)
    service = ShopService(source, market)
    product = source.create_product("Rockstar old", "account", 123)
    source.configure_delivery_schema(product, parse_schema_form("login,password\n:"), 123)
    link_product = source.create_product("Program old", "link", 123)
    source.change_product(
        link_product, "link_cipher", source_vault.encrypt("https://example.com/program")
    )
    await service.bind(product, "demo:old", 123)
    source.add_stock(product, ["old-user:secret", "spare-user:secret"], 123)
    sale = await market.create_sale("demo:old")
    source.observe(sale)
    await service.process(sale.id)
    source.setting("mock:message:old", source_vault.encrypt("secret-message"))
    source.close()

    owner_id = int(uuid4().hex[:12], 16)
    with pytest.raises(InvalidToken):
        import_sqlite(
            database,
            source_path,
            owner_id,
            "Bad key",
            "live",
            master_vault,
            Vault(Fernet.generate_key().decode()),
            str(uuid4()),
            {"token": "fake"},
        )
    with database.platform() as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) AS n FROM shops WHERE owner_id=%s", (owner_id,)
            ).fetchone()["n"]
            == 0
        )

    shop_id, counts = import_sqlite(
        database,
        source_path,
        owner_id,
        "Old shop",
        "live",
        master_vault,
        source_vault,
        str(uuid4()),
        {"token": "fake"},
    )
    assert counts["products"] == 2
    assert counts["stock"] == 2
    imported = AsyncStore(
        PostgresStore(database, shop_id, master_vault.scoped(shop_id), (owner_id,))
    )
    products = await imported.products()
    assert {p["name"] for p in products} == {"Rockstar old", "Program old"}
    assert delivery_schema(next(p for p in products if p["kind"] == "account"))["fields"] == [
        "login",
        "password",
    ]
    assert (
        await imported.stock_count(next(p["id"] for p in products if p["kind"] == "account")) == 1
    )
    assert (await imported.order(sale.id))["state"] == "delivered"
    rows = await imported.all("SELECT cipher FROM stock ORDER BY id")
    assert {imported.vault.decrypt(row["cipher"]) for row in rows} == {
        "old-user:secret",
        "spare-user:secret",
    }
    assert imported.vault.decrypt(await imported.setting("mock:message:old")) == "secret-message"
    assert all(row["admin_id"] == owner_id for row in await imported.all("SELECT * FROM outbox"))


async def test_telegram_multishop_selection_and_foreign_callback(database, monkeypatch):
    owner_a = int(uuid4().hex[:12], 16)
    owner_b = owner_a + 1
    settings = Settings(
        "98765:test-token",
        (owner_a,),
        "",
        Fernet.generate_key().decode(),
        database_url=URL,
        registration_open=True,
    )
    platform = ShopPlatform(database, settings)

    profile_names = iter(("First", "Second", "Third"))

    async def verify_credentials(token, user_agent="", proxy="", **options):
        return token, next(profile_names)

    monkeypatch.setattr(platform, "verify_credentials", verify_credentials)
    session = FakeTelegram()
    bot = Bot(settings.telegram_token, session=session)
    dispatcher = create_dispatcher(bot, platform, settings)
    counter = 0

    async def send(actor, text=None, callback=None):
        nonlocal counter
        counter += 1
        message = {
            "message_id": counter,
            "date": datetime.now(UTC),
            "chat": {"id": actor, "type": "private"},
            "from": {"id": actor, "is_bot": False, "first_name": "Owner"},
            "text": text or "Menu",
        }
        payload = (
            {
                "callback_query": {
                    "id": str(counter),
                    "from": message["from"],
                    "chat_instance": "test",
                    "data": callback,
                    "message": message,
                }
            }
            if callback
            else {"message": message}
        )
        await dispatcher.feed_update(bot, Update.model_validate({"update_id": counter, **payload}))

    try:
        await send(owner_a, "/shops")
        await send(owner_a, callback="p:new:mock")
        assert await platform.registry.shops(owner_a) == []
        await send(owner_a, callback="p:new:live")
        await send(owner_a, callback="p:login:token")
        await send(owner_a, str(uuid4()))
        shop_a = (await platform.registry.shops(owner_a))[0]["id"]
        assert await (await platform.service_for(owner_a, shop_a)).store.products() == []
        await send(owner_b, "/shops")
        await send(owner_b, callback="p:new:live")
        await send(owner_b, callback="p:login:token")
        await send(owner_b, str(uuid4()))
        shop_b = (await platform.registry.shops(owner_b))[0]["id"]
        await send(owner_a, callback=f"p:select:{shop_a}")
        selected = [m for m in session.calls if isinstance(m, SendMessage)][-1]
        home_callback = selected.reply_markup.inline_keyboard[0][0].callback_data
        assert home_callback.startswith("s") and home_callback.endswith("|home")
        await send(owner_a, callback=home_callback)
        assert "First" in [m for m in session.calls if isinstance(m, SendMessage)][-1].text

        await send(owner_a, callback="p:new:live")
        await send(owner_a, callback="p:login:token")
        await send(owner_a, str(uuid4()))
        assert (await platform.registry.selected(owner_a))["name"] == "Third"
        await send(owner_a, callback=home_callback)
        assert "First" in [m for m in session.calls if isinstance(m, SendMessage)][-1].text
        assert (await platform.registry.selected(owner_a))["name"] == "Third"
        prefix = home_callback.split("|", 1)[0]
        await send(owner_a, callback=f"{prefix}|new")
        await send(owner_a, "First only account")
        await send(owner_a, callback=f"{prefix}|kind:account")
        first = await platform.service_for(owner_a, shop_a)
        third = await platform.service_for(owner_a)
        assert any(p["name"] == "First only account" for p in await first.store.products())
        assert not any(p["name"] == "First only account" for p in await third.store.products())

        before = len(session.calls)
        await send(owner_b, callback=home_callback)
        assert any(
            "недоступен" in m.text.lower()
            for m in session.calls[before:]
            if isinstance(m, SendMessage)
        )
        assert (await platform.registry.selected(owner_b))["id"] == shop_b

        await send(owner_a, callback="s0|home")
        assert (
            "недоступен"
            in [m for m in session.calls if isinstance(m, SendMessage)][-1].text.lower()
        )
    finally:
        await platform.close()
        await dispatcher.storage.close()
        await dispatcher.fsm.events_isolation.close()
        await bot.session.close()


@pytest.fixture
async def email_console(database, monkeypatch):
    owner = int(uuid4().hex[:12], 16)
    settings = Settings(
        "98765:test-token",
        (owner,),
        "",
        Fernet.generate_key().decode(),
        database_url=URL,
        registration_open=True,
    )
    platform = ShopPlatform(database, settings)
    calls = []

    async def send_code(owner_id, email, **options):
        calls.append(("send", owner_id, email))

    async def confirm_code(email, code, **options):
        calls.append(("confirm", email, code))
        return LoginResult(token=f"fake-session:{email}")

    async def verify_credentials(token, user_agent="", proxy="", **options):
        return f"{owner}:{token}", "Verified seller"

    monkeypatch.setattr(platform.login, "send_code", send_code)
    monkeypatch.setattr(platform.login, "confirm_code", confirm_code)
    monkeypatch.setattr(platform, "verify_credentials", verify_credentials)
    session = FakeTelegram()
    bot = Bot(settings.telegram_token, session=session)
    dispatcher = create_dispatcher(bot, platform, settings)
    counter = 0

    async def send(text=None, callback=None, actor=None):
        nonlocal counter
        counter += 1
        actor = owner if actor is None else actor
        message = {
            "message_id": counter,
            "date": datetime.now(UTC),
            "chat": {"id": actor, "type": "private"},
            "from": {"id": actor, "is_bot": False, "first_name": "Owner"},
            "text": text or "Menu",
        }
        payload = (
            {
                "callback_query": {
                    "id": str(counter),
                    "from": message["from"],
                    "chat_instance": "test",
                    "data": callback,
                    "message": message,
                }
            }
            if callback
            else {"message": message}
        )
        await dispatcher.feed_update(bot, Update.model_validate({"update_id": counter, **payload}))

    state = dispatcher.fsm.get_context(bot=bot, chat_id=owner, user_id=owner)
    try:
        yield platform, session, send, state, owner, calls
    finally:
        await platform.close()
        await dispatcher.storage.close()
        await dispatcher.fsm.events_isolation.close()
        await bot.session.close()


async def test_email_onboarding_connects_store_without_browser_token(email_console):
    platform, session, send, state, owner, calls = email_console
    await send(callback="p:new:live")
    assert await state.get_state() == ConnectShop.email.state
    await state.update_data(name="Ignored custom name")
    prompt = [m for m in session.calls if isinstance(m, SendMessage)][-1].text
    assert "код входа" in prompt and "cookie" not in prompt
    await send("owner@example.com")
    assert await state.get_state() == ConnectShop.otp.state
    await send("000123")
    shops = await platform.registry.shops(owner)
    assert len(shops) == 1 and shops[0]["name"] == "Verified seller"
    row = await platform.registry.owned(owner, shops[0]["id"])
    assert platform.registry.credentials(row)["token"] == "fake-session:owner@example.com"
    assert "fake-session" not in row["credentials_cipher"]
    assert await state.get_data() == {}
    assert calls == [
        ("send", owner, "owner@example.com"),
        ("confirm", "owner@example.com", "000123"),
    ]
    assert len([m for m in session.calls if isinstance(m, DeleteMessage)]) == 2
    text = " ".join(m.text for m in session.calls if isinstance(m, SendMessage))
    assert "fake-session" not in text and "000123" not in text


async def test_token_input_accepts_one_line_and_uses_server_connection_options(
    email_console, monkeypatch
):
    platform, session, send, state, owner, _ = email_console
    platform.settings = replace(
        platform.settings, user_agent="configured-agent", proxy="http://proxy.example:8080"
    )
    verified = []

    async def verify(**credentials):
        verified.append(credentials)
        return "verified-seller", "Verified shop"

    monkeypatch.setattr(platform, "verify_credentials", verify)
    await send(callback="p:new:live")
    await send(callback="p:login:token")
    for invalid in ("fake-token\nextra-agent\nhttp://extra-proxy.example", " \n "):
        await send(invalid)
        assert await state.get_state() == ConnectShop.token.state
        assert await platform.registry.shops(owner) == []
        assert verified == []
    await send("  fake-token-only  ")
    assert verified == [
        {
            "owner_id": owner,
            "token": "fake-token-only",
            "user_agent": "configured-agent",
            "proxy": "http://proxy.example:8080",
        }
    ]
    shop = (await platform.registry.shops(owner))[0]
    credentials = platform.registry.credentials(await platform.registry.owned(owner, shop["id"]))
    assert credentials == {key: value for key, value in verified[0].items() if key != "owner_id"}
    assert await state.get_state() is None
    assert len([m for m in session.calls if isinstance(m, DeleteMessage)]) == 3
    assert "fake-token" not in " ".join(m.text for m in session.calls if isinstance(m, SendMessage))


async def test_token_refresh_preserves_existing_shop_connection_options(email_console, monkeypatch):
    platform, _, send, state, owner, _ = email_console
    seller = str(uuid4())
    shop = await platform.registry.create(
        owner,
        "Existing shop",
        "live",
        seller,
        {
            "token": "old-token",
            "user_agent": "saved-agent",
            "proxy": "http://saved-proxy.example:8080",
        },
    )
    verified = []

    async def verify(**credentials):
        verified.append(credentials)
        return seller, "Existing shop"

    async def refresh(actor, shop_id):
        assert (actor, shop_id) == (owner, shop)

    monkeypatch.setattr(platform, "verify_credentials", verify)
    monkeypatch.setattr(platform, "refresh", refresh)
    await send(callback=f"p:credentials:{shop}")
    await send(callback="p:login:token")
    await send("new-token")
    credentials = platform.registry.credentials(await platform.registry.owned(owner, shop))
    assert credentials == {
        "token": "new-token",
        "user_agent": "saved-agent",
        "proxy": "http://saved-proxy.example:8080",
    }
    assert len(verified) == 1 and verified[0]["token"] == "new-token"
    assert len(await platform.registry.shops(owner)) == 1
    assert await state.get_state() is None


async def test_email_two_factor_challenge_is_encrypted_and_scoped_to_owner(
    email_console, monkeypatch
):
    platform, session, send, state, owner, calls = email_console

    async def confirm_code(email, code, **options):
        return LoginResult(second_factor_session="private-challenge")

    async def second_factor(challenge, code, **options):
        assert challenge == "private-challenge" and code == "000001"
        calls.append(("two-factor",))
        return LoginResult(token="fake-2fa-session")

    monkeypatch.setattr(platform.login, "confirm_code", confirm_code)
    monkeypatch.setattr(platform.login, "confirm_second_factor", second_factor)
    await send(callback="p:new:live")
    await send("owner@example.com")
    await send("123456")
    assert await state.get_state() == ConnectShop.second_factor.state
    data = await state.get_data()
    assert "private-challenge" not in repr(data)
    cipher = data["login_second_factor_cipher"]
    assert platform.vault.scoped(owner).decrypt(cipher) == "private-challenge"
    with pytest.raises(InvalidToken):
        platform.vault.scoped(owner + 1).decrypt(cipher)
    await send("000001", actor=owner + 1)
    assert ("two-factor",) not in calls
    await send("000001")
    assert len(await platform.registry.shops(owner)) == 1
    assert await state.get_data() == {}
    text = " ".join(m.text for m in session.calls if isinstance(m, SendMessage))
    assert "private-challenge" not in text and "fake-2fa-session" not in text


async def test_email_login_retries_verification_without_reusing_consumed_otp(
    email_console, monkeypatch, caplog
):
    platform, session, send, state, owner, calls = email_console
    attempts = 0

    async def verify(token, user_agent="", proxy="", **options):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise NetworkError("private-session-in-error")
        return f"{owner}:{token}", "Verified seller"

    monkeypatch.setattr(platform, "verify_credentials", verify)
    await send(callback="p:new:live")
    await send("owner@example.com")
    await send("123456")
    assert await state.get_state() == ConnectShop.ready.state
    data = await state.get_data()
    assert "fake-session" not in repr(data) and "login_email" not in data
    assert (
        platform.vault.scoped(owner).decrypt(data["login_token_cipher"])
        == "fake-session:owner@example.com"
    )
    await send(callback="p:login:finish")
    assert attempts == 2 and len([c for c in calls if c[0] == "confirm"]) == 1
    assert len(await platform.registry.shops(owner)) == 1
    assert "private-session-in-error" not in caplog.text


async def test_email_request_timeout_still_allows_a_code_that_arrived(email_console, monkeypatch):
    platform, session, send, state, owner, calls = email_console

    async def timeout(owner_id, email, **options):
        raise NetworkError("private-error")

    monkeypatch.setattr(platform.login, "send_code", timeout)
    await send(callback="p:new:live")
    await send("timeout@example.com")
    assert await state.get_state() == ConnectShop.otp.state
    prompt = [m for m in session.calls if isinstance(m, SendMessage)][-1].text
    assert "Если письмо уже пришло" in prompt and "Код отправлен" not in prompt
    await send("123456")
    assert len(await platform.registry.shops(owner)) == 1


async def test_email_transport_is_pinned_across_resend_and_confirmation(email_console, monkeypatch):
    platform, session, send, state, owner, calls = email_console

    async def send_code(owner_id, email, **options):
        if calls:
            assert options["transport"] == "graphql"
        calls.append(("send",))
        return "graphql"

    async def confirm(email, code, **options):
        assert options["transport"] == "graphql"
        return LoginResult(token=f"fake-pinned-session:{owner}")

    monkeypatch.setattr(platform.login, "send_code", send_code)
    monkeypatch.setattr(platform.login, "confirm_code", confirm)
    await send(callback="p:new:live")
    await send("owner@example.com")
    assert (await state.get_data())["login_transport"] == "graphql"
    await send(callback="p:login:resend")
    await send("123456")
    assert len(calls) == 2 and len(await platform.registry.shops(owner)) == 1


async def test_email_server_error_logs_stage_and_preserves_route_for_a_delivered_code(
    email_console, monkeypatch, caplog
):
    platform, session, send, state, owner, calls = email_console

    async def fail(owner_id, email, **options):
        error = ServerError(503, "https://playerok.com", message="private-server-error")
        error.login_transport = "graphql"
        raise error

    async def confirm(email, code, **options):
        assert options["transport"] == "graphql"
        return LoginResult(token=f"fake-server-error-session:{owner}")

    monkeypatch.setattr(platform.login, "send_code", fail)
    monkeypatch.setattr(platform.login, "confirm_code", confirm)
    await send(callback="p:new:live")
    await send("owner@example.com")
    assert await state.get_state() == ConnectShop.otp.state
    assert "stage=email-send transport=graphql: ServerError HTTP=503" in caplog.text
    assert "private-server-error" not in caplog.text and "owner@example.com" not in caplog.text
    await send("123456")
    assert len(await platform.registry.shops(owner)) == 1


@pytest.mark.parametrize("expired", [False, True])
async def test_email_login_expiry_and_attempt_limit_clear_pending_secrets(
    email_console, monkeypatch, caplog, expired
):
    platform, session, send, state, owner, calls = email_console
    confirms = 0

    async def fail(email, code, **options):
        nonlocal confirms
        confirms += 1
        raise BadRequestError(400, "https://example.com", message="private-code-in-error")

    monkeypatch.setattr(platform.login, "confirm_code", fail)
    await send(callback="p:new:live")
    await send("owner@example.com")
    if expired:
        await state.update_data(login_expires=0)
    for _ in range(1 if expired else 5):
        await send("123456")
    assert confirms == (0 if expired else 5)
    assert await state.get_data() == {} and await state.get_state() is None
    assert await platform.registry.shops(owner) == []
    assert "private-code-in-error" not in caplog.text


async def test_cancelled_login_does_not_accept_old_resend_button(email_console):
    platform, session, send, state, owner, calls = email_console
    await send(callback="p:new:live")
    await send("owner@example.com")
    await send("/cancel")
    await send(callback="p:login:resend")
    assert calls == [("send", owner, "owner@example.com")]
    assert await state.get_data() == {}
    assert await platform.registry.shops(owner) == []


async def test_email_reconnect_cannot_replace_store_with_another_seller(email_console):
    platform, session, send, state, owner, calls = email_console
    await send(callback="p:new:live")
    await send("original@example.com")
    await send("123456")
    shop_id = (await platform.registry.shops(owner))[0]["id"]
    before = (await platform.registry.owned(owner, shop_id))["credentials_cipher"]
    await send(callback=f"p:credentials:{shop_id}")
    await send("other@example.com")
    await send("123456")
    after = await platform.registry.owned(owner, shop_id)
    assert after["credentials_cipher"] == before
    assert len(await platform.registry.shops(owner)) == 1
    await send("/cancel")
    assert await state.get_data() == {}


async def test_reconnect_updates_name_from_profile_and_preserves_products(
    email_console, monkeypatch
):
    platform, session, send, state, owner, calls = email_console
    seller = str(uuid4())
    names = iter(("OriginalUser", "RenamedUser"))

    async def verify(token, **options):
        return seller, next(names)

    monkeypatch.setattr(platform, "verify_credentials", verify)
    await send(callback="p:new:live")
    await send("original@example.com")
    await send("123456")
    shop = (await platform.registry.shops(owner))[0]
    assert shop["name"] == "OriginalUser"
    service = await platform.service_for(owner, shop["id"])
    product = await service.store.create_product("Existing product", "account")
    await send(callback=f"p:credentials:{shop['id']}")
    await send("original@example.com")
    await send("123456")
    assert (await platform.registry.shops(owner))[0]["name"] == "RenamedUser"
    service = await platform.service_for(owner, shop["id"])
    assert service.shop_name == "RenamedUser" and service.store.shop_label == "🏪 RenamedUser"
    assert (await service.store.product(product))["name"] == "Existing product"


async def test_profile_check_syncs_existing_shop_name_and_cached_panel(email_console, monkeypatch):
    platform, session, send, state, owner, calls = email_console
    seller = str(uuid4())
    shop = await platform.registry.create(
        owner, "Old custom name", "live", seller, {"token": "fake"}
    )
    service = await platform.service_for(owner, shop)

    async def profile():
        return SimpleNamespace(id=seller, username="ActualPlayerokName")

    monkeypatch.setattr(service.marketplace.account, "get_me", profile)
    assert await service.marketplace.connect() == "ActualPlayerokName"
    assert (await platform.registry.owned(owner, shop))["name"] == "ActualPlayerokName"
    assert service.shop_name == "ActualPlayerokName"
    assert service.store.shop_label == "🏪 ActualPlayerokName"

    async def foreign_profile():
        return SimpleNamespace(id="foreign-seller", username="ForeignName")

    monkeypatch.setattr(service.marketplace.account, "get_me", foreign_profile)
    with pytest.raises(ValueError, match="тому же"):
        await service.marketplace.connect()
    assert service.marketplace.seller_id == seller
    assert service.shop_name == "ActualPlayerokName"
