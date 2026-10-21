ALTER TABLE products
 ADD COLUMN republication_mode TEXT NOT NULL DEFAULT 'free'
 CHECK (republication_mode IN ('free','premium')),
 ADD COLUMN republication_max_cost INTEGER NOT NULL DEFAULT 0
 CHECK (republication_max_cost BETWEEN 0 AND 100000);
