"""Finance foundation: integer money, replay protection, balanced immutable postings."""

from uuid import uuid4

import pytest

from shopbot.finance.money import rubles_to_cents, validate_cents


@pytest.mark.parametrize(
    ("rubles", "expected"),
    [("0", 0), ("1", 100), ("0.01", 1), ("25.99", 2599), ("100.00", 10000)],
)
def test_precise_money(rubles, expected):
    assert rubles_to_cents(rubles) == expected


@pytest.mark.parametrize("value", [0.015, "1.001", "-2", "NaN", "Infinity", True, 1.25])
def test_money_rejects_inexact_untrusted_inputs(value):
    with pytest.raises(ValueError):
        rubles_to_cents(value)


@pytest.mark.parametrize("value", [True, 0, -1, 2**63, 1.2, "100"])
def test_expense_amount_is_positive_integer_kopecks(value):
    with pytest.raises(ValueError):
        validate_cents(value, positive=True)


def test_manual_expense_is_balanced_and_idempotent(shop):
    store, _, _ = shop
    key = str(uuid4())
    args = (1255, "advertising", "Размещение рекламы", "cash", key, 123)
    first = store.finance_add_expense(*args)
    second = store.finance_add_expense(*args)
    assert first["id"] == second["id"]
    assert first["amount_cents"] == 1255
    assert first["source"] == "manual"
    assert first["status"] == "confirmed"
    assert first["postings"] == [
        {"account": "operating_expense", "debit_cents": 1255, "credit_cents": 0},
        {"account": "cash", "debit_cents": 0, "credit_cents": 1255},
    ]
    assert store.finance_overview() == {
        "revenue_cents": None,
        "profit_cents": None,
        "expenses_cents": 1255,
        "sales_count": None,
        "reconciliation": "not_synced",
        "has_sales_events": False,
    }
    with pytest.raises(ValueError, match="уже использован"):
        store.finance_add_expense(2500, "advertising", "", "cash", key, 123)
    assert len(store.finance_list_operations()) == 1


def test_reversal_compensates_without_mutating_original(shop):
    store, _, _ = shop
    original = store.finance_add_expense(333, "subscriptions", "Сервис", "cash", str(uuid4()), 123)
    reversed_row = store.finance_reverse_expense(original["id"], 123)
    assert reversed_row["reversal_of"] == original["id"]
    assert reversed_row["kind"] == "reversal"
    assert store.finance_reverse_expense(original["id"], 123)["id"] == reversed_row["id"]
    assert store.finance_operation(original["id"]) == original
    assert sum(row["debit_cents"] for row in reversed_row["postings"]) == 333
    assert sum(row["credit_cents"] for row in reversed_row["postings"]) == 333
    assert store.finance_overview()["expenses_cents"] == 0
    with pytest.raises(ValueError):
        store.finance_reverse_expense(reversed_row["id"], 123)


def test_invalid_expense_creates_no_postings(shop):
    store, _, _ = shop
    key = str(uuid4())
    for category, account in (("unknown", "cash"), ("other", "nonexistent")):
        with pytest.raises(ValueError):
            store.finance_add_expense(100, category, "", account, key, 123)
    assert not store.finance_list_operations()
    assert store.all("SELECT * FROM finance_postings") == []


def test_delete_expense_preserves_evidence_and_replay_does_not_restore_it(shop):
    store, _, _ = shop
    args = (333, "services", "Ошибочная запись", "cash", str(uuid4()), 123)
    original = store.finance_add_expense(*args)
    remaining = store.finance_add_expense(100, "other", "", "cash", str(uuid4()), 123)
    expected = {"deleted": True, "operation_id": original["id"]}
    assert store.finance_delete_expense(original["id"], 123) == expected
    assert store.finance_delete_expense(original["id"], 123) == expected
    assert store.finance_add_expense(*args) == original
    assert store.finance_operation(original["id"]) == original
    assert store.finance_list_operations(limit=1) == [remaining]
    assert store.finance_overview()["expenses_cents"] == 100
    deleted = store.all("SELECT * FROM finance_expense_deletions")
    assert len(deleted) == 1 and deleted[0]["actor_id"] == 123
    assert (
        store.one("SELECT COUNT(*) AS n FROM audit WHERE action='finance.expense.delete'")["n"] == 1
    )
    with pytest.raises(ValueError, match="удалён"):
        store.finance_reverse_expense(original["id"], 123)


@pytest.mark.parametrize("operation_id", [True, 0, -1, "1", 1.0, 999])
def test_delete_expense_rejects_invalid_or_missing_operation(shop, operation_id):
    with pytest.raises(ValueError):
        shop[0].finance_delete_expense(operation_id, 123)
    assert shop[0].all("SELECT * FROM finance_expense_deletions") == []


def test_delete_expense_rejects_purchase_and_reversal(shop):
    store, _, _ = shop
    product = store.create_product("Product", "account")
    store.finance_create_batch(product, "main", "Purchase", 1, 300, "2026-10-20")
    purchase = store.finance_list_operations()[0]
    with pytest.raises(ValueError, match="ручной расход"):
        store.finance_delete_expense(purchase["id"], 123)
    expense = store.finance_add_expense(100, "other", "", "cash", str(uuid4()), 123)
    reversal = store.finance_reverse_expense(expense["id"], 123)
    with pytest.raises(ValueError, match="ручной расход"):
        store.finance_delete_expense(reversal["id"], 123)


def test_pagination_and_no_assumed_sales(shop):
    store, _, _ = shop
    for x in range(4):
        store.finance_add_expense(
            100 + x, "other", f"Тест {x}", "playerok_receivable", str(uuid4()), 123
        )
    page = store.finance_list_operations(limit=2, offset=1)
    assert len(page) == 2
    assert page[0]["id"] > page[1]["id"]
    with pytest.raises(ValueError):
        store.finance_list_operations(limit=101)
    assert store.finance_overview()["revenue_cents"] is None


def test_promotion_audit_separates_tariffs_from_verified_wallet_expenses(shop):
    from shopbot.domain import utcnow

    store, _, _ = shop
    product = store.create_product("Товар", "account")
    store.bind(product, "local-promo-item", "Тестовый лот", 123)
    listing = store.listings(product)[0]
    for cost, state in (
        (325, "succeeded"),
        (700, "uncertain"),
        (210, "reserved"),
        (99, "failed"),
    ):
        store.db.execute(
            "INSERT INTO promotions(listing_id,cost,state,created_at) VALUES (?,?,?,?)",
            (listing["id"], cost, state, utcnow()),
        )

    result = store.finance_promotion_audit(limit=2, offset=1)
    assert result["total"] == 4
    assert len(result["entries"]) == 2
    assert result["payment_verified"] is False
    assert result["by_state"] == {
        "reserved": {"count": 1, "tariff_cents": 210},
        "uncertain": {"count": 1, "tariff_cents": 700},
        "succeeded": {"count": 1, "tariff_cents": 325},
        "failed": {"count": 1, "tariff_cents": 99},
    }
    assert all(
        set(entry) == {"id", "tariff_cents", "state", "created_at", "listing_name"}
        for entry in result["entries"]
    )
    assert store.finance_list_operations() == []
    assert store.finance_overview()["expenses_cents"] == 0
    assert store.finance_overview()["profit_cents"] is None
    for args in ((0, 0), (101, 0), (50, -1), ("20", 0)):
        with pytest.raises(ValueError):
            store.finance_promotion_audit(*args)
