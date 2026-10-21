from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from shopbot.domain import Sale


def test_dashboard_uses_postings_and_reversal_dates_not_paginated_operations(shop, monkeypatch):
    store, _, _ = shop
    today = datetime.now(UTC).date()

    def expense(amount, category, when):
        monkeypatch.setattr("shopbot.finance.ledger.utcnow", lambda: when + "T12:00:00+00:00")
        return store.finance_add_expense(amount, category, "private memo", "cash", str(uuid4()))

    old = expense(500, "other", (today - timedelta(days=40)).isoformat())
    expense(12025, "advertising", (today - timedelta(days=1)).isoformat())
    # More than the audit list's page size: the graph must include all postings.
    for _ in range(60):
        expense(10, "subscriptions", today.isoformat())
    store.finance_reverse_expense(old["id"])
    product = store.create_product("Product", "account")
    store.finance_create_batch(
        product, "main", "Purchase", 1, 900, today.isoformat(), "", "cash", 123
    )
    data = store.finance_dashboard(7)
    assert len(data["daily"]) == 7
    assert data["daily"][-2]["expenses_cents"] == 12025
    assert data["daily"][-1]["expenses_cents"] == 100
    assert data["expenses_cents"] == 12125
    assert {row["category"]: row["cents"] for row in data["categories"]} == {
        "advertising": 12025,
        "subscriptions": 600,
        "other": -500,
    }
    assert data["revenue_cents"] is None and data["profit_cents"] is None
    assert "private memo" not in repr(data)


def test_dashboard_keeps_unknown_estimated_and_zero_costs_distinct(shop):
    store, _, _ = shop
    today = datetime.now(UTC).date()
    for index, (source, cost, days_ago) in enumerate(
        [
            ("batch", 101, 0),
            ("fixed", 0, 0),
            ("estimated", 55, 0),
            ("unknown", None, 0),
            ("batch", 999, 40),
        ]
    ):
        when = (today - timedelta(days=days_ago)).isoformat() + "T12:00:00+00:00"
        deal = f"cost-{index}"
        store.observe(Sale(deal, "lot", "private-chat", "private-buyer", 10, "PAID", when, True))
        store.db.execute(
            "INSERT INTO finance_sale_costs(deal_id,stock_kind,cost_cents,source,captured_at) "
            "VALUES (?,?,?,?,?)",
            (deal, "bonus" if index == 1 else "main", cost, source, when),
        )
    data = store.finance_dashboard(30)
    assert data["delivery_count"] == 4
    assert data["cost_cents"] == 156
    assert data["estimated_cost_cents"] == 55
    assert data["unpriced_count"] == 1
    assert data["daily"][-1]["unpriced_count"] == 1
    assert data["history_complete"] is False
    assert "private-buyer" not in repr(data) and "private-chat" not in repr(data)
    assert store.finance_dashboard(90)["cost_cents"] == 1155


@pytest.mark.parametrize("days", [True, 0, 1, 365, -7, "30", 30.0])
def test_dashboard_rejects_unsupported_periods(shop, days):
    with pytest.raises(ValueError):
        shop[0].finance_dashboard(days)


def test_dashboard_empty_period_is_a_cost_report_not_zero_profit(shop):
    data = shop[0].finance_dashboard(7)
    assert data["expenses_cents"] == data["cost_cents"] == data["unpriced_count"] == 0
    assert all(point["expenses_cents"] == point["cost_cents"] == 0 for point in data["daily"])
    assert data["profit_cents"] is None and data["revenue_cents"] is None


def test_moscow_report_uses_local_midnight_for_expenses_costs_and_period(shop, monkeypatch):
    store, _, _ = shop

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 10, 22, 22, 30, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr("shopbot.finance.ledger.datetime", Clock)
    for amount, stamp in (
        (1, "2026-10-16T20:59:59+00:00"),
        (100, "2026-10-16T21:00:00+00:00"),
        (200, "2026-10-18T20:59:59+00:00"),
        (300, "2026-10-18T21:00:00+00:00"),
        (400, "2026-10-22T21:00:00+00:00"),
        (800, "2026-10-23T21:00:00+00:00"),
    ):
        monkeypatch.setattr("shopbot.finance.ledger.utcnow", lambda stamp=stamp: stamp)
        store.finance_add_expense(amount, "other", "", "cash", str(uuid4()))
    for deal in ("priced", "unrecorded"):
        store.observe(
            Sale(deal, "lot", "chat", "Buyer", 90, "CONFIRMED", "2026-10-18T21:50:01+00:00", True)
        )
        store.state(deal, "delivered")
    store.db.execute(
        "INSERT INTO finance_sale_costs(deal_id,stock_kind,cost_cents,source,captured_at) "
        "VALUES ('priced','main',2000,'fixed','2026-10-18T21:50:01+00:00')"
    )
    report = store.finance_dashboard(7, timezone_name="Europe/Moscow")
    assert (report["start"], report["end"], report["timezone"]) == (
        "2026-10-17",
        "2026-10-23",
        "Europe/Moscow",
    )
    assert report["expenses_cents"] == 1000
    assert report["categories"] == [{"category": "other", "cents": 1000}]
    days = {row["day"]: row for row in report["daily"]}
    assert days["2026-10-17"]["expenses_cents"] == 100
    assert days["2026-10-18"]["expenses_cents"] == 200
    assert days["2026-10-19"]["expenses_cents"] == 300
    assert days["2026-10-19"]["cost_cents"] == 2000
    assert days["2026-10-19"]["unpriced_count"] == 1
    assert days["2026-10-23"]["expenses_cents"] == 400


@pytest.mark.parametrize("reversed_first", [False, True])
def test_deleted_expense_corrects_original_period_without_negative_cost_today(
    shop, monkeypatch, reversed_first
):
    store, _, _ = shop
    old = (datetime.now(UTC).date() - timedelta(days=40)).isoformat()
    with monkeypatch.context() as patch:
        patch.setattr("shopbot.finance.ledger.utcnow", lambda: old + "T12:00:00+00:00")
        expense = store.finance_add_expense(500, "other", "Old error", "cash", str(uuid4()))
    assert store.finance_dashboard(90)["expenses_cents"] == 500
    if reversed_first:
        store.finance_reverse_expense(expense["id"], 123)
        assert store.finance_dashboard(7)["expenses_cents"] == -500
    store.finance_delete_expense(expense["id"], 123)
    for days in (7, 30, 90):
        report = store.finance_dashboard(days)
        assert report["expenses_cents"] == 0
        assert all(point["expenses_cents"] == 0 for point in report["daily"])
        assert report["categories"] == []
    assert store.finance_list_operations() == []
    assert store.finance_overview()["expenses_cents"] == 0
