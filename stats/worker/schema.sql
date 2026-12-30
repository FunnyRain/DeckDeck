CREATE TABLE IF NOT EXISTS hits (
  day TEXT NOT NULL,
  uid TEXT NOT NULL,
  version TEXT NOT NULL,
  language TEXT NOT NULL,
  os TEXT NOT NULL,
  event TEXT NOT NULL,
  country TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (day, uid)
);
CREATE INDEX IF NOT EXISTS idx_hits_day ON hits(day);
