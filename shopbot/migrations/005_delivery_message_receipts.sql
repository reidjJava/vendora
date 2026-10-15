-- Associate deliveries with Playerok messages without adding visible order markers.
ALTER TABLE orders ADD COLUMN delivery_checkpoint TEXT;
ALTER TABLE orders ADD COLUMN delivery_message_id TEXT;
CREATE UNIQUE INDEX order_delivery_message ON orders(store_id,chat_id,delivery_message_id)
 WHERE delivery_message_id IS NOT NULL;
