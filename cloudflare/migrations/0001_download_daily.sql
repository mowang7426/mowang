-- Apply only to a separately approved, isolated D1 database first.
-- No events, identifiers, IP addresses, user agents, or fingerprints are stored.
-- UTC day at Worker response construction. No backfill or demo data.
CREATE TABLE IF NOT EXISTS download_daily (
  sha TEXT NOT NULL CHECK(length(sha) = 64 AND sha NOT GLOB '*[^0-9a-f]*'),
  day TEXT NOT NULL CHECK(day GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  requests INTEGER NOT NULL CHECK(typeof(requests) = 'integer' AND requests >= 0),
  PRIMARY KEY (sha, day)
) WITHOUT ROWID;
-- Rollback: disable STATS_ENABLED and remove the binding from the candidate
-- Worker after restoring its previously backed-up version. Keep this database.
-- Deliberately no destructive DROP, retention purge, or seeded counts.
