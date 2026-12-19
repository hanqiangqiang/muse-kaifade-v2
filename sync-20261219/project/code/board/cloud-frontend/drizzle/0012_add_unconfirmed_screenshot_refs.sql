ALTER TABLE today_rounds ADD COLUMN unconfirmed_shot_id text;
--> statement-breakpoint
ALTER TABLE today_rounds ADD COLUMN unconfirmed_shot_ts text;
--> statement-breakpoint
ALTER TABLE today_rounds ADD COLUMN unconfirmed_shot_available integer;
