"""Production finance isolation and PostgreSQL journal invariants."""

from uuid import uuid4

import psycopg
import pytest

from shopbot.async_store import AsyncStore
from shopbot.postgres import PostgresStore
from tests.test_postgres import URL, database, tenants  # noqa: F401

pytestmark = pytest.mark.skipif(not URL, reason="Set TEST_DATABASE_URL")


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
        PostgresStore(
            database, alice.store_id, alice.vault, alice.admins, actor_id=actor
        )
    )
    with pytest.raises(ValueError, match="владельц"):
        await manager.finance_overview()
    with pytest.raises(ValueError, match="владельц"):
        await manager.finance_add_expense(
            100, "other", "Hidden", "cash", str(uuid4()), actor
        )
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
