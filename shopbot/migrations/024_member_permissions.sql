ALTER TABLE shop_members ADD COLUMN permissions JSONB NOT NULL DEFAULT '["catalog","stock","orders","chats","automation","promotions","settings","notifications"]'::jsonb;
