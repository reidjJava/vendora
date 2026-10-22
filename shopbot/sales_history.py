"""Import seller-owned completed/transferred history without replaying fulfillment."""

from .domain import utcnow

HISTORY_STATUSES = frozenset({"SENT", "CONFIRMED", "ROLLED_BACK", "FAILED"})


class SalesHistoryOperations:
    def import_sales_history(self, sales):
        """Return IDs needing financial evidence; preserve existing fulfillment and prices."""
        history = {
            sale.id: sale for sale in sales if sale.seller_owned and sale.status in HISTORY_STATUSES
        }
        if not history:
            return []
        with self.transaction():
            listings = {
                row["item_id"]: row
                for row in self.all("SELECT l.item_id,l.product_id,l.name FROM listings l")
            }
            existing = {}
            identifiers = list(history)
            for offset in range(0, len(identifiers), 250):
                batch = identifiers[offset : offset + 250]
                placeholders = ",".join("?" for _ in batch)
                for row in self.all(
                    "SELECT o.id,o.history_imported,m.id AS match_id,"
                    "COALESCE(m.deal_confirmed_at,c.confirmed_at) AS confirmed_at "
                    "FROM orders o LEFT JOIN finance_wallet_matches m ON m.deal_id=o.id "
                    "LEFT JOIN finance_deal_confirmations c ON c.transaction_id=m.transaction_id "
                    f"WHERE o.id IN ({placeholders})",
                    tuple(batch),
                ):
                    existing[row["id"]] = row
            candidates = []
            now = utcnow()
            for sale in history.values():
                previous = existing.get(sale.id)
                if previous:
                    if previous["history_imported"] and (
                        previous["match_id"] is None
                        or (sale.status == "CONFIRMED" and not previous["confirmed_at"])
                    ):
                        candidates.append(sale.id)
                    continue
                listing = listings.get(sale.item_id)
                product_id = listing["product_id"] if listing else None
                state = "cancelled" if sale.status in {"ROLLED_BACK", "FAILED"} else "delivered"
                self.db.execute(
                    "INSERT INTO orders(id,item_id,product_id,chat_id,buyer,amount,market_status,"
                    "item_name,state,reason,created_at,updated_at,history_imported) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,1)",
                    (
                        sale.id,
                        sale.item_id,
                        product_id,
                        sale.chat_id,
                        sale.buyer,
                        sale.amount,
                        sale.status,
                        sale.item_name or (listing["name"] if listing else ""),
                        state,
                        "Импортировано из истории Playerok; повторная выдача не требуется.",
                        sale.created_at,
                        now,
                    ),
                )
                # Historical procurement cannot be reconstructed from today's stock/price.
                self.db.execute(
                    "INSERT INTO finance_sale_costs "
                    "(deal_id,product_id,stock_kind,unit_id,cost_cents,source,captured_at) "
                    "VALUES (?,?,'main',NULL,NULL,'unknown',?)",
                    (sale.id, product_id, sale.completed_at or sale.created_at or now),
                )
                candidates.append(sale.id)
            return candidates
