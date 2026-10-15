CREATE TABLE shop_members (
 store_id BIGINT NOT NULL REFERENCES shops(id) ON DELETE CASCADE,
 user_id BIGINT NOT NULL REFERENCES platform_users(telegram_id),
 role TEXT NOT NULL DEFAULT 'editor' CHECK (role = 'editor'),
 display_name TEXT NOT NULL DEFAULT '',
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 PRIMARY KEY(store_id,user_id)
);
CREATE INDEX shop_members_user ON shop_members(user_id,store_id);
CREATE TABLE shop_invites (
 token_hash TEXT PRIMARY KEY,
 store_id BIGINT NOT NULL REFERENCES shops(id) ON DELETE CASCADE,
 created_by BIGINT NOT NULL REFERENCES platform_users(telegram_id),
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 expires_at TIMESTAMPTZ NOT NULL,
 used_by BIGINT REFERENCES platform_users(telegram_id),
 used_at TIMESTAMPTZ,
 revoked BOOLEAN NOT NULL DEFAULT false
);
CREATE INDEX shop_invites_store ON shop_invites(store_id);
