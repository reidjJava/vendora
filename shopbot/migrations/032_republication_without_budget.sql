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
    -- PostgreSQL can evaluate the JSON cast before the key/join filters.
    -- Other settings are plain text; CASE keeps their values out of the cast.
    AND CASE WHEN pg_input_is_valid(s.value,'jsonb')
     THEN s.value::jsonb ->> 'promotion_id' END=p.id::text;
 END LOOP;
 PERFORM set_config('shopbot.store_id','',true);
END $$;
