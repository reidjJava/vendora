-- Match the ordered pages exposed by the Mini App; include the tenant in every prefix.
CREATE INDEX orders_created_page ON orders(store_id,created_at DESC,id DESC);
CREATE INDEX orders_market_page ON orders(store_id,market_status,created_at DESC,id DESC);
-- Candidate checks use item + state, and select the most recent delivered purchase.
CREATE INDEX orders_listing_state_date ON orders(store_id,item_id,state,created_at DESC,id DESC);
-- Queue polling only needs live commands, not the retained completed history.
CREATE INDEX worker_commands_expiring ON worker_commands(expires_at)
 WHERE status IN ('pending','claimed');
