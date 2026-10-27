import asyncio
import json

import pytest
from PlayerokAPI.exceptions import RateLimitError

from shopbot.playerok.service import ShopService
from tests.conftest import stocked
from tests.test_bonuses import configure, make_purchase


async def prepared(shop, monkeypatch, *, repeat=False, short=False):
    store, market, service = shop
    product, _ = await stocked(shop)
    template = "A" * 1000 + "\n" + "A" * 1000 + "\n{bonus}" if repeat else "😀" * 490 + "\n{bonus}"
    if short:
        configure(store, product, kind="text", payload="Short gift")
    else:
        configure(store, product, template=template)
    store.bonus_import(product, ["reserved-gift:secret", "other-gift:secret"], 123)
    sale = await make_purchase(shop, product)
    await service.process(sale.id)
    messages, attempts, failures = [], [], {}

    async def send(current, text):
        assert len(text.encode("utf-16-le")) // 2 <= 1000
        attempts.append(text)
        failure = failures.pop(len(attempts), None)
        if failure == "before":
            raise TimeoutError
        message_id = "gift-part-" + str(len(messages) + 1)
        messages.append((message_id, text))
        if failure == "after":
            raise TimeoutError
        return message_id

    async def receipts(current, text):
        return [message_id for message_id, body in messages if body == text]

    monkeypatch.setattr(market, "send_delivery", send)
    monkeypatch.setattr(market, "delivery_message_ids", receipts)
    return product, sale, messages, attempts, failures


async def test_long_bonus_sends_all_parts_and_accounts_for_only_one_gift(shop, monkeypatch):
    store, _, service = shop
    product, sale, messages, attempts, _ = await prepared(shop, monkeypatch)
    await service.bonus_tick()
    await service.bonus_tick()
    row = store.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (sale.id,))
    assert row["state"] == "sent"
    assert len(messages) == len(attempts) == 2
    assert "reserved-gift:secret" in "\n".join(attempts)
    assert "secret" not in row["checkpoint"]
    assert store.bonus_details(product)["available"] == 1
    assert store.stock_count(product) == 1
    assert (
        len(
            store.all(
                "SELECT id FROM finance_sale_costs WHERE deal_id=? AND stock_kind='bonus'",
                (sale.id,),
            )
        )
        == 1
    )


@pytest.mark.parametrize("part", [1, 2])
async def test_bonus_recovers_lost_part_response_after_restart_without_replay(
    shop, monkeypatch, part
):
    store, market, service = shop
    product, sale, messages, attempts, failures = await prepared(shop, monkeypatch)
    failures[part] = "after"
    await service.bonus_tick()
    store.recover()
    await ShopService(service.store, market).bonus_tick()
    row = store.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (sale.id,))
    assert row["state"] == "sent"
    assert len(messages) == len(attempts) == 2
    assert store.bonus_details(product)["available"] == 1


async def test_unknown_absent_bonus_part_remains_blocked_and_reserved(shop, monkeypatch):
    store, market, service = shop
    product, sale, messages, attempts, failures = await prepared(shop, monkeypatch)
    failures[2] = "before"
    await service.bonus_tick()
    original = store.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (sale.id,))
    with pytest.raises(ValueError, match="Не все части"):
        store.bonus_sent(sale.id, messages[0][0])
    store.recover()
    await ShopService(service.store, market).bonus_tick()
    await service.bonus_tick()
    current = store.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (sale.id,))
    assert current["state"] == "uncertain"
    assert current["stock_id"] == original["stock_id"]
    assert len(messages) == 1 and len(attempts) == 2
    assert store.bonus_details(product)["available"] == 1


async def test_legacy_uncertain_long_bonus_is_not_split_or_retried(shop, monkeypatch):
    store, _, service = shop
    product, sale, messages, attempts, _ = await prepared(shop, monkeypatch)
    rule_version = store.one("SELECT updated_at FROM bonus_rules WHERE product_id=?", (product,))
    store.bonus_prepare(sale.id, rule_version["updated_at"])
    store.bonus_prepare_send(sale.id, [])
    store.bonus_undetermined(sale.id, "Previous send outcome unknown")
    await service.bonus_tick()
    row = store.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (sale.id,))
    assert row["state"] == "uncertain"
    assert json.loads(row["checkpoint"]) == []
    assert messages == attempts == []


async def test_repeated_bonus_text_uses_each_parts_own_baseline(shop, monkeypatch):
    store, market, service = shop
    _, sale, messages, attempts, failures = await prepared(shop, monkeypatch, repeat=True)
    messages.append(("old-identical-message", "A" * 1000))
    failures[2] = "after"
    await service.bonus_tick()
    await ShopService(service.store, market).bonus_tick()
    row = store.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (sale.id,))
    plan = json.loads(row["checkpoint"])
    assert row["state"] == "sent"
    assert len(attempts) == 3
    assert [part["message_id"] for part in plan["parts"]] == [
        "gift-part-2",
        "gift-part-3",
        "gift-part-4",
    ]


async def test_independent_bonus_processors_do_not_duplicate_parts(shop, monkeypatch):
    store, market, service = shop
    _, sale, messages, attempts, _ = await prepared(shop, monkeypatch)
    other = ShopService(service.store, market)
    await asyncio.gather(service.bonus_tick(), other.bonus_tick())
    await service.bonus_tick()
    row = store.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (sale.id,))
    assert row["state"] == "sent"
    assert len(messages) == len(attempts) == 2


@pytest.mark.parametrize("long", [False, True])
async def test_rate_limit_defers_rejected_bonus_without_an_uncertain_send(shop, monkeypatch, long):
    store, market, service = shop
    _, sale, messages, attempts, _ = await prepared(shop, monkeypatch, short=not long)
    send = market.send_delivery
    rejected = 0

    async def rate_limited(current, text):
        nonlocal rejected
        rejected += 1
        raise RateLimitError(429, "https://playerok.com/graphql", retry_after=120)

    monkeypatch.setattr(market, "send_delivery", rate_limited)
    await service.bonus_tick()
    row = store.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (sale.id,))
    assert row["state"] == "reserved"
    assert json.loads(row["checkpoint"])["retry_at"] > row["updated_at"]
    assert store.all("SELECT id FROM finance_sale_costs WHERE stock_kind='bonus'") == []
    store.recover()
    await service.bonus_tick()
    assert rejected == 1
    assert messages == attempts == []
    plan = json.loads(row["checkpoint"])
    plan["retry_at"] = "2000-01-01T00:00:00+00:00"
    store.db.execute(
        "UPDATE bonus_deliveries SET checkpoint=? WHERE order_id=?", (json.dumps(plan), sale.id)
    )
    monkeypatch.setattr(market, "send_delivery", send)
    await service.bonus_tick()
    assert store.one("SELECT state FROM bonus_deliveries WHERE order_id=?", (sale.id,)) == {
        "state": "sent"
    }
    assert len(messages) == len(attempts) == (2 if long else 1)


async def test_rate_limit_on_later_part_preserves_receipt_cost_and_same_gift(shop, monkeypatch):
    store, market, service = shop
    product, sale, messages, attempts, _ = await prepared(shop, monkeypatch)
    send = market.send_delivery
    calls = 0

    async def rate_limited(current, text):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RateLimitError(429, "https://playerok.com/graphql")
        return await send(current, text)

    monkeypatch.setattr(market, "send_delivery", rate_limited)
    await service.bonus_tick()
    row = store.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (sale.id,))
    plan = json.loads(row["checkpoint"])
    assert row["state"] == "reserved"
    assert plan["parts"][0]["message_id"] == messages[0][0]
    assert plan["parts"][1]["state"] == "queued"
    assert len(store.all("SELECT id FROM finance_sale_costs WHERE stock_kind='bonus'")) == 1
    plan["retry_at"] = "2000-01-01T00:00:00+00:00"
    store.db.execute(
        "UPDATE bonus_deliveries SET checkpoint=? WHERE order_id=?", (json.dumps(plan), sale.id)
    )
    store.recover()
    await ShopService(service.store, market).bonus_tick()
    current = store.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (sale.id,))
    assert current["state"] == "sent" and current["stock_id"] == row["stock_id"]
    assert len(attempts) == len(messages) == 2
    assert store.bonus_details(product)["available"] == 1
    assert len(store.all("SELECT id FROM finance_sale_costs WHERE stock_kind='bonus'")) == 1


async def test_ambiguous_duplicate_receipts_do_not_complete_or_continue_bonus(shop, monkeypatch):
    store, _, service = shop
    _, sale, messages, attempts, failures = await prepared(shop, monkeypatch)
    failures[1] = "after"
    await service.bonus_tick()
    messages.append(("duplicate", messages[0][1]))
    await service.bonus_tick()
    row = store.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (sale.id,))
    assert row["state"] == "uncertain"
    assert len(attempts) == 1


@pytest.mark.parametrize("stop_after_part", [0, 1])
async def test_disabling_shop_after_bonus_claim_preserves_gift_and_confirmed_parts(
    shop, monkeypatch, stop_after_part
):
    """A disabled shop must never start the next HTTP send after a DB await."""
    store, market, service = shop
    product, sale, messages, attempts, _ = await prepared(shop, monkeypatch)
    original_claim = service.store.bonus_claim_part

    async def stop_after_claim(*args, **kwargs):
        claimed = await original_claim(*args, **kwargs)
        if claimed and args[1] == stop_after_part:
            service.active = False
        return claimed

    monkeypatch.setattr(service.store, "bonus_claim_part", stop_after_claim)
    await service.bonus_tick()

    row = store.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (sale.id,))
    checkpoint = json.loads(row["checkpoint"])
    assert row["state"] == "reserved"
    assert row["stock_id"] is not None
    assert checkpoint["parts"][stop_after_part]["state"] == "queued"
    assert "baseline" not in checkpoint["parts"][stop_after_part]
    assert len(messages) == len(attempts) == stop_after_part
    if stop_after_part:
        assert checkpoint["parts"][0]["message_id"] == messages[0][0]
    assert store.bonus_details(product)["available"] == 1

    # A fresh process resumes the same gift, skipping every confirmed part.
    await ShopService(service.store, market).bonus_tick()
    completed = store.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (sale.id,))
    assert completed["state"] == "sent"
    assert completed["stock_id"] == row["stock_id"]
    assert len(messages) == len(attempts) == 2
    assert len({message_id for message_id, _ in messages}) == 2
    assert store.bonus_details(product)["available"] == 1
    assert (
        len(
            store.all(
                "SELECT id FROM finance_sale_costs WHERE deal_id=? AND stock_kind='bonus'",
                (sale.id,),
            )
        )
        == 1
    )


@pytest.mark.parametrize("short", [False, True])
async def test_disabling_shop_during_bonus_history_read_never_starts_send(shop, monkeypatch, short):
    store, market, service = shop
    product, sale, messages, attempts, _ = await prepared(shop, monkeypatch, short=short)
    started, resume = asyncio.Event(), asyncio.Event()
    original_ids = market.delivery_message_ids

    async def delayed_history(current, text):
        started.set()
        await resume.wait()
        return await original_ids(current, text)

    monkeypatch.setattr(market, "delivery_message_ids", delayed_history)
    running = asyncio.create_task(service.bonus_tick())
    try:
        await asyncio.wait_for(started.wait(), timeout=3)
        service.active = False
    finally:
        resume.set()
        await asyncio.wait_for(running, timeout=3)

    row = store.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (sale.id,))
    assert row["state"] == "reserved"
    if not short:
        assert json.loads(row["checkpoint"])["parts"][0]["state"] == "queued"
    assert messages == attempts == []
    # Text bonuses are reusable; only unique gifts consume bonus stock.
    assert store.bonus_details(product)["available"] == (2 if short else 1)

    # No new gift is reserved and no original part is replayed on restart.
    await ShopService(service.store, market).bonus_tick()
    completed = store.one("SELECT * FROM bonus_deliveries WHERE order_id=?", (sale.id,))
    assert completed["state"] == "sent"
    assert completed["stock_id"] == row["stock_id"]
    assert len(messages) == len(attempts) == (1 if short else 2)
