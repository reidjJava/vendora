-- Nullable metadata: do not invent attempt times for existing deliveries.
ALTER TABLE orders ADD COLUMN delivery_attempted_at TEXT;
