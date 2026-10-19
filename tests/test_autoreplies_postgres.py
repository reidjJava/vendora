import asyncio

import psycopg
import pytest

from shopbot.async_store import AsyncStore
from shopbot.domain import utcnow
from shopbot.playerok.service import ShopService
from shopbot.postgres import PostgresStore
from tests.test_autoreplies import ReplyMarket, event
from tests.test_memberships import join
from tests.test_memberships import team as team
from tests.test_postgres import URL
from tests.test_postgres import database as database
from tests.test_postgres import tenants as tenants

pytestmark = pytest.mark.skipif(not URL, reason="Set TEST_DATABASE_URL to disposable PostgreSQL")


async def test_rls_composite_foreign_keys_and_shop_isolated_rules(database, tenants):
    _, first, second = tenants
    template = await first.reply_template_save(
        {"name": "Ответ", "text": "Здравствуйте"}, first.admins[0]
    )
    rule = await first.reply_rule_save(
        {"name": "Правило", "template_id": template["id"]}, first.admins[0]
    )
    assert await second.reply_rules() == []
    assert await second.reply_templates() == []
    with pytest.raises(ValueError):
        await second.reply_rule_save(
            {"name": "Чужой", "template_id": template["id"]}, second.admins[0]
        )
    with pytest.raises(ValueError):
        await second.reply_rule_delete(rule["id"], second.admins[0])
    with database.platform() as conn:
        assert conn.execute("SELECT * FROM reply_rules").fetchall() == []
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        await second.one(
            "INSERT INTO reply_rules(name,config,template_id,activated_at,updated_at) "
            "VALUES (?,?,?,?,?) RETURNING id",
            ("Чужой шаблон", "{}", template["id"], utcnow(), utcnow()),
        )


async def test_category_deletion_is_tenant_isolated(tenants):
    _, first, second = tenants
    category = (await first.reply_category_save("Частная категория", [], first.admins[0]))[0]
    assert await second.reply_categories() == []
    with pytest.raises(ValueError, match="недоступна"):
        await second.reply_category_delete(category["id"], second.admins[0])
    assert (await first.reply_categories())[0]["id"] == category["id"]
    await first.reply_category_delete(category["id"], first.admins[0])
    assert await first.reply_categories() == []


async def test_two_database_connections_claim_only_one_send_and_recover(tenants):
    _, first, _ = tenants
    await first.reply_settings_save({"enabled": True}, first.admins[0])
    await first.reply_rule_save(
        {"name": "Ответ", "event": "message", "text": "Здравствуйте", "enabled": True},
        first.admins[0],
    )
    value = event()
    second = AsyncStore(
        PostgresStore(first.backend.db.database, first.store_id, first.vault, first.admins)
    )
    await asyncio.gather(first.reply_ingest([value]), second.reply_ingest([value]))
    await asyncio.gather(first.reply_process_events(), second.reply_process_events())
    assert len(await first.reply_history()) == 1
    market = ReplyMarket()
    await asyncio.gather(
        ShopService(first, market).automation_tick([]),
        ShopService(second, market).automation_tick([]),
    )
    assert market.calls == 1
    assert (await first.reply_history())[0]["status"] == "sent"


async def test_manager_repository_permissions_cannot_be_forged(team):
    platform, owner, _, shop, _, service, *_ = team
    member = await join(team)
    template = await service.store.reply_template_save(
        {"name": "Ответ", "text": "Здравствуйте"}, owner
    )
    with pytest.raises(ValueError, match="владельцу"):
        await member.store.reply_rule_save({"name": "Нет", "text": "Нет"}, owner)
    with pytest.raises(ValueError, match="владельцу"):
        await member.store.reply_template_delete(template["id"], owner)
    category = (await service.store.reply_category_save("Команда", [], owner))[0]
    with pytest.raises(ValueError, match="владельцу"):
        await member.store.reply_category_delete(category["id"], owner)
    await member.store.reply_template_use(template["id"], owner, favorite=True)
    # The repository substitutes the authenticated actor, including personal favorites.
    assert (await member.store.reply_templates())[0]["favorite"] == 1
    await platform.registry.revoke_member(owner, shop, member.actor_id)
    with pytest.raises(ValueError):
        await member.store.reply_templates()
