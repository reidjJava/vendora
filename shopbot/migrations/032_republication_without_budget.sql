-- A post-sale publication is a sale-related cost, independent of bump budgets.
ALTER TABLE promotions ADD COLUMN purpose TEXT NOT NULL DEFAULT 'bump'
 CHECK(purpose IN ('bump','republication'));

DO $$
DECLARE tenant BIGINT;
BEGIN
 FOR tenant IN SELECT id FROM shops LOOP
  PERFORM set_config('shopbot.store_id',tenant::text,true);
  UPDATE promotions p SET purpose='republication'
   FROM settings s
   WHERE s.store_id=p.store_id AND s.key='republication:' || p.listing_id::text
    AND s.value::jsonb ->> 'promotion_id'=p.id::text;
 END LOOP;
 PERFORM set_config('shopbot.store_id','',true);
END $$;
