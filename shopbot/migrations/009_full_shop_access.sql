ALTER TABLE shop_members DROP CONSTRAINT shop_members_role_check;
UPDATE shop_members SET role='manager' WHERE role='editor';
ALTER TABLE shop_members ALTER COLUMN role SET DEFAULT 'manager';
ALTER TABLE shop_members ADD CONSTRAINT shop_members_role_check CHECK (role='manager');
