"""Abrupt process exits at durable fulfillment boundaries, against disposable PG."""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from shopbot.async_store import AsyncStore
from shopbot.playerok.service import ShopService
from shopbot.postgres import PostgresDatabase, PostgresStore
from shopbot.security import Vault
from tests.fakes import MockMarketplace
from tests.test_postgres import URL, setup_sale
from tests.test_postgres import database as database
from tests.test_postgres import tenants as tenants

pytestmark = pytest.mark.skipif(not URL, reason="Set TEST_DATABASE_URL to disposable PostgreSQL")
ROOT = Path(__file__).resolve().parents[1]
EXIT_FAULT = 79
SQL_FAULTS = {
    "during_reserve": "UPDATE stock SET state='reserved'",
    "during_receipt": "UPDATE orders SET delivery_message_id=",
    "during_stock_sold": "UPDATE stock SET state='sold'",
    "during_sent_state": "UPDATE orders SET state='sent'",
}
SINGLE_FAULTS = [
    "after_observe",
    "during_reserve",
    "after_reserve",
    "after_checkpoint",
    "before_http",
    "after_http",
    "before_receipt",
    "during_receipt",
    "during_stock_sold",
    "during_sent_state",
    "after_receipt",
    "after_status",
    "after_delivered",
]
PART_FAULTS = ["after_plan"] + [
    f"after_{boundary}_{index}" for index in range(3) for boundary in ("claim", "http", "confirm")
]


class DurableCrashMarketplace(MockMarketplace):
    """A synthetic remote message ledger that survives the issuer's hard exit.

    Separate committed operations model acknowledged remote writes. This tests
    the recovery protocol, not actual Playerok transport or pagination behavior.
    """

    async def receipts(self, sale):
        value = await self.store.setting("crash-test:messages:" + sale.id)
        return json.loads(self.store.vault.decrypt(value)) if value else []

    async def save_receipts(self, sale, messages):
        await self.store.setting(
            "crash-test:messages:" + sale.id, self.store.vault.encrypt(json.dumps(messages))
        )

    async def send_delivery(self, sale, text):
        messages = await self.receipts(sale)
        message_id = f"receipt-{sale.id}-{len(messages)}"
        messages.append([message_id, text])
        await self.save_receipts(sale, messages)
        return message_id

    async def delivery_message_ids(self, sale, text):
        return [message_id for message_id, body in await self.receipts(sale) if body == text]


async def crash_child():
    """Called only in the child; os._exit bypasses finally and transaction cleanup."""
    stage = os.environ["VENDORA_TEST_CRASH_STAGE"]
    database = PostgresDatabase(os.environ["TEST_DATABASE_URL"])
    store = AsyncStore(
        PostgresStore(
            database,
            int(os.environ["VENDORA_TEST_STORE"]),
            Vault(os.environ["VENDORA_TEST_KEY"]),
            (int(os.environ["VENDORA_TEST_OWNER"]),),
        )
    )
    market = DurableCrashMarketplace(store)

    def crash():
        print("Injected hard exit: " + stage, flush=True)
        os._exit(EXIT_FAULT)

    if stage in SQL_FAULTS:
        original = store.backend.db.execute

        def execute(sql, args=()):
            result = original(sql, args)
            if sql.startswith(SQL_FAULTS[stage]):
                crash()
            return result

        store.backend.db.execute = execute
    else:
        owner, method, when, index = {
            "after_observe": (store, "observe", "after", None),
            "after_reserve": (store, "reserve", "after", None),
            "after_checkpoint": (store, "prepare_delivery_send", "after", None),
            "before_http": (market, "send_delivery", "before", None),
            "after_http": (market, "send_delivery", "after", None),
            "before_receipt": (store, "commit_delivery", "before", None),
            "after_receipt": (store, "commit_delivery", "after", None),
            "after_status": (market, "mark_sent", "after", None),
            "after_delivered": (store, "state", "after", "delivered"),
            "after_plan": (store, "prepare_delivery_parts", "after", None),
        }.get(stage, (None, None, None, None))
        if owner is None:
            _, boundary, part_index = stage.split("_")
            index = int(part_index)
            owner, method, when = {
                "claim": (store, "claim_delivery_part", "after"),
                "confirm": (store, "confirm_delivery_part", "after"),
                "http": (market, "send_delivery", "after"),
            }[boundary]
        original = getattr(owner, method)
        http_index = 0

        async def wrapped(*args, **kwargs):
            nonlocal http_index
            matches = index is None or (method != "send_delivery" and args[1] == index)
            if method == "send_delivery" and index is not None:
                matches = http_index == index
                http_index += 1
            if when == "before" and matches:
                crash()
            result = await original(*args, **kwargs)
            if when == "after" and matches:
                crash()
            return result

        setattr(owner, method, wrapped)
    await ShopService(store, market).process(os.environ["VENDORA_TEST_DEAL"])
    raise RuntimeError("Crash boundary was not reached: " + stage)


@pytest.mark.parametrize(
    "multipart,stage", [(False, s) for s in SINGLE_FAULTS] + [(True, s) for s in PART_FAULTS]
)
async def test_hard_exit_recovers_original_reserve_and_never_replays_confirmed_parts(
    database, tenants, multipart, stage
):
    _, store, _ = tenants
    product, _, _, sale = await setup_sale(store)
    market = DurableCrashMarketplace(store)
    if multipart:
        await store.change_product(
            product, "template", "A" * 1000 + "\n" + "A" * 1000 + "\n{payload}"
        )
        await market.save_receipts(sale, [["historical-identical", "A" * 1000]])
    environment = os.environ | {
        "VENDORA_TEST_CRASH_STAGE": stage,
        "VENDORA_TEST_STORE": str(store.store_id),
        "VENDORA_TEST_KEY": store.vault._key.decode(),
        "VENDORA_TEST_OWNER": str(store.admins[0]),
        "VENDORA_TEST_DEAL": sale.id,
    }
    result = await asyncio.to_thread(
        subprocess.run,
        [
            sys.executable,
            "-u",
            "-c",
            (
                "import asyncio; from tests.test_fulfillment_crash_postgres import crash_child; "
                "asyncio.run(crash_child())"
            ),
        ],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == EXIT_FAULT, (stage, result.stdout, result.stderr[-2000:])
    before = await store.order(sale.id)
    before_messages = await market.receipts(sale)
    early = stage in {"after_observe", "during_reserve"}
    assert await store.stock_count(product) == (2 if early else 1)
    if early:
        assert before["stock_id"] is None and before["delivery_cipher"] is None

    independent = PostgresDatabase(URL)
    try:
        reopened = AsyncStore(PostgresStore(independent, store.store_id, store.vault, store.admins))
        restarted_market = DurableCrashMarketplace(reopened)
        restarted = ShopService(reopened, restarted_market)
        await reopened.recover()
        await restarted.process(sale.id)
        unknown_unsent = stage in {"after_checkpoint", "before_http"} or "after_claim_" in stage
        if unknown_unsent:
            # An unresolved request is never automatically retried, even when
            # this fake proves it did not reach its synthetic remote ledger.
            assert (await reopened.order(sale.id))["state"] == "uncertain"
            assert await restarted_market.receipts(sale) == before_messages
            await restarted.process(sale.id, manual_retry=True, actor=store.admins[0])
        after = await reopened.order(sale.id)
        assert after["state"] == "delivered"
        if before["stock_id"] is not None:
            assert after["stock_id"] == before["stock_id"]
            assert after["delivery_cipher"] == before["delivery_cipher"]
        assert await reopened.stock_count(product) == 1
        messages = await restarted_market.receipts(sale)
        delivered = [(key, text) for key, text in messages if key != "historical-identical"]
        assert len(delivered) == (3 if multipart else 1)
        if multipart:
            plan = await reopened.delivery_part_plan(sale.id)
            assert [part["message_id"] for part in plan["parts"]] == [key for key, _ in delivered]
            assert sum(text == "A" * 1000 for _, text in delivered) == 2
        assert (
            len(await reopened.all("SELECT id FROM finance_sale_costs WHERE deal_id=?", (sale.id,)))
            == 1
        )
    finally:
        independent.close()
