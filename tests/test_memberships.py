import asyncio
import hashlib
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from aiogram import Bot
from aiogram.methods import SendMessage
from aiogram.types import ReplyKeyboardMarkup, Update
from cryptography.fernet import Fernet

from shopbot.config import Settings
from shopbot.delivery import parse_schema_form
from shopbot.domain import BuyerChat, BuyerMessage, Sale, utcnow
from shopbot.telegram import create_dispatcher, flush_notifications
from shopbot.telegram.platform import ControlPlatform
from tests.test_postgres import URL
from tests.test_postgres import database as database
from tests.test_telegram import FakeTelegram

pytestmark = pytest.mark.skipif(not URL, reason="Set TEST_DATABASE_URL to disposable PostgreSQL")


def test_full_access_migration_upgrades_existing_members_and_new_defaults(database):
    with database.platform() as conn:
        # A temporary table shadows the real one; no other test tenants are changed.
        conn.execute(
            "CREATE TEMP TABLE shop_members (id integer,role text DEFAULT 'editor' "
            "CONSTRAINT shop_members_role_check CHECK(role='editor')) ON COMMIT DROP"
        )
        conn.execute("INSERT INTO pg_temp.shop_members(id) VALUES (1)")
        script = Path("shopbot/migrations/009_full_shop_access.sql").read_text(encoding="utf-8")
        conn.execute(script, prepare=False)
        conn.execute("INSERT INTO pg_temp.shop_members(id) VALUES (2)")
        assert [
            row["role"] for row in conn.execute("SELECT role FROM pg_temp.shop_members ORDER BY id")
        ] == ["manager", "manager"]


@pytest.fixture
async def team(database):
    owner = int(uuid4().hex[:12], 16)
    settings = Settings(
        "98765:test-token",
        (owner,),
        "",
        Fernet.generate_key().decode(),
        database_url=URL,
        registration_open=False,
    )
    platform = ControlPlatform(database, settings)
    registry = platform.registry
    shop = await registry.create(owner, "Shared shop", "live", str(uuid4()), {"token": "fake"})
    other = await registry.create(owner, "Private shop", "live", str(uuid4()), {"token": "fake"})
    service = await platform.service_for(owner, shop)
    product = await service.store.create_product("Account", "account", owner)
    private = await platform.service_for(owner, other)
    private_product = await private.store.create_product("Private account", "account", owner)
    yield platform, owner, owner + 1, shop, other, service, product, private_product
    await platform.close()


async def join(team, actor=None):
    platform, owner, manager, shop, *_ = team
    token = await platform.registry.invite(owner, shop)
    await platform.registry.accept_invite(actor or manager, token, "Test Manager")
    return await platform.service_for(actor or manager, shop)


async def test_changing_product_republication_requires_promotions_permission(team):
    platform, owner, manager, shop, _, service, product, _ = team
    shared = await join(team)
    await platform.registry.update_member_permissions(owner, shop, manager, ["catalog"])
    current = await shared.store.catalog_product(product)
    # An editor's full product form may include an unchanged publication policy.
    await shared.store.catalog_save(
        product,
        {
            "name": "Renamed account",
            "republication_mode": "free",
            "republication_max_cost": 0,
        },
        current["revision"],
        manager,
    )
    current = await shared.store.catalog_product(product)
    with pytest.raises(ValueError, match="прав"):
        await shared.store.catalog_save(
            product,
            {
                "republication_mode": "premium",
                "republication_max_cost": 2500,
            },
            current["revision"],
            manager,
        )
    assert (await service.store.catalog_product(product))["republication_mode"] == "free"
    await platform.registry.update_member_permissions(
        owner, shop, manager, ["catalog", "promotions"]
    )
    await shared.store.catalog_save(
        product,
        {
            "republication_mode": "premium",
            "republication_max_cost": 2500,
        },
        current["revision"],
        manager,
    )
    assert (await service.store.catalog_product(product))["republication_mode"] == "premium"
    await platform.registry.update_member_permissions(owner, shop, manager, ["catalog"])
    current = await shared.store.catalog_product(product)
    with pytest.raises(ValueError, match="прав"):
        await shared.store.catalog_save(
            product, {"republication_max_cost": 5000}, current["revision"], manager
        )


@pytest.fixture
async def team_console(team):
    platform, owner, *_ = team
    session = FakeTelegram()
    bot = Bot(platform.settings.telegram_token, session=session)
    dispatcher = create_dispatcher(bot, platform, platform.settings)
    counter = 0

    async def update(text=None, callback=None, actor=owner):
        nonlocal counter
        counter += 1
        user = {"id": actor, "is_bot": False, "first_name": "Test Manager"}
        message = {
            "message_id": counter,
            "date": datetime.now(UTC),
            "chat": {"id": actor, "type": "private"},
            "from": user,
            "text": text or "Panel",
        }
        payload = {"message": message}
        if callback:
            payload = {
                "callback_query": {
                    "id": str(counter),
                    "from": user,
                    "chat_instance": "test",
                    "data": callback,
                    "message": message,
                }
            }
        await dispatcher.feed_update(bot, Update.model_validate({"update_id": counter, **payload}))

    yield session, update
    await dispatcher.storage.close()
    await dispatcher.fsm.events_isolation.close()
    await session.close()


async def test_invite_is_hashed_single_use_and_preserves_owner_selection(team, database):
    platform, owner, manager, shop, other, *_ = team
    token = await platform.registry.invite(owner, shop)
    with database.platform() as conn:
        row = conn.execute(
            "SELECT * FROM shop_invites WHERE token_hash=%s",
            (hashlib.sha256(token.encode()).hexdigest(),),
        ).fetchone()
    assert token not in repr(row)
    assert 86300 < (row["expires_at"] - row["created_at"]).total_seconds() < 86500
    with pytest.raises(ValueError, match="владелец"):
        await platform.registry.accept_invite(owner, token, "Owner")
    await platform.registry.accept_invite(manager, token, "Manager\nName")
    with pytest.raises(ValueError):
        await platform.registry.accept_invite(manager + 1, token, "Other")
    shops = await platform.registry.shops(manager)
    assert [(s["id"], s["role"]) for s in shops] == [(shop, "manager")]
    assert (await platform.registry.selected(owner))["id"] == other
    assert (await platform.registry.selected(manager))["id"] == shop
    assert (await platform.registry.members(owner, shop))[0]["display_name"] == "Manager Name"
    accessible = await platform.registry.accessible(manager, shop)
    assert "credentials_cipher" not in accessible
    with pytest.raises(ValueError):
        await platform.registry.owned(manager, shop)


async def test_concurrent_accept_has_one_winner(team):
    platform, owner, manager, shop, *_ = team
    token = await platform.registry.invite(owner, shop)
    results = await asyncio.gather(
        *(
            platform.registry.accept_invite(actor, token, "Manager")
            for actor in (manager, manager + 1)
        ),
        return_exceptions=True,
    )
    assert sum(isinstance(result, dict) for result in results) == 1
    assert len(await platform.registry.members(owner, shop)) == 1


@pytest.mark.parametrize("invalid", ["expired", "revoked", "disabled", "deleted"])
async def test_unusable_invites_are_rejected(team, database, invalid):
    platform, owner, manager, shop, *_ = team
    token = await platform.registry.invite(owner, shop)
    if invalid == "expired":
        with database.platform() as conn:
            conn.execute(
                "UPDATE shop_invites SET expires_at=now()-interval '1 second' WHERE store_id=%s",
                (shop,),
            )
    elif invalid == "revoked":
        await platform.registry.revoke_invites(owner, shop)
    elif invalid == "disabled":
        await platform.registry.disable(owner, shop)
    else:
        await platform.registry.delete(owner, shop)
    with pytest.raises(ValueError):
        await platform.registry.accept_invite(manager, token, "Manager")
    assert not await platform.registry.has_access(manager)


async def test_manager_can_edit_cards_and_audit_has_actual_actor(team):
    platform, owner, manager, shop, _, service, product, private_product = team
    shared = await join(team)
    store = shared.store
    await store.change_product(product, "name", "Edited account", owner)
    await store.change_product(product, "instructions", "Contact support", owner)
    await store.change_product(product, "low_stock", 5, owner)
    await store.configure_delivery_schema(product, parse_schema_form("login,password\n|"), owner)
    await store.save_delivery_text(product, "Thank you! {login} / {password}", owner)
    card = await store.product(product)
    assert card["name"] == "Edited account" and card["low_stock"] == 5
    assert (await store.products())[0]["name"] == "Edited account"
    assert await store.stock_count(product) == 0
    with pytest.raises(ValueError):
        await store.change_product(private_product, "name", "Cross tenant")
    audit = await service.store.all("SELECT actor FROM audit WHERE action='product.name'")
    assert audit and {r["actor"] for r in audit} == {manager}
    assert shared.actor_id == manager and shared.owner_id == owner and shared.role == "manager"
    assert len(await platform.registry.shops(manager)) == 1
    assert (await platform.registry.accessible(manager, shop))["role"] == "manager"


async def test_manager_can_manage_stock_settings_and_connection(team):
    platform, owner, manager, shop, other, service, product, *_ = team
    shared = await join(team)
    await service.store.add_stock(product, ["private-login:private-password"], owner)
    program = await service.store.create_product("Download", "link", owner)
    await service.store.change_product(
        program, "link_cipher", service.store.vault.encrypt("https://example.com/private")
    )
    cipher = (await shared.store.product(program))["link_cipher"]
    assert shared.store.vault.decrypt(cipher) == "https://example.com/private"
    assert len(await shared.store.all("SELECT * FROM stock")) == 1
    await shared.store.add_stock(product, ["new:stock"], owner)
    await shared.store.setting("daily_bump_budget", "999")
    assert await service.store.setting("daily_bump_budget") == "999"
    created = await shared.store.create_product("New product", "account", owner)
    await shared.store.archive_product(created, owner)
    assert await shared.store.stock_count(product) == 2
    await shared.store.change_product(program, "link_cipher", None, owner)
    assert not (await service.store.product(program))["link_cipher"]
    platform.client.call = AsyncMock()
    await shared.request("shop.bump", listing_id=1)
    platform.client.call.assert_awaited_once_with(manager, shop, "shop.bump", listing_id=1)
    row = await platform.registry.managed(manager, shop)
    await platform.registry.replace_credentials(
        manager, shop, row["seller_id"], {"token": "replacement"}, name="Updated profile"
    )
    assert (
        platform.registry.credentials(await platform.registry.owned(owner, shop))["token"]
        == "replacement"
    )
    with pytest.raises(ValueError):
        await platform.registry.replace_credentials(
            manager, shop, "different seller", {"token": "fake"}
        )
    with pytest.raises(ValueError):
        await platform.registry.select(manager, other)
    assert (await service.store.product(product))["enabled"]
    await service.store.notify("member-test", "Purchase notification")
    assert {r["admin_id"] for r in await service.store.due_notifications()} == {owner, manager}


async def customer_event(service, kind, event_id):
    now = utcnow()
    if kind == "purchase":
        await service.store.observe(Sale(event_id, "item", "chat", "Buyer", 100, "PAID", now, True))
        return "sale:" + event_id
    chat = BuyerChat("customer-chat", "buyer", "Buyer", event_id, now)
    message = BuyerMessage(event_id, chat.id, "Buyer", "Hello from buyer", now)
    await service.store.record_buyer_messages(chat, [message], now)
    return f"buyer-message:{chat.id}:{event_id}"


@pytest.mark.parametrize("kind", ["purchase", "message"])
async def test_customer_events_reach_current_team_only_without_service_reload_or_history(
    team, kind
):
    platform, owner, manager, _, other, service, *_ = team
    # The service was loaded before either employee joined.
    old_key = await customer_event(service, kind, "before-invite")
    await join(team)
    await customer_event(service, kind, "before-invite")
    assert {
        r["admin_id"]
        for r in await service.store.all(
            "SELECT admin_id FROM outbox WHERE event_key=?", (old_key,)
        )
    } == {owner}
    key = await customer_event(service, kind, "first-team-event")
    await customer_event(service, kind, "first-team-event")
    assert {
        r["admin_id"]
        for r in await service.store.all("SELECT admin_id FROM outbox WHERE event_key=?", (key,))
    } == {owner, manager}
    await join(team, manager + 1)
    latest_key = await customer_event(service, kind, "second-team-event")
    assert {
        r["admin_id"]
        for r in await service.store.all(
            "SELECT admin_id FROM outbox WHERE event_key=?", (latest_key,)
        )
    } == {owner, manager, manager + 1}
    private = await platform.service_for(owner, other)
    private_key = await customer_event(private, kind, "second-team-event")
    assert {
        r["admin_id"]
        for r in await private.store.all(
            "SELECT admin_id FROM outbox WHERE event_key=?", (private_key,)
        )
    } == {owner}
    session = FakeTelegram()
    bot = Bot(platform.settings.telegram_token, session=session)
    try:
        await flush_notifications(bot, service)
        assert {int(call.chat_id) for call in session.calls} == {owner, manager, manager + 1}
        assert all(row["sent"] for row in await service.store.all("SELECT * FROM outbox"))
    finally:
        await bot.session.close()


@pytest.mark.parametrize("rejoin", [False, True])
async def test_revocation_cancels_queued_team_notification_even_after_waiting_for_slot(
    team, monkeypatch, rejoin
):
    platform, owner, manager, shop, _, service, *_ = team
    await join(team)
    await customer_event(service, "message", "queued-before-revoke")
    loaded = asyncio.Event()
    original_due = service.store.due_notifications

    async def due():
        rows = await original_due()
        loaded.set()
        return rows

    monkeypatch.setattr(service.store, "due_notifications", due)
    slots = asyncio.Semaphore(0)
    session = FakeTelegram()
    bot = Bot(platform.settings.telegram_token, session=session)
    sending = asyncio.create_task(flush_notifications(bot, service, slots=slots))
    try:
        await asyncio.wait_for(loaded.wait(), 2)
        await platform.registry.revoke_member(owner, shop, manager)
        assert not await service.store.all("SELECT id FROM outbox WHERE admin_id=?", (manager,))
        if rejoin:
            await join(team)
            await customer_event(service, "message", "queued-before-revoke")
        slots.release()
        await asyncio.wait_for(sending, 2)
        assert [int(call.chat_id) for call in session.calls] == [owner]
    finally:
        sending.cancel()
        await asyncio.gather(sending, return_exceptions=True)
        await bot.session.close()


async def test_pending_notification_rechecks_membership_even_without_queue_cleanup(team):
    platform, owner, manager, shop, _, service, *_ = team
    await join(team)
    await customer_event(service, "message", "stale-permission")
    rows = await service.store.due_notifications()
    employee_row = next(row for row in rows if row["admin_id"] == manager)
    with platform.database.platform() as conn:
        conn.execute("DELETE FROM shop_members WHERE store_id=%s AND user_id=%s", (shop, manager))
    assert not await service.store.prepare_notification(employee_row)
    assert await service.store.all("SELECT id FROM outbox WHERE admin_id=?", (manager,)) == []
    assert await service.store.prepare_notification(
        next(row for row in rows if row["admin_id"] == owner)
    )


async def test_blocked_employee_does_not_prevent_delivery_to_other_team_members(team, monkeypatch):
    from aiogram.exceptions import TelegramForbiddenError

    platform, owner, manager, _, _, service, *_ = team
    await join(team)
    await join(team, manager + 1)
    await customer_event(service, "purchase", "blocked-recipient")
    session = FakeTelegram()
    original_request = session.make_request

    async def request(bot, method, timeout=None):
        if isinstance(method, SendMessage) and int(method.chat_id) == manager:
            raise TelegramForbiddenError(method=method, message="Forbidden")
        return await original_request(bot, method, timeout)

    monkeypatch.setattr(session, "make_request", request)
    bot = Bot(platform.settings.telegram_token, session=session)
    try:
        await flush_notifications(bot, service)
        assert {int(call.chat_id) for call in session.calls} == {owner, manager + 1}
        rows = {row["admin_id"]: row for row in await service.store.all("SELECT * FROM outbox")}
        assert rows[owner]["sent"] and rows[manager + 1]["sent"]
        assert rows[manager]["sent"] == 0 and rows[manager]["attempts"] == 1
    finally:
        await bot.session.close()


async def test_all_shop_alerts_reach_owner_and_employees(team):
    _, owner, manager, _, _, service, *_ = team
    await join(team)
    for key in (
        "order:deal:delivered",
        "processing-error:deal",
        "low:deal",
        "bump-unavailable:1:0",
    ):
        await service.store.notify(key, "Notification")
        recipients = {
            row["admin_id"]
            for row in await service.store.all(
                "SELECT admin_id FROM outbox WHERE event_key=?", (key,)
            )
        }
        assert recipients == {owner, manager}


async def test_revocation_blocks_existing_services_and_retains_other_members(team):
    platform, owner, manager, shop, _, service, product, *_ = team
    shared = await join(team)
    second = await join(team, manager + 1)
    await platform.registry.revoke_member(owner, shop, manager)
    assert await platform.registry.selected(manager) is None
    assert await platform.registry.shops(manager) == []
    for operation, args in [
        ("product", (product,)),
        ("change_product", (product, "name", "Late edit")),
    ]:
        with pytest.raises(ValueError, match="отозван"):
            await getattr(shared.store, operation)(*args)
    with pytest.raises(ValueError):
        await platform.service_for(manager, shop)
    assert (await second.store.product(product))["name"] == "Account"
    assert (await service.store.product(product))["name"] == "Account"


async def test_visible_inventory_respects_shop_access_and_revocation(team):
    from aiohttp.test_utils import TestClient, TestServer

    from shopbot.miniapp.app import create_app
    from tests.miniapp_support import signed

    platform, owner, manager, shop, other, service, product, private_product = team
    await service.store.add_stock(product, ["shared-login:shared-password"], owner)
    private = await platform.service_for(owner, other)
    await private.store.add_stock(private_product, ["private-login:other-shop-password"], owner)
    await join(team)
    headers = {"Authorization": "tma " + signed(manager, token=platform.settings.telegram_token)}
    async with TestClient(TestServer(create_app(platform.settings, platform))) as client:
        path = f"/api/shops/{shop}/products/{product}"
        response = await client.get(path + "/stock", headers=headers)
        assert "shared-login:shared-password" in await response.text()
        response = await client.post(
            path + "/preview",
            headers=headers,
            json={"template": "{payload}", "schema": {}},
        )
        assert "shared-login:shared-password" in await response.text()
        for store_id in (shop, other):
            foreign = f"/api/shops/{store_id}/products/{private_product}"
            response = await client.get(foreign + "/stock", headers=headers)
            assert response.status in {400, 403}
            assert "other-shop-password" not in await response.text()
        await platform.registry.revoke_member(owner, shop, manager)
        response = await client.get(path + "/stock", headers=headers)
        assert response.status == 403 and "shared-password" not in await response.text()
        response = await client.post(
            path + "/preview",
            headers=headers,
            json={"template": "{payload}", "schema": {}},
        )
        assert response.status == 403 and "shared-password" not in await response.text()


async def test_manager_can_clear_own_catalog_stock_but_not_other_shop_or_after_revocation(team):
    platform, owner, manager, shop, other, service, product, private_product = team
    await service.store.add_stock(product, ["shared-key"], owner)
    private = await platform.service_for(owner, other)
    await private.store.add_stock(private_product, ["private-key"], owner)
    shared = await join(team)
    with pytest.raises(ValueError):
        await shared.store.clear_stock(private_product, owner)
    assert await private.store.stock_count(private_product) == 1
    assert await shared.store.clear_stock(product, owner) == 1
    audit = await service.store.all("SELECT actor FROM audit WHERE action='stock.clear'")
    assert [row["actor"] for row in audit] == [manager]
    await service.store.add_stock(product, ["fresh-key"], owner)
    await platform.registry.revoke_member(owner, shop, manager)
    with pytest.raises(ValueError):
        await shared.store.clear_stock(product, manager)
    assert await service.store.stock_count(product) == 1


async def test_deleting_shop_cascades_memberships_invites_and_selection(team, database):
    platform, owner, manager, shop, other, *_ = team
    await join(team)
    await platform.registry.invite(owner, shop)
    await platform.registry.delete(owner, shop)
    with database.platform() as conn:
        assert (
            conn.execute("SELECT * FROM shop_members WHERE store_id=%s", (shop,)).fetchall() == []
        )
        assert (
            conn.execute("SELECT * FROM shop_invites WHERE store_id=%s", (shop,)).fetchall() == []
        )
    assert await platform.registry.selected(manager) is None
    assert (await platform.registry.selected(owner))["id"] == other


async def test_manager_own_shop_and_other_selection_survive_revocation(team):
    platform, owner, manager, shop, *_ = team
    await join(team)
    own = await platform.registry.create(
        manager, "Managers shop", "live", str(uuid4()), {"token": "fake"}
    )
    assert {s["role"] for s in await platform.registry.shops(manager)} == {"owner", "manager"}
    assert (await platform.service_for(manager, own)).role == "owner"
    await platform.registry.revoke_member(owner, shop, manager)
    assert (await platform.registry.selected(manager))["id"] == own
    assert await platform.registry.has_access(manager)
    assert [s["id"] for s in await platform.registry.shops(manager)] == [own]


async def test_start_invitation_requires_acceptance_in_miniapp(team, team_console):
    platform, owner, manager, shop, *_ = team
    session, update = team_console
    token = await platform.registry.invite(owner, shop)
    await update(text="/start join_" + token, actor=manager)
    assert not await platform.registry.has_access(manager)
    assert "подтвердите приглашение" in session.calls[-2].text
    await platform.registry.accept_invite(manager, token, "Via Mini App")
    await update(text="/status", actor=manager)
    assert "Shared shop" in session.calls[-1].text
    assert "Private shop" not in session.calls[-1].text
    assert not session.calls[-1].reply_markup


async def test_owner_telegram_has_no_invitation_or_deletion_controls(team, team_console):
    _, _, _, _, _, _, _, _ = team
    session, update = team_console
    for command in ("/start", "/help", "/status"):
        await update(text=command)
        message = session.calls[-1]
        # Command shortcuts are allowed; shop management stays in the panel.
        assert message.reply_markup is None or isinstance(message.reply_markup, ReplyKeyboardMarkup)
        assert "/shops" not in message.text


async def test_revoked_member_cannot_confirm_pending_emergency_pause(team, team_console):
    platform, owner, manager, shop, _, service, *_ = team
    session, update = team_console
    await join(team)
    await update(text="/pause", actor=manager)
    assert "/pause подтвердить" in session.calls[-1].text
    await platform.registry.revoke_member(owner, shop, manager)
    await update(text="/pause подтвердить", actor=manager)
    assert await service.store.setting("fulfillment_paused") != "1"


async def test_only_owner_can_view_members_revoke_access_and_manage_invites(team):
    platform, owner, manager, shop, *_ = team
    await join(team)
    with pytest.raises(ValueError, match="только владельцу"):
        await platform.registry.invite(manager, shop)
    token = await platform.registry.invite(owner, shop)
    await platform.registry.accept_invite(manager + 1, token, "Second manager")
    for operation, args in [
        ("members", (manager, shop)),
        ("revoke_member", (manager, shop, manager + 1)),
        ("revoke_member", (manager, shop, manager)),
        ("revoke_member", (manager, shop, owner)),
        ("revoke_invites", (manager, shop)),
    ]:
        with pytest.raises(ValueError, match="только владельцу"):
            await getattr(platform.registry, operation)(*args)
    assert len(await platform.registry.members(owner, shop)) == 2
    assert await platform.registry.has_access(manager + 1)
    await platform.registry.revoke_member(owner, shop, manager + 1)
    assert not await platform.registry.has_access(manager + 1)
    token = await platform.registry.invite(owner, shop)
    await platform.registry.revoke_invites(owner, shop)
    with pytest.raises(ValueError):
        await platform.registry.accept_invite(manager + 2, token, "Third manager")


async def test_old_membership_buttons_cannot_reveal_or_change_access(team, team_console):
    platform, owner, manager, shop, _, service, product, *_ = team
    session, update = team_console
    await join(team)
    for actor in (owner, manager, manager + 77):
        for callback in (
            f"p:delete:{shop}",
            f"p:invite:{shop}",
            f"p:members:{shop}",
            f"p:revoke:{shop}:{manager}",
            f"s{shop}|archiveyes:{product}",
            f"s{shop}|pause",
            f"s{shop}|new",
        ):
            await update(callback=callback, actor=actor)
    assert await service.store.product(product)
    assert await service.store.setting("fulfillment_paused") != "1"
    assert (await platform.registry.managed(owner, shop))["enabled"]
    assert [row["user_id"] for row in await platform.registry.members(owner, shop)] == [manager]
    assert not [call for call in session.calls if isinstance(call, SendMessage)]


@pytest.mark.parametrize("revoked", [False, True])
async def test_old_manager_invitation_cannot_be_accepted(team, database, revoked):
    platform, owner, manager, shop, *_ = team
    await join(team)
    token = await platform.registry.invite(owner, shop)
    # Simulate an unused invitation issued before managers lost invitation rights.
    with database.platform() as conn:
        conn.execute(
            "UPDATE shop_invites SET created_by=%s WHERE token_hash=%s",
            (manager, hashlib.sha256(token.encode()).hexdigest()),
        )
    if revoked:
        await platform.registry.revoke_member(owner, shop, manager)
    with pytest.raises(ValueError):
        await platform.registry.accept_invite(manager + 1, token, "New manager")
    assert not await platform.registry.has_access(manager + 1)


async def test_manager_can_disable_restore_but_cannot_delete_shared_shop(team):
    platform, owner, manager, shop, other, *_ = team
    await join(team)
    await platform.registry.disable(manager, shop)
    assert not (await platform.registry.managed(manager, shop, include_disabled=True))["enabled"]
    await platform.registry.restore(manager, shop)
    await platform.registry.select(manager, shop)
    assert (await platform.registry.selected(manager))["owner_id"] == owner
    with pytest.raises(ValueError, match="только владельцу"):
        await platform.registry.delete(manager, shop)
    assert (await platform.registry.selected(manager))["id"] == shop
    assert (await platform.registry.owned(owner, shop))["enabled"]
    assert (await platform.registry.owned(owner, other))["enabled"]


async def test_manager_can_pause_and_audit_records_actual_actor(team, team_console):
    _, owner, manager, _, _, service, product, *_ = team
    session, update = team_console
    await join(team)
    before = await service.store.product(product)
    await update(text="/pause", actor=manager)
    await update(text="/pause подтвердить", actor=manager)
    assert await service.store.setting("fulfillment_paused") == "1"
    assert await service.store.product(product) == before
    audit = await service.store.all("SELECT actor FROM audit WHERE action='shop.fulfillment_pause'")
    assert [row["actor"] for row in audit] == [manager]


async def test_pause_confirmation_remains_bound_when_selected_shop_changes(team, team_console):
    platform, owner, manager, shop, other, service, *_ = team
    session, update = team_console
    await join(team)
    await platform.registry.select(owner, shop)
    await update(text="/pause")
    assert "Shared shop" in session.calls[-1].text
    await platform.registry.select(owner, other)
    await update(text="/pause подтвердить", actor=manager)
    assert await service.store.setting("fulfillment_paused") != "1"
    await update(text="/pause подтвердить")
    assert await service.store.setting("fulfillment_paused") == "1"
    other_service = await platform.service_for(owner, other)
    assert await other_service.store.setting("fulfillment_paused") != "1"


async def test_pause_requires_selection_when_multiple_shops_are_available(
    team, team_console, database
):
    platform, owner, _, shop, other, service, *_ = team
    session, update = team_console
    with database.platform() as conn:
        conn.execute("DELETE FROM user_preferences WHERE owner_id=%s", (owner,))
    await update(text="/pause")
    assert "Выберите магазин" in session.calls[-1].text
    await update(text="/pause подтвердить")
    assert await service.store.setting("fulfillment_paused") != "1"


async def test_owner_can_change_employee_permissions_and_revoke_notifications(team):
    platform, owner, manager, shop, _, service, *_ = team
    await join(team)
    await platform.registry.update_member_permissions(
        owner, shop, manager, ["chats", "notifications"]
    )
    members = await platform.registry.members(owner, shop)
    assert members[0]["permissions"] == ["chats", "notifications"]
    await service.store.notify("permissions:test1", "First")
    assert {
        row["admin_id"]
        for row in await service.store.all(
            "SELECT * FROM outbox WHERE event_key='permissions:test1'"
        )
    } == {owner, manager}
    await platform.registry.update_member_permissions(owner, shop, manager, ["chats"])
    assert (
        await service.store.all("SELECT * FROM outbox WHERE admin_id=? AND sent=0", (manager,))
        == []
    )
    await service.store.notify("permissions:test2", "Second")
    assert {
        row["admin_id"]
        for row in await service.store.all(
            "SELECT * FROM outbox WHERE event_key='permissions:test2'"
        )
    } == {owner}
    with pytest.raises(ValueError, match="Некорректные"):
        await platform.registry.update_member_permissions(owner, shop, manager, ["unknown"])
    with pytest.raises(ValueError):
        await platform.registry.update_member_permissions(manager, shop, manager, ["catalog"])


async def test_restricted_employee_cannot_access_catalog_or_submit_order_commands(team):
    platform, owner, manager, shop, _, service, *_ = team
    shared = await join(team)
    await platform.registry.update_member_permissions(owner, shop, manager, ["chats"])
    with pytest.raises(ValueError, match="Недостаточно прав"):
        await shared.store.catalog_products()
    assert isinstance(await shared.store.all("SELECT id FROM products"), list)


async def test_personal_telegram_preferences_are_isolated_by_shop_and_user(team):
    platform, owner, manager, shop, other, service, *_ = team
    await join(team)
    private = await platform.service_for(owner, other)
    assert await platform.registry.notification_preference(owner, shop)
    assert await platform.registry.notification_preference(manager, shop)
    await service.store.notify("preferences:queued", "Already queued")
    await platform.registry.set_notification_preference(manager, shop, False)
    assert not await platform.registry.notification_preference(manager, shop)
    assert await platform.registry.notification_preference(owner, shop)
    assert await platform.registry.notification_preference(owner, other)
    assert {
        row["admin_id"] for row in await service.store.all("SELECT * FROM outbox WHERE sent=0")
    } == {owner}
    await service.store.notify("preferences:new", "New event")
    assert {
        row["admin_id"]
        for row in await service.store.all("SELECT * FROM outbox WHERE event_key='preferences:new'")
    } == {owner}
    await private.store.notify("preferences:private", "Private shop event")
    assert {row["admin_id"] for row in await private.store.due_notifications()} == {owner}
    await platform.registry.set_notification_preference(manager, shop, True)
    await service.store.notify("preferences:again", "Enabled again")
    assert {
        row["admin_id"]
        for row in await service.store.all(
            "SELECT * FROM outbox WHERE event_key='preferences:again'"
        )
    } == {owner, manager}
    with pytest.raises(ValueError):
        await platform.registry.set_notification_preference(manager, other, False)
    with pytest.raises(ValueError):
        await platform.registry.set_notification_preference(owner, shop, 1)


async def test_disabling_notifications_cancels_previously_loaded_delivery(team):
    platform, owner, manager, shop, _, service, *_ = team
    await join(team)
    await service.store.notify("preferences:pending", "Pending")
    rows = await service.store.due_notifications()
    employee = next(row for row in rows if row["admin_id"] == manager)
    await platform.registry.set_notification_preference(manager, shop, False)
    assert not await service.store.prepare_notification(employee)


async def test_notification_categories_are_independent_per_employee(team):
    from shopbot.notification_categories import CATEGORIES

    platform, owner, manager, shop, _, service, *_ = team
    await join(team)
    selected = {key: True for key in CATEGORIES}
    selected["messages"] = False
    selected["promotions"] = False
    await platform.registry.set_notification_settings(manager, shop, True, selected)
    assert (await platform.registry.notification_settings(manager, shop))["categories"] == selected
    assert (await platform.registry.notification_settings(owner, shop))["categories"] == {
        key: True for key in CATEGORIES
    }
    for key in ("buyer-message:chat:1", "sale:new", "bump-unavailable:1:1", "order:new:sent"):
        await service.store.notify(key, "Notification")
    expected = {
        row["event_key"]: row["admin_id"]
        for row in await service.store.all("SELECT event_key,admin_id FROM outbox")
        if row["admin_id"] == manager
    }
    assert "sale:new" in expected
    assert "order:new:sent" in expected
    assert "buyer-message:chat:1" not in expected
    assert "bump-unavailable:1:1" not in expected
    with pytest.raises(ValueError):
        await platform.registry.set_notification_settings(
            manager, shop, True, {**selected, "unknown": True}
        )
