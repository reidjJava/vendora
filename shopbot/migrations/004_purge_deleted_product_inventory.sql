-- Purge unissued inventory left by the previous product deletion behavior.
-- Keep any record associated with an order, even if its state was changed manually.
DO $$
DECLARE shop BIGINT;
BEGIN
 FOR shop IN SELECT id FROM shops LOOP
  PERFORM set_config('shopbot.store_id', shop::text, true);
  DELETE FROM stock AS s
  WHERE s.store_id=shop AND s.state IN ('available','removed')
   AND EXISTS (SELECT 1 FROM products p WHERE p.store_id=s.store_id
               AND p.id=s.product_id AND p.archived=1)
   AND NOT EXISTS (SELECT 1 FROM orders o WHERE o.store_id=s.store_id AND o.stock_id=s.id);
  UPDATE products SET link_cipher=NULL WHERE store_id=shop AND archived=1;
 END LOOP;
 PERFORM set_config('shopbot.store_id', '', true);
END $$;
