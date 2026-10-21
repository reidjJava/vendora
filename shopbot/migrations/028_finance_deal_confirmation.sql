-- Buyer confirmation recognises a sale before Playerok releases held wallet funds.
-- Existing links are refreshed against the marketplace before using this evidence.
ALTER TABLE finance_wallet_matches ADD COLUMN deal_status TEXT;
ALTER TABLE finance_wallet_matches ADD COLUMN deal_confirmed_at TEXT;
