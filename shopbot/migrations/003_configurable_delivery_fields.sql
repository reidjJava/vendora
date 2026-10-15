ALTER TABLE products ADD COLUMN delivery_schema TEXT NOT NULL DEFAULT '{}';

-- Preserve previously saved templates and the corresponding inventory format.
DO $$
DECLARE shop BIGINT;
BEGIN
 FOR shop IN SELECT id FROM shops LOOP
  PERFORM set_config('shopbot.store_id', shop::text, true);
  UPDATE products SET delivery_schema=
   '{"fields":["email","account_pass","email_pass"],"format":"delimited","delimiter":"auto"}'
  WHERE store_id=shop AND kind='account' AND delivery_schema='{}'
   AND (template LIKE '%{email}%' OR template LIKE '%{account_pass}%' OR template LIKE '%{email_pass}%');
 END LOOP;
 PERFORM set_config('shopbot.store_id', '', true);
END $$;
