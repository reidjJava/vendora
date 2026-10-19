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
    original = store.finance_add_expense(
        333, "subscriptions", "Сервис", "cash", str(uuid4()), 123
    )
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
