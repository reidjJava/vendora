"""SQLite companion to the PostgreSQL finance migration (for tests and legacy import)."""

FINANCE_SCHEMA = """
CREATE TABLE IF NOT EXISTS finance_operations (
 id INTEGER PRIMARY KEY,
 event_key TEXT NOT NULL UNIQUE,
 payload_hash TEXT NOT NULL CHECK(length(payload_hash)=64),
 kind TEXT NOT NULL CHECK(kind IN
 ('expense','reversal','sale','commission','cogs','promotion','bonus','purchase','transfer','refund','adjustment')),
 category TEXT NOT NULL DEFAULT '',
 source TEXT NOT NULL CHECK(source IN ('manual','playerok','calculated')),
 status TEXT NOT NULL CHECK(status IN ('preliminary','confirmed','needs_review')),
 amount_cents INTEGER NOT NULL CHECK(amount_cents > 0),
 memo TEXT NOT NULL DEFAULT '',
 actor_id INTEGER,
 reversal_of INTEGER UNIQUE REFERENCES finance_operations(id),
 occurred_at TEXT NOT NULL,
 created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS finance_operations_period ON finance_operations(occurred_at,id);
CREATE INDEX IF NOT EXISTS finance_operations_kind ON finance_operations(kind,category,occurred_at);
CREATE TABLE IF NOT EXISTS finance_expense_deletions (
 id INTEGER PRIMARY KEY,
 operation_id INTEGER NOT NULL UNIQUE REFERENCES finance_operations(id),
 actor_id INTEGER NOT NULL,
 deleted_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS finance_postings (
 id INTEGER PRIMARY KEY,
 operation_id INTEGER NOT NULL REFERENCES finance_operations(id),
 account TEXT NOT NULL CHECK(account IN
 ('cash','playerok_receivable','inventory','revenue','cogs','playerok_fee',
  'promotion','operating_expense','bonus_expense','owner_equity')),
 debit_cents INTEGER NOT NULL DEFAULT 0 CHECK(debit_cents >= 0),
 credit_cents INTEGER NOT NULL DEFAULT 0 CHECK(credit_cents >= 0),
 CHECK ((debit_cents > 0 AND credit_cents = 0) OR (credit_cents > 0 AND debit_cents = 0))
);
CREATE INDEX IF NOT EXISTS finance_postings_operation ON finance_postings(operation_id);
CREATE INDEX IF NOT EXISTS finance_postings_account ON finance_postings(account,operation_id);
CREATE TABLE IF NOT EXISTS finance_sync_state (
 id INTEGER PRIMARY KEY,
 stream TEXT NOT NULL UNIQUE,
 checkpoint TEXT NOT NULL DEFAULT '',
 updated_at TEXT NOT NULL
);
"""
