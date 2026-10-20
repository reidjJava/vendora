"""SQLite schema for cost policies, batches and immutable deal cost snapshots."""

FINANCE_COST_SCHEMA = """
CREATE TABLE IF NOT EXISTS finance_product_cost_policies (
 id INTEGER PRIMARY KEY,
 product_id INTEGER NOT NULL REFERENCES products(id),
 stock_kind TEXT NOT NULL CHECK(stock_kind IN ('main','bonus')),
 revision INTEGER NOT NULL CHECK(revision>0),
 mode TEXT NOT NULL CHECK(mode IN ('fixed','batch','combined')),
 fixed_cost_cents INTEGER CHECK(fixed_cost_cents>=0),
 actor_id INTEGER,
 created_at TEXT NOT NULL,
 UNIQUE(product_id,stock_kind,revision)
);
CREATE INDEX IF NOT EXISTS finance_policy_recent
 ON finance_product_cost_policies(product_id,stock_kind,revision DESC);
CREATE TABLE IF NOT EXISTS finance_batches (
 id INTEGER PRIMARY KEY,
 product_id INTEGER NOT NULL REFERENCES products(id),
 stock_kind TEXT NOT NULL CHECK(stock_kind IN ('main','bonus')),
 title TEXT NOT NULL CHECK(length(title) BETWEEN 1 AND 100),
 request_key TEXT NOT NULL UNIQUE CHECK(length(request_key)=36),
 request_hash TEXT NOT NULL CHECK(length(request_hash)=64),
 quantity INTEGER NOT NULL CHECK(quantity>0),
 total_cents INTEGER NOT NULL CHECK(total_cents>=0),
 assigned_count INTEGER NOT NULL DEFAULT 0 CHECK(assigned_count>=0 AND assigned_count<=quantity),
 note TEXT NOT NULL DEFAULT '',
 purchased_at TEXT NOT NULL,
 actor_id INTEGER,
 created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS finance_batches_product
 ON finance_batches(product_id,stock_kind,purchased_at DESC);
CREATE TABLE IF NOT EXISTS finance_unit_costs (
 id INTEGER PRIMARY KEY,
 product_id INTEGER NOT NULL REFERENCES products(id),
 stock_id INTEGER UNIQUE REFERENCES stock(id) ON DELETE SET NULL,
 batch_id INTEGER NOT NULL REFERENCES finance_batches(id),
 allocation_index INTEGER NOT NULL CHECK(allocation_index>=0),
 cost_cents INTEGER NOT NULL CHECK(cost_cents>=0),
 created_at TEXT NOT NULL,
 UNIQUE(batch_id,allocation_index)
);
CREATE INDEX IF NOT EXISTS finance_main_batch ON finance_unit_costs(batch_id);
CREATE TABLE IF NOT EXISTS finance_bonus_costs (
 id INTEGER PRIMARY KEY,
 product_id INTEGER NOT NULL REFERENCES products(id),
 stock_id INTEGER UNIQUE REFERENCES bonus_stock(id) ON DELETE SET NULL,
 batch_id INTEGER NOT NULL REFERENCES finance_batches(id),
 allocation_index INTEGER NOT NULL CHECK(allocation_index>=0),
 cost_cents INTEGER NOT NULL CHECK(cost_cents>=0),
 created_at TEXT NOT NULL,
 UNIQUE(batch_id,allocation_index)
);
CREATE INDEX IF NOT EXISTS finance_bonus_batch ON finance_bonus_costs(batch_id);
CREATE TABLE IF NOT EXISTS finance_sale_costs (
 id INTEGER PRIMARY KEY,
 deal_id TEXT NOT NULL REFERENCES orders(id),
 product_id INTEGER,
 stock_kind TEXT NOT NULL CHECK(stock_kind IN ('main','bonus')),
 unit_id INTEGER,
 cost_cents INTEGER CHECK(cost_cents>=0),
 source TEXT NOT NULL CHECK(source IN ('batch','fixed','estimated','unknown')),
 captured_at TEXT NOT NULL,
 UNIQUE(deal_id,stock_kind)
);
CREATE INDEX IF NOT EXISTS finance_sale_cost_period
 ON finance_sale_costs(product_id,captured_at DESC);
CREATE TABLE IF NOT EXISTS finance_sale_cost_inputs (
 id INTEGER PRIMARY KEY,
 sale_cost_id INTEGER NOT NULL UNIQUE REFERENCES finance_sale_costs(id),
 cost_cents INTEGER NOT NULL CHECK(cost_cents>=0),
 revision INTEGER NOT NULL CHECK(revision>0),
 actor_id INTEGER NOT NULL,
 recorded_at TEXT NOT NULL
);
"""
