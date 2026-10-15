CREATE TABLE worker_commands (
 id UUID PRIMARY KEY,
 owner_id BIGINT NOT NULL CHECK (owner_id > 0),
 store_id BIGINT,
 operation TEXT NOT NULL,
 payload_cipher TEXT,
 result_cipher TEXT,
 status TEXT NOT NULL DEFAULT 'pending'
   CHECK (status IN ('pending','running','done','failed','unknown','cancelled')),
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 expires_at TIMESTAMPTZ NOT NULL,
 completed_at TIMESTAMPTZ
);
CREATE INDEX worker_commands_pending ON worker_commands(created_at) WHERE status='pending';
CREATE INDEX worker_commands_store ON worker_commands(store_id);
ALTER TABLE worker_commands ENABLE ROW LEVEL SECURITY;
ALTER TABLE worker_commands FORCE ROW LEVEL SECURITY;
CREATE POLICY command_isolation ON worker_commands
 USING (
   owner_id = NULLIF(current_setting('shopbot.command_owner',true),'')::bigint
   OR current_setting('shopbot.command_worker',true) = '1'
 )
 WITH CHECK (
   owner_id = NULLIF(current_setting('shopbot.command_owner',true),'')::bigint
   OR current_setting('shopbot.command_worker',true) = '1'
 );
CREATE TABLE worker_status (
 name TEXT PRIMARY KEY,
 instance_id UUID NOT NULL,
 heartbeat_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
