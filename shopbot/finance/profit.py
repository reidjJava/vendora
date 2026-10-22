"""Preliminary results from completed sales and frozen delivery costs.

SELL/IN.value is the seller's receipt AFTER commission (owner-confirmed example:
buyer paid 90 RUB, wallet received 72 RUB, 2026-10-20). The fee is informational:
never subtract it again. This report is not a bank reconciliation or a closed period.
"""

import json
from collections import defaultdict
from datetime import datetime, timedelta

from ..domain import utcnow
from .calendar import report_day as _day
from .calendar import report_timezone
from .extra_deliveries import ALL_SALE_COSTS
from .promotion_costs import PROMOTION_TYPES, promotion_allocations


class ProfitOperations:
    def finance_match_wallet_cost(
        self,
        kind: str,
        target: str,
        transaction_id: str,
        confirmed: bool,
        actor: int = 0,
        *,
        expected_target=None,
    ) -> dict:
        """Owner explicitly confirms a refund or promotion; no matching by amount/date."""
        if kind not in {"refund", "promotion"} or confirmed is not True:
            raise ValueError("Проверьте операцию на Playerok и подтвердите её связь.")
        if not isinstance(transaction_id, str) or not 1 <= len(transaction_id) <= 128:
            raise ValueError("Некорректная транзакция.")
        with self.transaction():
            event = self.one(
                "SELECT e.* FROM finance_wallet_events e "
                "JOIN finance_wallet_heads h ON h.event_id=e.id WHERE h.transaction_id=?",
                (transaction_id,),
            )
            if not event or event["status"] != "CONFIRMED" or event["direction"] != "OUT":
                raise ValueError("Нужно подтверждённое списание из кошелька этого магазина.")
            if event["value_cents"] is None or _day(event["completed_at"]) is None:
                raise ValueError("Сумма или дата списания не подтверждены.")
            if kind == "refund":
                table, column = "finance_refund_matches", "deal_id"
                if event["operation"] != "REFUND":
                    raise ValueError("Эта транзакция не является возвратом.")
                if event["fee_cents"] != 0:
                    raise ValueError("Комиссия возврата неизвестна или требует отдельной сверки.")
                sale = self.one(
                    "SELECT e.* FROM finance_wallet_matches m "
                    "JOIN orders o ON o.id=m.deal_id "
                    "JOIN finance_wallet_heads h ON h.transaction_id=m.transaction_id "
                    "JOIN finance_wallet_events e ON e.id=h.event_id "
                    "WHERE m.deal_id=? AND e.operation='SELL' AND e.direction='IN'",
                    (target,),
                )
                if not sale:
                    raise ValueError("Сначала сверьте продажу этой сделки с кошельком.")
                if sale["status"] != "CONFIRMED" or sale["value_cents"] is None:
                    raise ValueError("Продажа отменена или требует дополнительной сверки.")
                refunds = self.one(
                    "SELECT COALESCE(SUM(e.value_cents),0) AS cents "
                    "FROM finance_refund_matches m "
                    "JOIN finance_wallet_heads h ON h.transaction_id=m.transaction_id "
                    "JOIN finance_wallet_events e ON e.id=h.event_id "
                    "WHERE m.deal_id=? AND m.transaction_id<>? AND e.status='CONFIRMED'",
                    (target, transaction_id),
                )
                if int(refunds["cents"]) + event["value_cents"] > sale["value_cents"]:
                    raise ValueError("Возвраты превышают поступление по продаже. Проверьте связь.")
            else:
                table, column = "finance_promotion_matches", "promotion_id"
                try:
                    target = int(target)
                except (ValueError, TypeError) as exc:
                    raise ValueError("Укажите номер поднятия.") from exc
                promotion = self.one("SELECT cost,state FROM promotions WHERE id=?", (target,))
                if not promotion or promotion["state"] != "succeeded":
                    raise ValueError("Поднятие не подтверждено как выполненное в этом магазине.")
                if event["operation"] not in PROMOTION_TYPES:
                    raise ValueError("Транзакция не относится к продвижению.")
                if event["fee_cents"] != 0 or event["value_cents"] != promotion["cost"]:
                    raise ValueError("Списание отличается от тарифа или комиссия требует проверки.")
                other = self.one(
                    "SELECT transaction_id FROM finance_promotion_matches WHERE promotion_id=?",
                    (target,),
                )
                if other and other["transaction_id"] != transaction_id:
                    raise ValueError("Поднятие уже связано с другим списанием.")
            previous = self.one(
                f"SELECT {column} AS target FROM {table} WHERE transaction_id=?", (transaction_id,)
            )
            if previous:
                if previous["target"] != target:
                    if expected_target is None or str(expected_target) != str(previous["target"]):
                        raise ValueError("Связь уже изменена. Обновите данные перед исправлением.")
                    self.db.execute(
                        f"UPDATE {table} SET {column}=?,actor_id=?,matched_at=? "
                        "WHERE transaction_id=?",
                        (target, actor, utcnow(), transaction_id),
                    )
                    self.audit(
                        actor,
                        "finance." + kind + ".rematch",
                        json.dumps(
                            {
                                "transaction_id": transaction_id,
                                "previous": previous["target"],
                                "target": target,
                            }
                        ),
                    )
            else:
                self.db.execute(
                    f"INSERT INTO {table}(transaction_id,{column},actor_id,matched_at) "
                    "VALUES (?,?,?,?)",
                    (transaction_id, target, actor, utcnow()),
                )
                self.audit(actor, "finance." + kind + ".match", transaction_id)
            return {"transaction_id": transaction_id, "target": target, "source": "owner_confirmed"}

    def finance_unmatch_wallet_cost(
        self, kind, transaction_id, expected_target, confirmed, actor=0
    ):
        if kind not in {"refund", "promotion"} or confirmed is not True:
            raise ValueError("Подтвердите удаление связи.")
        table, column = (
            ("finance_refund_matches", "deal_id")
            if kind == "refund"
            else ("finance_promotion_matches", "promotion_id")
        )
        with self.transaction():
            previous = self.one(
                f"SELECT {column} AS target FROM {table} WHERE transaction_id=?", (transaction_id,)
            )
            if previous:
                if str(expected_target) != str(previous["target"]):
                    raise ValueError("Связь уже изменена. Обновите данные.")
                self.db.execute(f"DELETE FROM {table} WHERE transaction_id=?", (transaction_id,))
                self.audit(
                    actor,
                    "finance." + kind + ".unmatch",
                    json.dumps(
                        {
                            "transaction_id": transaction_id,
                            "previous": previous["target"],
                        }
                    ),
                )
            return {"removed": previous is not None, "transaction_id": transaction_id}

    def finance_profit_period(
        self, start: str, end: str, expenses: dict[str, int], *, timezone_name: str = "UTC"
    ) -> dict:
        """All arithmetic uses integer kopecks; missing evidence blocks a complete result."""
        tz = report_timezone(timezone_name)

        def day_of(value):
            return _day(value, tz)

        first, last = datetime.fromisoformat(start).date(), datetime.fromisoformat(end).date()
        daily = {
            (first + timedelta(days=i)).isoformat(): {
                "net_receipts_cents": 0,
                "pending_receipts_cents": 0,
                "refunds_cents": 0,
                "sale_cost_cents": 0,
                "replacement_cost_cents": 0,
                "promotion_cents": 0,
                "cancelled_promotion_cents": 0,
                "calculated_net_sales_cents": 0,
                "calculated_promotion_cents": 0,
                "calculated_refunds_cents": 0,
                "settled_sales_count": 0,
                "calculated_sales_count": 0,
                "known_profit_cents": -expenses.get((first + timedelta(days=i)).isoformat(), 0),
                "incomplete": False,
            }
            for i in range((last - first).days + 1)
        }
        issues = defaultdict(int)
        latest = self.all(
            "SELECT e.*,h.checked_at AS head_checked_at,m.deal_id,m.deal_status,"
            "COALESCE(e.listing_item_id,(SELECT previous.listing_item_id "
            "FROM finance_wallet_events previous WHERE previous.transaction_id=e.transaction_id "
            "AND previous.listing_item_id IS NOT NULL ORDER BY previous.id DESC LIMIT 1)) "
            "AS original_listing_id,"
            "COALESCE(m.deal_confirmed_at,c.confirmed_at) AS deal_confirmed_at,"
            "o.product_id,o.item_id,o.item_name,o.market_status,o.created_at AS order_created_at,"
            "p.name AS product_name "
            "FROM finance_wallet_heads h JOIN finance_wallet_events e ON e.id=h.event_id "
            "LEFT JOIN finance_wallet_matches m ON m.transaction_id=e.transaction_id "
            "LEFT JOIN finance_deal_confirmations c ON c.transaction_id=m.transaction_id "
            "LEFT JOIN orders o ON o.id=m.deal_id "
            "LEFT JOIN products p ON p.id=o.product_id"
        )
        by_deal = {row["deal_id"]: row for row in latest if row["deal_id"]}
        promotion_links = promotion_allocations(
            latest,
            self.all("SELECT id,item_id,created_at FROM orders"),
            {
                row["transaction_id"]: row["item_id"]
                for row in self.all(
                    "SELECT m.transaction_id,l.item_id FROM finance_promotion_matches m "
                    "JOIN promotions p ON p.id=m.promotion_id "
                    "JOIN listings l ON l.id=p.listing_id"
                )
            },
        )
        promotion_by_deal = defaultdict(list)
        for row in latest:
            link = promotion_links.get(row["transaction_id"])
            if link and link["purchase"] and link["purchase"]["deal_id"]:
                promotion_by_deal[link["purchase"]["deal_id"]].append(row)
        replacements = {
            # PostgreSQL SUM(bigint) is numeric/Decimal; API money stays integer kopecks.
            row["deal_id"]: int(row["cost"])
            for row in self.all(
                "SELECT x.deal_id,SUM((x.quantity-x.returned_quantity)*x.unit_cost_cents) AS cost "
                "FROM finance_extra_deliveries x JOIN orders o ON o.id=x.deal_id "
                "WHERE x.kind='replacement' GROUP BY x.deal_id"
            )
        }
        costs = defaultdict(dict)
        for row in self.all(
            f"SELECT c.deal_id,c.stock_kind,c.cost_cents,c.source FROM {ALL_SALE_COSTS} c "
            "JOIN orders o ON o.id=c.deal_id"
        ):
            costs[row["deal_id"]][row["stock_kind"]] = row
        bonuses = {
            row["order_id"]
            for row in self.all(
                "SELECT b.order_id FROM bonus_deliveries b "
                "JOIN orders o ON o.id=b.order_id WHERE b.state='sent'"
            )
        }
        refunds = {
            row["transaction_id"]: row["deal_id"]
            for row in self.all("SELECT transaction_id,deal_id FROM finance_refund_matches")
        }
        refund_totals = defaultdict(int)
        for item in latest:
            deal = refunds.get(item["transaction_id"])
            if (
                deal
                and item["operation"] == "REFUND"
                and item["direction"] == "OUT"
                and item["status"] == "CONFIRMED"
                and item["value_cents"] is not None
            ):
                refund_totals[deal] += item["value_cents"]
        # Only a rolled-back sale needs its previous confirmed receipt. Ordinary
        # sales already carry the evidence in their current head.
        prior = {}
        if any(
            row["status"] == "ROLLED_BACK"
            and row["operation"] == "SELL"
            and row["direction"] == "IN"
            for row in latest
        ):
            prior = {
                row["transaction_id"]: row
                for row in self.all(
                    "SELECT e.* FROM finance_wallet_heads h "
                    "JOIN finance_wallet_events current ON current.id=h.event_id "
                    "JOIN finance_wallet_events e ON e.id=("
                    "SELECT MAX(previous.id) FROM finance_wallet_events previous "
                    "WHERE previous.transaction_id=h.transaction_id "
                    "AND previous.status='CONFIRMED') "
                    "WHERE current.status='ROLLED_BACK' "
                    "AND current.operation='SELL' AND current.direction='IN'"
                )
            }
        products = {}
        excluded_products = {}
        counted_sales = set()
        valid_sales = set()
        excluded_receipt_deals = set()
        known_activity = False
        fee_total, fee_missing = 0, False
        estimated_cost = 0
        receipt_missing = False
        used_deal_confirmation = False
        recognised_promotions = set()
        deferred_promotion = 0
        unallocated_promotion = 0

        informational = {
            "estimated_costs",
            "observed_rollback_dates",
            "unconfirmed_receipts",
            "unverified_promotions",
        }

        def issue(name, day=None):
            issues[name] += 1
            if day in daily and name not in informational:
                daily[day]["incomplete"] = True

        def product(row):
            key = (
                ("product", row["product_id"])
                if row["product_id"] is not None
                else ("item", row["item_id"])
            )
            excluded = (
                row.get("status") in {"ROLLED_BACK", "CANCELLED", "FAILED"}
                or row.get("market_status") in {"ROLLED_BACK", "FAILED"}
                or refund_totals.get(row.get("deal_id", row.get("id")), 0) > 0
            )
            deal_id = row.get("deal_id", row.get("id"))
            spent = any(
                item["cost_cents"] is None or item["cost_cents"] > 0
                for item in costs[deal_id].values()
            ) or bool(promotion_by_deal[deal_id])
            target = excluded_products if excluded and not spent else products
            if key not in target:
                target[key] = {
                    "product_id": row["product_id"],
                    "name": row["product_name"] or row["item_name"] or "Товар без названия",
                    "sales_count": 0,
                    "settled_sales_count": 0,
                    "calculated_sales_count": 0,
                    "pending_sales_count": 0,
                    "pending_wallet_sales_count": 0,
                    "cancelled_sales_count": 0,
                    "unmatched_sales_count": 0,
                    "net_receipts_cents": 0,
                    "refunds_cents": 0,
                    "cost_cents": 0,
                    "replacement_cost_cents": 0,
                    "promotion_cents": 0,
                    "known_profit_cents": 0,
                    "missing_cost_count": 0,
                }
            return target[key]

        def record_promotions(deal_id, day, entry, *, cancelled=False, include_in_profit=True):
            nonlocal known_activity
            for charge in promotion_by_deal[deal_id]:
                recognised_promotions.add(charge["transaction_id"])
                if day_of(charge["completed_at"]) is None:
                    issue("unknown_cost_dates", day)
                elif charge["value_cents"] is None:
                    issue("unknown_promotion_amounts", day)
                elif charge["fee_cents"] != 0:
                    issue("unknown_promotion_fees", day)
                else:
                    value = charge["value_cents"]
                    daily[day]["promotion_cents"] += value
                    if cancelled:
                        daily[day]["cancelled_promotion_cents"] += value
                    entry["promotion_cents"] += value
                    if include_in_profit:
                        daily[day]["calculated_promotion_cents"] += value
                        daily[day]["known_profit_cents"] -= value
                        entry["known_profit_cents"] -= value
                        known_activity = True

        def record_loss(row, day, deal_id):
            nonlocal known_activity
            entry = product(row)
            entry["cancelled_sales_count"] += 1
            record_promotions(deal_id, day, entry, cancelled=True)
            required = ["main"] + (["bonus"] if deal_id in bonuses else [])
            snapshots = [costs[deal_id].get(kind) for kind in required]
            snapshots += [
                item for kind, item in costs[deal_id].items() if kind.startswith("extra-")
            ]
            if not all(item and item["cost_cents"] is not None for item in snapshots):
                entry["missing_cost_count"] += 1
                issue("missing_costs", day)
                return
            cost = sum(item["cost_cents"] for item in snapshots)
            daily[day]["sale_cost_cents"] += cost
            daily[day]["replacement_cost_cents"] += replacements.get(deal_id, 0)
            daily[day]["known_profit_cents"] -= cost
            entry["cost_cents"] += cost
            entry["replacement_cost_cents"] += replacements.get(deal_id, 0)
            entry["known_profit_cents"] -= cost
            known_activity = known_activity or cost > 0

        for row in latest:
            if row["operation"] != "SELL" or row["direction"] != "IN":
                continue
            confirmed_day = day_of(row["deal_confirmed_at"])
            confirmed_sale = confirmed_day is not None and row["status"] in {
                "PENDING",
                "PROCESSING",
                "CONFIRMED",
                "ROLLED_BACK",
            }
            buyer_unconfirmed = (
                row["deal_status"] in {"PENDING", "PAID", "SENT"} and not confirmed_sale
            )
            base = (
                row
                if row["status"] == "CONFIRMED" and not buyer_unconfirmed
                else prior.get(row["transaction_id"])
            )
            if base is None and confirmed_sale:
                base = row
            if (
                row["status"] not in {"CONFIRMED", "ROLLED_BACK"} and not confirmed_sale
            ) or base is None:
                day = day_of(row["created_at"]) or day_of(row["observed_at"])
                if (
                    row["deal_id"]
                    and day in daily
                    and (
                        row["status"] in {"ROLLED_BACK", "CANCELLED", "FAILED"}
                        or row["market_status"] in {"ROLLED_BACK", "FAILED"}
                    )
                ):
                    record_loss(row, day, row["deal_id"])
                    continue
                if row["deal_id"] and day in daily:
                    counted_sales.add(row["deal_id"])
                    entry = product(row)
                    entry["sales_count"] += 1
                    status_key = (
                        "cancelled_sales_count"
                        if row["status"] == "ROLLED_BACK"
                        else "pending_sales_count"
                    )
                    entry[status_key] += 1
                    receipt_missing = True
                    issue("unconfirmed_receipts", day)
                continue
            day = confirmed_day or day_of(base["completed_at"])
            rollback_day = (
                day_of(row["head_checked_at"]) if row["status"] == "ROLLED_BACK" else None
            )
            if day is None:
                fallback = day_of(base["created_at"]) or day_of(base["observed_at"])
                if fallback in daily:
                    issue("unknown_sale_dates", fallback)
                    receipt_missing = True
                    if row["deal_id"]:
                        counted_sales.add(row["deal_id"])
                continue
            if day not in daily and rollback_day not in daily:
                continue
            if not row["deal_id"]:
                issue("unmatched_sales", day or rollback_day)
                receipt_missing = True
                continue
            entry = product(row)
            if day in daily:
                used_deal_confirmation = used_deal_confirmation or confirmed_sale
                counted_sales.add(row["deal_id"])
            price = base["value_cents"]
            if price is None or day is None:
                issue("unknown_sale_amounts", day or rollback_day)
                receipt_missing = True
                continue
            kinds = ["main"] + (["bonus"] if row["deal_id"] in bonuses else [])
            snapshots = [costs[row["deal_id"]].get(kind) for kind in kinds]
            snapshots += [
                item for kind, item in costs[row["deal_id"]].items() if kind.startswith("extra-")
            ]
            cost_known = all(item and item["cost_cents"] is not None for item in snapshots)
            cost = sum(item["cost_cents"] for item in snapshots) if cost_known else None
            if day in daily:
                counted_sales.add(row["deal_id"])
                record_promotions(
                    row["deal_id"],
                    day,
                    entry,
                    cancelled=row["status"] == "ROLLED_BACK"
                    or row["market_status"] in {"ROLLED_BACK", "FAILED"},
                    include_in_profit=cost_known,
                )
                entry["sales_count"] += 1
                entry["settled_sales_count"] += 1
                daily[day]["settled_sales_count"] += 1
                daily[day]["net_receipts_cents"] += price
                entry["net_receipts_cents"] += price
                if confirmed_sale and row["status"] in {"PENDING", "PROCESSING"}:
                    daily[day]["pending_receipts_cents"] += price
                    entry["pending_wallet_sales_count"] += 1
                if base["fee_cents"] is None:
                    fee_missing = True
                else:
                    fee_total += base["fee_cents"]
                if cost_known:
                    valid_sales.add(row["deal_id"])
                    entry["calculated_sales_count"] += 1
                    daily[day]["calculated_sales_count"] += 1
                    daily[day]["calculated_net_sales_cents"] += price
                    known_activity = True
                    daily[day]["sale_cost_cents"] += cost
                    daily[day]["replacement_cost_cents"] += replacements.get(row["deal_id"], 0)
                    daily[day]["known_profit_cents"] += price - cost
                    entry["cost_cents"] += cost
                    entry["replacement_cost_cents"] += replacements.get(row["deal_id"], 0)
                    entry["known_profit_cents"] += price - cost
                    if any(item["source"] == "estimated" for item in snapshots):
                        issues["estimated_costs"] += 1
                        estimated_cost += sum(
                            item["cost_cents"]
                            for item in snapshots
                            if item["source"] == "estimated"
                        )
                else:
                    # Omit the whole sale from the partial result: its receipt and
                    # associated promotion must enter the calculation together.
                    excluded_receipt_deals.add(row["deal_id"])
                    issue("missing_costs", day)
                    entry["missing_cost_count"] += 1
            if rollback_day in daily:
                entry["cancelled_sales_count"] += 1
                # A rollback reverses the original receipt once. Inventory is not restored.
                daily[rollback_day]["refunds_cents"] += price
                entry["refunds_cents"] += price
                if cost_known or day not in daily:
                    daily[rollback_day]["calculated_refunds_cents"] += price
                    daily[rollback_day]["known_profit_cents"] -= price
                    entry["known_profit_cents"] -= price
                    known_activity = True
                issues["observed_rollback_dates"] += 1

        for row in latest:
            day = day_of(row["completed_at"])
            if row["status"] == "CONFIRMED" and day is None and row["operation"] == "REFUND":
                fallback = day_of(row["created_at"]) or day_of(row["observed_at"])
                if fallback in daily:
                    issue("unknown_cost_dates", fallback)
            if row["status"] != "CONFIRMED" or day not in daily:
                continue
            if row["operation"] == "REFUND" and row["direction"] == "OUT":
                deal = refunds.get(row["transaction_id"])
                sale = by_deal.get(deal)
                if not sale:
                    issue("unmatched_refunds", day)
                    continue
                if sale["status"] != "CONFIRMED":
                    # The same economic reversal may also be visible as ROLLED_BACK.
                    issue("ambiguous_refunds", day)
                    continue
                if sale["value_cents"] is None or refund_totals[deal] > sale["value_cents"]:
                    issue("ambiguous_refunds", day)
                    continue
                if row["value_cents"] is None:
                    issue("unknown_refund_amounts", day)
                    continue
                if row["fee_cents"] != 0:
                    issue("unknown_refund_fees", day)
                    continue
                value = row["value_cents"]
                daily[day]["refunds_cents"] += value
                entry = product(sale)
                entry["refunds_cents"] += value
                if deal not in excluded_receipt_deals:
                    daily[day]["calculated_refunds_cents"] += value
                    daily[day]["known_profit_cents"] -= value
                    entry["known_profit_cents"] -= value
                    known_activity = True

        for row in latest:
            link = promotion_links.get(row["transaction_id"])
            if link is None or row["transaction_id"] in recognised_promotions:
                continue
            cost_day = day_of(row["completed_at"]) or day_of(row["created_at"])
            if cost_day is None:
                if day_of(row["observed_at"]) in daily:
                    issue("unknown_cost_dates", day_of(row["observed_at"]))
                continue
            if cost_day > end:
                continue
            purchase = link["purchase"]
            target = by_deal.get(purchase["deal_id"]) if purchase else None
            if target:
                sale_day = day_of(target["deal_confirmed_at"])
                if sale_day is None and target["status"] == "CONFIRMED":
                    sale_day = day_of(target["completed_at"])
                if sale_day is not None and sale_day < start:
                    continue  # Attributed to a completed sale in another period.
            if not link["listing"] or link["ambiguous"] or (purchase and not purchase["deal_id"]):
                if cost_day in daily:
                    issue("unallocated_promotions", cost_day)
                    unallocated_promotion += row["value_cents"] or 0
            else:
                # A known listing's next purchase is unfinished or not observed yet.
                # Keep the cost visible without subtracting it from completed deals.
                deferred_promotion += row["value_cents"] or 0

        for row in self.all(
            "SELECT p.id,p.created_at FROM promotions p "
            "LEFT JOIN finance_promotion_matches m ON m.promotion_id=p.id "
            "WHERE p.cost>0 AND p.state IN ('succeeded','reserved','uncertain') AND m.id IS NULL"
        ):
            day = day_of(row["created_at"])
            if day in daily:
                issue("unverified_promotions", day)
        for row in self.all(
            "SELECT o.id,o.created_at,o.product_id,o.item_id,o.item_name,o.market_status,o.state,"
            "p.name AS product_name "
            "FROM orders o LEFT JOIN products p ON p.id=o.product_id "
            "LEFT JOIN finance_wallet_matches m ON m.deal_id=o.id "
            "WHERE m.id IS NULL AND (o.state IN ('sent','delivered') OR "
            "(o.state='cancelled' AND EXISTS "
            "(SELECT 1 FROM finance_sale_costs c WHERE c.deal_id=o.id)))"
        ):
            day = day_of(row["created_at"])
            if day in daily:
                if row["state"] == "cancelled" or row["market_status"] in {"ROLLED_BACK", "FAILED"}:
                    record_loss(row, day, row["id"])
                    continue
                counted_sales.add(row["id"])
                entry = product(row)
                entry["sales_count"] += 1
                entry["unmatched_sales_count"] += 1
                receipt_missing = True
                issue("unmatched_orders", day)

        blocking = sum(count for name, count in issues.items() if name not in informational)
        known_profit = sum(row["known_profit_cents"] for row in daily.values())
        receipt = sum(row["net_receipts_cents"] for row in daily.values())
        refunded = sum(row["refunds_cents"] for row in daily.values())
        for row in daily.values():
            row["profit_cents"] = (
                row["known_profit_cents"] if known_activity and not row["incomplete"] else None
            )
        return {
            "profit_cents": known_profit if known_activity and not blocking else None,
            "known_profit_cents": known_profit if known_activity else None,
            "net_receipts_cents": receipt if not receipt_missing else None,
            "net_sales_cents": receipt,
            "calculated_net_sales_cents": sum(
                row["calculated_net_sales_cents"] for row in daily.values()
            ),
            "calculated_promotion_cents": sum(
                row["calculated_promotion_cents"] for row in daily.values()
            ),
            "calculated_refunds_cents": sum(
                row["calculated_refunds_cents"] for row in daily.values()
            ),
            "pending_receipts_cents": sum(row["pending_receipts_cents"] for row in daily.values()),
            "refunds_cents": refunded,
            "sale_cost_cents": sum(row["sale_cost_cents"] for row in daily.values()),
            "promotion_cents": sum(row["promotion_cents"] for row in daily.values()),
            "completed_promotion_cents": sum(
                row["promotion_cents"] - row["cancelled_promotion_cents"] for row in daily.values()
            ),
            "cancelled_promotion_cents": sum(
                row["cancelled_promotion_cents"] for row in daily.values()
            ),
            "replacement_cost_cents": sum(row["replacement_cost_cents"] for row in daily.values()),
            "deferred_promotion_cents": deferred_promotion,
            "unallocated_promotion_cents": unallocated_promotion,
            "promotion_basis": "next_purchase_same_listing",
            "commission_cents": None if fee_missing else fee_total,
            "estimated_cost_cents": estimated_cost,
            "sales_count": len(counted_sales),
            "calculated_sales_count": len(valid_sales),
            "settled_sales_count": sum(row["settled_sales_count"] for row in daily.values()),
            "issues": dict(issues),
            "history_complete": False,
            "status": "preliminary" if known_activity and not blocking else "incomplete",
            "amount_basis": "seller_net_sale" if used_deal_confirmation else "seller_net_receipt",
            "daily": daily,
            "products": list(products.values()),
        }
