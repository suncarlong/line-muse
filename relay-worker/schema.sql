-- D1 schema for the LINE webhook relay queue.
-- seq is the autoincrement primary key (SQLite only allows AUTOINCREMENT on
-- INTEGER PRIMARY KEY); webhook_event_id is UNIQUE, which is what makes
-- INSERT OR IGNORE dedupe LINE redeliveries.
CREATE TABLE IF NOT EXISTS events (
  seq              INTEGER PRIMARY KEY AUTOINCREMENT,
  webhook_event_id TEXT NOT NULL UNIQUE,
  received_at      INTEGER NOT NULL,  -- epoch milliseconds
  payload          TEXT NOT NULL,     -- raw LINE event JSON
  acked_at         INTEGER            -- epoch ms when VM confirmed; NULL = pending
);

CREATE INDEX IF NOT EXISTS idx_events_pending
  ON events (acked_at, seq);

-- Latest daily briefing HTML page (fixed URL /briefing, overwritten).
CREATE TABLE IF NOT EXISTS briefing_page (
  id         INTEGER PRIMARY KEY CHECK (id = 1),
  html       TEXT NOT NULL,
  updated_at INTEGER NOT NULL
);

-- Stock chart PNGs for LINE Flex card hero images (base64 text).
-- Name is <code>-<yyyymmdd>; cron deletes rows older than 7 days.
CREATE TABLE IF NOT EXISTS chart_images (
  name       TEXT PRIMARY KEY,
  png_base64 TEXT NOT NULL,
  updated_at INTEGER NOT NULL
);
