-- Public bot identity shared by the Telegram process and Mini App.
CREATE TABLE platform_metadata (
 key TEXT PRIMARY KEY,
 value TEXT NOT NULL
);
