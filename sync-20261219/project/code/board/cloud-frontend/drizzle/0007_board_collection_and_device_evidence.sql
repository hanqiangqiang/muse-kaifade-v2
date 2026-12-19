ALTER TABLE board_snapshots ADD COLUMN runner_ended integer;
--> statement-breakpoint
ALTER TABLE board_snapshots ADD COLUMN stopped_evidence text;
--> statement-breakpoint
ALTER TABLE board_snapshots ADD COLUMN error_category text;
--> statement-breakpoint
ALTER TABLE board_snapshots ADD COLUMN last_success_at text;
--> statement-breakpoint
ALTER TABLE board_snapshots ADD COLUMN actions_fetched_at text;
--> statement-breakpoint
ALTER TABLE board_snapshots ADD COLUMN actions_error text;
--> statement-breakpoint
ALTER TABLE board_snapshots ADD COLUMN today_complete integer;
--> statement-breakpoint
CREATE TABLE board_collection (
  id integer PRIMARY KEY,
  snapshot_at text,
  last_attempt_at text,
  last_success_at text,
  last_windows_success_at text,
  consecutive_failures integer NOT NULL DEFAULT 0,
  fetch_duration_ms integer,
  partial integer NOT NULL DEFAULT 0,
  error_category text,
  source text,
  saved_at integer NOT NULL
);
