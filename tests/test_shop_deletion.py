import asyncio
from uuid import uuid4

import psycopg
import pytest
from aiogram.methods import SendMessage
from cryptography.fernet import Fernet

from shopbot.config import Settings
from shopbot.playerok.platform import ShopPlatform
from shopbot.registry import SHOP_DATA_TABLES
from tests.fakes import MockMarketplace
from tests.test_postgres import URL, setup_sale
from tests.test_postgres import database as database
from tests.test_postgres import email_console as email_console
from tests.test_postgres import tenants as tenants

pytestmark = pytest.mark.skipif(not URL, reason="Set TEST_DATABASE_URL to disposable PostgreSQL")


async def populate(store):
    product, market, service, sale = await setup_sale(store)
    await service.process(sale.id)
    await store.setting("daily_bump_budget", "500")
    listing = (await store.listings(product))[0]
    await store.change_listing(listing["id"], bump_minutes=30, actor=store.admins[0])
    await store.claim_promotion(listing["id"], 0)
    return {table: await store.all(f"SELECT * FROM {table}") for table in SHOP_DATA_TABLES}


async def test_delete_purges_all_owned_shop_data_and_preserves_other_tenant(tenants):
    registry, alice, bob = tenants
    first = await populate(alice)
    second = await populate(bob)
    row = await registry.owned(alice.admins[0], alice.store_id)
    counts = await registry.delete(alice.admins[0], alice.store_id)
    for table in SHOP_DATA_TABLES:
        assert counts[table] == len(first[table]) and counts[table] > 0
        assert await alice.all(f"SELECT * FROM {table}") == []
        assert await bob.all(f"SELECT * FROM {table}") == second[table]
    assert await registry.selected(alice.admins[0]) is None
    assert (await registry.selected(bob.admins[0]))["id"] == bob.store_id
    assert await registry.shops(alice.admins[0]) == []
    with pytest.raises(ValueError):
        await registry.owned(alice.admins[0], alice.store_id, include_disabled=True)
    # Deletion frees the Playerok account to reconnect with an empty catalog.
    new_shop = await registry.create(
        alice.admins[0], "Again", "live", row["seller_id"], {"token": "new"}
    )
    assert new_shop != alice.store_id


async def test_foreign_owner_cannot_delete_a_shop(tenants):
    registry, alice, bob = tenants
    before = await populate(alice)
    with pytest.raises(ValueError, match="недоступен"):
        await registry.delete(bob.admins[0], alice.store_id)
    assert (await registry.owned(alice.admins[0], alice.store_id))["enabled"]
    for table in SHOP_DATA_TABLES:
        assert await alice.all(f"SELECT * FROM {table}") == before[table]


async def test_delete_preserves_selection_of_another_owned_shop(tenants):
    registry, alice, _ = tenants
    other = await registry.create(alice.admins[0], "Other", "live", str(uuid4()), {"token": "fake"})
    await registry.delete(alice.admins[0], alice.store_id)
    assert (await registry.selected(alice.admins[0]))["id"] == other


async def test_delete_is_atomic_when_unexpected_dependency_blocks_it(database, tenants):
    registry, alice, _ = tenants
    before = await populate(alice)
    name = "delete_guard_" + uuid4().hex[:12]
    with database.platform() as conn:
        conn.execute(
            psycopg.sql.SQL("CREATE TABLE {} (shop_id BIGINT REFERENCES shops(id))").format(
                psycopg.sql.Identifier(name)
            )
        )
        conn.execute(
            psycopg.sql.SQL("INSERT INTO {} VALUES (%s)").format(psycopg.sql.Identifier(name)),
            (alice.store_id,),
        )
    try:
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            await registry.delete(alice.admins[0], alice.store_id)
        assert (await registry.owned(alice.admins[0], alice.store_id))["enabled"]
        assert (await registry.selected(alice.admins[0]))["id"] == alice.store_id
        for table in SHOP_DATA_TABLES:
            assert await alice.all(f"SELECT * FROM {table}") == before[table]
    finally:
        with database.platform() as conn:
            conn.execute(psycopg.sql.SQL("DROP TABLE {}").format(psycopg.sql.Identifier(name)))


async def test_selection_and_deletion_are_serialized_for_same_owner(tenants):
    registry, alice, _ = tenants
    results = await asyncio.gather(
        registry.select(alice.admins[0], alice.store_id),
        registry.delete(alice.admins[0], alice.store_id),
        return_exceptions=True,
    )
    assert not any(
        isinstance(result, Exception) and not isinstance(result, ValueError) for result in results
    )
    assert await registry.shops(alice.admins[0]) == []
    assert await registry.selected(alice.admins[0]) is None


async def test_platform_delete_waits_for_active_operation_and_rejects_stale_load(
    database, monkeypatch
):
    owner = int(uuid4().hex[:12], 16)
    settings = Settings(
        "98765:test-token", (owner,), "", Fernet.generate_key().decode(), database_url=URL
    )
    platform = ShopPlatform(database, settings)
    shop = await platform.registry.create(
        owner, "Delete wait", "live", str(uuid4()), {"token": "fake"}
    )
    row = await platform.registry.owned(owner, shop)
    service = await platform.load(row)
    await service.marketplace.close()
    closed = []

    class Market(MockMarketplace):
        async def close(self):
            closed.append(True)

    service.marketplace = Market(service.store)
    product = await service.store.create_product("Keep until stopped", "account")
    await service.store.add_stock(product, ["private-stock"], owner)
    started, release, disabled = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original_disable = platform.registry.disable

    async def disable(actor, shop_id):
        await original_disable(actor, shop_id)
        disabled.set()

    monkeypatch.setattr(platform.registry, "disable", disable)

    async def active_operation():
        async with service.lock:
            started.set()
            await release.wait()

    active = asyncio.create_task(active_operation())
    await started.wait()
    job = asyncio.create_task(asyncio.sleep(3600))
    platform.jobs[shop] = job
    deleting = asyncio.create_task(platform.delete(owner, shop))
    stale = None
    try:
        await asyncio.wait_for(disabled.wait(), 5)
        assert not (await platform.registry.owned(owner, shop, include_disabled=True))["enabled"]
        assert not service.active and not closed and not deleting.done()
        assert await service.store.stock_count(product) == 1
        stale = asyncio.create_task(platform.load(row))
        release.set()
        await active
        await deleting
        with pytest.raises(ValueError, match="недоступен"):
            await stale
        assert closed == [True] and job.cancelled()
        assert shop not in platform.services and shop not in platform.jobs
    finally:
        release.set()
        await asyncio.gather(active, deleting, *([stale] if stale else []), return_exceptions=True)
        await platform.close()


async def test_deleted_last_shop_does_not_reappear_from_environment_bootstrap(
    database, monkeypatch
):
    owner = int(uuid4().hex[:12], 16)
    settings = Settings(
        "98765:test-token",
        (owner,),
        "legacy-env-token",
        Fernet.generate_key().decode(),
        database_url=URL,
    )
    platform = ShopPlatform(database, settings)
    shop = await platform.registry.create(owner, "Last", "live", str(uuid4()), {"token": "fake"})
    await platform.delete(owner, shop)
    calls = []

    async def verify(*args, **kwargs):
        calls.append(True)
        return str(uuid4()), "Unexpected reimport"

    monkeypatch.setattr(platform, "verify_credentials", verify)
    await platform.bootstrap()
    assert calls == [] and await platform.registry.shops(owner) == []
    await platform.close()


def deletion_confirmation(session):
    message = [call for call in session.calls if isinstance(call, SendMessage)][-1]
    assert "весь склад" in message.text and "история сделок" in message.text
    return message.reply_markup.inline_keyboard[0][0].callback_data


@pytest.mark.parametrize("disabled", [False, True])
async def test_telegram_delete_active_or_disabled_shop_with_confirmation(email_console, disabled):
    platform, session, send, state, owner, calls = email_console
    await send(callback="p:new:live")
    await send("delete@example.com")
    await send("123456")
    shop = (await platform.registry.shops(owner))[0]["id"]
    if disabled:
        await platform.disable(owner, shop)
    await send("/shops")
    message = [call for call in session.calls if isinstance(call, SendMessage)][-1]
    assert not any(
        b.callback_data.startswith("p:delete:")
        for row in message.reply_markup.inline_keyboard
        for b in row
    )
    if disabled:
        await send(callback=f"p:restore:{shop}")
    await send(callback=f"p:select:{shop}")
    message = [call for call in session.calls if isinstance(call, SendMessage)][-1]
    assert any(
        b.callback_data == f"p:delete:{shop}"
        for row in message.reply_markup.inline_keyboard
        for b in row
    )
    await send(callback=f"p:delete:{shop}")
    confirmation = deletion_confirmation(session)
    assert await platform.registry.shops(owner)
    await send(callback=confirmation)
    assert await platform.registry.shops(owner) == []
    assert await state.get_data() == {}
    # Reusing the confirmation cannot perform another deletion.
    await send(callback=confirmation)
    assert "устарело" in [call for call in session.calls if isinstance(call, SendMessage)][-1].text


async def test_cancelled_and_replaced_confirmation_cannot_delete_shop(email_console):
    platform, session, send, state, owner, calls = email_console
    await send(callback="p:new:live")
    await send("keep@example.com")
    await send("123456")
    shop = (await platform.registry.shops(owner))[0]["id"]
    await send(callback=f"p:delete:{shop}")
    old = deletion_confirmation(session)
    await send("/cancel")
    await send(callback=old)
    assert await platform.registry.shops(owner)
    await send(callback=f"p:delete:{shop}")
    assert deletion_confirmation(session) != old
    await send(callback=old)
    assert await platform.registry.shops(owner)
    assert "устарело" in [call for call in session.calls if isinstance(call, SendMessage)][-1].text


async def test_foreign_user_cannot_confirm_owner_shop_deletion(email_console):
    platform, session, send, state, owner, calls = email_console
    await send(callback="p:new:live")
    await send("private@example.com")
    await send("123456")
    shop = (await platform.registry.shops(owner))[0]["id"]
    await send(callback=f"p:delete:{shop}")
    confirmation = deletion_confirmation(session)
    await send(callback=f"p:delete:{shop}", actor=owner + 1)
    await send(callback=confirmation, actor=owner + 1)
    assert await platform.registry.shops(owner)
    await send(callback=confirmation)
    assert await platform.registry.shops(owner) == []
