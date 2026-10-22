-- Historical deals are visible/accountable, but never trigger fulfillment or publication.
ALTER TABLE orders ADD COLUMN history_imported SMALLINT NOT NULL DEFAULT 0
 CHECK(history_imported IN (0,1));
