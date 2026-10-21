import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import psycopg
import pytest
from cryptography.fernet import Fernet

from shopbot.config import Settings
from shopbot.playerok.platform import ShopPlatform
from shopbot.registry import SHOP_DATA_TABLES
from tests.fakes import MockMarketplace
from tests.test_memberships import team as team
from tests.test_miniapp_management import execute, quote
from tests.test_miniapp_management import panel as panel
from tests.test_postgres import URL, setup_sale
from tests.test_postgres import database as database
from tests.test_postgres import tenants as tenants

pytestmark = pytest.mark.skipif(not URL, reason="Set TEST_DATABASE_URL to disposable PostgreSQL")


async def shop_rows(store, table):
    order = "key" if table == "settings" else "id"
    return await store.all(f"SELECT * FROM {table} ORDER BY {order}")


async def populate(store):
    product, market, service, sale = await setup_sale(store)
    # Keep an unknown delivery cost so the fixture also covers cost-input deletion.
    await store.finance_set_product_cost(product, "main", "batch", None, 0, store.admins[0])
    await service.process(sale.id)
    # Seed all bonus tables, including a pending review check and a delivered gift.
    # Shop deletion must remove these rows before removing their parent orders/products.
    initial = await store.bonus_details(product)
    review_rule = {
        "enabled": True,
        "trigger": "review",
        "kind": "unique",
        "template": "Ваш подарок: {bonus}",
        "payload": "",
    }
    await store.bonus_configure(product, review_rule, initial["revision"], store.admins[0])
    await store.bonus_import(product, ["bonus-account-1", "bonus-account-2"], store.admins[0])
    pending_review = await market.create_sale("demo:rockstar")
    await store.observe(pending_review)
    await service.process(pending_review.id)
    await service.bonus_tick()
    assert await store.one(
        "SELECT id FROM bonus_review_checks WHERE order_id=?", (pending_review.id,)
    )
    revision = (await store.bonus_details(product))["revision"]
    await store.bonus_configure(
        product, {**review_rule, "trigger": "purchase"}, revision, store.admins[0]
    )
    await store.add_stock(product, ["account-for-bonus-deletion"], store.admins[0])
    eligible = await market.create_sale("demo:rockstar")
    await store.observe(eligible)
    await service.process(eligible.id)
    await service.bonus_tick()
    assert await store.one("SELECT id FROM bonus_deliveries WHERE order_id=?", (eligible.id,))
    await store.setting("daily_bump_budget", "500")
    listing = (await store.listings(product))[0]
    await store.change_listing(listing["id"], bump_minutes=30, actor=store.admins[0])
    await store.claim_promotion(listing["id"], 0)
    template = await store.reply_template_save(
        {"name": "Ответ", "text": "Здравствуйте"}, store.admins[0]
    )
    await store.reply_template_use(template["id"], store.admins[0], favorite=True)
    await store.reply_rule_save(
        {"name": "Инструкция", "event": "delivered", "template_id": template["id"]}, store.admins[0]
    )
    await store.reply_category_save("Игры", [product], store.admins[0])
    await store.reply_chat_save(sale.chat_id, {"needs_attention": True}, store.admins[0])
    await store.reply_process_events()
    expense = await store.finance_add_expense(
        123, "other", "Удаление", "cash", str(uuid4()), store.admins[0]
    )
    await store.finance_delete_expense(expense["id"], store.admins[0])
    await store.one(
        "INSERT INTO finance_sync_state(stream,checkpoint,updated_at) VALUES (?,?,?) RETURNING id",
        ("sales", "checkpoint", "2026-10-19T00:00:00+00:00"),
    )
    await store.finance_set_product_cost(product, "main", "combined", 12, 1, store.admins[0])
    await store.finance_snapshot_sale_cost(sale.id, "main")
    await store.finance_set_delivery_cost(sale.id, "main", 12, 0, store.admins[0])
    await store.finance_wallet_ingest_page(
        [
            {
                "id": "wallet-" + sale.id,
                "operation": "SELL",
                "direction": "IN",
                "status": "CONFIRMED",
                "value_cents": 500,
                "fee_cents": 25,
                "created_at": "2026-10-20T00:00:00Z",
                "completed_at": "2026-10-20T00:01:00Z",
            }
        ],
        "",
        None,
    )
    await store.finance_wallet_match(
        sale.id,
        "wallet-" + sale.id,
        deal_status="CONFIRMED",
        deal_completed_at="2026-10-20T00:01:00Z",
    )
    await store.finance_wallet_ingest_page(
        [
            {
                "id": "refund-" + sale.id,
                "operation": "REFUND",
                "direction": "OUT",
                "status": "CONFIRMED",
                "value_cents": 50,
                "fee_cents": 0,
                "created_at": "2026-10-20T00:00:00Z",
                "completed_at": "2026-10-20T00:01:00Z",
            },
            {
                "id": "premium-" + sale.id,
                "operation": "ITEM_PREMIUM_PRIORITY",
                "direction": "OUT",
                "status": "CONFIRMED",
                "value_cents": 10,
                "fee_cents": 0,
                "created_at": "2026-10-20T00:00:00Z",
                "completed_at": "2026-10-20T00:01:00Z",
            },
        ],
        "",
        None,
    )
    await store.finance_match_wallet_cost(
        "refund", sale.id, "refund-" + sale.id, True, store.admins[0]
    )
    promo = await store.one(
        "INSERT INTO promotions(listing_id,cost,state,created_at) VALUES (?,?,?,?) RETURNING id",
        (listing["id"], 10, "succeeded", "2026-10-20T00:01:00Z"),
    )
    await store.finance_match_wallet_cost(
        "promotion", str(promo["id"]), "premium-" + sale.id, True, store.admins[0]
    )
    await store.add_stock(product, ["finance-deletion-account:secret"], store.admins[0])
    main_unit = await store.one(
        "SELECT id FROM stock WHERE product_id=? AND state='available' ORDER BY id DESC LIMIT 1",
        (product,),
    )
    main_batch = await store.finance_create_batch(
        product, "main", "Тестовая закупка", 1, 12, "2026-10-19", actor=store.admins[0]
    )
    await store.finance_assign_batch(main_batch["id"], [main_unit["id"]], store.admins[0])
    bonus_unit = await store.one(
        "SELECT id FROM bonus_stock WHERE product_id=? AND state='available' ORDER BY id LIMIT 1",
        (product,),
    )
    bonus_batch = await store.finance_create_batch(
        product, "bonus", "Закупка бонусов", 1, 5, "2026-10-19", actor=store.admins[0]
    )
    await store.finance_assign_batch(bonus_batch["id"], [bonus_unit["id"]], store.admins[0])
    await store.finance_add_extra_delivery(
        sale.id, "replacement", 1, 5, "", str(uuid4()), store.admins[0]
    )
    await store.finance_return_base_delivery(sale.id, "main", True, 0, store.admins[0])
    return {table: await shop_rows(store, table) for table in SHOP_DATA_TABLES}


async def test_delete_purges_all_owned_shop_data_and_preserves_other_tenant(tenants):
    registry, alice, bob = tenants
    first = await populate(alice)
    second = await populate(bob)
    row = await registry.owned(alice.admins[0], alice.store_id)
    counts = await registry.delete(alice.admins[0], alice.store_id)
    for table in SHOP_DATA_TABLES:
        assert counts[table] == len(first[table]) and counts[table] > 0
        assert await alice.all(f"SELECT * FROM {table}") == []
        assert await shop_rows(bob, table) == second[table]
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
        assert await shop_rows(alice, table) == before[table]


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
            assert await shop_rows(alice, table) == before[table]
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


async def deletion_confirmation(client, team):
    platform, owner, _, shop, *_ = team
    response, value = await quote(client, platform, owner, shop, "delete")
    assert response.status == 200
    data = await response.json()
    assert "весь склад" in data["summary"] and "история сделок" in data["summary"]
    return value, data["confirmation"]


@pytest.mark.parametrize("disabled", [False, True])
async def test_miniapp_delete_active_or_disabled_shop_with_confirmation(panel, disabled):
    client, team = panel
    platform, owner, _, shop, other, *_ = team
    if disabled:
        await platform.registry.disable(owner, shop)
    value, token = await deletion_confirmation(client, team)
    assert await platform.registry.managed(owner, shop, include_disabled=True)
    platform.delete = AsyncMock(side_effect=platform.registry.delete)
    assert (await execute(client, platform, owner, shop, value, token)).status == 200
    with pytest.raises(ValueError):
        await platform.registry.managed(owner, shop, include_disabled=True)
    assert (await platform.registry.owned(owner, other))["enabled"]
    assert (await execute(client, platform, owner, shop, value, token)).status == 403


async def test_unsubmitted_and_stale_miniapp_confirmation_cannot_delete_shop(panel):
    client, team = panel
    platform, owner, _, shop, *_ = team
    value, old = await deletion_confirmation(client, team)
    # Closing the confirmation window sends no mutation.
    assert (await platform.registry.owned(owner, shop))["enabled"]
    _, replacement = await deletion_confirmation(client, team)
    assert replacement != old
    await platform.registry.disable(owner, shop)
    platform.delete = AsyncMock(side_effect=platform.registry.delete)
    assert (await execute(client, platform, owner, shop, value, old)).status == 409
    platform.delete.assert_not_awaited()
    assert not (await platform.registry.owned(owner, shop, include_disabled=True))["enabled"]


async def test_foreign_user_cannot_confirm_owner_shop_deletion(panel):
    client, team = panel
    platform, owner, manager, shop, *_ = team
    value, token = await deletion_confirmation(client, team)
    platform.delete = AsyncMock(side_effect=platform.registry.delete)
    assert (await execute(client, platform, manager, shop, value, token)).status == 403
    platform.delete.assert_not_awaited()
    assert await platform.registry.owned(owner, shop)
    assert (await execute(client, platform, owner, shop, value, token)).status == 200
