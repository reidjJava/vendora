-- Keep send reconciliation bounded; counters remain across restarts.
ALTER TABLE reply_history ADD COLUMN review_checks INTEGER NOT NULL DEFAULT 0;
CREATE INDEX reply_history_retention ON reply_history(store_id,status,created_at);
CREATE INDEX reply_events_retention ON reply_events(store_id,processed,created_at);
