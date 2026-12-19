ALTER TABLE `board_snapshots` ADD COLUMN `fetched_at` text;
--> statement-breakpoint
ALTER TABLE `board_snapshots` ADD COLUMN `poll_error` text;
