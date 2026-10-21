"""Fixed, batch and combined inventory costing with money conservation."""

import pytest

from tests.conftest import stocked


def test_fixed_cost_is_versioned_and_zero_is_not_unknown(shop):
    store, _, _ = shop
    product = store.create_product("Лицензия", "link")
    initial = store.finance_product_cost(product)
    assert initial["mode"] == "combined"
    assert initial["fixed_cost_cents"] == 0
    fixed = store.finance_set_product_cost(product, "main", "fixed", 0, 0, 123)
    assert fixed["revision"] == 1
    assert fixed["fixed_cost_cents"] == 0
    assert store.finance_product_cost(product, "bonus")["fixed_cost_cents"] == 0
    with pytest.raises(ValueError, match="другом окне"):
        store.finance_set_product_cost(product, "main", "fixed", 20, 0, 123)
    updated = store.finance_set_product_cost(product, "main", "fixed", 25, 1, 123)
    assert updated["revision"] == 2
    assert [
        row["fixed_cost_cents"]
        for row in store.all(
            "SELECT fixed_cost_cents FROM finance_product_cost_policies "
            "WHERE product_id=? ORDER BY revision",
            (product,),
        )
    ] == [0, 25]


def test_batch_cents_are_exact_and_no_double_assignment(shop):
    store, _, _ = shop
    product = store.create_product("Аккаунты", "account")
    store.add_stock(product, ["one:pw", "two:pw", "three:pw"], 123)
    ids = [row["id"] for row in store.all("SELECT id FROM stock ORDER BY id")]
    batch = store.finance_create_batch(
        product, "main", "Закупка 3", 3, 1000, "2026-10-19", actor=123
    )
    assert batch["remaining"] == 3
    result = store.finance_assign_batch(batch["id"], ids, 123)
    assert result["remaining"] == 0
    assert [store.finance_unit_cost("main", value)["cost_cents"] for value in ids] == [
        334,
        333,
        333,
    ]
    assert (
        sum(
            row["cost_cents"]
            for row in store.all(
                "SELECT cost_cents FROM finance_unit_costs WHERE batch_id=?", (batch["id"],)
            )
        )
        == 1000
    )
    with pytest.raises(ValueError):
        store.finance_assign_batch(batch["id"], [ids[0]], 123)
    assert store.finance_overview()["expenses_cents"] == 0
    purchase = store.one(
        "SELECT id FROM finance_operations WHERE kind='purchase' AND event_key=?",
        (f"purchase:batch:{batch['id']}",),
    )
    assert purchase is not None
    postings = store.all(
        "SELECT account,debit_cents,credit_cents FROM finance_postings "
        "WHERE operation_id=? ORDER BY id",
        (purchase["id"],),
    )
    assert [(row["debit_cents"], row["credit_cents"]) for row in postings] == [(1000, 0), (0, 1000)]


@pytest.mark.parametrize("stock_kind", ["main", "bonus"])
def test_default_zero_cost_yields_to_batch_and_preserves_explicit_unknown(shop, stock_kind):
    store, _, _ = shop
    product = store.create_product("Default cost", "account")
    if stock_kind == "main":
        store.add_stock(product, ["account:password"], 123)
        table = "stock"
    else:
        store.bonus_import(product, ["gift"], 123)
        table = "bonus_stock"
    unit = store.one(f"SELECT id FROM {table}")["id"]
    assert store.finance_unit_cost(stock_kind, unit) == {
        "cost_cents": 0,
        "source": "estimated",
        "batch_id": None,
    }
    # Explicitly clearing the fallback still means the cost is unknown.
    store.finance_set_product_cost(product, stock_kind, "combined", None, 0, 123)
    assert store.finance_unit_cost(stock_kind, unit)["cost_cents"] is None
    batch = store.finance_create_batch(product, stock_kind, "Purchase", 1, 125, "2026-10-21")
    store.finance_assign_batch(batch["id"], [unit], 123)
    assert store.finance_unit_cost(stock_kind, unit)["cost_cents"] == 125


@pytest.mark.parametrize("kind", ["account", "link"])
async def test_default_zero_cost_is_captured_for_future_sales(shop, kind):
    store, _, service = shop
    product, sale = await stocked(shop, kind=kind)
    await service.process(sale.id)
    captured = store.finance_snapshot_sale_cost(sale.id)
    assert captured["cost_cents"] == 0
    assert store.finance_dashboard(7)["unpriced_count"] == 0
    saved = store.finance_set_product_cost(
        product, "main", "fixed", 250, 0, 123, apply_to_unpriced=True
    )
    assert saved["updated_deliveries"] == 0
    assert store.finance_snapshot_sale_cost(sale.id) == captured


def test_cost_priority_and_different_procurement_prices(shop):
    store, _, _ = shop
    product = store.create_product("Accounts", "account")
    store.finance_set_product_cost(product, "main", "combined", 200, 0, 123)
    store.add_stock(product, ["a:pass", "b:pass", "c:pass"], 123)
    ids = [row["id"] for row in store.all("SELECT id FROM stock ORDER BY id")]
    first = store.finance_create_batch(product, "main", "A", 1, 123, "2026-10-19", actor=123)
    second = store.finance_create_batch(product, "main", "B", 1, 999, "2026-10-19", actor=123)
    store.finance_assign_batch(first["id"], [ids[0]], 123)
    store.finance_assign_batch(second["id"], [ids[1]], 123)
    assert store.finance_unit_cost("main", ids[0]) == {
        "cost_cents": 123,
        "source": "batch",
        "batch_id": first["id"],
    }
    assert store.finance_unit_cost("main", ids[1])["cost_cents"] == 999
    assert store.finance_unit_cost("main", ids[2]) == {
        "cost_cents": 200,
        "source": "estimated",
        "batch_id": None,
    }
    config = store.finance_product_cost(product)
    store.finance_set_product_cost(product, "main", "batch", None, config["revision"], 123)
    assert store.finance_unit_cost("main", ids[2])["cost_cents"] is None


def test_bonus_costs_use_independent_inventory_and_policy(shop):
    store, _, _ = shop
    product = store.create_product("Подарок", "account")
    store.bonus_import(product, ["g1", "g2"], 123)
    store.add_stock(product, ["account:secret"], 123)
    bonus = [r["id"] for r in store.all("SELECT id FROM bonus_stock ORDER BY id")]
    normal = store.one("SELECT id FROM stock")["id"]
    store.finance_set_product_cost(product, "main", "fixed", 777, 0, 123)
    store.finance_set_product_cost(product, "bonus", "combined", 50, 0, 123)
    batch = store.finance_create_batch(product, "bonus", "Gifts", 1, 7, "2026-10-19", actor=123)
    store.finance_assign_batch(batch["id"], [bonus[0]], 123)
    assert store.finance_unit_cost("bonus", bonus[0])["cost_cents"] == 7
    assert store.finance_unit_cost("bonus", bonus[1])["cost_cents"] == 50
    assert store.finance_unit_cost("main", normal)["cost_cents"] == 777
    with pytest.raises(ValueError):
        store.finance_assign_batch(batch["id"], [normal], 123)


async def test_sale_cost_snapshot_remains_unchanged_after_policy_edit(shop):
    store, _, service = shop
    product, sale = await stocked(shop)
    store.finance_set_product_cost(product, "main", "fixed", 250, 0, 123)
    await service.process(sale.id)
    # The normal fulfillment path must have frozen the cost without an HTTP call.
    automatically_recorded = store.one(
        "SELECT * FROM finance_sale_costs WHERE deal_id=? AND stock_kind='main'",
        (sale.id,),
    )
    assert automatically_recorded is not None
    captured = store.finance_snapshot_sale_cost(sale.id)
    assert captured == automatically_recorded
    assert captured["cost_cents"] == 250
    assert captured["source"] == "fixed"
    assert store.finance_snapshot_sale_cost(sale.id) == captured
    saved = store.finance_set_product_cost(
        product, "main", "fixed", 400, 1, 123, apply_to_unpriced=True
    )
    assert saved["updated_deliveries"] == 0
    assert store.finance_snapshot_sale_cost(sale.id)["cost_cents"] == 250


async def test_batch_import_dedup_and_unknown_cost(shop):
    store, _, service = shop
    product, sale = await stocked(shop, values=["unique:pw"])
    assert store.import_stock(product, ["unique:pw"], 123)["duplicates"] == 1
    store.finance_set_product_cost(product, "main", "batch", None, 0, 123)
    await service.process(sale.id)
    cost = store.finance_snapshot_sale_cost(sale.id)
    assert cost["source"] == "unknown"
    assert cost["cost_cents"] is None
    # Unknown is never a confirmed zero and captures are not implicitly rewritten.
    store.finance_set_product_cost(product, "main", "fixed", 0, 1, 123)
    assert store.finance_snapshot_sale_cost(sale.id) == cost


def test_zero_price_batch_and_removed_stock_cost_history(shop):
    store, _, _ = shop
    product = store.create_product("Keys", "account")
    store.add_stock(product, ["a:p"], 123)
    unit = store.one("SELECT id FROM stock")["id"]
    batch = store.finance_create_batch(product, "main", "Free", 1, 0, "2026-10-19", actor=123)
    store.finance_assign_batch(batch["id"], [unit], 123)
    assert store.finance_unit_cost("main", unit)["cost_cents"] == 0
    store.clear_stock(product, 123)
    row = store.one(
        "SELECT stock_id,cost_cents FROM finance_unit_costs WHERE batch_id=?", (batch["id"],)
    )
    assert row == {"stock_id": None, "cost_cents": 0}
    assert store.finance_overview()["expenses_cents"] == 0


def test_batch_replay_does_not_create_second_purchase(shop):
    from uuid import uuid4

    store, _, _ = shop
    product = store.create_product("Ключи", "account")
    key = str(uuid4())

    def create(amount):
        return store.finance_create_batch(
            product,
            "main",
            "Загрузка",
            2,
            amount,
            "2026-10-19",
            actor=123,
            idempotency_key=key,
        )

    first = create(201)
    assert create(201)["id"] == first["id"]
    assert len(store.finance_batches(product)) == 1
    assert len(store.finance_list_operations()) == 1
    with pytest.raises(ValueError, match="уже использован"):
        create(202)
    assert len(store.finance_list_operations()) == 1


def test_fixed_mode_ignores_batch_cost_until_combined(shop):
    store, _, _ = shop
    product = store.create_product("Account", "account")
    store.add_stock(product, ["a:pw"], 123)
    unit = store.one("SELECT id FROM stock")["id"]
    batch = store.finance_create_batch(product, "main", "База", 1, 888, "2026-10-19", actor=123)
    store.finance_assign_batch(batch["id"], [unit], 123)
    store.finance_set_product_cost(product, "main", "fixed", 123, 0, 123)
    assert store.finance_unit_cost("main", unit) == {
        "cost_cents": 123,
        "source": "fixed",
        "batch_id": None,
    }
    store.finance_set_product_cost(product, "main", "combined", 123, 1, 123)
    assert store.finance_unit_cost("main", unit)["cost_cents"] == 888
    store.finance_set_product_cost(product, "main", "batch", None, 2, 123)
    assert store.finance_unit_cost("main", unit)["source"] == "batch"


def test_assignable_inventory_filters_priced_units_and_pages(shop):
    store, _, _ = shop
    product = store.create_product("Bulk", "account")
    store.add_stock(product, [f"login{i}:pw" for i in range(23)], 123)
    start = store.finance_assignable_units(product, "main")
    assert start["total"] == 23
    assert len(start["units"]) == 20
    assert start["next_offset"] == 20
    page = store.finance_assignable_units(product, "main", 20)
    assert len(page["units"]) == 3 and page["next_offset"] is None
    first = start["units"][0]["id"]
    batch = store.finance_create_batch(product, "main", "Unit", 1, 100, "2026-10-19", actor=123)
    store.finance_assign_batch(batch["id"], [first], 123)
    updated = store.finance_assignable_units(product, "main")
    assert updated["total"] == 22
    assert first not in [row["id"] for row in updated["units"]]
    with pytest.raises(ValueError):
        store.finance_assignable_units(product, "main", -1)
    with pytest.raises(ValueError):
        store.finance_assignable_units(product, "main", "3")


def test_bonus_assignable_inventory_is_separate(shop):
    store, _, _ = shop
    product = store.create_product("Bonus", "account")
    store.add_stock(product, ["main:pw"], 123)
    store.bonus_import(product, ["gift-one", "gift-two"], 123)
    bonus = store.finance_assignable_units(product, "bonus")
    assert bonus["total"] == 2
    main = store.finance_assignable_units(product, "main")
    assert main["total"] == 1
    assert "cipher" not in str(bonus)


@pytest.mark.asyncio
async def test_cost_is_not_snapshotted_before_confirmed_send(shop, monkeypatch):
    """If Playerok accepts the message but the DB commit fails, reconcile once."""
    store, market, service = shop
    product, sale = await stocked(shop)
    store.finance_set_product_cost(product, "main", "fixed", 125, 0, 123)
    original = store._finance_capture_sale_cost_locked

    def fail_capture(deal_id, kind):
        raise RuntimeError("finance write failed")

    monkeypatch.setattr(store, "_finance_capture_sale_cost_locked", fail_capture)
    with pytest.raises(RuntimeError, match="finance write failed"):
        await service.process(sale.id)

    assert store.order(sale.id)["state"] == "sending"
    assert store.one("SELECT id FROM finance_sale_costs WHERE deal_id=?", (sale.id,)) is None
    assert (
        store.one("SELECT state FROM stock WHERE id=?", (store.order(sale.id)["stock_id"],))[
            "state"
        ]
        == "reserved"
    )

    monkeypatch.setattr(store, "_finance_capture_sale_cost_locked", original)
    await service.process(sale.id)
    assert store.order(sale.id)["state"] == "delivered"
    assert len(store.all("SELECT id FROM finance_sale_costs WHERE deal_id=?", (sale.id,))) == 1
    assert store.finance_snapshot_sale_cost(sale.id)["cost_cents"] == 125
    assert await market.delivery_message_ids(
        sale, store.vault.decrypt(store.order(sale.id)["delivery_cipher"])
    ) == [f"message-{sale.id}"]


@pytest.mark.asyncio
async def test_bonus_delivery_captures_independent_cost_exactly_once(shop):
    from shopbot.bonuses import DEFAULT_BONUS_TEMPLATE

    store, market, service = shop
    product, _ = await stocked(shop)
    settings = store.bonus_details(product)
    store.bonus_configure(
        product,
        {
            "enabled": True,
            "trigger": "purchase",
            "kind": "unique",
            "template": DEFAULT_BONUS_TEMPLATE,
            "payload": "",
        },
        settings["revision"],
        123,
    )
    store.bonus_import(product, ["gift-a", "gift-b"], 123)
    bonus_id = store.one("SELECT id FROM bonus_stock ORDER BY id")["id"]
    batch = store.finance_create_batch(product, "bonus", "Gifts", 1, 73, "2026-10-20", actor=123)
    store.finance_assign_batch(batch["id"], [bonus_id], 123)
    store.finance_set_product_cost(product, "main", "fixed", 500, 0, 123)
    store.finance_set_product_cost(product, "bonus", "combined", 100, 0, 123)

    # Only purchases made AFTER rule activation qualify for a bonus.
    sale = await market.create_sale(f"demo:product-{product}")
    store.observe(sale)
    await service.process(sale.id)
    assert (
        store.one(
            "SELECT cost_cents FROM finance_sale_costs WHERE deal_id=? AND stock_kind='main'",
            (sale.id,),
        )["cost_cents"]
        == 500
    )
    assert (
        store.one(
            "SELECT id FROM finance_sale_costs WHERE deal_id=? AND stock_kind='bonus'",
            (sale.id,),
        )
        is None
    )

    await service.bonus_tick()
    snapshot = store.one(
        "SELECT * FROM finance_sale_costs WHERE deal_id=? AND stock_kind='bonus'",
        (sale.id,),
    )
    assert snapshot["cost_cents"] == 73
    assert snapshot["source"] == "batch"
    assert snapshot["unit_id"] == bonus_id

    store.finance_set_product_cost(product, "bonus", "fixed", 999, 1, 123)
    await service.bonus_tick()
    assert store.finance_snapshot_sale_cost(sale.id, "bonus") == snapshot
    assert len(store.all("SELECT id FROM finance_sale_costs WHERE deal_id=?", (sale.id,))) == 2


@pytest.mark.asyncio
async def test_manual_bonus_confirmation_freezes_cost(shop):
    from shopbot.bonuses import DEFAULT_BONUS_TEMPLATE

    store, market, service = shop
    product, _ = await stocked(shop)
    previous = store.bonus_details(product)
    store.bonus_configure(
        product,
        {
            "enabled": True,
            "trigger": "purchase",
            "kind": "manual",
            "template": DEFAULT_BONUS_TEMPLATE,
            "payload": "Передать вручную",
        },
        previous["revision"],
        123,
    )
    store.finance_set_product_cost(product, "bonus", "fixed", 88, 0, 123)
    # Only purchases made AFTER rule activation qualify for a bonus.
    sale = await market.create_sale(f"demo:product-{product}")
    store.observe(sale)
    await service.process(sale.id)
    await service.bonus_tick()
    assert (
        store.one(
            "SELECT id FROM finance_sale_costs WHERE deal_id=? AND stock_kind='bonus'",
            (sale.id,),
        )
        is None
    )
    store.bonus_complete_manual(product, sale.id, 123)
    assert store.finance_snapshot_sale_cost(sale.id, "bonus")["cost_cents"] == 88
    assert store.finance_snapshot_sale_cost(sale.id, "bonus")["unit_id"] is None


@pytest.mark.asyncio
async def test_link_delivery_automatically_uses_fixed_cost_without_stock(shop):
    store, _, service = shop
    product, sale = await stocked(shop, kind="link")
    store.finance_set_product_cost(product, "main", "fixed", 0, 0, 123)
    await service.process(sale.id)
    row = store.one(
        "SELECT cost_cents,source,unit_id FROM finance_sale_costs WHERE deal_id=?",
        (sale.id,),
    )
    assert row == {"cost_cents": 0, "source": "fixed", "unit_id": None}


@pytest.mark.asyncio
async def test_delivery_cost_audit_keeps_provenance_and_unknowns(shop):
    store, market, service = shop
    product, first = await stocked(shop)
    store.finance_set_product_cost(product, "main", "combined", 25, 0, 123)
    available = [row["id"] for row in store.all("SELECT id FROM stock ORDER BY id")]
    batch = store.finance_create_batch(product, "main", "One", 1, 123, "2026-10-20")
    store.finance_assign_batch(batch["id"], [available[0]], 123)
    await service.process(first.id)
    second = await market.create_sale(first.item_id)
    store.observe(second)
    await service.process(second.id)

    unknown_product, free = await stocked(shop, kind="link")
    store.finance_set_product_cost(unknown_product, "main", "batch", None, 0, 123)
    await service.process(free.id)
    fixed_product, fixed = await stocked(shop, kind="link")
    store.finance_set_product_cost(fixed_product, "main", "fixed", 0, 0, 123)
    await service.process(fixed.id)

    report = store.finance_delivery_costs(2, 1)
    assert report["total"] == 4
    assert len(report["entries"]) == 2
    assert report["scope"] == "captured_deliveries_only"
    assert report["history_complete"] is False
    assert report["by_source"] == {
        "batch": {"count": 1, "cents": 123},
        "fixed": {"count": 1, "cents": 0},
        "estimated": {"count": 1, "cents": 25},
        "unknown": {"count": 1, "cents": 0},
    }
    assert all(
        set(row)
        == {
            "deal_id",
            "stock_kind",
            "cost_cents",
            "source",
            "captured_at",
            "product_name",
            "cost_revision",
        }
        for row in report["entries"]
    )
    assert any(
        row["source"] == "unknown" and row["cost_cents"] is None
        for row in store.finance_delivery_costs()["entries"]
    )
    with pytest.raises(ValueError):
        store.finance_delivery_costs(0, 0)
    with pytest.raises(ValueError):
        store.finance_delivery_costs(10, -1)
