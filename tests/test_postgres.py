import asyncio
import json
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from cryptography.fernet import Fernet, InvalidToken

from shopbot.async_store import AsyncStore
from shopbot.config import Settings
from shopbot.delivery import delivery_schema, parse_schema_form
from shopbot.domain import BuyerChat, BuyerMessage, Sale, utcnow
from shopbot.migration import import_sqlite
from shopbot.playerok.platform import ShopPlatform
from shopbot.playerok.service import ShopService
from shopbot.postgres import PostgresDatabase, PostgresStore
from shopbot.registry import ShopRegistry
from shopbot.security import Vault
from shopbot.store import Store
from tests.fakes import MockMarketplace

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


def test_republication_migration_skips_plain_text_settings_and_keeps_tenant_links(database):
    script = (
        Path(__file__).resolve().parents[1]
        / "shopbot/migrations/032_republication_without_budget.sql"
    ).read_text(encoding="utf-8")
    with database.platform() as conn:
        # Run the actual migration against isolated tables representing a populated
        # pre-032 database. No production/test tenant tables are changed here.
        conn.execute("SET LOCAL search_path=pg_temp,pg_catalog")
        conn.execute("CREATE TEMP TABLE shops(id BIGINT) ON COMMIT DROP")
        conn.execute(
            "CREATE TEMP TABLE promotions(store_id BIGINT,id BIGINT,listing_id BIGINT) "
            "ON COMMIT DROP"
        )
        conn.execute(
            "CREATE TEMP TABLE settings(store_id BIGINT,key TEXT,value TEXT) ON COMMIT DROP"
        )
        conn.execute("INSERT INTO shops VALUES (1),(2)")
        conn.execute("INSERT INTO promotions VALUES (1,10,7),(2,20,8),(2,21,7),(1,30,9)")
        for store_id, key, value in [
            (1, "key_check", "encrypted-not-json"),
            (1, "worker:last_poll", "2026-10-22T14:54:35Z"),
            (1, "republication:7", '{"promotion_id":10}'),
            (2, "republication:7", '{"promotion_id":10}'),
            (2, "republication:8", '{"promotion_id":20}'),
            (1, "republication:9", "malformed-json"),
        ]:
            conn.execute("INSERT INTO settings VALUES (%s,%s,%s)", (store_id, key, value))
        conn.execute(script, prepare=False)
        assert conn.execute("SELECT id,purpose FROM promotions ORDER BY id").fetchall() == [
            {"id": 10, "purpose": "republication"},
            {"id": 20, "purpose": "republication"},
            {"id": 21, "purpose": "bump"},
            {"id": 30, "purpose": "bump"},
        ]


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


@pytest.mark.parametrize(
    "state,status", [("held", "SENT"), ("held", "PAID"), ("uncertain", "CONFIRMED")]
)
async def test_older_manual_handover_does_not_block_new_republication_or_release_stock(
    tenants, state, status
):
    from unittest.mock import AsyncMock

    from shopbot.playerok.republication import republish_after_sales

    _, alice, bob = tenants
    product, market, service, old = await setup_sale(alice)
    await alice.add_stock(product, ["next-sale:secret"], alice.admins[0])
    reserved = await alice.reserve(old)
    await alice.state(old.id, state, "Manual handover needs review")
    await alice.observe(replace(old, status=status))
    latest = await market.create_sale(old.item_id)
    await alice.observe(latest)
    await service.process(latest.id)
    with alice.backend.db.operation():
        alice.backend.db.execute(
            "UPDATE orders SET created_at=? WHERE id=?", ("2000-01-01T00:00:00+00:00", old.id)
        )
    before = await alice.order(old.id)
    await alice.setting(f"mock:lot:{old.item_id}", "SOLD")
    market.republish = AsyncMock(wraps=market.republish)
    candidates = await alice.republication_candidates()
    assert len(candidates) == 1 and candidates[0]["deal_id"] == latest.id
    assert await bob.republication_candidates() == []
    await republish_after_sales(service)
    await republish_after_sales(service)
    market.republish.assert_awaited_once_with(old.item_id)
    assert await alice.order(old.id) == before
    assert await alice.one("SELECT state FROM stock WHERE id=?", (reserved["stock_id"],)) == {
        "state": "reserved"
    }
    assert await alice.stock_count(product) == 1


async def test_republication_warning_waits_and_confirmation_cancels_only_its_tenant(tenants):
    _, alice, bob = tenants
    product, _, service, sale = await setup_sale(alice)
    await service.process(sale.id)
    listing_id = (await alice.listings(product))[0]["id"]
    assert await alice.claim_republication(listing_id, sale.id)
    await alice.republication_result(listing_id, sale.id, "uncertain")
    assert not await alice.republication_notify_uncertain(listing_id, sale.id)
    checkpoint = await alice.republication_checkpoint(listing_id)
    checkpoint["attempted_at"] = "2000-01-01T00:00:00+00:00"
    await alice.setting(f"republication:{listing_id}", json.dumps(checkpoint))
    assert await alice.republication_notify_uncertain(listing_id, sale.id)
    event = f"order:{sale.id}:republication"
    rows = await alice.all("SELECT * FROM outbox WHERE event_key=?", (event,))
    assert len(rows) == 1
    await bob.notify(event, "Other tenant warning")
    await alice.republication_result(listing_id, sale.id, "confirmed")
    assert not await alice.prepare_notification(rows[0])
    assert not await alice.republication_notify_uncertain(listing_id, sale.id)
    assert await alice.all("SELECT id FROM outbox WHERE event_key=?", (event,)) == []
    assert len(await bob.all("SELECT id FROM outbox WHERE event_key=?", (event,))) == 1


async def test_multipart_bonus_rate_limit_preserves_receipt_reserve_and_tenant_scope(tenants):
    from unittest.mock import AsyncMock

    from PlayerokAPI.exceptions import RateLimitError

    from shopbot.bonuses import DEFAULT_BONUS_TEMPLATE

    _, alice, bob = tenants
    product, market, service, _ = await setup_sale(alice)
    details = await alice.bonus_details(product)
    await alice.bonus_configure(
        product,
        {
            "enabled": True,
            "trigger": "purchase",
            "kind": "unique",
            "template": "😀" * 490 + "\n" + DEFAULT_BONUS_TEMPLATE,
            "payload": "",
        },
        details["revision"],
        alice.admins[0],
    )
    await alice.bonus_import(product, ["gift:private", "next:private"], alice.admins[0])
    sale = await market.create_sale("demo:rockstar")
    await alice.observe(sale)
    await service.process(sale.id)
    market.send_delivery = AsyncMock(
        side_effect=["gift-first", RateLimitError(429, "https://playerok.com/graphql"), "gift-last"]
    )
    market.delivery_message_ids = AsyncMock(return_value=[])
    await service.bonus_tick()
    original = await alice.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (sale.id,))
    plan = json.loads(original["checkpoint"])
    assert original["state"] == "reserved"
    assert plan["parts"][0]["message_id"] == "gift-first"
    assert await alice.bonus_pending() == []
    assert await bob.one("SELECT id FROM bonus_deliveries WHERE order_id=?", (sale.id,)) is None
    assert await bob.all("SELECT id FROM finance_sale_costs WHERE deal_id=?", (sale.id,)) == []
    await bob.bonus_rate_limited(sale.id)
    plan["retry_at"] = "2000-01-01T00:00:00+00:00"
    with alice.backend.db.operation():
        alice.backend.db.execute(
            "UPDATE bonus_deliveries SET checkpoint=? WHERE order_id=?", (json.dumps(plan), sale.id)
        )
    await alice.recover()
    await ShopService(alice, market).bonus_tick()
    final = await alice.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (sale.id,))
    assert final["state"] == "sent" and final["stock_id"] == original["stock_id"]
    assert market.send_delivery.await_count == 3
    assert (await alice.bonus_details(product))["available"] == 1
    assert (
        len(
            await alice.all(
                "SELECT id FROM finance_sale_costs WHERE deal_id=? AND stock_kind='bonus'",
                (sale.id,),
            )
        )
        == 1
    )


async def test_multipart_delivery_receipts_and_cost_are_persisted_for_only_the_owner(tenants):
    from unittest.mock import AsyncMock

    _, alice, bob = tenants
    product, market, service, sale = await setup_sale(alice)
    await alice.change_product(product, "template", "x" * 700 + "\n{payload}\n" + "y" * 480)
    market.send_delivery = AsyncMock(side_effect=["first-part-receipt", "last-part-receipt"])
    market.delivery_message_ids = AsyncMock(return_value=[])
    await service.process(sale.id)
    await service.process(sale.id)
    plan = await alice.delivery_part_plan(sale.id)
    assert [part["message_id"] for part in plan["parts"]] == [
        "first-part-receipt",
        "last-part-receipt",
    ]
    assert market.send_delivery.await_count == 2
    assert (await alice.order(sale.id))["state"] == "delivered"
    assert (
        len(await alice.all("SELECT id FROM finance_sale_costs WHERE deal_id=?", (sale.id,))) == 1
    )
    assert await bob.delivery_part_plan(sale.id) is None
    assert not await bob.claim_delivery_part(sale.id, 0, [])


async def test_product_premium_republication_without_bump_budget_and_shop_isolation(tenants):
    _, alice, bob = tenants
    product, market, service, sale = await setup_sale(alice)
    bob_product = await bob.create_product("Free keys", "account")
    current = await alice.catalog_product(product)
    assert current["republication_mode"] == "free"
    await alice.catalog_save(
        product,
        {
            "republication_mode": "premium",
        },
        current["revision"],
        alice.admins[0],
    )
    await alice.setting("daily_bump_budget", "0")
    await service.process(sale.id)
    await alice.setting(f"mock:lot:{sale.item_id}", "SOLD")
    await service.tick()
    await service.tick()
    assert (await market.resolve_lot(sale.item_id)).status == "APPROVED"
    assert (await alice.management_budget())["spent"] == 0
    assert (await alice.all("SELECT purpose FROM promotions")) == [{"purpose": "republication"}]
    assert len(await alice.all("SELECT * FROM promotions")) == 1
    assert (await bob.catalog_product(bob_product))["republication_mode"] == "free"
    assert (await bob.management_budget())["spent"] == 0


async def test_order_name_snapshots_are_scoped_to_the_shop(tenants):
    _, first, second = tenants
    deal_id = str(uuid4())
    for store, name in ((first, "Товар первого магазина"), (second, "Товар второго магазина")):
        await store.observe(
            Sale(deal_id, "item", "chat", "Buyer", 100, "PAID", utcnow(), True, item_name=name)
        )
        await store.state(deal_id, "delivered", "Товар передан покупателю")
        assert await store.order_name(deal_id) == name
        rows = await store.all(
            "SELECT text FROM outbox WHERE event_key=?", (f"order:{deal_id}:delivered",)
        )
        assert rows and all(f"Сделка: {name}\n" in row["text"] for row in rows)
    assert await first.order_name(deal_id) == "Товар первого магазина"


async def test_historical_import_is_tenant_scoped_and_does_not_reserve_stock(tenants):
    _, alice, bob = tenants
    shared_id = str(uuid4())
    for store in (alice, bob):
        product, _, _, original = await setup_sale(store)
        history = replace(
            original, id=shared_id, status="CONFIRMED", created_at="2026-10-15T12:00:00Z"
        )
        assert await store.import_sales_history([history]) == [shared_id]
        assert await store.import_sales_history([history]) == [
            shared_id
        ]  # Awaiting wallet evidence.
        row = await store.order(shared_id)
        assert row["history_imported"] == 1
        assert row["product_id"] == product
        assert row["stock_id"] is row["delivery_cipher"] is None
        assert await store.stock_count(product) == 2
        assert (await store.finance_snapshot_sale_cost(shared_id))["cost_cents"] is None
    assert (await alice.order(shared_id))["product_id"] != (await bob.order(shared_id))[
        "product_id"
    ]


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


async def test_finance_dashboard_costs_are_tenant_scoped(tenants):
    _, alice, bob = tenants
    for store, amount in ((alice, 101), (bob, 999)):
        await store.finance_add_expense(amount, "other", "Expense", "cash", str(uuid4()))
    assert (await alice.finance_dashboard(7))["expenses_cents"] == 101
    assert (await bob.finance_dashboard(7))["expenses_cents"] == 999


async def test_profit_and_current_wallet_versions_are_tenant_scoped(tenants):
    _, alice, bob = tenants
    orders = []
    for store, expense in ((alice, 100), (bob, 500)):
        product, _, service, order = await setup_sale(store)
        await store.finance_set_product_cost(product, "main", "fixed", 2000, 0)
        await service.process(order.id)
        tx = {
            "id": "shared-profit-transaction",
            "operation": "SELL",
            "direction": "IN",
            "status": "CONFIRMED",
            "value_cents": 7200,
            "fee_cents": 1800,
            "created_at": utcnow(),
            "completed_at": utcnow(),
        }
        await store.finance_wallet_ingest_page([tx], "", None)
        await store.finance_wallet_match(order.id, tx["id"])
        await store.finance_add_expense(expense, "other", "Expense", "cash", str(uuid4()))
        orders.append(order)
    assert (await alice.finance_dashboard(7))["profit_cents"] == 5100
    assert (await bob.finance_dashboard(7))["profit_cents"] == 4700
    await alice.finance_wallet_refresh_transaction({**tx, "status": "ROLLED_BACK"})
    assert (await alice.finance_dashboard(7))["profit_cents"] == -2100
    assert (await bob.finance_dashboard(7))["profit_cents"] == 4700
    refund = {
        **tx,
        "id": "owner-refund",
        "operation": "REFUND",
        "direction": "OUT",
        "value_cents": 100,
        "fee_cents": 0,
    }
    await alice.finance_wallet_ingest_page([refund], "", None)
    with pytest.raises(ValueError):
        await alice.finance_match_wallet_cost("refund", orders[1].id, refund["id"], True)


async def test_profit_upgrade_backfills_heads_under_force_rls(database, tenants):
    _, alice, _ = tenants
    tx = {
        "id": "upgrade-profit-tx",
        "operation": "SELL",
        "direction": "IN",
        "status": "CONFIRMED",
        "value_cents": 7200,
        "fee_cents": 1800,
        "created_at": utcnow(),
        "completed_at": utcnow(),
    }
    await alice.finance_wallet_ingest_page([tx], "", None)
    await alice.all(
        "DELETE FROM finance_wallet_heads WHERE transaction_id=? RETURNING id", (tx["id"],)
    )
    migration = (Path(__file__).parents[1] / "shopbot/migrations/019_finance_profit.sql").read_text(
        encoding="utf-8"
    )
    backfill = (
        migration.split("-- Existing evidence")[1]
        .split("\n", 1)[1]
        .split("CREATE TABLE finance_refund_matches")[0]
    )
    with database.pool.connection() as conn, conn.transaction():
        conn.execute(backfill, prepare=False)
    assert (await alice.finance_wallet_observations())["entries"][0]["transaction_id"] == tx["id"]


async def test_buyer_message_checkpoints_and_queues_are_tenant_scoped(tenants):
    _, alice, bob = tenants
    at = "2026-10-16T09:00:00+00:00"
    chat = BuyerChat("same-chat", "buyer", "Buyer", "same-message", at)
    message = BuyerMessage("same-message", chat.id, "Buyer", "Hello", at)
    await alice.record_buyer_messages(chat, [message], at)
    await alice.record_buyer_messages(chat, [message], at)
    assert len(await alice.all("SELECT * FROM outbox")) == 1
    assert await bob.buyer_message_checkpoint(chat.id) is None
    assert await bob.all("SELECT * FROM outbox") == []
    await bob.record_buyer_messages(chat, [message], at)
    assert {row["admin_id"] for row in await bob.all("SELECT * FROM outbox")} == {bob.admins[0]}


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


async def test_postgres_burst_of_24_simulated_buyers_preserves_stock_and_receipts(
    tenants, monkeypatch
):
    _, store, _ = tenants
    product, market, service, first = await setup_sale(store)
    await store.add_stock(
        product,
        [f"pg-burst-login-{index}:pg-secret-{index}" for index in range(22)],
        store.admins[0],
    )
    sales = [first]
    for _ in range(23):
        sale = await market.create_sale(first.item_id)
        await store.observe(sale)
        sales.append(sale)

    original_send = market.send_delivery
    attempts = {}
    active = peak = 0

    async def delivery_ids(sale, text):
        saved = await market.store.setting(f"mock:message:{sale.id}")
        if saved and market.store.vault.decrypt(saved) == text:
            return [f"message-{sale.id}"]
        return []

    async def delayed_send(sale, text):
        nonlocal active, peak
        attempts[sale.id] = attempts.get(sale.id, 0) + 1
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.002)
            return await original_send(sale, text)
        finally:
            active -= 1

    monkeypatch.setattr(market, "send_delivery", delayed_send)
    monkeypatch.setattr(market, "delivery_message_ids", delivery_ids)
    await asyncio.wait_for(service.tick(), timeout=30)
    orders = [await store.order(sale.id) for sale in sales]
    assert all(order["state"] == "delivered" for order in orders)
    assert len({order["stock_id"] for order in orders}) == 24
    assert len({order["delivery_message_id"] for order in orders}) == 24
    assert await store.stock_count(product) == 0
    assert len(attempts) == 24
    assert all(count == 1 for count in attempts.values())
    assert 1 < peak <= 4
    await service.tick()
    assert sum(attempts.values()) == 24


async def test_postgres_monitor_alerts_are_scoped_to_correct_shop(tenants):
    _, alice, bob = tenants
    _, _, _, sale = await setup_sale(alice)
    at = (datetime.now(UTC) + timedelta(minutes=20)).isoformat()
    a = await alice.monitor_check(at=at)
    b = await bob.monitor_check(at=at)
    assert a["pending_paid_count"] == 1
    assert b["pending_paid_count"] == 0
    assert "pending" in a["active_alerts"]
    assert "pending" not in b["active_alerts"]
    assert await alice.one("SELECT id FROM outbox WHERE event_key='monitor:pending:1'")
    assert await bob.one("SELECT id FROM outbox WHERE event_key='monitor:pending:1'") is None
    assert (await alice.order(sale.id))["market_status"] == "PAID"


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


@pytest.mark.parametrize("interruption", ["pending", "dispute", "pause"])
@pytest.mark.parametrize("remote_sent", [False, True])
async def test_postgres_unknown_checkpoint_survives_state_changes_and_restart(
    database, tenants, monkeypatch, interruption, remote_sent
):
    _, store, _ = tenants
    product, market, service, sale = await setup_sale(store)
    original_send = market.send_delivery
    attempts = 0

    async def lost_response(current, text):
        nonlocal attempts
        attempts += 1
        if remote_sent:
            await original_send(current, text)
        raise TimeoutError

    monkeypatch.setattr(market, "send_delivery", lost_response)
    with pytest.raises(TimeoutError):
        await service.process(sale.id)
    reserved = await store.order(sale.id)
    if interruption == "pause":
        await store.state(sale.id, "paused", "Operator paused an unresolved send")
    else:
        changed = (
            replace(sale, status="PENDING")
            if interruption == "pending"
            else replace(sale, has_problem=True)
        )
        await market._save(changed)
        await service.process(sale.id)
        assert (await store.order(sale.id))["state"] == "held"
        await market._save(sale)

    async def counted_send(current, text):
        nonlocal attempts
        attempts += 1
        return await original_send(current, text)

    monkeypatch.setattr(market, "send_delivery", counted_send)
    reopened = AsyncStore(PostgresStore(database, store.store_id, store.vault, store.admins))
    await reopened.recover()
    await ShopService(reopened, market).process(
        sale.id, manual_retry=interruption != "pause", actor=store.admins[0]
    )
    current = await reopened.order(sale.id)
    assert attempts == (2 if not remote_sent and interruption != "pause" else 1)
    assert current["stock_id"] == reserved["stock_id"]
    assert current["delivery_cipher"] == reserved["delivery_cipher"]
    assert current["delivery_checkpoint"] == reserved["delivery_checkpoint"]
    assert await reopened.stock_count(product) == 1
    if remote_sent or interruption != "pause":
        assert current["state"] == "delivered"
        assert current["delivery_message_id"]
    else:
        assert current["state"] == "uncertain"
        assert current["delivery_message_id"] is None
        assert await store.setting(f"mock:message:{sale.id}") is None


async def test_independent_postgres_processors_do_not_duplicate_simultaneous_deliveries(
    database, tenants, monkeypatch
):
    _, store, _ = tenants
    product, market, first, sale_a = await setup_sale(store)
    sale_b = await market.create_sale(sale_a.item_id)
    await store.observe(sale_b)
    other_store = AsyncStore(PostgresStore(database, store.store_id, store.vault, store.admins))
    second = ShopService(other_store, market)
    entered, release = asyncio.Event(), asyncio.Event()
    attempts = []
    original_send = market.send_delivery

    async def slow_send(sale, text):
        attempts.append(sale.id)
        if sale.id == sale_a.id:
            entered.set()
            await release.wait()
        return await original_send(sale, text)

    monkeypatch.setattr(market, "send_delivery", slow_send)
    sending = asyncio.create_task(first.process(sale_a.id))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        # Another process has no access to the first service's asyncio.Lock.
        # The durable send claim must prevent it from reissuing the same account.
        await asyncio.wait_for(second.process(sale_a.id), timeout=5)
        await asyncio.wait_for(second.process(sale_b.id), timeout=5)
        assert attempts.count(sale_a.id) == 1
        assert attempts.count(sale_b.id) == 1
    finally:
        release.set()
        await sending

    await asyncio.gather(first.process(sale_a.id), second.process(sale_b.id))
    a, b = await store.order(sale_a.id), await other_store.order(sale_b.id)
    assert a["state"] == b["state"] == "delivered"
    assert a["delivery_message_id"] and b["delivery_message_id"]
    assert a["stock_id"] != b["stock_id"]
    assert await store.stock_count(product) == 0
    assert attempts.count(sale_a.id) == attempts.count(sale_b.id) == 1


@pytest.mark.parametrize("state", ["paused", "held", "cancelled"])
@pytest.mark.parametrize("multipart", [False, True])
async def test_postgres_unresolved_checkpoint_blocks_other_chat_orders(
    database, tenants, monkeypatch, state, multipart
):
    _, store, _ = tenants
    product, market, service, first = await setup_sale(store)
    second = replace(await market.create_sale(first.item_id), chat_id=first.chat_id)
    await market._save(second)
    await store.observe(second)
    attempts = []

    async def timeout_before_send(current, text):
        attempts.append(current.id)
        raise TimeoutError

    monkeypatch.setattr(market, "send_delivery", timeout_before_send)
    with pytest.raises(TimeoutError):
        await service.process(first.id)
    reserved = await store.order(first.id)
    await store.state(first.id, state, "Unresolved send changed display state")
    if multipart:
        await store.change_product(product, "template", "x" * 1000 + "\n{payload}")
    other = AsyncStore(PostgresStore(database, store.store_id, store.vault, store.admins))
    await ShopService(other, market).process(second.id)
    assert attempts == [first.id]
    assert (await other.order(first.id))["delivery_checkpoint"] == reserved["delivery_checkpoint"]
    assert (await other.order(second.id))["delivery_message_id"] is None


async def test_postgres_cancellation_after_remote_send_reconciles_without_reissue(
    database, tenants, monkeypatch
):
    _, store, _ = tenants
    product, market, first, sale = await setup_sale(store)
    remote_sent = asyncio.Event()
    original_send = market.send_delivery
    sends = 0

    async def remote_send_without_response(current, text):
        nonlocal sends
        sends += 1
        await original_send(current, text)
        remote_sent.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(market, "send_delivery", remote_send_without_response)
    running = asyncio.create_task(first.process(sale.id))
    try:
        await asyncio.wait_for(remote_sent.wait(), timeout=5)
    finally:
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running

    assert sends == 1
    before = await store.order(sale.id)
    assert before["state"] in {"sending", "uncertain"}
    assert before["stock_id"] is not None
    assert before["delivery_message_id"] is None

    restarted_store = AsyncStore(PostgresStore(database, store.store_id, store.vault, store.admins))
    await restarted_store.recover()
    restarted = ShopService(restarted_store, market)
    await restarted.process(sale.id)
    after = await restarted_store.order(sale.id)
    assert after["state"] == "delivered"
    assert after["stock_id"] == before["stock_id"]
    assert after["delivery_message_id"] == f"message-{sale.id}"
    assert sends == 1
    assert await restarted_store.stock_count(product) == 1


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


async def test_profile_check_syncs_existing_shop_name_and_cached_panel(
    account_platform, monkeypatch
):
    platform, owner = account_platform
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


@pytest.fixture
async def account_platform(database):
    owner = int(uuid4().hex[:12], 16)
    settings = Settings(
        "98765:test-token", (owner,), "", Fernet.generate_key().decode(), database_url=URL
    )
    platform = ShopPlatform(database, settings)
    try:
        yield platform, owner
    finally:
        await platform.close()


async def test_finance_is_tenant_scoped_and_forced_rls(database, tenants):
    _, alice, bob = tenants
    expense = await alice.finance_add_expense(
        501, "services", "One", "cash", str(uuid4()), alice.admins[0]
    )
    assert len(await alice.finance_list_operations()) == 1
    assert await bob.finance_list_operations() == []
    assert (await bob.finance_overview())["expenses_cents"] == 0
    with database.platform() as conn:
        assert conn.execute("SELECT * FROM finance_operations").fetchall() == []
        row = conn.execute(
            "SELECT relrowsecurity,relforcerowsecurity FROM pg_class "
            "WHERE relname='finance_operations'"
        ).fetchone()
        assert row["relrowsecurity"] and row["relforcerowsecurity"]
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        await bob.one(
            "INSERT INTO finance_postings(operation_id,account,debit_cents) "
            "VALUES (?,'operating_expense',?)",
            (expense["id"], 501),
        )


async def test_finance_methods_reject_shop_managers(database, tenants):
    registry, alice, _ = tenants
    actor = alice.admins[0] + 100
    token = await registry.invite(alice.admins[0], alice.store_id)
    await registry.accept_invite(actor, token, "Manager")
    manager = AsyncStore(
        PostgresStore(database, alice.store_id, alice.vault, alice.admins, actor_id=actor)
    )
    with pytest.raises(ValueError, match="владельц"):
        await manager.finance_overview()
    with pytest.raises(ValueError, match="владельц"):
        await manager.finance_add_expense(100, "other", "Hidden", "cash", str(uuid4()), actor)
    with pytest.raises(ValueError, match="владельц"):
        await manager.finance_delete_expense(1, actor)
    with pytest.raises(ValueError, match="владельц"):
        await manager.finance_set_delivery_cost("order", "main", 0, 0, actor)
    assert await alice.finance_list_operations() == []


async def test_finance_postgres_balance_and_immutability(database, tenants):
    _, alice, _ = tenants
    record = await alice.finance_add_expense(
        200, "other", "Audit", "cash", str(uuid4()), alice.admins[0]
    )
    with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
        await alice.one("DELETE FROM finance_operations WHERE id=?", (record["id"],))
    with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
        await alice.one(
            "UPDATE finance_postings SET credit_cents=999 WHERE operation_id=?",
            (record["id"],),
        )
    assert (await alice.finance_overview())["expenses_cents"] == 200


async def test_finance_expense_deletion_is_isolated_immutable_and_idempotent(database, tenants):
    _, alice, bob = tenants
    expense = await alice.finance_add_expense(
        501, "services", "Error", "cash", str(uuid4()), alice.admins[0]
    )
    with pytest.raises(ValueError, match="не найдена"):
        await bob.finance_delete_expense(expense["id"], bob.admins[0])
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        await bob.one(
            "INSERT INTO finance_expense_deletions(operation_id,actor_id,deleted_at) "
            "VALUES (?,?,?) RETURNING id",
            (expense["id"], bob.admins[0], "2026-10-20T00:00:00Z"),
        )
    for _ in range(2):
        assert await alice.finance_delete_expense(expense["id"], alice.admins[0]) == {
            "deleted": True,
            "operation_id": expense["id"],
        }
    assert await alice.finance_list_operations() == []
    assert await alice.finance_operation(expense["id"]) == expense
    assert (await alice.finance_overview())["expenses_cents"] == 0
    assert (await alice.finance_dashboard(7))["expenses_cents"] == 0
    assert len(await alice.all("SELECT * FROM finance_expense_deletions")) == 1
    assert await bob.all("SELECT * FROM finance_expense_deletions") == []
    with database.platform() as conn:
        assert conn.execute("SELECT * FROM finance_expense_deletions").fetchall() == []
        flags = conn.execute(
            "SELECT relrowsecurity,relforcerowsecurity FROM pg_class "
            "WHERE relname='finance_expense_deletions'"
        ).fetchone()
        assert flags["relrowsecurity"] and flags["relforcerowsecurity"]
    with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
        await alice.one("DELETE FROM finance_expense_deletions RETURNING id")


async def test_finance_postgres_overview_is_json_safe_before_and_after_reversal(tenants):
    _, alice, bob = tenants

    async def check(store, expected):
        report = await store.finance_overview()
        assert type(report["expenses_cents"]) is int
        assert json.loads(json.dumps(report))["expenses_cents"] == expected
        assert report["revenue_cents"] is None and report["profit_cents"] is None

    await check(alice, 0)
    expense = await alice.finance_add_expense(
        1255, "other", "JSON-safe overview", "cash", str(uuid4()), alice.admins[0]
    )
    await check(alice, 1255)
    await check(bob, 0)
    await alice.finance_reverse_expense(expense["id"], alice.admins[0])
    await check(alice, 0)


async def test_buyer_confirmation_recognises_held_funds_only_for_its_tenant(database, tenants):
    from shopbot.domain import utcnow
    from tests.test_finance_wallet_sync import wallet_tx

    _, alice, bob = tenants
    product, _, service, order = await setup_sale(alice)
    await alice.finance_set_product_cost(product, "main", "fixed", 2000, 0, alice.admins[0])
    await service.process(order.id)
    pending = {**wallet_tx("held-sale", status="PROCESSING", value=7200), "completed_at": None}
    await alice.finance_wallet_ingest_page([pending], "", None)
    await alice.finance_wallet_match(order.id, pending["id"])
    original = await alice.all("SELECT * FROM finance_wallet_matches")
    assert (await alice.finance_dashboard(7))["profit_cents"] is None
    await alice.finance_wallet_match(
        order.id, pending["id"], deal_status="CONFIRMED", deal_completed_at=utcnow()
    )
    report = await alice.finance_dashboard(7)
    assert report["profit_cents"] == 5200
    assert report["profit"]["pending_receipts_cents"] == 7200
    assert (await alice.finance_wallet_observations())["entries"][0]["status"] == "PROCESSING"
    assert (await bob.finance_dashboard(7))["profit_cents"] is None
    assert await bob.all("SELECT * FROM finance_wallet_matches") == []
    assert await bob.all("SELECT * FROM finance_deal_confirmations") == []
    # Retry after confirmation, including older callers without metadata.
    await alice.finance_wallet_match(
        order.id, pending["id"], deal_status="CONFIRMED", deal_completed_at=utcnow()
    )
    await alice.finance_wallet_match(order.id, pending["id"])
    assert await alice.all("SELECT * FROM finance_wallet_matches") == original
    assert len(await alice.all("SELECT * FROM finance_deal_confirmations")) == 1
    assert await alice.finance_wallet_pending_count() == 0
    assert (await alice.finance_dashboard(7))["profit_cents"] == 5200
    with database.platform() as conn:
        assert conn.execute("SELECT * FROM finance_deal_confirmations").fetchall() == []
        flags = conn.execute(
            "SELECT relrowsecurity,relforcerowsecurity FROM pg_class "
            "WHERE relname='finance_deal_confirmations'"
        ).fetchone()
        assert flags["relrowsecurity"] and flags["relforcerowsecurity"]
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        await bob.one(
            "INSERT INTO finance_deal_confirmations(transaction_id,confirmed_at,observed_at) "
            "VALUES (?,?,?) RETURNING id",
            (pending["id"], utcnow(), utcnow()),
        )
    for sql in (
        "UPDATE finance_wallet_matches SET deal_status='CONFIRMED' RETURNING id",
        "UPDATE finance_deal_confirmations SET confirmed_at='changed' RETURNING id",
        "DELETE FROM finance_deal_confirmations RETURNING id",
    ):
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            await alice.one(sql)


async def test_linked_pending_receipts_remain_in_tenant_reconciliation_queue(tenants):
    from tests.test_finance_wallet_sync import wallet_tx

    _, alice, bob = tenants
    _, _, service, order = await setup_sale(alice)
    await service.process(order.id)
    pending = wallet_tx("linked-pending", status="PENDING")
    await alice.finance_wallet_ingest_page([pending], "", None)
    await alice.finance_wallet_match(order.id, pending["id"])
    assert await alice.finance_wallet_pending_count() == 1
    assert await alice.finance_wallet_next_match_candidate() == order.id
    assert await bob.finance_wallet_pending_count() == 0
    assert await bob.finance_wallet_next_match_candidate() is None
    await alice.finance_wallet_refresh_transaction({**pending, "status": "CONFIRMED"})
    # Wallet completion alone does not supply the buyer's completion date.
    assert await alice.finance_wallet_pending_count() == 1
    await alice.finance_wallet_match(
        order.id,
        pending["id"],
        deal_status="CONFIRMED",
        deal_completed_at=pending["completed_at"],
    )
    assert await alice.finance_wallet_pending_count() == 0
    assert await alice.finance_wallet_next_match_candidate() is None


async def test_old_wallet_receipt_gets_buyer_date_despite_stale_local_status(tenants):
    from unittest.mock import AsyncMock

    from tests.test_finance_wallet_sync import wallet_tx

    _, alice, bob = tenants
    _, market, service, order = await setup_sale(alice)
    await service.process(order.id)
    tx = {**wallet_tx("old-released", value=7200), "completed_at": "2026-10-20T22:25:15.289Z"}
    await alice.finance_wallet_ingest_page([tx], "", None)
    await alice.finance_wallet_match(order.id, tx["id"])
    assert await alice.finance_wallet_pending_count() == 1
    original = await alice.all("SELECT * FROM finance_wallet_matches")
    market.finance_transaction = AsyncMock(return_value=tx)
    market.finance_verified_deal_transaction = AsyncMock(
        return_value={
            "deal_id": order.id,
            "item_id": order.item_id,
            "transaction_id": tx["id"],
            "deal_status": "CONFIRMED",
            "deal_completed_at": "2026-10-18T22:25:03.500Z",
        }
    )
    assert await service.finance_reconcile_pending() == {
        "checked": 1,
        "matched": 1,
        "failed": 0,
        "remaining": 0,
    }
    assert await alice.all("SELECT * FROM finance_wallet_matches") == original
    report = await alice.finance_profit_period(
        "2026-10-18", "2026-10-22", {}, timezone_name="Europe/Moscow"
    )
    assert report["daily"]["2026-10-19"]["profit_cents"] == 7200
    assert report["daily"]["2026-10-20"]["profit_cents"] == 0
    assert report["daily"]["2026-10-21"]["profit_cents"] == 0
    assert await bob.finance_wallet_pending_count() == 0
    assert await bob.all("SELECT * FROM finance_deal_confirmations") == []
    # The same hour-bucket aggregation must work with PostgreSQL's numeric SUMs.
    await alice.finance_add_expense(101, "other", "", "cash", str(uuid4()))
    assert (await alice.finance_dashboard(7, timezone_name="Europe/Moscow"))[
        "expenses_cents"
    ] == 101


async def test_product_price_fills_only_its_tenants_unknown_delivery_costs(tenants):
    _, alice, bob = tenants
    orders = []
    for store in (alice, bob):
        product, _, service, order = await setup_sale(store)
        await store.finance_set_product_cost(product, "main", "batch", None, 0, store.admins[0])
        await service.process(order.id)
        orders.append((product, order))
    product, order = orders[0]
    result = await alice.finance_set_product_cost(
        product, "main", "combined", 2000, 1, alice.admins[0], apply_to_unpriced=True
    )
    assert result["updated_deliveries"] == 1
    assert (await alice.finance_delivery_costs())["entries"][0]["cost_cents"] == 2000
    assert (await alice.finance_snapshot_sale_cost(order.id))["cost_cents"] is None
    assert (await bob.finance_delivery_costs())["entries"][0]["cost_cents"] is None
    assert await bob.all("SELECT * FROM finance_sale_cost_inputs") == []


async def test_past_delivery_cost_input_is_tenant_isolated(database, tenants):
    _, alice, bob = tenants
    product, _, service, order = await setup_sale(alice)
    await alice.finance_set_product_cost(product, "main", "batch", None, 0, alice.admins[0])
    await service.process(order.id)
    snapshot = await alice.finance_snapshot_sale_cost(order.id)
    assert snapshot["cost_cents"] is None
    with pytest.raises(ValueError, match="не найдена"):
        await bob.finance_set_delivery_cost(order.id, "main", 2000, 0, bob.admins[0])
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        await bob.one(
            "INSERT INTO finance_sale_cost_inputs "
            "(sale_cost_id,cost_cents,revision,actor_id,recorded_at) "
            "VALUES (?,?,?,?,?) RETURNING id",
            (snapshot["id"], 2000, 1, bob.admins[0], "2026-10-20T00:00:00Z"),
        )
    result = await alice.finance_set_delivery_cost(order.id, "main", 2000, 0, alice.admins[0])
    assert result["revision"] == 1
    assert (await alice.finance_dashboard(7))["unpriced_count"] == 0
    assert (await alice.finance_delivery_costs())["by_source"]["owner_confirmed"] == {
        "count": 1,
        "cents": 2000,
    }
    assert await alice.finance_snapshot_sale_cost(order.id) == snapshot
    assert await bob.all("SELECT * FROM finance_sale_cost_inputs") == []
    with database.platform() as conn:
        assert conn.execute("SELECT * FROM finance_sale_cost_inputs").fetchall() == []
        flags = conn.execute(
            "SELECT relrowsecurity,relforcerowsecurity FROM pg_class "
            "WHERE relname='finance_sale_cost_inputs'"
        ).fetchone()
        assert flags["relrowsecurity"] and flags["relforcerowsecurity"]


async def test_finance_cost_rls_and_exact_procurement_ledger(database, tenants):
    _, alice, bob = tenants
    product = await alice.create_product("Stock", "account")
    await alice.add_stock(product, ["a:p", "b:p"], alice.admins[0])
    ids = [
        row["id"]
        for row in await alice.all(
            "SELECT id FROM stock WHERE product_id=? ORDER BY id", (product,)
        )
    ]
    await alice.finance_set_product_cost(product, "main", "combined", 42, 0, alice.admins[0])
    batch = await alice.finance_create_batch(
        product, "main", "PG batch", 2, 101, "2026-10-19", actor=alice.admins[0]
    )
    await alice.finance_assign_batch(batch["id"], ids, alice.admins[0])
    actual = [await alice.finance_unit_cost("main", uid) for uid in ids]
    assert [value["cost_cents"] for value in actual] == [51, 50]
    with database.platform() as conn:
        assert conn.execute("SELECT * FROM finance_batches").fetchall() == []
        assert conn.execute("SELECT * FROM finance_unit_costs").fetchall() == []
    with pytest.raises(ValueError, match="Товар"):
        await bob.finance_batches(product)
    assert await bob.all("SELECT * FROM finance_batches") == []


async def test_postgres_delivery_cost_audit_is_tenant_isolated_and_json_safe(tenants):
    _, alice, bob = tenants
    product, _, service, sale = await setup_sale(alice)
    await alice.finance_set_product_cost(product, "main", "fixed", 325, 0, alice.admins[0])
    await service.process(sale.id)

    report = await alice.finance_delivery_costs()
    assert report["total"] == 1
    assert report["by_source"]["fixed"] == {"count": 1, "cents": 325}
    assert type(report["by_source"]["fixed"]["cents"]) is int
    assert type(report["total"]) is int
    assert report["entries"][0]["deal_id"] == sale.id
    assert (await bob.finance_delivery_costs())["total"] == 0


async def test_postgres_promotion_audit_is_tenant_isolated(tenants):
    _, alice, bob = tenants
    product, _, _, _ = await setup_sale(alice)
    listing_id = (await alice.listings(product))[0]["id"]
    await alice.set_bump_cost(listing_id, 350, alice.admins[0])
    await alice.setting("daily_bump_budget", "350")
    attempt = await alice.claim_promotion(listing_id, 350)
    assert (await alice.finance_promotion_audit())["by_state"]["reserved"] == {
        "count": 1,
        "tariff_cents": 350,
    }
    await alice.promotion_result(attempt, "succeeded")
    report = await alice.finance_promotion_audit()
    assert report["by_state"]["succeeded"] == {"count": 1, "tariff_cents": 350}
    assert type(report["by_state"]["succeeded"]["tariff_cents"]) is int
    assert report["payment_verified"] is False
    assert (await bob.finance_promotion_audit())["entries"] == []


async def test_profit_deducts_seller_fee_cost_premium_and_top_only_for_its_tenant(tenants):
    from tests.test_finance_profit import transaction

    _, alice, bob = tenants
    for store, cost, premium, top, expected in (
        (alice, 2000, 1000, 500, 3700),
        (bob, 1000, 300, 100, 5800),
    ):
        product, _, service, order = await setup_sale(store)
        await store.finance_set_product_cost(product, "main", "fixed", cost, 0)
        await service.process(order.id)
        events = [
            transaction("sale", value=7200, fee=1800),
            transaction("premium", value=premium, fee=0, operation="ITEM_PREMIUM_PRIORITY"),
            transaction("top", value=top, fee=0, operation="ITEM_CUSTOM_PRIORITY"),
        ]
        from datetime import datetime, timedelta

        before_sale = (
            datetime.fromisoformat(events[0]["created_at"]) - timedelta(minutes=1)
        ).isoformat()
        for event in events:
            event["item_id"] = order.item_id
            if event["direction"] == "OUT":
                event["created_at"] = event["completed_at"] = before_sale
        await store.finance_wallet_ingest_page(events, "", None)
        await store.finance_wallet_match(order.id, "sale")
        await store.finance_wallet_ingest_page(events, "", None)
        report = await store.finance_dashboard(7)
        assert report["profit_cents"] == expected
        assert report["profit"]["commission_cents"] == 1800
        assert report["profit"]["sale_cost_cents"] == cost
        assert report["profit"]["promotion_cents"] == premium + top
        assert report["profit"]["products"][0]["promotion_cents"] == premium + top
        assert report["profit"]["products"][0]["known_profit_cents"] == expected
        assert await store.all("SELECT * FROM finance_promotion_matches") == []
    assert (await alice.finance_dashboard(7))["profit_cents"] == 3700
    assert (await bob.finance_dashboard(7))["profit_cents"] == 5800


async def test_wallet_inbox_isolation_checkpoint_and_replay_on_postgres(tenants):
    _, alice, bob = tenants
    record = {
        "id": "shared-wallet-transaction",
        "operation": "SELL",
        "direction": "IN",
        "status": "CONFIRMED",
        "value_cents": 101,
        "fee_cents": None,
        "created_at": "2026-10-20T00:00:00Z",
        "completed_at": None,
    }
    first = await alice.finance_wallet_ingest_page([record], "", "next-cursor")
    assert first["new_observations"] == 1
    assert (await alice.finance_wallet_state())["checkpoint"] == "next-cursor"
    assert (await bob.finance_wallet_observations())["entries"] == []
    # Same externally scoped transaction ID cannot reveal or overwrite another tenant.
    other = await bob.finance_wallet_ingest_page([record], "", None)
    assert other["new_observations"] == 1
    assert (await bob.finance_wallet_observations())["total"] == 1
    replay = await alice.finance_wallet_ingest_page([record], "next-cursor", None)
    assert replay["new_observations"] == 0
    assert (await alice.finance_wallet_observations())["total"] == 1
    assert (await alice.finance_overview())["profit_cents"] is None


async def test_postgres_wallet_report_is_tenant_scoped_and_distinguishes_reversals(tenants):
    _, alice, bob = tenants
    sale = {
        "id": "wallet-sale",
        "operation": "SELL",
        "direction": "IN",
        "status": "CONFIRMED",
        "value_cents": 4050,
        "fee_cents": None,
        "created_at": "2026-10-20T00:00:00Z",
        "completed_at": "2026-10-20T00:00:20Z",
    }
    await alice.finance_wallet_ingest_page([sale], "", None)
    a = await alice.finance_wallet_report()
    b = await bob.finance_wallet_report()
    assert a["observed_count"] == 1
    assert a["matched_count"] == 0
    assert a["confirmed_matched_wallet_value_cents"] == 0
    assert b["observed_count"] == 0
    await alice.finance_wallet_ingest_page([{**sale, "status": "ROLLED_BACK"}], "", None)
    assert (await alice.finance_wallet_report())["rolled_back_count"] == 1
    assert (await bob.finance_wallet_report())["rolled_back_count"] == 0
    assert (await alice.finance_overview())["profit_cents"] is None


async def test_extra_delivery_costs_are_idempotent_and_tenant_isolated(tenants):
    _, alice, bob = tenants
    product, _, service, order = await setup_sale(alice)
    await alice.finance_set_product_cost(product, "main", "fixed", 400, 0, alice.admins[0])
    await service.process(order.id)
    key = str(uuid4())
    args = (order.id, "replacement", 3, 400, "Three replacements", key, alice.admins[0])
    first, replay = await asyncio.gather(
        alice.finance_add_extra_delivery(*args), alice.finance_add_extra_delivery(*args)
    )
    assert first == replay
    assert first["total_cost_cents"] == 1600
    entry = first["entries"][0]
    with pytest.raises(ValueError, match="не найдена"):
        await bob.finance_return_extra_delivery(order.id, entry["id"], 1, 1, bob.admins[0])
    with pytest.raises(ValueError, match="не найдена"):
        await bob.finance_order_deliveries(order.id)
    result = await alice.finance_return_extra_delivery(order.id, entry["id"], 2, 1, alice.admins[0])
    assert result["total_cost_cents"] == 800
    result = await alice.finance_return_base_delivery(order.id, "main", True, 0, alice.admins[0])
    assert result["total_cost_cents"] == 400
    report = await alice.finance_dashboard(7)
    assert report["cost_cents"] == 400
    from tests.test_finance_profit import transaction

    receipt = transaction("replacement-sale")
    await alice.finance_wallet_ingest_page([receipt], "", None)
    await alice.finance_wallet_match(order.id, receipt["id"])
    report = await alice.finance_dashboard(7)
    assert report["profit_cents"] == 6800
    assert type(report["profit"]["replacement_cost_cents"]) is int
    assert report["profit"]["replacement_cost_cents"] == 400
    assert report["profit"]["products"][0]["replacement_cost_cents"] == 400
    assert sum(day["replacement_cost_cents"] for day in report["daily"]) == 400
    json.dumps(report, allow_nan=False)
    assert (await bob.finance_dashboard(7))["profit"]["replacement_cost_cents"] == 0
