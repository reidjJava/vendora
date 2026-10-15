import asyncio
import hashlib
import re
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from aiogram import Bot
from aiogram.methods import SendMessage
from aiogram.types import Update
from cryptography.fernet import Fernet

from shopbot.config import Settings
from shopbot.delivery import parse_schema_form
from shopbot.telegram import create_dispatcher
from shopbot.telegram.context import shop_tag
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
    assert {r["admin_id"] for r in await service.store.due_notifications()} == {owner}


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


async def test_visible_inventory_respects_shop_access_and_revocation(team, team_console):
    platform, owner, manager, shop, other, service, product, private_product = team
    session, update = team_console
    await service.store.add_stock(product, ["shared-login:shared-password"], owner)
    private = await platform.service_for(owner, other)
    await private.store.add_stock(private_product, ["private-login:other-shop-password"], owner)
    await join(team)
    await update(callback=f"{shop_tag(shop)}|stock:{product}:0", actor=manager)
    assert "shared-login:shared-password" in session.calls[-1].text
    await update(callback=f"{shop_tag(shop)}|preview:{product}", actor=manager)
    assert "shared-login:shared-password" in session.calls[-1].text
    for callback in (
        f"{shop_tag(other)}|stock:{private_product}:0",
        f"{shop_tag(shop)}|stock:{private_product}:0",
        f"{shop_tag(other)}|preview:{private_product}",
        f"{shop_tag(shop)}|preview:{private_product}",
    ):
        await update(callback=callback, actor=manager)
        assert "other-shop-password" not in session.calls[-1].text
    await platform.registry.revoke_member(owner, shop, manager)
    before = len(session.calls)
    await update(callback=f"{shop_tag(shop)}|stock:{product}:0", actor=manager)
    await update(callback=f"{shop_tag(shop)}|preview:{product}", actor=manager)
    assert "shared-password" not in repr(session.calls[before:])
    assert "other-shop-password" not in repr(session.calls)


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


async def test_owner_invites_manager_in_closed_bot_and_full_ui_is_available(team, team_console):
    platform, owner, manager, shop, _, service, product, *_ = team
    session, update = team_console
    await update(callback=f"p:select:{shop}")
    assert any(
        b.callback_data == f"p:members:{shop}"
        for row in session.calls[-1].reply_markup.inline_keyboard
        for b in row
    )
    await update(callback=f"p:invite:{shop}")
    invitation = session.calls[-1].text
    token = re.search(r"https://t.me/test_shop_bot\?start=join_([A-Za-z0-9_-]{43})", invitation)[1]
    await update(text=f"/start join_{token}", actor=manager)
    assert "Shared shop" in session.calls[-1].text or "Ваши магазины" in session.calls[-1].text
    assert all(
        b.callback_data != "p:new:live"
        for row in session.calls[-1].reply_markup.inline_keyboard
        for b in row
    )
    await update(callback=f"p:select:{shop}", actor=manager)
    assert [b.text for row in session.calls[-1].reply_markup.inline_keyboard for b in row] == [
        "📊 Открыть панель",
        "🔄 Обновить сессию Playerok",
        "⏸ Отключить магазин",
        "⬅️ Магазины",
    ]
    await update(callback=f"p:members:{shop}", actor=manager)
    assert "недоступен" in session.calls[-1].text
    await update(callback=f"p:invite:{shop}", actor=manager)
    assert "только владельцу" in session.calls[-1].text
    await update(callback=f"p:delete:{shop}", actor=manager)
    assert "недоступен" in session.calls[-1].text
    await update(callback=f"{shop_tag(shop)}|home", actor=manager)
    assert "Playerok LIVE" in session.calls[-1].text
    await update(callback=f"{shop_tag(shop)}|product:{product}", actor=manager)
    callbacks = [
        b.callback_data.split("|", 1)[-1]
        for row in session.calls[-1].reply_markup.inline_keyboard
        for b in row
    ]
    assert f"edit:{product}:name" in callbacks and f"edit:{product}:template" in callbacks
    assert f"edit:{product}:stock" in callbacks and f"archive:{product}" in callbacks
    await update(callback=f"{shop_tag(shop)}|edit:{product}:name", actor=manager)
    await update(text="Edited via Telegram", actor=manager)
    assert (await service.store.product(product))["name"] == "Edited via Telegram"
    await update(callback="p:new:live", actor=manager)
    assert "закрыто" in session.calls[-1].text
    assert len(await platform.registry.shops(manager)) == 1


async def test_owner_still_has_invitation_and_deletion_buttons(team, team_console):
    _, owner, _, shop, *_ = team
    session, update = team_console
    await update(callback=f"p:select:{shop}", actor=owner)
    assert any(
        b.callback_data == f"p:delete:{shop}"
        for row in session.calls[-1].reply_markup.inline_keyboard
        for b in row
    )
    await update(callback=f"p:members:{shop}", actor=owner)
    assert any(
        b.callback_data == f"p:invite:{shop}"
        for row in session.calls[-1].reply_markup.inline_keyboard
        for b in row
    )


async def test_full_controls_and_revoked_open_form_cannot_modify_data(team, team_console):
    platform, owner, manager, shop, _, service, product, *_ = team
    session, update = team_console
    await join(team)
    platform.client.call = AsyncMock()
    await update(callback=f"{shop_tag(shop)}|pause", actor=manager)
    assert await service.store.setting("fulfillment_paused") == "1"
    await update(callback=f"{shop_tag(shop)}|budget", actor=manager)
    await update(text="25", actor=manager)
    assert await service.store.setting("daily_bump_budget") == "2500"
    await update(callback=f"{shop_tag(shop)}|edit:{product}:stock", actor=manager)
    await update(text="login:secret", actor=manager)
    assert await service.store.stock_count(product) == 1
    await update(callback=f"{shop_tag(shop)}|orders:0", actor=manager)
    assert session.calls[-1].text == "Покупок пока нет"
    for callback in [
        f"p:invite:{shop}",
        f"p:members:{shop}",
        f"p:credentials:{shop}",
        f"p:delete:{shop}",
    ]:
        await update(callback=callback, actor=manager)
        assert isinstance(session.calls[-1], SendMessage)
    platform.client.call.assert_not_awaited()
    await update(callback=f"{shop_tag(shop)}|edit:{product}:name", actor=manager)
    await update(callback=f"p:revoke:{shop}:{manager}", actor=owner)
    await update(text="Stale form write", actor=manager)
    assert "Доступ к магазину закрыт" in session.calls[-1].text
    assert (await service.store.product(product))["name"] == "Account"
    assert await platform.registry.selected(manager) is None
    assert (await platform.registry.members(owner, shop)) == []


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
    platform, owner, manager, shop, *_ = team
    session, update = team_console
    await join(team)
    token = await platform.registry.invite(owner, shop)
    other = manager + 1
    await platform.registry.accept_invite(other, token, "Private participant name")
    unused = await platform.registry.invite(owner, shop)
    command = platform.queue.submit(other, shop, "shop.check", {}, 60)
    try:
        for callback in [
            f"p:members:{shop}",
            f"p:members:{shop}:10",
            f"p:revoke:{shop}:{other}",
            f"p:revoke:{shop}:{manager}",
            f"p:revokeinvites:{shop}",
        ]:
            await update(callback=callback, actor=manager)
            text = session.calls[-1].text
            assert "недоступен" in text or "только владельцу" in text
            assert "Private participant name" not in text
        assert {m["user_id"] for m in await platform.registry.members(owner, shop)} == {
            manager,
            other,
        }
        assert (await platform.registry.selected(other))["id"] == shop
        assert platform.queue.read(other, command)["status"] == "pending"
        await platform.registry.accept_invite(manager + 2, unused, "Third manager")
        await update(callback=f"p:members:{shop}", actor=owner)
        assert "Private participant name" in session.calls[-1].text
    finally:
        platform.queue.cancel_pending(other, command)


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


async def test_manager_schema_template_and_preview_via_telegram(team, team_console):
    _, _, manager, shop, _, service, product, *_ = team
    session, update = team_console
    await join(team)
    tag = shop_tag(shop)
    await update(callback=f"{tag}|edit:{product}:schema", actor=manager)
    await update(text="login,password", actor=manager)
    await update(callback=f"{tag}|schemaformat:json", actor=manager)
    await update(callback=f"{tag}|edit:{product}:template", actor=manager)
    await update(text="Спасибо! Логин: {login}. Пароль: {password}", actor=manager)
    await service.store.add_stock(
        product, ['{"login":"real-secret-login","password":"real-secret-pass"}'], service.owner_id
    )
    await update(callback=f"{tag}|preview:{product}", actor=manager)
    assert "Пример с реальными данными товара" in session.calls[-1].text
    assert "real-secret-login" in session.calls[-1].text
    assert "real-secret-pass" in session.calls[-1].text
    assert await service.store.stock_count(product) == 1
    await update(callback=f"{tag}|edit:{product}:template", actor=manager)
    text = "Логин: {login}. Пароль: {password}\nНапишите продавцу, если нужна помощь."
    await update(text=text, actor=manager)
    assert (await service.store.product(product))["template"] == text
