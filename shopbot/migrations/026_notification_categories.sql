ALTER TABLE shop_notification_preferences ADD COLUMN disabled_categories JSONB NOT NULL DEFAULT '[]'::jsonb;
