"""SQLite wallet-reconciliation inbox. Immutable observations, no accounting postings."""

FINANCE_WALLET_SCHEMA = """
CREATE TABLE IF NOT EXISTS finance_wallet_events (
 id INTEGER PRIMARY KEY,
 transaction_id TEXT NOT NULL CHECK(length(transaction_id) BETWEEN 1 AND 128),
 payload_hash TEXT NOT NULL CHECK(length(payload_hash)=64),
 operation TEXT NOT NULL,
 direction TEXT NOT NULL,
 status TEXT NOT NULL,
 value_cents INTEGER CHECK(value_cents>=0),
 fee_cents INTEGER CHECK(fee_cents>=0),
 created_at TEXT,
 completed_at TEXT,
 listing_item_id TEXT CHECK(length(listing_item_id) BETWEEN 1 AND 128),
 observed_at TEXT NOT NULL,
 UNIQUE(transaction_id,payload_hash)
);
CREATE INDEX IF NOT EXISTS finance_wallet_event_recent
 ON finance_wallet_events(transaction_id,id DESC);
CREATE TABLE IF NOT EXISTS finance_wallet_matches (
 id INTEGER PRIMARY KEY,
 transaction_id TEXT NOT NULL UNIQUE CHECK(length(transaction_id) BETWEEN 1 AND 128),
 deal_id TEXT NOT NULL UNIQUE REFERENCES orders(id),
 matched_at TEXT NOT NULL,
 deal_status TEXT,
 deal_confirmed_at TEXT
);
CREATE TABLE IF NOT EXISTS finance_deal_confirmations (
 id INTEGER PRIMARY KEY,
 transaction_id TEXT NOT NULL UNIQUE REFERENCES finance_wallet_matches(transaction_id),
 confirmed_at TEXT NOT NULL,
 observed_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS finance_wallet_matches_immutable_update
 BEFORE UPDATE ON finance_wallet_matches BEGIN
 SELECT RAISE(ABORT, 'finance journal is append-only');
END;
CREATE TRIGGER IF NOT EXISTS finance_deal_confirmations_immutable_update
 BEFORE UPDATE ON finance_deal_confirmations BEGIN
 SELECT RAISE(ABORT, 'finance journal is append-only');
END;
CREATE TRIGGER IF NOT EXISTS finance_deal_confirmations_immutable_delete
 BEFORE DELETE ON finance_deal_confirmations BEGIN
 SELECT RAISE(ABORT, 'finance journal is append-only');
END;
"""
