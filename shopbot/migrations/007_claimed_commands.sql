ALTER TABLE worker_commands DROP CONSTRAINT worker_commands_status_check;
ALTER TABLE worker_commands ADD CONSTRAINT worker_commands_status_check
 CHECK (status IN ('pending','claimed','running','done','failed','unknown','cancelled'));
