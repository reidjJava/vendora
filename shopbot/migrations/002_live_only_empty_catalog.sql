-- Retire legacy training shops without deleting their data.
DELETE FROM user_preferences
WHERE selected_shop_id IN (SELECT id FROM shops WHERE mode='mock');
UPDATE shops SET enabled=false WHERE mode='mock';
ALTER TABLE shops ADD CONSTRAINT shops_live_only_active CHECK (mode='live' OR NOT enabled);

-- Archive only untouched, empty cards made by the old seed_catalog routine.
-- RLS is forced even for the table owner, so set each store's context explicitly.
DO $$
DECLARE shop BIGINT;
BEGIN
 FOR shop IN SELECT id FROM shops LOOP
  PERFORM set_config('shopbot.store_id', shop::text, true);
  UPDATE products AS p SET archived=1, enabled=0
  WHERE p.store_id=shop AND p.archived=0 AND p.enabled=0
   AND ((p.name IN ('Rockstar • аккаунты', 'City Car Driving • аккаунты') AND p.kind='account')
        OR (p.name='Программы • скачивание' AND p.kind='link'))
   AND p.instructions='' AND p.link_cipher IS NULL AND p.low_stock=2
   AND EXISTS (SELECT 1 FROM audit a WHERE a.store_id=p.store_id
               AND a.action='product.create' AND a.actor=0 AND a.reference=p.id::text)
   AND NOT EXISTS (SELECT 1 FROM audit a WHERE a.store_id=p.store_id
                   AND a.action LIKE 'product.%' AND a.reference=p.id::text
                   AND (a.actor<>0 OR a.action NOT IN ('product.create','product.enabled')))
   AND NOT EXISTS (SELECT 1 FROM listings l WHERE l.store_id=p.store_id AND l.product_id=p.id)
   AND NOT EXISTS (SELECT 1 FROM stock s WHERE s.store_id=p.store_id AND s.product_id=p.id)
   AND NOT EXISTS (SELECT 1 FROM orders o WHERE o.store_id=p.store_id AND o.product_id=p.id);
 END LOOP;
 PERFORM set_config('shopbot.store_id', '', true);
END $$;
