-- New mode is opt-in: existing schedules keep their previous interval behavior.
ALTER TABLE listings ADD COLUMN bump_mode TEXT NOT NULL DEFAULT 'interval';
ALTER TABLE listings ADD COLUMN bump_position_threshold INTEGER NOT NULL DEFAULT 5;
ALTER TABLE listings ADD COLUMN bump_renewal_tariff_id TEXT NOT NULL DEFAULT '';
