DROP TABLE entry_details;
--> statement-breakpoint
DROP TABLE entries;
--> statement-breakpoint
CREATE TABLE board_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_ts TEXT NOT NULL,
  room TEXT,
  doing TEXT,
  last TEXT,
  guard_json TEXT,
  mode TEXT,
  code_ver TEXT,
  discovered INTEGER NOT NULL DEFAULT 0,
  joined INTEGER NOT NULL DEFAULT 0,
  missed_count INTEGER NOT NULL DEFAULT 0,
  saved_at INTEGER NOT NULL
);
--> statement-breakpoint
CREATE TABLE queue_rounds (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  snapshot_id INTEGER NOT NULL,
  room TEXT NOT NULL,
  prize TEXT NOT NULL,
  draw_at_ms INTEGER NOT NULL,
  found_at TEXT
);
--> statement-breakpoint
CREATE TABLE today_rounds (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  snapshot_id INTEGER NOT NULL,
  room TEXT NOT NULL,
  prize TEXT NOT NULL,
  draw_at TEXT NOT NULL,
  result TEXT,
  confirmed INTEGER NOT NULL DEFAULT 0
);
