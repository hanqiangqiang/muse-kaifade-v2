ALTER TABLE `board_snapshots` ADD COLUMN `device_key` text;
--> statement-breakpoint
ALTER TABLE `board_snapshots` ADD COLUMN `device_label` text;
--> statement-breakpoint
ALTER TABLE `board_snapshots` ADD COLUMN `device_alive` integer;
--> statement-breakpoint
ALTER TABLE `board_snapshots` ADD COLUMN `device_status_age_secs` integer;
