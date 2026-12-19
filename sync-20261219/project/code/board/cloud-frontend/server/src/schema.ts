// Drizzle schema for this space.
//
// The board is read-only: it stores snapshots copied from a local poller
// file that mirrors the Windows lucky-bag runner's own records
// (C:\fudai\state\status-now.json plus the day's actions log). Only the
// read path writes here; nothing in this space touches the phone or the
// drawing program.

import { integer, sqliteTable, text } from "drizzle-orm/sqlite-core";

// One row per saved snapshot of the runner's status file. The board reads
// only the newest row; older rows are pruned by the save action.
export const boardSnapshots = sqliteTable("board_snapshots", {
  id: integer("id").primaryKey({ autoIncrement: true }),
  // The status file's own timestamp (ISO 8601, Asia/Shanghai offset).
  sourceTs: text("source_ts").notNull(),
  // Which room the runner is in right now; null when it is in no room.
  room: text("room"),
  // What it is doing right now, in the source's own words (e.g. 进房).
  doing: text("doing"),
  // The runner's last action note, in the source's own words.
  last: text("last"),
  // The round it has joined and is staying in the room for, JSON-encoded;
  // null when it has not joined a round it is waiting on.
  guardJson: text("guard_json"),
  // Screenshot of the guard round as matched by the collector
  // ({id, ts, available} JSON); null when no screenshot matched. The
  // image bytes live in the collector's board-shots directory and are
  // read on demand by the getShot action — never stored here.
  guardShotJson: text("guard_shot_json"),
  // Xiaomi run state from its display_profile record ({profile,
  // desired_profile, pending, reason, updated_at} JSON): draw means
  // the four conditions (home WiFi + charging + nobody using + adb)
  // were met and it is drawing; original means paused/returned with
  // the reason and transition time. Null when unread / Huawei.
  runStateJson: text("run_state_json"),
  // 1 when the collector reports this device has no record yet
  // (no_record=true, e.g. the iPhone before its first run): the row
  // is a placeholder so the device still appears on the board as
  // 暂无记录/未开始 with today counts of 0 — not stale, not an error.
  // Null/0 on rows carrying a real record.
  noRecord: integer("no_record"),
  mode: text("mode"),
  codeVer: text("code_ver"),
  // Today's counters as recorded by the source. When todaySource is
  // "actions" these come from the day's actions log (whose stats survive a
  // runner restart); the status file's own stats reset to zero on restart,
  // so its counters are only stored when todaySource is "stats".
  discovered: integer("discovered").notNull().default(0),
  joined: integer("joined").notNull().default(0),
  missedCount: integer("missed_count").notNull().default(0),
  // Where today's joined rounds came from: "actions" (the day's actions
  // log) or "stats" (the status file's stats block, the fallback).
  todaySource: text("today_source"),
  // When the poller fetched this snapshot from the Windows records (ISO
  // 8601); null for snapshots saved by the retired agent-based refresh.
  fetchedAt: text("fetched_at"),
  // The poller's error text from its last read of the Windows records,
  // verbatim; null when that read succeeded.
  pollError: text("poll_error"),
  // Which phone this snapshot belongs to ("huawei" / "xiaomi"); null on
  // snapshots saved before the board went multi-device (those are the
  // Huawei line). The board keeps one newest snapshot per device.
  deviceKey: text("device_key"),
  // The device's display name as the poller labels it (华为 / 小米).
  deviceLabel: text("device_label"),
  // Whether the poller considered this device's runner alive at fetch
  // time (1/0); null when the snapshot predates the devices map.
  deviceAlive: integer("device_alive"),
  // Age in seconds of the device's status record at fetch time, as the
  // poller measured it; null when unknown.
  deviceStatusAgeSecs: integer("device_status_age_secs"),
  // Schema v2 evidence fields (2026-12-17 collector upgrade). runnerEnded
  // is 1 only when the status record itself says the runner ended; null
  // means no such evidence — staleness alone never proves 停抽/拔电.
  runnerEnded: integer("runner_ended"),
  stoppedEvidence: text("stopped_evidence"),
  // Plain-language error category from the collector (never raw text).
  errorCategory: text("error_category"),
  // Last time the collector successfully read this device's record.
  lastSuccessAt: text("last_success_at"),
  // When today's actions log was last read, its plain error category,
  // and whether today's counters are complete (0 = incomplete / last
  // known, must not be shown as a complete today count).
  actionsFetchedAt: text("actions_fetched_at"),
  actionsError: text("actions_error"),
  todayComplete: integer("today_complete"),
  // Which day the actions log belongs to (YYYYMMDD); when it is not
  // today, the stored today rounds are yesterday's and must not be
  // shown as today's.
  actionsDate: text("actions_date"),
  // Data-layer confirmed-join count for today (the snapshot slice's
  // score.confirmed, 2026-12-19): the 今日战绩 已确认 caliber — all
  // confirmed joins, including prize-unread ones. NOT
  // history_calendar's today entry, which counts only confirmed
  // joins with a readable prize and can run lower. Null when the
  // snapshot carried no score (older collector).
  scoreConfirmed: integer("score_confirmed"),
  // When this snapshot was saved into the board's database.
  savedAt: integer("saved_at", { mode: "timestamp_ms" })
    .notNull()
    .$defaultFn(() => new Date()),
});

// Known upcoming rounds from the snapshot's queue, already filtered to
// iPhone prizes and deduped by the save action.
export const queueRounds = sqliteTable("queue_rounds", {
  id: integer("id").primaryKey({ autoIncrement: true }),
  snapshotId: integer("snapshot_id").notNull(),
  room: text("room").notNull(),
  prize: text("prize").notNull(),
  // Draw instant (epoch ms), from the source's `draw` epoch-seconds value.
  drawAtMs: integer("draw_at_ms").notNull(),
  // When the runner first saw this round (ISO 8601 from the source).
  foundAt: text("found_at"),
  // Where this queue entry came from: "peer" when the other phone
  // discovered the round and shared it into this phone's queue, a device
  // key/label when the source names the discoverer, null when this phone
  // discovered it itself (or the source does not say).
  sharedFrom: text("shared_from"),
  // Which device has claimed this round to go join it, when the source
  // records a claim (device key/label, or "peer"); null when no claim is
  // recorded — the board then says 未认领 rather than guessing.
  claimBy: text("claim_by"),
});

// Today's already-joined iPhone rounds from the snapshot's stats.
export const todayRounds = sqliteTable("today_rounds", {
  id: integer("id").primaryKey({ autoIncrement: true }),
  snapshotId: integer("snapshot_id").notNull(),
  room: text("room").notNull(),
  prize: text("prize").notNull(),
  // Draw time as the source recorded it (ISO 8601, Asia/Shanghai offset).
  drawAt: text("draw_at").notNull(),
  // Result in the source's own words; null when no result was recorded.
  result: text("result"),
  confirmed: integer("confirmed").notNull().default(0),
  // The join screenshot the collector matched to this round, if any:
  // its id (file stem in board-shots), when it was taken, and whether
  // the image file has been read into the local cache yet (0 = still
  // being read, the page shows 截图读取中）. All null when no screenshot
  // matched this round — never another round's picture.
  shotId: text("shot_id"),
  shotTs: text("shot_ts"),
  shotAvailable: integer("shot_available"),
  // The screenshot taken for this round when join verification did
  // NOT confirm （核验未确认， e.g. a coupon popup covered the panel):
  // the collector returns it as unconfirmed_shot, separate from the
  // success shot above. Record only — the page never renders it
  // （未确认不放图， 2026-12-19 user); it only marks the round
  // 核验未确认 for the 暂无成功截图 label. Null when the
  // round has a success shot or no picture at all.
  unconfirmedShotId: text("unconfirmed_shot_id"),
  unconfirmedShotTs: text("unconfirmed_shot_ts"),
  unconfirmedShotAvailable: integer("unconfirmed_shot_available"),
});

// Collection-chain state from the snapshot file's top level (schema v2):
// whether the collector is still reading Windows, when it last succeeded,
// and how many reads in a row have failed. One row (id=1), replaced only
// by a snapshot at least as new. This is what lets the page say
// "读不到 Windows 记录…抽奖是否继续未知" instead of dressing old device
// records up as live, and to notice the collector itself having stopped
// (snapshot_at no longer advancing).
export const boardCollection = sqliteTable("board_collection", {
  id: integer("id").primaryKey(),
  snapshotAt: text("snapshot_at"),
  lastAttemptAt: text("last_attempt_at"),
  lastSuccessAt: text("last_success_at"),
  lastWindowsSuccessAt: text("last_windows_success_at"),
  consecutiveFailures: integer("consecutive_failures").notNull().default(0),
  fetchDurationMs: integer("fetch_duration_ms"),
  partial: integer("partial").notNull().default(0),
  errorCategory: text("error_category"),
  // Where the records came from: "windows" / "cloud" / "none".
  source: text("source"),
  // 福袋情况 (2026-12-19): this golden period's prize changes found
  // while patrolling rooms, as the collector's prize_situation JSON
  // ({available, period_label, period_start, period_end, generated_at,
  // items:[{ts, room, room_display, old_prize, new_prize, device,
  // device_label, skip_until}]}). Items are already filtered to the
  // current period by the data layer; skip_until marks a room whose
  // prize turned into something not drawn （如电瓶车） and is skipped
  // for patrol/joining until the period ends. Null when the snapshot
  // carried no such field — the page then says 暂时读不到， never
  // 本时段无变化.
  prizeSituationJson: text("prize_situation_json"),
  // 现在能抽的直播间 (2026-12-19): rooms confirmed in the last
  // 30 minutes with a prize in the drawn scope, as the collector's
  // valid_rooms JSON ({available, window_minutes, generated_at,
  // items:[{room, room_display, prize, prize_display, last_seen_at,
  // devices, device_labels, next_draw_at}]}). Already deduped across
  // phones, period-skipped rooms excluded, sorted by next draw — all
  // by the Windows data layer; the board only displays it. Null when
  // the snapshot carried no such field — the page then says 暂时读不到，
  // never 最近半小时还没确认到.
  validRoomsJson: text("valid_rooms_json"),
  // 历史战绩日历 (2026-12-19): per-day confirmed-join counts split by
  // device and prize, as the collector's history_calendar JSON
  // ({available, generated_at, today, days:{"2026-12-19":{confirmed,
  // devices:{huawei,xiaomi}, prizes:{i17:17,...}}}, coverage}).
  // Only days with raw records appear in days (from 2026-12-13); a
  // date missing from days is no data and the calendar cell shows the
  // date only — never a filled-in number. Confirmed joins with a
  // readable prize only （状态不明 and prize-unread confirmed rounds
  // both excluded; prize names are short names shown as-is). Null
  // when the snapshot carried no such
  // field — the panel then says 历史战绩暂时读不到.
  historyCalendarJson: text("history_calendar_json"),
  savedAt: integer("saved_at", { mode: "timestamp_ms" })
    .notNull()
    .$defaultFn(() => new Date()),
});
