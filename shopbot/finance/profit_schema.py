"""Current wallet versions and explicit owner confirmations; no inferred links."""

FINANCE_PROFIT_SCHEMA = """
CREATE TABLE IF NOT EXISTS finance_wallet_heads (
 id INTEGER PRIMARY KEY, transaction_id TEXT NOT NULL UNIQUE,
 event_id INTEGER NOT NULL REFERENCES finance_wallet_events(id), checked_at TEXT NOT NULL
);
INSERT OR IGNORE INTO finance_wallet_heads(transaction_id,event_id,checked_at)
 SELECT transaction_id,MAX(id),MAX(observed_at) FROM finance_wallet_events GROUP BY transaction_id;
CREATE TABLE IF NOT EXISTS finance_refund_matches (
 id INTEGER PRIMARY KEY, transaction_id TEXT NOT NULL UNIQUE,
 deal_id TEXT NOT NULL REFERENCES orders(id), actor_id INTEGER NOT NULL, matched_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS finance_promotion_matches (
 id INTEGER PRIMARY KEY, transaction_id TEXT NOT NULL UNIQUE,
 promotion_id INTEGER NOT NULL UNIQUE REFERENCES promotions(id),
 actor_id INTEGER NOT NULL, matched_at TEXT NOT NULL
);
"""
