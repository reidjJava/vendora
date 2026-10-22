-- Retain the original listing reference without rewriting immutable observations.
-- History sync/transaction refresh appends enriched observations for existing entries.
ALTER TABLE finance_wallet_events ADD COLUMN listing_item_id TEXT
 CHECK(length(listing_item_id) BETWEEN 1 AND 128);
