ALTER TABLE board_snapshots ADD COLUMN guard_shot_json text;
--> statement-breakpoint
ALTER TABLE today_rounds ADD COLUMN shot_id text;
--> statement-breakpoint
ALTER TABLE today_rounds ADD COLUMN shot_ts text;
--> statement-breakpoint
ALTER TABLE today_rounds ADD COLUMN shot_available integer;
