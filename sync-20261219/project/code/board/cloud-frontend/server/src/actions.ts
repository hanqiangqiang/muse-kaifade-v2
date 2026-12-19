// Actions for the iPhone 福袋看板.
//
// The board is strictly read-only toward the outside world. Its data comes
// from one local snapshot file that a read-only poller (systemd service
// fudai-board-poller, outside this space) rewrites about every 40 seconds
// from the Windows runner's own records (status-now.json plus the day's
// actions log). Nothing here operates the phone or the drawing program,
// and nothing here talks to Windows any more.
//
//   getBoard      — reads the snapshot file (through the privileged file
//                   reader), validates and stores it, and returns the
//                   board. When the file cannot be read or does not parse,
//                   it returns the last stored snapshot and says so
//                   (fromCache) instead of blanking the board.
//   refreshBoard  — the same local re-read, kept for the page's refresh
//                   button and the existing 2-minute schedule; it never
//                   dispatches a background agent. With manual:true
//                   (the page's 「重新获取」 button only) it asks the
//                   poller for one fetch and waits briefly for the
//                   snapshot to advance — outside the golden periods
//                   (08:00–15:00, 20:00–01:30 Asia/Shanghai) the poller
//                   fetches only on that manual request (2026-12-19
//                   user: 黄金时段结束之后不用刷新看板了，手动点才刷新）.
//                   The ask is primarily a database write: production
//                   testing showed the privileged trigger-file write
//                   does not land on the host, while a DB write does
//                   (app.db-wal advances), so off-golden the poller
//                   treats a wal advance as the manual signal. That
//                   makes every other off-golden path write-free by
//                   contract: scheduled refreshBoard (no manual)
//                   never writes, and getBoard writes only when the
//                   database holds nothing yet — otherwise the
//                   2-minute schedule or a page/widget read would
//                   itself trigger the fetch it must not trigger.
//   saveSnapshot  — kept only so snapshots saved by the old agent-based
//                   refresh still validate; nothing calls it now.

import {
defineAction,
z,
type ActionsModule,
type Ctx,
} from "@hatch/space-sdk";
import { privileged } from "@space/privileged";
import { asc, desc, eq, inArray, isNull, or } from "drizzle-orm";
import type { BatchItem } from "drizzle-orm/batch";
import * as schema from "./schema";

// The poller's snapshot file shape:
//   { fetched_at, error, last_attempt_at?, status: {...}, today_rounds,
//     today_missed }
// `status` is the Windows status file verbatim; `today_rounds` are the
// day's joined iPhone rounds from the actions log (result already reduced
// to the part after "结果:"); `today_missed` is the day's 错过 count. On a
// failed poll the file keeps the last good status and carries `error`.
const queueItemInput = z.object({
  room: z.string(),
  prize: z.string(),
  draw: z.number(),
  found_at: z.string().nullish(),
  // "peer" when the other phone discovered this round and shared it into
  // this phone's queue; absent when this phone found it itself.
  shared_from: z.unknown().optional(),
  // Claim markers, under whichever name the runner records them; read
  // leniently (string only) so an unexpected shape never breaks the board.
  claimed_by: z.unknown().optional(),
  claim_by: z.unknown().optional(),
  claim_device: z.unknown().optional(),
  assigned_to: z.unknown().optional(),
  assignee: z.unknown().optional(),
  owner: z.unknown().optional(),
});
// A join screenshot reference as the collector matches it to a round:
// {id, ts, available}. The id is the file stem in the collector's
// board-shots cache (<id>-thumb.jpg / <id>-large.jpg); available=false
// means the record matched but the image is still being read in the
// background. Read leniently (unknown in, strict parse here) so a
// malformed shot never breaks the board, and an id outside the strict
// shape is treated as no screenshot at all.
const shotIdPattern = /^(huawei|xiaomi|iphone)-\d{8}-\d{6}-[0-9a-f]{8}$/;
const shotRefInput = z.object({
  id: z.string().regex(shotIdPattern),
  ts: z.string().nullish(),
  available: z.boolean().nullish(),
});
type ShotRef = { id: string; ts: string | null; available: boolean };
function parseShotRef(value: unknown): ShotRef | null {
  const parsed = shotRefInput.safeParse(value);
  if (!parsed.success) return null;
  return {
    id: parsed.data.id,
    ts: parsed.data.ts ?? null,
    available: parsed.data.available !== false,
  };
}

// A success screenshot may only ride on the round it was matched to,
// and only once that round's join is confirmed: a 核验未确认 / 状态不明
// round never carries one (the page shows 暂无成功截图 in its place and
// keeps saying 状态不明）, however well a picture fits its time window.
// The matching key the board can verify is device + shot time + draw
// time: the shot id itself encodes the device and the Shanghai
// wall-clock second it was taken (<device>-YYYYMMDD-HHMMSS-<hash>,
// device = huawei / xiaomi / iphone — the iPhone 11's confirmed joins
// return their success screenshots the same way), and the collector
// only matches a join screenshot taken in the window
// [draw-300s, draw+30s]. A shot that fails any part of that key —
// another phone's picture, a time outside the window, an unreadable
// time — is dropped to "暂无截图" rather than shown on a round it does
// not belong to. One shot id also belongs to exactly one round: when
// the same id somehow lands on several rounds, only the confirmed
// round whose draw follows the shot most closely keeps it.
function shotTimeMs(shot: ShotRef): number | null {
  if (shot.ts) {
    const ms = new Date(shot.ts).getTime();
    if (Number.isFinite(ms)) return ms;
  }
  const m = /^(?:huawei|xiaomi|iphone)-(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})-[0-9a-f]{8}$/.exec(
    shot.id,
  );
  if (!m) return null;
  const ms = new Date(
    `${m[1]}-${m[2]}-${m[3]}T${m[4]}:${m[5]}:${m[6]}+08:00`,
  ).getTime();
  return Number.isFinite(ms) ? ms : null;
}

function shotFitsRound(
  deviceKey: string,
  drawMs: number,
  shot: ShotRef | null,
): shot is ShotRef {
  if (!shot || !Number.isFinite(drawMs)) return false;
  if (!shot.id.startsWith(`${deviceKey}-`)) return false;
  const shotMs = shotTimeMs(shot);
  if (shotMs == null) return false;
  const deltaMs = drawMs - shotMs;
  return deltaMs >= -30_000 && deltaMs <= 300_000;
}

type RunState = {
  profile: string | null;
  desiredProfile: string | null;
  pending: boolean;
  reason: string | null;
  updatedAt: string | null;
};
// Accepts both the collector's snake_case snapshot shape and the
// camelCase shape stored in run_state_json.
const runStateInput = z.object({
  profile: z.string().nullish(),
  desired_profile: z.string().nullish(),
  desiredProfile: z.string().nullish(),
  pending: z.boolean().nullish(),
  reason: z.string().nullish(),
  updated_at: z.string().nullish(),
  updatedAt: z.string().nullish(),
});
function parseRunState(value: unknown): RunState | null {
  const parsed = runStateInput.safeParse(value);
  if (!parsed.success) return null;
  const d = parsed.data;
  const desired = d.desired_profile ?? d.desiredProfile ?? null;
  if (d.profile == null && desired == null && d.reason == null) return null;
  return {
    profile: d.profile ?? null,
    desiredProfile: desired,
    pending: d.pending === true,
    reason: d.reason ?? null,
    updatedAt: d.updated_at ?? d.updatedAt ?? null,
  };
}

const statsRoundInput = z.object({
  room: z.string(),
  prize: z.string(),
  draw_at: z.string(),
  join_remaining: z.number().nullish(),
  result: z.string().nullish(),
  confirmed: z.boolean().nullish(),
  shot: z.unknown().optional(),
  // Screenshot taken for the round whose join verification did not
  // confirm; returned by the collector instead of `shot`.
  unconfirmed_shot: z.unknown().optional(),
});
const statusInput = z.object({
  ts: z.string().min(1),
  room: z.string().nullish(),
  doing: z.string().nullish(),
  last: z.string().nullish(),
  guard: z.unknown().optional(),
  queue_next: z.string().nullish(),
  queue: z
    .array(z.unknown())
    .default([])
    .transform((items) =>
      items.flatMap((item) => {
        const parsed = queueItemInput.safeParse(item);
        return parsed.success ? [parsed.data] : [];
      }),
    ),
  stats: z
    .object({
      discovered: z.number().default(0),
      joined: z.number().default(0),
      missed: z.array(z.unknown()).default([]),
      rounds: z
        .array(z.unknown())
        .default([])
        .transform((items) =>
          items.flatMap((item) => {
            const parsed = statsRoundInput.safeParse(item);
            return parsed.success ? [parsed.data] : [];
          }),
        ),
    })
    .nullish(),
  mode: z.string().nullish(),
  code_ver: z.string().nullish(),
});
const todayRoundInput = z.object({
  room: z.string(),
  prize: z.string(),
  draw_at: z.string(),
  result: z.string().nullish(),
  // Present only if the collector starts carrying join confirmation on
  // today_rounds itself; absent means the actions-log round is a
  // confirmed join, as before.
  confirmed: z.boolean().nullish(),
  // The screenshot matched to this round, or null when none matched.
  shot: z.unknown().optional(),
  // The round's 核验未确认 screenshot (collector's unconfirmed_shot):
  // a picture was taken and returned, but verification did not
  // confirm the join, so it must never pose as a success shot.
  unconfirmed_shot: z.unknown().optional(),
  // Windows-side preprocessing (2026-12-18): merged_rounds entries
  // carry display-cleaned room/prize names. When present they are the
  // names the board stores and shows; the raw readings stay in
  // room/prize for provenance but are not displayed.
  room_display: z.string().nullish(),
  prize_display: z.string().nullish(),
  join_remaining: z.number().nullish(),
});
// One phone's slice of the snapshot file (the `devices` map the poller
// added once a second phone, 小米, got its own runner): same shape as the
// top level, plus the poller's own liveness verdict for that phone.
const deviceSnapshotInput = z.object({
  key: z.string().nullish(),
  label: z.string().nullish(),
  fetched_at: z.string().nullish(),
  error: z.string().nullish(),
  // Parsed separately per device: a malformed status for one phone is
  // that phone's "记录读不懂", never a whole-board failure.
  status: z.unknown().nullish(),
  today_rounds: z
    .array(z.unknown())
    .default([])
    .transform((items) =>
      items.flatMap((item) => {
        const parsed = todayRoundInput.safeParse(item);
        return parsed.success ? [parsed.data] : [];
      }),
    ),
  today_missed: z.number().default(0),
  status_age_secs: z.number().nullish(),
  alive: z.boolean().nullish(),
  // Schema v2 (2026-12-17 collector upgrade). source_ts is the record's
  // own timestamp — the only clock staleness may be judged by; fetched_at
  // is merely when the collector last read (possibly old) records.
  // runner_ended is true only when the record itself says the runner
  // ended, null when there is no such evidence.
  source_ts: z.string().nullish(),
  last_success_at: z.string().nullish(),
  actions_fetched_at: z.string().nullish(),
  actions_date: z.string().nullish(),
  actions_error: z.string().nullish(),
  today_complete: z.boolean().nullish(),
  runner_ended: z.boolean().nullish(),
  stopped_evidence: z.string().nullish(),
  error_category: z.string().nullish(),
  // Success screenshot of the round currently being guarded, matched
  // by the collector; null when there is no guard round or no
  // screenshot matched it. It is only shown once the guard round's
  // join is confirmed — an unconfirmed guard round shows
  // 暂无成功截图 and keeps saying unconfirmed.
  guard_shot: z.unknown().nullish(),
  // Xiaomi run state (display_profile): draw/original + reason +
  // transition time; null when the collector could not read it.
  run_state: z.unknown().nullish(),
  // Windows-side preprocessing (2026-12-18): today's rounds already
  // merged and deduped on Windows (actions log + status stats), each
  // with its matched screenshot and display-cleaned room/prize names,
  // so the board no longer merges today_rounds + stats itself. With
  // preprocessed_at + score also present the list is authoritative
  // (待查定性 overrides applied; empty is a true 0) and replaces
  // stored rounds outright; absent/unreadable (older collector /
  // preprocessing failed) falls back to the old board-side merge.
  // The sibling `score` aggregate's
  // confirmed count is read (score.confirmed, below): since
  // 2026-12-19 今日战绩's 已确认 is each phone's score.confirmed
  // (all confirmed joins, including ones whose prize was not read
  // clearly) — never history_calendar's today entry, which since
  // the same day counts only confirmed joins with a readable prize
  // and can run lower. Not the board's any-join-evidence count
  // either, which ran 3 higher than the data layer (36 vs 33).
  // True when this device has produced no record yet (the iPhone
  // before its first run: status=null, today_rounds=[]). That is a
  // stated state — 暂无记录/未开始 — not staleness and not an error;
  // once records appear the collector flips it false and data flows
  // through the same path as the other phones.
  no_record: z.boolean().nullish(),
  merged_rounds: z
    .array(z.unknown())
    .nullish()
    .transform((items) =>
      items == null
        ? null
        : items.flatMap((item) => {
            const parsed = todayRoundInput.safeParse(item);
            return parsed.success ? [parsed.data] : [];
          }),
    ),
  preprocessed_at: z.string().nullish(),
  // Windows preprocessing aggregate ({joined, confirmed, unknown,
  // won, lost, pending, by_prize}). score.confirmed IS the
  // 今日战绩 已确认 (all confirmed joins); with preprocessed_at
  // and merged_rounds present, the whole aggregate + list is the
  // settled today record (overrides applied) and replaces any
  // board-side recomputation from raw actions. Parsed tolerantly
  // in scoreOf/scoreConfirmedOf; absent/unreadable stays null.
  score: z.unknown().nullish(),
});
type DeviceSnapshot = z.infer<typeof deviceSnapshotInput>;

const fileSnapshotInput = z.object({
  schema_version: z.number().nullish(),
  fetched_at: z.string().nullish(),
  error: z.string().nullish(),
  // Schema v2 collection-chain state. fetched_at/last_success_at only
  // advance on a successful read (a failure never refreshes them);
  // snapshot_at is when the collector last wrote the file at all, so a
  // frozen snapshot_at means the collector itself has stopped.
  snapshot_at: z.string().nullish(),
  last_attempt_at: z.string().nullish(),
  last_success_at: z.string().nullish(),
  last_windows_success_at: z.string().nullish(),
  consecutive_failures: z.number().nullish(),
  fetch_duration_ms: z.number().nullish(),
  partial: z.boolean().nullish(),
  error_category: z.string().nullish(),
  source: z.string().nullish(),
  // Top-level mirror of the Huawei slice's guard screenshot (legacy
  // snapshots without the devices map).
  guard_shot: z.unknown().nullish(),
  status: z.unknown().nullish(),
  today_rounds: z
    .array(z.unknown())
    .default([])
    .transform((items) =>
      items.flatMap((item) => {
        const parsed = todayRoundInput.safeParse(item);
        return parsed.success ? [parsed.data] : [];
      }),
    ),
  today_missed: z.number().default(0),
  // Per-phone data keyed by device key ("huawei" / "xiaomi"). Absent in
  // snapshots written before the second phone existed; the top-level
  // fields are then the (only) Huawei line.
  devices: z.record(z.string(), deviceSnapshotInput).nullish(),
  // 福袋情况 (2026-12-19): this golden period's prize changes found
  // while patrolling ({available, period_label, period_start,
  // period_end, generated_at, items:[{ts, room, room_display,
  // old_prize, new_prize, device, device_label, skip_until}]}),
  // already filtered to the current period by the data layer. Parsed
  // tolerantly in prizeSituationOf; absent/unreadable means the page
  // says 福袋情况暂时读不到， never 本时段无变化.
  prize_situation: z.unknown().nullish(),
  // 现在能抽的直播间 (2026-12-19): rooms confirmed in the last
  // 30 minutes whose prize is in the drawn scope ({available,
  // window_minutes, generated_at, items:[{room, room_display, prize,
  // prize_display, last_seen_at, devices, device_labels,
  // next_draw_at}]}), already deduped across phones, period-skipped
  // rooms excluded and sorted by next draw by the Windows data layer.
  // Parsed tolerantly in validRoomsOf; absent/unreadable means the
  // page says 现在能抽的直播间暂时读不到， never 还没确认到.
  valid_rooms: z.unknown().nullish(),
  // 历史战绩日历 (2026-12-19): per-day confirmed-join counts split by
  // device and prize ({available, generated_at, today:"2026-12-19",
  // days:{"2026-12-19":{confirmed, devices:{huawei,xiaomi},
  // prizes:{i17:17,...}}}, coverage:{huawei:[...],xiaomi:[...]}}).
  // Counts are confirmed joins with a readable prize only; prize
  // names are the data layer's short names, shown as-is.
  // Only days with raw records appear in days; a missing date is no
  // data. Parsed tolerantly in historyCalendarOf; absent/unreadable
  // means the panel says 历史战绩暂时读不到， never invented numbers.
  history_calendar: z.unknown().nullish(),
});
type FileSnapshot = z.infer<typeof fileSnapshotInput>;

// saveSnapshot's request: the old agent refresh passed the decoded status
// JSON (plus optional actions-log extras). Kept unchanged so any snapshot
// saved that way still validates.
const snapshotInput = statusInput.extend({
  actions_rounds: z.array(statsRoundInput).nullish(),
  actions_missed: z.number().nullish(),
});

// The guard object in the status file: the round the runner has joined and
// is staying in the room for. Only the fields the board shows are read out.
const guardInput = z.object({
  room: z.string(),
  prize: z.string(),
  draw_epoch: z.number(),
  state: z.string().nullish(),
});

const queueRoundOut = z.object({
  room: z.string(),
  prize: z.string(),
  drawAtMs: z.number(),
  drawHms: z.string(),
  foundAt: z.string().nullable(),
  status: z.enum(["joined_waiting", "current_room", "not_joined"]),
  // "peer" / device key / label when another phone discovered this round
  // and shared it in; null when this phone discovered it itself.
  sharedFrom: z.string().nullable(),
  // Which device claimed this round to go join it, as recorded by the
  // source; null when no claim is recorded.
  claimBy: z.string().nullable(),
});
// A matched join screenshot, passed through as the collector recorded
// it. available=false: matched, image still being read — the page
// shows 截图读取中 and retries on the next refresh, never "no shot".
const shotOut = z.object({
  id: z.string(),
  ts: z.string().nullable(),
  available: z.boolean(),
});
const todayRoundOut = z.object({
  room: z.string(),
  prize: z.string(),
  // Draw instant (ISO 8601, Asia/Shanghai offset) so the page can age
  // the most recent joined round live and surface a participation
  // gap （已多久没参加到新轮次） without guessing from the clock text.
  drawAt: z.string(),
  drawHms: z.string(),
  resultText: z.string(),
  // False for a round only the status record knows about whose join
  // was never confirmed （状态不明）; it is listed and counted in the
  // record total, but never as a confirmed join.
  confirmed: z.boolean(),
  shot: shotOut.nullable(),
  // Whether a 核验未确认 screenshot exists for this round (taken and
  // returned, but no success shot). Boolean only — the picture's id
  // never leaves the server （未确认不放图， 2026-12-19 user): the
  // page only needs the mark so the picture slot reads 暂无成功截图，
  // and getShot refuses unconfirmed-shot ids outright.
  hasUnconfirmedShot: z.boolean(),
});
// One phone's 今日战绩， always all prizes: the merged today rounds
// (actions-log rounds + status-record rounds, deduped) split by
// normalized prize content. Each prize row reports results only
// （中奖 + 未中 + 待查 = that row's 台次）; join confirmation （已确认 /
// 状态不明， where 状态不明 includes rounds with no confirmation mark)
// is a separate count in the summary, so a 状态不明 round whose 未中
// popup was read still counts as 未中 here.
const recordPrizeOut = z.object({
  prize: z.string(),
  total: z.number(),
  wins: z.number(),
  losses: z.number(),
  pending: z.number(),
});
const todayRecordOut = z.object({
  total: z.number(),
  confirmed: z.number(),
  unconfirmed: z.number(),
  wins: z.number(),
  losses: z.number(),
  pending: z.number(),
  prizes: z.array(recordPrizeOut),
});
const guardRoundOut = z.object({
  room: z.string(),
  prize: z.string(),
  drawAtMs: z.number(),
  drawHms: z.string(),
  // The runner's own join state for this round ("joined" /
  // "unconfirmed" / …) as recorded; an unconfirmed guard round must
  // keep saying unconfirmed — a screenshot never upgrades it.
  state: z.string().nullable(),
});
// One phone's board: everything the page shows for a single device,
// plus the poller's liveness verdict for it.
const deviceBoard = z.object({
  key: z.string(),
  label: z.string(),
  hasData: z.boolean(),
  // True when the collector says this phone has no record yet
  // （暂无记录/未开始）: hasData is false, today counts are a true 0,
  // and the page must not word it as 停更 or a read failure.
  noRecord: z.boolean(),
  sourceTs: z.string().nullable(),
  sourceHms: z.string().nullable(),
  // When the poller last fetched this device's snapshot from Windows
  // (ISO), as opposed to sourceTs, the status record's own timestamp.
  fetchedAt: z.string().nullable(),
  room: z.string().nullable(),
  doing: z.string().nullable(),
  last: z.string().nullable(),
  guarding: z.boolean(),
  // The joined round being waited on, whatever its prize is.
  guard: guardRoundOut.nullable(),
  // Screenshot of the guard round when the collector matched one;
  // null when there is no live guard round or no matched screenshot.
  guardShot: shotOut.nullable(),
  // Xiaomi run state (charging/drawing vs paused/returned + reason +
  // transition time); null for Huawei or when unread — the page then
  // says 状态未知 instead of guessing.
  runState: z
    .object({
      profile: z.string().nullable(),
      desiredProfile: z.string().nullable(),
      pending: z.boolean(),
      reason: z.string().nullable(),
      updatedAt: z.string().nullable(),
    })
    .nullable(),
  mode: z.string().nullable(),
  queue: z.array(queueRoundOut),
  todayRounds: z.array(todayRoundOut),
  todayDiscovered: z.number(),
  todayJoined: z.number(),
  // How many of today's joined rounds were for an iPhone; the page's
  // 只看 iPhone view shows this as its 参加 count.
  todayJoinedIphone: z.number(),
  // Joined records whose result is not yet confirmed （结果待查）; never
  // folded into 未中奖， and 参加记录 is not "全部确认参加".
  todayPending: z.number(),
  todayPendingIphone: z.number(),
  // Joined rounds whose join was never confirmed （状态不明）, all
  // prizes and the iPhone subset.
  todayUnconfirmed: z.number(),
  todayUnconfirmedIphone: z.number(),
  // 今日战绩： merged today rounds split by prize content, always all
  // prizes regardless of the page's 只看 iPhone / 全部奖品 toggle.
  todayRecord: todayRecordOut,
  // Data-layer confirmed count for today (score.confirmed) as last
  // stored; null when no score was ever read for this phone. The
  // 战绩 已确认 itself is aligned onto this in boardFromDb —
  // history_calendar's today entry is a narrower caliber
  // (confirmed + prize read clearly) and never substitutes.
  scoreConfirmed: z.number().nullable(),
  todayMissed: z.number(),
  // Where today's joined rounds came from: "actions" (the day's actions
  // log, via the poller snapshot) or "stats" (the status file's stats
  // fallback).
  todaySource: z.enum(["actions", "stats"]),
  // The poller's own error text for this device, verbatim, when its last
  // read of the Windows records failed; null when the last read succeeded.
  pollError: z.string().nullable(),
  // The poller's verdict: false when this device's runner is stopped or
  // unreachable; null for snapshots that predate the devices map.
  alive: z.boolean().nullable(),
  // Age in seconds of this device's status record when the poller
  // fetched it; null when unknown. A frozen value from collection time —
  // the page must compute the current age from sourceTs at render time,
  // never present this as the current age.
  statusAgeSecs: z.number().nullable(),
  // True only when the record itself says the runner ended; null when
  // there is no such evidence (staleness alone proves neither 停抽 nor
  // 拔电）.
  runnerEnded: z.boolean().nullable(),
  stoppedEvidence: z.string().nullable(),
  // Plain-language error category; never raw exception/connection text.
  errorCategory: z.string().nullable(),
  lastSuccessAt: z.string().nullable(),
  actionsFetchedAt: z.string().nullable(),
  // Day the today statistics belong to (YYYYMMDD); not today means the
  // page must say 今日记录还没读到 instead of showing old counts.
  actionsDate: z.string().nullable(),
  actionsError: z.string().nullable(),
  // False when today's counters are incomplete / last-known; the page
  // must say so instead of presenting them as a complete today count.
  todayComplete: z.boolean().nullable(),
});

// Collection-chain state: is the collector still reading Windows, when
// did it last succeed, how many failures in a row. Kept separate from
// per-device staleness so "读不到 Windows" and "某台记录停更" are never
// conflated.
const collectionOut = z.object({
  source: z.string().nullable(),
  snapshotAt: z.string().nullable(),
  lastAttemptAt: z.string().nullable(),
  lastSuccessAt: z.string().nullable(),
  lastWindowsSuccessAt: z.string().nullable(),
  consecutiveFailures: z.number(),
  fetchDurationMs: z.number().nullable(),
  partial: z.boolean(),
  errorCategory: z.string().nullable(),
});
type DeviceBoard = z.infer<typeof deviceBoard>;

// 福袋情况： prize changes found while patrolling in the current
// golden period. available=false means the collector could not
// provide it (or the field is missing) — the page says 暂时读不到
// and never dresses that up as 本时段无变化. Items are the data
// layer's current-period list only; oldPrize null means only the
// new prize was seen （如电瓶车就写电瓶车）; skipUntil non-null means
// the room turned into a prize that is not drawn and is skipped for
// patrol/joining until the period ends.
const prizeSituationOut = z.object({
  available: z.boolean(),
  periodLabel: z.string().nullable(),
  periodStart: z.string().nullable(),
  periodEnd: z.string().nullable(),
  generatedAt: z.string().nullable(),
  items: z.array(
    z.object({
      ts: z.string(),
      room: z.string(),
      oldPrize: z.string().nullable(),
      newPrize: z.string(),
      device: z.string().nullable(),
      deviceLabel: z.string().nullable(),
      skipUntil: z.string().nullable(),
    }),
  ),
});
type PrizeSituation = z.infer<typeof prizeSituationOut>;

const PRIZE_SITUATION_UNAVAILABLE: PrizeSituation = {
  available: false,
  periodLabel: null,
  periodStart: null,
  periodEnd: null,
  generatedAt: null,
  items: [],
};

const prizeSituationItemInput = z.object({
  ts: z.string(),
  room: z.string().nullish(),
  room_display: z.string().nullish(),
  old_prize: z.string().nullish(),
  new_prize: z.string(),
  device: z.string().nullish(),
  device_label: z.string().nullish(),
  skip_until: z.string().nullish(),
});
const prizeSituationInput = z.object({
  available: z.boolean(),
  period_label: z.string().nullish(),
  period_start: z.string().nullish(),
  period_end: z.string().nullish(),
  generated_at: z.string().nullish(),
  items: z
    .array(z.unknown())
    .default([])
    .transform((items) =>
      items.flatMap((item) => {
        const parsed = prizeSituationItemInput.safeParse(item);
        if (!parsed.success) return [];
        const room = (parsed.data.room_display ?? parsed.data.room ?? "").trim();
        const newPrize = parsed.data.new_prize.trim();
        if (!room || !newPrize) return [];
        const oldPrize = parsed.data.old_prize?.trim();
        return [
          {
            ts: parsed.data.ts,
            room,
            oldPrize: oldPrize ? oldPrize : null,
            newPrize,
            device: parsed.data.device ?? null,
            deviceLabel: parsed.data.device_label ?? null,
            skipUntil: parsed.data.skip_until ?? null,
          },
        ];
      }),
    ),
});

// Parse the collector's prize_situation (or the stored JSON of it).
// Anything missing or unreadable is unavailable, never an empty
// "no changes this period".
function prizeSituationOf(raw: unknown): PrizeSituation {
  const parsed = prizeSituationInput.safeParse(raw);
  if (!parsed.success || !parsed.data.available) {
    return PRIZE_SITUATION_UNAVAILABLE;
  }
  return {
    available: true,
    periodLabel: parsed.data.period_label ?? null,
    periodStart: parsed.data.period_start ?? null,
    periodEnd: parsed.data.period_end ?? null,
    generatedAt: parsed.data.generated_at ?? null,
    items: parsed.data.items,
  };
}

// 现在能抽的直播间： rooms confirmed while patrolling in the last
// windowMinutes whose prize is in the drawn scope. The data layer
// already deduped across phones, excluded this period's skipped
// rooms and sorted by next draw; the board displays as-is and never
// derives rooms itself. available=false means the collector could
// not provide it (or the field is missing) — the page says 暂时读不到
// and never dresses that up as 还没确认到能抽的直播间. nextDrawAt
// null means no known next round for that room (not estimated).
const validRoomsOut = z.object({
  available: z.boolean(),
  windowMinutes: z.number().nullable(),
  generatedAt: z.string().nullable(),
  items: z.array(
    z.object({
      room: z.string(),
      prize: z.string(),
      lastSeenAt: z.string().nullable(),
      deviceLabels: z.array(z.string()),
      nextDrawAt: z.string().nullable(),
    }),
  ),
});
type ValidRooms = z.infer<typeof validRoomsOut>;

const VALID_ROOMS_UNAVAILABLE: ValidRooms = {
  available: false,
  windowMinutes: null,
  generatedAt: null,
  items: [],
};

const validRoomItemInput = z.object({
  room: z.string().nullish(),
  room_display: z.string().nullish(),
  prize: z.string().nullish(),
  prize_display: z.string().nullish(),
  last_seen_at: z.string().nullish(),
  device_labels: z.array(z.unknown()).nullish(),
  next_draw_at: z.string().nullish(),
});
const validRoomsInput = z.object({
  available: z.boolean(),
  window_minutes: z.number().nullish(),
  generated_at: z.string().nullish(),
  items: z
    .array(z.unknown())
    .default([])
    .transform((items) =>
      items.flatMap((item) => {
        const parsed = validRoomItemInput.safeParse(item);
        if (!parsed.success) return [];
        const room = (parsed.data.room_display ?? parsed.data.room ?? "").trim();
        const prize = (
          parsed.data.prize_display ??
          parsed.data.prize ??
          ""
        ).trim();
        if (!room || !prize) return [];
        return [
          {
            room,
            prize,
            lastSeenAt: parsed.data.last_seen_at ?? null,
            deviceLabels: (parsed.data.device_labels ?? []).filter(
              (label): label is string =>
                typeof label === "string" && label.trim() !== "",
            ),
            nextDrawAt: parsed.data.next_draw_at ?? null,
          },
        ];
      }),
    ),
});

// Parse the collector's valid_rooms (or the stored JSON of it).
// Anything missing or unreadable is unavailable, never an empty
// "no usable rooms confirmed".
function validRoomsOf(raw: unknown): ValidRooms {
  const parsed = validRoomsInput.safeParse(raw);
  if (!parsed.success || !parsed.data.available) {
    return VALID_ROOMS_UNAVAILABLE;
  }
  return {
    available: true,
    windowMinutes: parsed.data.window_minutes ?? null,
    generatedAt: parsed.data.generated_at ?? null,
    items: parsed.data.items,
  };
}

// 历史战绩日历： per-day counts split by device and by prize,
// aggregated by the data layer from the raw records (only days
// with records appear; a date absent from days is no data and its
// calendar cell shows the date only — future and no-data dates
// are never filled in). Caliber (2026-12-19 user): confirmed joins
// whose prize was read clearly only — 状态不明 rounds and
// confirmed-but-prize-unread rounds are both out, so today's
// calendar number can be lower than 今日战绩's 已确认
// (score.confirmed, all confirmed). Prize names arrive already
// normalized to short names (i17 / i17pro / i18 / iduo / 华为 /
// 红米 / 小米 / iPad / MacBook / 平板） and pass through as-is;
// numbers are never recomputed here. A device
// appears in a day's devices only when that phone has records that
// day (e.g. 小米 starts 2026-12-16), so a missing device line means
// no record, not a recorded zero. available=false means the
// collector could not provide it (or the field is missing) — the
// panel says 历史战绩暂时读不到 and never dresses that up as no
// history.
const historyCalendarOut = z.object({
  available: z.boolean(),
  generatedAt: z.string().nullable(),
  // The data layer's today (YYYY-MM-DD, Asia/Shanghai); the calendar
  // highlights it and opens on its month. Null when unavailable.
  today: z.string().nullable(),
  days: z.array(
    z.object({
      date: z.string(),
      confirmed: z.number(),
      devices: z.array(
        z.object({
          key: z.string(),
          label: z.string(),
          count: z.number(),
        }),
      ),
      prizes: z.array(
        z.object({
          prize: z.string(),
          count: z.number(),
        }),
      ),
    }),
  ),
});
type HistoryCalendar = z.infer<typeof historyCalendarOut>;

const HISTORY_CALENDAR_UNAVAILABLE: HistoryCalendar = {
  available: false,
  generatedAt: null,
  today: null,
  days: [],
};

const HISTORY_DEVICE_LABELS: Record<string, string> = {
  huawei: "华为",
  xiaomi: "小米",
  iphone: "iPhone",
};
const HISTORY_DEVICE_ORDER = ["huawei", "xiaomi", "iphone"];

function historyCountOf(value: unknown): number | null {
  return typeof value === "number" &&
    Number.isFinite(value) &&
    value >= 0
    ? Math.round(value)
    : null;
}

// Parse the collector's history_calendar (or the stored JSON of it).
// Anything missing or unreadable is unavailable, never an empty
// calendar posing as no history. Days/prizes with unreadable counts
// are dropped rather than guessed.
function historyCalendarOf(raw: unknown): HistoryCalendar {
  if (raw == null || typeof raw !== "object") {
    return HISTORY_CALENDAR_UNAVAILABLE;
  }
  const input = raw as {
    available?: unknown;
    generated_at?: unknown;
    today?: unknown;
    days?: unknown;
  };
  if (input.available !== true) return HISTORY_CALENDAR_UNAVAILABLE;
  const days: HistoryCalendar["days"] = [];
  if (input.days != null && typeof input.days === "object") {
    for (const [date, value] of Object.entries(
      input.days as Record<string, unknown>,
    )) {
      if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) continue;
      if (value == null || typeof value !== "object") continue;
      const day = value as {
        confirmed?: unknown;
        devices?: unknown;
        prizes?: unknown;
      };
      const confirmed = historyCountOf(day.confirmed);
      if (confirmed == null) continue;
      const devices: HistoryCalendar["days"][number]["devices"] = [];
      if (day.devices != null && typeof day.devices === "object") {
        const byKey = day.devices as Record<string, unknown>;
        for (const key of HISTORY_DEVICE_ORDER) {
          if (!(key in byKey)) continue;
          const count = historyCountOf(byKey[key]);
          if (count == null) continue;
          devices.push({
            key,
            label: HISTORY_DEVICE_LABELS[key] ?? key,
            count,
          });
        }
      }
      const prizes: HistoryCalendar["days"][number]["prizes"] = [];
      if (day.prizes != null && typeof day.prizes === "object") {
        for (const [prize, countValue] of Object.entries(
          day.prizes as Record<string, unknown>,
        )) {
          const name = prize.trim();
          const count = historyCountOf(countValue);
          // Prize-unread rounds never enter the calendar （没读清的
          // 不放进去）; the data layer already excludes them, this
          // only keeps a stray label off the page.
          if (!name || name === "奖品没读清" || count == null || count === 0)
            continue;
          prizes.push({ prize: name, count });
        }
        prizes.sort(
          (a, b) => b.count - a.count || a.prize.localeCompare(b.prize),
        );
      }
      days.push({ date, confirmed, devices, prizes });
    }
    days.sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0));
  }
  return {
    available: true,
    generatedAt:
      typeof input.generated_at === "string" ? input.generated_at : null,
    today:
      typeof input.today === "string" &&
      /^\d{4}-\d{2}-\d{2}$/.test(input.today)
        ? input.today
        : null,
    days,
  };
}

// A device slice's preprocessing aggregate ({joined, confirmed,
// unknown, won, lost, pending, by_prize}). Readable only when both
// joined and confirmed are real counts; anything missing or
// unreadable is null (no score), never a guessed zero. Together
// with preprocessed_at and merged_rounds, a readable score marks
// the slice as Windows-preprocessed with the 待查定性 overrides
// already applied (board_preprocess apply_overrides) — the board
// then takes merged_rounds + score as the today record verbatim
// instead of recomputing from the raw actions log (2026-12-19:
// recomputing resurrected 15 rounds the overrides had settled as
// not-joined, 华为 showed 55 台次/待查 19 against score
// joined 40/pending 0).
type PreprocessScore = {
  joined: number;
  confirmed: number;
  unknown: number | null;
  won: number | null;
  lost: number | null;
  pending: number | null;
};
function scoreOf(raw: unknown): PreprocessScore | null {
  if (raw == null || typeof raw !== "object") return null;
  const s = raw as Record<string, unknown>;
  const joined = historyCountOf(s.joined);
  const confirmed = historyCountOf(s.confirmed);
  if (joined == null || confirmed == null) return null;
  return {
    joined,
    confirmed,
    unknown: historyCountOf(s.unknown),
    won: historyCountOf(s.won),
    lost: historyCountOf(s.lost),
    pending: historyCountOf(s.pending),
  };
}

// score.confirmed out of a device slice's preprocessing aggregate.
// Kept tolerant on its own (a score carrying only confirmed still
// aligns 战绩 已确认）; the stricter scoreOf above is what marks a
// slice preprocessed-authoritative.
function scoreConfirmedOf(raw: unknown): number | null {
  if (raw == null || typeof raw !== "object") return null;
  return historyCountOf((raw as { confirmed?: unknown }).confirmed);
}

const boardResponse = deviceBoard.extend({
  // Every phone's board, 华为/小米/iPhone order. Top-level fields are
  // the Huawei board (kept for the widget and older readers).
  devices: z.array(deviceBoard),
  // True when this response is the last stored snapshot because the
  // snapshot file itself could not be read just now.
  fromCache: z.boolean(),
  // Server time (epoch ms) when this response was assembled; the page
  // uses it to correct its own clock before computing record ages and
  // countdowns, so a skewed phone clock cannot fake freshness.
  servedAt: z.number(),
  collection: collectionOut,
  // 福袋情况 for the current golden period (see prizeSituationOut).
  prizeSituation: prizeSituationOut,
  // 现在能抽的直播间 (see validRoomsOut).
  validRooms: validRoomsOut,
  // 历史战绩日历 (see historyCalendarOut).
  historyCalendar: historyCalendarOut,
  // Plain-text board state (all three phones, staleness evidence, today
  // counts with their read time) for text-only readers that cannot
  // render the page.
  summaryText: z.string(),
  // Whether servedAt falls in a golden period (08:00–15:00,
  // 20:00–01:30 Asia/Shanghai). False means the collector is not
  // fetching on its own and the data only moves on a manual
  // refreshBoard({manual:true}) — a frozen snapshot then is
  // expected, not a failure. Added 2026-12-19; older pages ignore it.
  goldenPeriod: z.boolean(),
});
type BoardResponse = z.infer<typeof boardResponse>;

const hmsFmt = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  hourCycle: "h23",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
});
const dayFmt = new Intl.DateTimeFormat("en-CA", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});

function hmsOf(ms: number): string {
  return hmsFmt.format(new Date(ms));
}

// Golden periods: 08:00–15:00 and 20:00–01:30 Asia/Shanghai, the
// same boundaries the collector gates its fetching on. Outside
// them a frozen snapshot is the expected state (manual refresh
// only), never a collection failure — summaryText and the page
// word it neutrally instead of as 停更/采集异常.
const shanghaiTimeFmt = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Shanghai",
  hourCycle: "h23",
  hour: "2-digit",
  minute: "2-digit",
});
function isGoldenPeriod(nowMs: number): boolean {
  const parts = shanghaiTimeFmt.formatToParts(new Date(nowMs));
  const hour = Number(parts.find((p) => p.type === "hour")?.value ?? "0");
  const minute = Number(parts.find((p) => p.type === "minute")?.value ?? "0");
  const mins = (hour % 24) * 60 + minute;
  return (mins >= 8 * 60 && mins < 15 * 60) || mins >= 20 * 60 || mins < 90;
}
function shanghaiDayOf(date: Date): string {
  return dayFmt.format(date);
}
// The one iPhone-prize caliber, identical to the client's
// isIphonePrize (sharedRounds.ts) and the Windows board: strip spaces,
// lowercase; accessories and non-phone Apple prizes never count
// (iPad / 手机壳 / 保护壳 / 保护套 / 耳机 / 手环 / MacBook); "iphone"
// counts; a Chinese model name counts too — 苹果18Pro> (a real sample
// the old iphone-only search excluded), 苹果18ProMX, 苹果Duo/Air/Pro/Max.
function isIphonePrize(prize: string): boolean {
  const s = prize.toLowerCase().replace(/\s+/g, "");
  if (
    s.includes("ipad") ||
    s.includes("手机壳") ||
    s.includes("保护壳") ||
    s.includes("保护套") ||
    s.includes("耳机") ||
    s.includes("手环") ||
    s.includes("macbook")
  ) {
    return false;
  }
  if (s.includes("iphone")) return true;
  if (/苹果\d/.test(s)) return true;
  if (/苹果(duo|air|pro|max)/.test(s)) return true;
  return false;
}

// Result wording is a whitelist of explicit confirmed formats only,
// identical to the Windows board: the draw popup read in the room
// （弹窗读到）, or the result later confirmed from the notification
// list during 待查核查 and written back by the data layer's
// result_overrides as 未中奖（通知确认） (2026-12-19: 4 Huawei rounds
// settled that way — without this format they stayed 结果待查 on
// the board while score.pending was already 0). Anything else —
// 未能确认是否中奖， 含中奖字样需核实， 未读到， empty, unknown text —
// is 结果待查； unknown text is never echoed to the page, and a
// sentence merely containing 中奖 is never a win.
function resultText(
  result: string | null | undefined,
  _confirmed: boolean,
): string {
  const t = (result ?? "").trim();
  if (/^未中奖[（(](弹窗读到|通知确认)[）)]$/.test(t)) return "未中奖";
  if (/^(已)?中奖了?[（(](弹窗读到|通知确认)[）)]$/.test(t))
    return "中奖了";
  return "结果待查";
}

function isPendingResult(result: string | null): boolean {
  return resultText(result, true) === "结果待查";
}

// Join-confirmation evidence for one today round. The Windows
// preprocessing (merged_rounds) only carries `confirmed` on rounds
// copied from status stats — actions-log rounds arrive with the field
// missing even when the join plainly happened, so a missing mark alone
// must not demote them to 状态不明 (that collapsed 已确认 to single
// digits once stats reset on restart). A round counts as 已确认 when
// any source proves the join: an explicit confirmed=true, the explicit
// result popup （未中奖/中奖了（弹窗读到） — that popup only shows for a
// participant), or a recorded join_remaining （参加时剩余秒数）. With
// none of these — confirmed=false or missing and no popup read — the
// join stays 状态不明， exactly as before.
function joinConfirmedEvidence(r: {
  confirmed?: boolean | null;
  result?: string | null;
  join_remaining?: number | null;
}): boolean {
  if (r.confirmed === true) return true;
  if (typeof r.join_remaining === "number") return true;
  return resultText(bareResult(r.result), true) !== "结果待查";
}

// The actions log's 轮次汇总 rows carry a whole sentence as `result`
// ("iPhone17 开奖… 参加时剩余157秒 结果:未中奖（弹窗读到）"); keep only the
// part after the last "结果:" so the board stores the bare result. Rows
// whose result has no such marker are stored as-is. (The poller already
// reduces its today_rounds this way; this stays for the stats fallback and
// the legacy saveSnapshot path.)
function bareResult(result: string | null | undefined): string | null {
  if (!result) return null;
  const marker = "结果:";
  const idx = result.lastIndexOf(marker);
  return idx >= 0 ? result.slice(idx + marker.length).trim() : result;
}

// A queue entry's discovery source / claim marker, kept only when the
// source recorded a plain string ("peer", a device key, or a label);
// anything else is treated as not recorded.
function markerText(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

function claimOf(q: z.infer<typeof queueItemInput>): string | null {
  return (
    markerText(q.claimed_by) ??
    markerText(q.claim_by) ??
    markerText(q.claim_device) ??
    markerText(q.assigned_to) ??
    markerText(q.assignee) ??
    markerText(q.owner)
  );
}

// The runner's room/doing/last fields are written for the program's own
// logs, not for people: when a run ends, `last` can be a whole raw record
// dump ("mode=live 参加成功1轮 … 轮次[{'room': … 'confirmed': True}]"),
// `doing` can be an internal phrase like "runner结束", and `room` can be
// a non-room word like "汇总" (the end-of-run summary) or "列表页". The
// board shows plain language only: raw-looking text is cut at the first
// raw marker, internal words are translated, and a "room" that is not a
// live room becomes null (the page then says 不在任何直播间).
const RAW_TEXT_MARKERS = [
  "mode=",
  "轮次[",
  "[{",
  "{'",
  '{"',
  "[",
  "]",
  "'room'",
  "'prize'",
  "'draw_at'",
  "True",
  "False",
  "None",
];

// The part of a status note before any raw structure starts, with
// dangling separators trimmed; "" when the note is raw from the start.
function plainHead(text: string): string {
  let cut = text.length;
  for (const m of RAW_TEXT_MARKERS) {
    const i = text.indexOf(m);
    if (i >= 0 && i < cut) cut = i;
  }
  return text
    .slice(0, cut)
    .replace(/[\s,，、:：;；'"]+$/u, "")
    .trim();
}

// Clean a free-text status note (the runner's `last`): keep the plain
// opening, drop the rest; a note that is raw from the start is dropped
// entirely rather than shown as a data dump.
function cleanNote(text: string | null): string | null {
  if (!text) return null;
  const head = plainHead(text.trim());
  return head.length >= 2 ? head : null;
}

// Clean the `doing` field: internal end-of-run wording becomes a plain
// sentence; anything else goes through the same raw-text cut as `last`.
function cleanDoing(text: string | null): string | null {
  if (!text) return null;
  const t = text.trim();
  if (!t) return null;
  if (/runner/i.test(t)) {
    return t.includes("结束") ? "抽奖程序已结束" : null;
  }
  const head = plainHead(t);
  if (head) return head;
  return t.includes("结束") ? "抽奖程序已结束" : null;
}

// Words the runner puts in `room` that are not live rooms at all.
const NON_ROOM_WORDS = new Set([
  "汇总",
  "列表页",
  "直播列表",
  "直播列表页",
  "主页推荐",
  "主页",
  "首页",
  "关注页",
  "推荐页",
  "桌面",
  "未知",
  "无",
]);

// Cut an unclosed parenthetical tail ("孙铱（17号早8..." -> "孙铱",
// "彩虹夫妇（." -> "彩虹夫妇"); a closed parenthetical is part of the name.
function stripUnclosedParen(name: string): string {
  const cut = name.replace(/[（(][^）)]*$/u, "").trim();
  return cut || name;
}

// Screen-reading fragments can lead a room name (") 彩虹夫妇" — the
// tail of a parenthetical the reading cut into; "?刘媛媛·媛之有物").
// Leading punctuation is never part of a room name; strip it wherever
// a name is shown — and in same-round matching, where the raw reading
// ("?刘媛媛·媛之有物") must match its preprocessed display name
// ("刘媛媛媛之有物") or the round double-counts.
function stripLeadingFragment(name: string): string {
  return name
    .replace(/^[\s）)】\]》〉·,，、:：;；.．\-—_>＞/／|\\?？!！~～*＊#＃@＠]+/u, "")
    .trim();
}

// Room titles carry the day's date glued to the host name, often cut
// off mid-fragment by the screen reading: "贾乃亮12.1" (from
// 贾乃亮12.18早…), "国岳18号数" / "国岳18号数字", "琦儿12月16",
// "彩虹夫妇18" on the 18th. The date fragment is not part of the
// room's name anyone recognizes, so display drops it. Only date-shaped
// tails go: a bare trailing number is stripped only when it is
// today's day-of-month attached to a Chinese name （彩虹夫妇18), so
// names that genuinely end in digits （小小101, 刘媛媛·海参20 on the
// 18th) survive untouched. Matching already treats these variants as
// the same room (client normalizeRoom); this is display only and
// never changes counts or round identity.
function stripDateFragment(name: string): string {
  const before = name.trim();
  let t = before.replace(/[.．]\s*$/u, "").trim();
  t = t
    .replace(
      /[（(]\s*\d{1,2}\s*(?:月\s*\d{0,2}\s*[日号]?|[.．]\d{0,2}|[日号])[^）)]*[）)]\s*$/u,
      "",
    )
    .replace(
      /(?:\d{1,2}\s*月\s*\d{1,2}\s*[日号]?|\d{1,2}\s*[.．]\s*\d{1,2}\s*(?:早|晚|上午|下午|直播|专场)?|\d{1,2}\s*号\s*(?:数字|数|直播|专场)?)\s*$/u,
      "",
    )
    .trim();
  const todayDay = Number(shanghaiDayOf(new Date()).slice(8, 10));
  t = t.replace(
    /([\u4e00-\u9fff]{3,})0?(\d{1,2})$/u,
    (whole, prefix: string, num: string) =>
      Number(num) === todayDay ? prefix : whole,
  );
  t = t.replace(/[\s·.\-—_]+$/u, "").trim();
  return t || before;
}

function cleanRoom(room: string | null): string | null {
  if (!room) return null;
  const t = stripLeadingFragment(room.trim());
  if (!t || NON_ROOM_WORDS.has(t)) return null;
  if (RAW_TEXT_MARKERS.some((m) => t.includes(m))) return null;
  const cleaned = stripDateFragment(stripUnclosedParen(t));
  return NON_ROOM_WORDS.has(cleaned) ? null : cleaned;
}

// A round's room name comes from the runner's screen reading and can
// carry a trailing truncation mark ("琦儿12月16...", "秦磊男装上新...")
// or raw structure. Unlike the current-room field above, a round always
// has a room, so this never returns null: it strips the truncation mark
// and any raw tail and keeps the plain name.
function cleanRoundRoom(room: string): string {
  const t = stripDateFragment(
    stripLeadingFragment(
      stripUnclosedParen(
        room
          .trim()
          .replace(/(?:\.{2,}|…+)\s*$/u, "")
          .trim(),
      ),
    ),
  );
  if (!t) return "房间没读清";
  if (RAW_TEXT_MARKERS.some((m) => t.includes(m))) {
    const head = plainHead(t);
    return head ? stripDateFragment(head) : t;
  }
  return t;
}

// A queued round's `prize` is the lucky-bag panel's screen-read text
// verbatim: "福袋奖品 (免费购） 0.3万人成功参与／06：31后开奖 【陈三废专属】
// 红米/" — the real prize name is what remains once the panel's fixed
// boilerplate （福袋奖品、免费购、X万人成功参与、HH:MM后开奖、【…专属】、
// 官方正品） is stripped. A prize with no such boilerplate (the joined
// rounds' "iPhone17") passes through trimmed. When nothing identifiable
// remains — the reading never captured the product name — the board says
// 奖品没读清 instead of showing the fragment dump.
const PRIZE_RAW_MARKERS = ["福袋奖品", "成功参与", "后开奖", "免费购", "【"];

function cleanPrize(prize: string): string {
  const t = prize.trim();
  if (!PRIZE_RAW_MARKERS.some((m) => t.includes(m))) {
    // Even a plain prize can carry a stray bracket fragment from the
    // screen reading ("）红米"); strip bracket/punctuation edges. The
    // Windows-preprocessed prize_display can also arrive as "红米/R"
    // (truncated "Redmi" tail) — that is bare 红米， not a model.
    const plain = t
      .replace(/^[）)】\]\s·,，、:：;；-]+|[（(【\]\s·,，、:：;；>＞-]+$/g, "")
      .replace(/红米\s*[/／]\s*(?:R|Re|Red|Redm|Redmi)$/i, "红米")
      .trim();
    return plain ? plain : "奖品没读清";
  }
  const rest = t
    .replace(/福袋奖品/g, " ")
    .replace(/[（(][^（）()]*[）)]/g, " ")
    .replace(/[\d.]+\s*万?人[^／/]*?成功参与/g, " ")
    // Countdown boilerplate, including a stray bracket inside it
    // ("02：36 ）后开奖") and spaced colons ("00 : 32 后开奖").
    .replace(/\d{1,2}\s*[:：]\s*\d{2}\s*[）)]?\s*后开奖/g, " ")
    .replace(/【[^】]*】/g, " ")
    .replace(/【[^】]*$/g, " ")
    .replace(/官方正品|原装正品/g, " ")
    // Leftover bracket fragments from a misread panel ("(免费购) ）0.4万
    // 人成功参与…红米" leaves "）红米") are never part of a prize name.
    .replace(/[（）()【】[\]]/g, " ")
    .replace(/[／/]/g, " ")
    // Truncated latin tail after 红米 ("红米/R", "红米/Re") is the start
    // of "Redmi" cut off by the panel edge, not part of the name.
    .replace(/红米\s+(?:R|Re|Red|Redm|Redmi)(?=\s|$)/g, "红米")
    .replace(/\s+/g, " ")
    .trim()
    .replace(/^[\s·,，、:：;；-]+|[\s·,，、:：;；>＞-]+$/g, "");
  if (!rest) return "奖品没读清";
  // A lone short latin fragment ("MONOR") is a cut-off brand, not a
  // prize name anyone can identify.
  if (/^[A-Za-z]{2,6}$/.test(rest) && !/^(iphone|ipad|macbook|redmi)$/i.test(rest)) {
    return "奖品没读清";
  }
  return rest;
}

// --- 今日战绩 prize normalization ------------------------------------
// The record panel splits today by prize content, so the same prize
// read several ways must land in one row: 苹果18Pro / iPhone18Pro /
// iPhone 18 Pro are one row, "iPhone 0" is an iPhone whose model was
// not read, a panel fragment ending in 红米/R is 红米/其他手机， and an
// iPhone 手机壳 is an accessory, never an iPhone. A specific model
// stays specific （红米 14C, iPhone 18 Pro Max); only a bare brand or
// category falls back to the category label. Rank orders the rows:
// iPhone models, MacBook, iPad/平板， other phones, other prizes and
// accessories, unread last.
type PrizeGroup = { label: string; rank: number; sortScore: number };

function normalizeRecordPrize(prize: string): PrizeGroup {
  const cleaned = cleanPrize(prize);
  const compact = cleaned
    .toLowerCase()
    .replace(/\s+/g, "")
    .replace(/苹果/g, "iphone");
  if (!cleaned || cleaned === "奖品没读清") {
    return { label: "奖品没读清", rank: 5, sortScore: 0 };
  }
  if (/(手机壳|保护壳|保护套|耳机|手环|充电器|数据线|贴膜)/.test(cleaned)) {
    return {
      label: cleaned.length <= 20 ? cleaned : "配件/其他",
      rank: 4,
      sortScore: 0,
    };
  }
  if (compact.includes("macbook")) {
    const variant = compact.includes("air")
      ? " Air"
      : compact.includes("pro")
        ? " Pro"
        : "";
    return { label: `MacBook${variant}`, rank: 1, sortScore: variant ? 1 : 0 };
  }
  if (compact.includes("ipad")) {
    const variant = compact.includes("pro")
      ? " Pro"
      : compact.includes("air")
        ? " Air"
        : compact.includes("mini")
          ? " mini"
          : "";
    return { label: `iPad${variant}`, rank: 2, sortScore: variant ? 1 : 0 };
  }
  if (cleaned.includes("平板")) {
    return {
      label: cleaned === "平板" ? "iPad/平板" : cleaned,
      rank: 2,
      sortScore: 0,
    };
  }
  const iphoneAt = compact.indexOf("iphone");
  if (iphoneAt >= 0) {
    const rest = compact.slice(iphoneAt + "iphone".length);
    const m = rest.match(/^(\d{1,2})?(promax|promx|pro|max|air|duo|mini|plus|e)?/);
    const model = m?.[1] ? Number(m[1]) : null;
    const variantRaw = m?.[2] ?? null;
    const variant =
      variantRaw === "promax" || variantRaw === "promx"
        ? "Pro Max"
        : variantRaw
          ? variantRaw.charAt(0).toUpperCase() + variantRaw.slice(1)
          : null;
    const variantScore =
      variant === "Pro Max"
        ? 5
        : variant === "Pro"
          ? 4
          : variant === "Max"
            ? 3
            : variant === "Air" || variant === "Duo"
              ? 2
              : variant
                ? 1
                : 0;
    if (model != null && model > 0) {
      return {
        label: `iPhone ${model}${variant ? ` ${variant}` : ""}`,
        rank: 0,
        sortScore: model * 10 + variantScore,
      };
    }
    if (variant) {
      return { label: `iPhone ${variant}`, rank: 0, sortScore: variantScore };
    }
    // "iPhone 0" / bare "iPhone": the phone is known, the model is not.
    return { label: "iPhone（型号没读清）", rank: 0, sortScore: -1 };
  }
  if (compact.includes("红米") || compact.includes("redmi")) {
    const after = cleaned
      .replace(/.*?(?:红米|redmi)/i, "")
      .replace(/^[\s·\-/]+/, "")
      .trim();
    const modelRaw = after.match(/^[A-Za-z0-9][A-Za-z0-9 .+-]*/)?.[0]?.trim();
    // A lone latin letter ("红米 R" from a truncated "Redmi") is not a
    // model anyone can identify; bare 红米 falls back to the category.
    const model =
      modelRaw && !/^[A-Za-z]$/.test(modelRaw) ? modelRaw : undefined;
    return {
      label: model ? `红米 ${model}` : "红米/其他手机",
      rank: 3,
      sortScore: model ? 1 : 0,
    };
  }
  const brand = cleaned.match(
    /^(小米|华为|荣耀|三星|一加|真我|魅族|努比亚|中兴|OPPO|vivo|realme|iQOO|Pixel)/i,
  )?.[1];
  if (brand) {
    const rest = cleaned.slice(brand.length).trim();
    return {
      label: rest ? `${brand}${rest.startsWith(" ") ? "" : " "}${rest}`.trim() : `${brand}手机`,
      rank: 3,
      sortScore: rest ? 1 : 0,
    };
  }
  if (cleaned.includes("手机")) {
    return {
      label: cleaned === "手机" ? "其他手机" : cleaned,
      rank: 3,
      sortScore: 0,
    };
  }
  return {
    label: cleaned.length <= 24 ? cleaned : `${cleaned.slice(0, 24)}…`,
    rank: 4,
    sortScore: 0,
  };
}

// How identifiable a prize reading is, for choosing between two
// readings of the same round when merging: a specific model beats a
// bare category, which beats an unread fragment; raw panel text and
// overlong fragments lose.
function prizeReadingScore(prize: string): number {
  const group = normalizeRecordPrize(prize);
  let score = group.rank === 5 ? 0 : 30 + group.sortScore;
  if (group.label === "iPhone（型号没读清）") score = 20;
  if (PRIZE_RAW_MARKERS.some((m) => prize.includes(m))) score -= 15;
  if (prize.trim().length > 30) score -= 10;
  return score;
}

type TodayRecord = z.infer<typeof todayRecordOut>;

function emptyTodayRecord(): TodayRecord {
  return {
    total: 0,
    confirmed: 0,
    unconfirmed: 0,
    wins: 0,
    losses: 0,
    pending: 0,
    prizes: [],
  };
}

// Aggregate one phone's merged today rounds into its 今日战绩. Result
// classification is the same whitelist as everywhere else: only the
// runner's explicit popup formats count as 中奖/未中， everything else
// is 待查； a round whose join was never confirmed is 状态不明 on top
// of whatever its result says.
function recordOfRounds(
  rounds: { prize: string; result: string | null; confirmed: boolean }[],
): TodayRecord {
  const record = emptyTodayRecord();
  const byLabel = new Map<
    string,
    z.infer<typeof recordPrizeOut> & { rank: number; sortScore: number }
  >();
  for (const r of rounds) {
    const text = resultText(r.result, r.confirmed);
    const win = text === "中奖了";
    const loss = text === "未中奖";
    const pending = !win && !loss;
    record.total += 1;
    if (r.confirmed) record.confirmed += 1;
    else record.unconfirmed += 1;
    if (win) record.wins += 1;
    if (loss) record.losses += 1;
    if (pending) record.pending += 1;
    const group = normalizeRecordPrize(r.prize);
    let row = byLabel.get(group.label);
    if (!row) {
      row = {
        prize: group.label,
        total: 0,
        wins: 0,
        losses: 0,
        pending: 0,
        rank: group.rank,
        sortScore: group.sortScore,
      };
      byLabel.set(group.label, row);
    }
    row.total += 1;
    if (win) row.wins += 1;
    if (loss) row.losses += 1;
    if (pending) row.pending += 1;
  }
  record.prizes = [...byLabel.values()]
    .sort(
      (a, b) =>
        a.rank - b.rank ||
        b.total - a.total ||
        b.sortScore - a.sortScore ||
        a.prize.localeCompare(b.prize, "zh-CN"),
    )
    .map(({ rank: _rank, sortScore: _sortScore, ...row }) => row);
  return record;
}

function safeJsonParse(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

// Read the guard round out of the stored guard JSON. Returns null when
// there is no guard or when it does not parse. All prizes are kept; the
// page's 只看 iPhone / 全部奖品 toggle filters what is shown.
function parseGuardRound(
  guardJson: string | null,
): { room: string; prize: string; drawAtMs: number; state: string | null } | null {
  if (!guardJson) return null;
  let raw: unknown;
  try {
    raw = JSON.parse(guardJson);
  } catch {
    return null;
  }
  const parsed = guardInput.safeParse(raw);
  if (!parsed.success) return null;
  return {
    room: parsed.data.room,
    prize: parsed.data.prize,
    drawAtMs: Math.round(parsed.data.draw_epoch * 1000),
    state: parsed.data.state ?? null,
  };
}

// Read and parse the poller's snapshot file. Returns null when the file
// cannot be read, is not JSON, or does not match the expected shape — the
// caller then falls back to the last stored snapshot.
async function readFileSnapshot(ctx: Ctx): Promise<FileSnapshot | null> {
  let content: string | null;
  try {
    const res = await ctx.executePrivileged(privileged.readBoardSnapshot, {});
    content = res.content;
  } catch {
    return null;
  }
  if (!content) return null;
  let raw: unknown;
  try {
    raw = JSON.parse(content);
  } catch {
    return null;
  }
  const parsed = fileSnapshotInput.safeParse(raw);
  return parsed.success ? parsed.data : null;
}

// Which stored snapshots belong to a device. Snapshots saved before the
// board went multi-device have no device key; those are the Huawei line.
function deviceCondition(deviceKey: string) {
  return deviceKey === "huawei"
    ? or(
        eq(schema.boardSnapshots.deviceKey, "huawei"),
        isNull(schema.boardSnapshots.deviceKey),
      )
    : eq(schema.boardSnapshots.deviceKey, deviceKey);
}

type DeviceMeta = {
  key: string;
  label: string;
  alive: boolean | null;
  statusAgeSecs: number | null;
  runnerEnded: boolean | null;
  stoppedEvidence: string | null;
  errorCategory: string | null;
  lastSuccessAt: string | null;
  actionsFetchedAt: string | null;
  actionsDate: string | null;
  actionsError: string | null;
  todayComplete: boolean | null;
  guardShot: ShotRef | null;
  runState: RunState | null;
  noRecord: boolean;
  // score.confirmed from the slice (data-layer confirmed caliber);
  // null when the slice carried no readable score.
  scoreConfirmed: number | null;
};

// The three phones, in board order. Generic logic everywhere else:
// a fourth key in the snapshot would flow through the same paths.
const DEVICE_ORDER = ["huawei", "xiaomi", "iphone"];
function deviceLabel(key: string): string {
  return key === "huawei" ? "华为" : key === "xiaomi" ? "小米" : key === "iphone" ? "iPhone" : key;
}

const HUAWEI_META: DeviceMeta = {
  key: "huawei",
  label: "华为",
  alive: null,
  statusAgeSecs: null,
  runnerEnded: null,
  stoppedEvidence: null,
  errorCategory: null,
  lastSuccessAt: null,
  actionsFetchedAt: null,
  actionsDate: null,
  actionsError: null,
  todayComplete: null,
  guardShot: null,
  runState: null,
  noRecord: false,
  scoreConfirmed: null,
};

// --- Today-statistics helpers ----------------------------------------
// Status and today statistics are saved independently: a missing or
// stale status must never block fresh actions data, and fresh status
// must never relabel yesterday's statistics as today's. actionsDate
// follows the actions data itself, never the attempt date.

// "20261217" -> "2026-12-17"; anything else is not a date we trust.
function actionsDateToDay(actionsDate: string | null | undefined): string | null {
  if (!actionsDate || !/^\d{8}$/.test(actionsDate)) return null;
  return `${actionsDate.slice(0, 4)}-${actionsDate.slice(4, 6)}-${actionsDate.slice(6, 8)}`;
}
function dayToActionsDate(day: string): string {
  return day.replace(/-/g, "");
}
// Shanghai calendar day (YYYY-MM-DD) of an ISO instant; null when the
// timestamp does not parse (never throw on a malformed record).
function shanghaiDayOfIso(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const ms = new Date(iso).getTime();
  if (!Number.isFinite(ms)) return null;
  return shanghaiDayOf(new Date(ms));
}

type TodayRoundInput = z.infer<typeof statsRoundInput> & {
  // True when room/prize are the Windows-preprocessed display names
  // (merged_rounds room_display/prize_display): they win over a stored
  // raw reading of the same round instead of competing on length.
  displayNames?: boolean;
};

// Room name reduced for same-round matching: parenthetical tails,
// truncation marks, trailing dates and prize digits are screen-reading
// noise ("陈三废姐弟17" is 陈三废姐弟）, not a different room. Internal
// punctuation is noise too — the preprocessed display name drops the
// separator ("刘媛媛媛") where the raw reading kept it ("刘媛媛·媛"),
// and those must still match as one room or the round double-counts.
function normalizeRoomForMerge(room: string): string {
  return cleanRoundRoom(room)
    .toLowerCase()
    .replace(/[（(].*$/u, "")
    .replace(/\d+\s*月\s*\d*\s*[日号]?\s*$/u, "")
    .replace(/\d+\s*$/u, "")
    .replace(/[\s·.\-—_]+$/u, "")
    .replace(/[\s·.\-—_]+/gu, "")
    .trim();
}

function roomsCompatibleForMerge(a: string, b: string): boolean {
  const na = normalizeRoomForMerge(a);
  const nb = normalizeRoomForMerge(b);
  if (!na || !nb) return false;
  if (na === nb) return true;
  const [short, long] = na.length <= nb.length ? [na, nb] : [nb, na];
  return short.length >= 2 && long.startsWith(short);
}

// Merge the actions-log rounds with the status record's stats rounds
// into one list for the record panel. Neither source alone is the
// whole day: today_rounds misses join-unconfirmed rounds that only
// stats carries, and stats resets on runner restart and misses
// earlier rounds (including a 00:00 红米 round) that the actions log
// has. Same room (compatible names) + same draw instant (±2s reading
// jitter) is the same round — prize is deliberately not part of the
// key, because the two sources can read the same round's prize
// differently ("iPhone 0" vs "iPhone18Pro"); the more identifiable
// reading wins. Confirmation is OR (an actions-log copy proves the
// join) and an explicit result beats a pending one.
//
// Screenshots follow the round's own matching key (same device +
// shot time inside [draw-300s, draw+30s], see shotFitsRound) and the
// confirmed-join caliber: only a round with join evidence carries a
// success screenshot, so a 状态不明 round's picture is dropped here
// （暂无成功截图 on the page) and can never claim a shot id away from
// the confirmed round it belongs to. A fresh copy's screenshot wins
// over a stored one for the same round (a wrongly attached stored
// picture must heal, not persist forever), a stored picture only
// fills in when the fresh copy has none that fits, and a picture
// that fits neither copy's round is dropped to 暂无截图 — never
// carried onto another round. Finally each shot id is kept on
// exactly one round, the confirmed one whose draw follows it most
// closely.
function dedupeTodayRounds(
  deviceKey: string,
  rounds: TodayRoundInput[],
  targetDay: string | null,
  // Authoritative preprocessed list (merged_rounds + score +
  // preprocessed_at, overrides already applied on Windows): every
  // entry is a counted round exactly as the data layer settled it,
  // so entries are never merged into each other and `confirmed` is
  // taken verbatim — a confirmed=false round whose 未中 popup was
  // read stays 状态不明 (score.unknown), it is not upgraded by
  // join evidence. Only the screenshot key rules below still apply.
  authoritative = false,
): TodayRoundInput[] {
  const merged: TodayRoundInput[] = [];
  for (const r of rounds) {
    const day = shanghaiDayOfIso(r.draw_at);
    if (day == null) continue;
    if (targetDay != null && day !== targetDay) continue;
    const drawMs = new Date(r.draw_at).getTime();
    const idx = authoritative
      ? -1
      : merged.findIndex(
          (prev) =>
            Math.abs(new Date(prev.draw_at).getTime() - drawMs) <= 2000 &&
            roomsCompatibleForMerge(prev.room, r.room),
        );
    const incomingShot = parseShotRef(r.shot);
    const incomingUnconfirmed = parseShotRef(r.unconfirmed_shot);
    const fittingShot = shotFitsRound(deviceKey, drawMs, incomingShot)
      ? incomingShot
      : null;
    const fittingUnconfirmed = shotFitsRound(
      deviceKey,
      drawMs,
      incomingUnconfirmed,
    )
      ? incomingUnconfirmed
      : null;
    const incomingConfirmed = authoritative
      ? r.confirmed === true
      : joinConfirmedEvidence(r);
    const incoming: TodayRoundInput = {
      ...r,
      result: bareResult(r.result),
      confirmed: incomingConfirmed,
      shot: incomingConfirmed ? fittingShot : null,
      // The 核验未确认 picture rides along under its own name (same
      // device + time-window key), so a round whose verification
      // failed still shows the screenshot that was taken and
      // returned, labeled 未确认 — never as a success shot, and
      // never silently dropped into 暂无截图. A fitting `shot` on a
      // join-unconfirmed round is such a picture too.
      unconfirmed_shot:
        fittingUnconfirmed ?? (incomingConfirmed ? null : fittingShot),
    };
    if (idx < 0) {
      // No join evidence, no success screenshot — even a picture that
      // fits the time window must not dress a 状态不明 round up as a
      // confirmed join. Its 未确认 picture stays, under that label.
      // A success shot supersedes the 未确认 one for the same round.
      merged.push(
        incoming.shot
          ? { ...incoming, unconfirmed_shot: null }
          : incoming,
      );
      continue;
    }
    const prev = merged[idx] ?? incoming;
    const prevExplicit = resultText(prev.result, true) !== "结果待查";
    const nextExplicit = resultText(incoming.result, true) !== "结果待查";
    const prevShot = parseShotRef(prev.shot);
    const prevUnconfirmed = parseShotRef(prev.unconfirmed_shot);
    const mergedConfirmed =
      prev.confirmed === true || incoming.confirmed === true;
    const mergedShot = mergedConfirmed
      ? (incoming.shot ??
        (shotFitsRound(deviceKey, new Date(prev.draw_at).getTime(), prevShot)
          ? prevShot
          : null))
      : null;
    merged[idx] = {
      ...prev,
      // Preprocessed display names are the names to show; a stored raw
      // reading of the same round must not outvote them on length.
      room: incoming.displayNames
        ? incoming.room
        : cleanRoundRoom(incoming.room).length >
            cleanRoundRoom(prev.room).length
          ? incoming.room
          : prev.room,
      prize: incoming.displayNames
        ? incoming.prize
        : prizeReadingScore(incoming.prize) > prizeReadingScore(prev.prize)
          ? incoming.prize
          : prev.prize,
      displayNames: prev.displayNames || incoming.displayNames,
      result: prevExplicit
        ? prev.result
        : nextExplicit
          ? incoming.result
          : (prev.result ?? incoming.result),
      confirmed: mergedConfirmed,
      join_remaining: prev.join_remaining ?? incoming.join_remaining,
      // Fresh matching wins; the stored picture only fills a gap,
      // and only when it fits this same round's key. Either way the
      // success picture only rides once some copy proves the join.
      shot: mergedShot,
      // No success picture: keep the 核验未确认 picture (fresh copy
      // first, stored fills the gap) under its own label.
      unconfirmed_shot: mergedShot
        ? null
        : (incoming.unconfirmed_shot ??
          (shotFitsRound(
            deviceKey,
            new Date(prev.draw_at).getTime(),
            prevUnconfirmed,
          )
            ? prevUnconfirmed
            : null)),
    };
  }
  // One screenshot, one round: if the same id ended up on several
  // rounds, keep it only where the draw follows the shot most
  // closely; the rest show 暂无截图.
  const bestByShotId = new Map<string, number>();
  merged.forEach((r, i) => {
    const shot = parseShotRef(r.shot);
    if (!shot) return;
    const shotMs = shotTimeMs(shot);
    if (shotMs == null) return;
    const delta = Math.abs(new Date(r.draw_at).getTime() - shotMs);
    const best = bestByShotId.get(shot.id);
    if (best == null) {
      bestByShotId.set(shot.id, i);
      return;
    }
    const bestRound = merged[best];
    const bestDelta = bestRound
      ? Math.abs(new Date(bestRound.draw_at).getTime() - shotMs)
      : Infinity;
    if (delta < bestDelta) bestByShotId.set(shot.id, i);
  });
  merged.forEach((r, i) => {
    const shot = parseShotRef(r.shot);
    if (shot && bestByShotId.get(shot.id) !== i) r.shot = null;
  });
  // Same one-picture-one-round rule for 未确认 pictures, and a
  // picture claimed as some round's success shot never also rides
  // as another round's 未确认 picture.
  const bestUnconfirmedByShotId = new Map<string, number>();
  merged.forEach((r, i) => {
    const shot = parseShotRef(r.unconfirmed_shot);
    if (!shot || bestByShotId.has(shot.id)) return;
    const shotMs = shotTimeMs(shot);
    if (shotMs == null) return;
    const delta = Math.abs(new Date(r.draw_at).getTime() - shotMs);
    const best = bestUnconfirmedByShotId.get(shot.id);
    if (best == null) {
      bestUnconfirmedByShotId.set(shot.id, i);
      return;
    }
    const bestRound = merged[best];
    const bestDelta = bestRound
      ? Math.abs(new Date(bestRound.draw_at).getTime() - shotMs)
      : Infinity;
    if (delta < bestDelta) bestUnconfirmedByShotId.set(shot.id, i);
  });
  merged.forEach((r, i) => {
    const shot = parseShotRef(r.unconfirmed_shot);
    if (shot && bestUnconfirmedByShotId.get(shot.id) !== i) {
      r.unconfirmed_shot = null;
    }
  });
  return merged.sort((a, b) => (a.draw_at < b.draw_at ? -1 : 1));
}

// A stored round's confirmation must not outvote a fresh copy of the
// same round: 已确认 needs join evidence in a current source
// (joinConfirmedEvidence — explicit confirmed=true, the result popup,
// or join_remaining); with no such evidence the round is 状态不明.
// Stored rows written under an older caliber would otherwise keep
// 已确认 + 状态不明 from reconciling with 参加台次 forever. So a
// stored round that a fresh source covers loses its stored
// confirmation flag and takes the fresh evidence (the merge re-derives
// it, popup result included); a stored round no fresh source covers
// keeps what was stored.
function demoteStoredConfirmation(
  prevRounds: TodayRoundInput[],
  freshRounds: TodayRoundInput[],
  day: string | null,
): TodayRoundInput[] {
  const fresh = freshRounds.filter(
    (r) => day == null || shanghaiDayOfIso(r.draw_at) === day,
  );
  if (fresh.length === 0) return prevRounds;
  return prevRounds.map((prev) => {
    if (prev.confirmed !== true) return prev;
    const drawMs = new Date(prev.draw_at).getTime();
    const covered = fresh.some(
      (r) =>
        Math.abs(new Date(r.draw_at).getTime() - drawMs) <= 2000 &&
        roomsCompatibleForMerge(prev.room, r.room),
    );
    return covered ? { ...prev, confirmed: false } : prev;
  });
}

// What actions data a device slice actually carries, and which day it
// belongs to — or null when the slice carries no new actions data
// (read failed with nothing cached for that day). The collector sets
// actions_date to the attempt day even on failure, so the date is
// derived from the data: rounds carry their own day; an empty result
// only counts as that day's data when the read completed
// (today_complete) or a same-day cached read brought a missed count.
// Empty + incomplete + error is "no new data": stored statistics keep
// their own date instead of being relabeled today.
//
// Windows-preprocessed merged_rounds is the today list: it already
// merges the actions log with the status stats, attaches each
// round's screenshot, and — since the 待查核查 overrides landed
// (result_overrides.json, applied by board_preprocess
// apply_overrides) — carries the settled verdicts: rounds settled
// as not-joined are removed, notification-confirmed results are
// written in. When the slice carries all three of preprocessed_at,
// merged_rounds and a readable score, that list is authoritative
// (preprocessed=true): 今日战绩 and 今日记录 are exactly
// merged_rounds + score, an empty list is a true 0, and neither
// the raw today_rounds nor previously stored rounds may be merged
// back underneath — doing so resurrected the 15 override-removed
// Huawei rounds on 2026-12-19 (page 55 台次/待查 19, score
// joined 40/pending 0, and 重新获取 could not fix it because every
// refresh recomputed the same way). A merged_rounds without
// preprocessed_at/score (older collector, list known incomplete)
// keeps the legacy merge-underneath behavior; missing/unreadable
// merged_rounds falls back to today_rounds and the old board-side
// merge (preprocessed=false either way).
function actionsDataOfSlice(
  slice: DeviceSnapshot,
  deviceKey: string,
): {
  date: string;
  rounds: TodayRoundInput[];
  missed: number;
  preprocessed: boolean;
} | null {
  const merged = slice.merged_rounds ?? null;
  const authoritative =
    merged != null &&
    typeof slice.preprocessed_at === "string" &&
    slice.preprocessed_at.trim() !== "" &&
    scoreOf(slice.score) != null &&
    (merged.length === 0 ||
      merged.some((r) => shanghaiDayOfIso(r.draw_at) != null));
  const useMerged =
    authoritative ||
    (merged != null &&
      merged.length > 0 &&
      merged.some((r) => shanghaiDayOfIso(r.draw_at) != null));
  const raw: TodayRoundInput[] = useMerged
    ? merged.map((r) => ({
        room: r.room_display?.trim() ? r.room_display.trim() : r.room,
        prize: r.prize_display?.trim() ? r.prize_display.trim() : r.prize,
        draw_at: r.draw_at,
        join_remaining: r.join_remaining ?? null,
        result: bareResult(r.result),
        confirmed: r.confirmed === true,
        shot: r.shot ?? null,
        unconfirmed_shot: r.unconfirmed_shot ?? null,
        displayNames: true,
      }))
    : slice.today_rounds.map((r) => ({
        room: r.room,
        prize: r.prize,
        draw_at: r.draw_at,
        result: bareResult(r.result),
        confirmed: r.confirmed === true,
        shot: r.shot ?? null,
        unconfirmed_shot: r.unconfirmed_shot ?? null,
      }));
  const claimedDay = actionsDateToDay(slice.actions_date);
  if (raw.length > 0) {
    const days = raw
      .map((r) => shanghaiDayOfIso(r.draw_at))
      .filter((d): d is string => d != null)
      .sort();
    const latestDay = days[days.length - 1] ?? null;
    if (!latestDay) return null;
    // Prefer the claimed day when the rounds actually contain it;
    // otherwise the rounds' own latest day wins over the claim.
    const targetDay =
      claimedDay && days.includes(claimedDay) ? claimedDay : latestDay;
    return {
      date: dayToActionsDate(targetDay),
      rounds: dedupeTodayRounds(deviceKey, raw, targetDay, authoritative),
      missed: slice.today_missed,
      preprocessed: authoritative,
    };
  }
  if (authoritative) {
    // Preprocessed and empty is a settled true 0 for that day
    // (e.g. iPhone before its first round), not "no new data":
    // it replaces whatever was stored, never merges under it.
    const day = claimedDay ?? shanghaiDayOfIso(slice.preprocessed_at);
    if (day) {
      return {
        date: dayToActionsDate(day),
        rounds: [],
        missed: slice.today_missed,
        preprocessed: true,
      };
    }
  }
  if (slice.today_complete === true && claimedDay) {
    return { date: dayToActionsDate(claimedDay), rounds: [], missed: slice.today_missed, preprocessed: false };
  }
  if (
    slice.today_missed > 0 &&
    claimedDay &&
    shanghaiDayOfIso(slice.actions_fetched_at) === claimedDay
  ) {
    return { date: dayToActionsDate(claimedDay), rounds: [], missed: slice.today_missed, preprocessed: false };
  }
  return null;
}

// Serialize every board read-modify-write in this process. Concurrent
// refreshes (page interval + widget + manual + schedule) otherwise
// interleave insert/prune: each writer used to delete every row but
// its own, so two writers could delete each other's new rows and a
// reader could catch a parent row before its queue/today children
// landed. Under the lock, plus the single atomic batch per snapshot
// below (parent + children + prune of strictly older rows), a reader
// only ever sees a complete version, and an old request can neither
// delete nor roll back a newer one.
let boardWriteChain: Promise<unknown> = Promise.resolve();
function withBoardLock<T>(fn: () => Promise<T>): Promise<T> {
  const run = boardWriteChain.then(fn, fn);
  boardWriteChain = run.then(
    () => undefined,
    () => undefined,
  );
  return run;
}

// Store one snapshot (status JSON + today's rounds) as one device's
// newest data, pruning that device's older snapshots (other devices'
// rows are untouched). Shared by the file-based read and the legacy
// saveSnapshot action.
//
// Today rounds are stored merged: the fresh today list (actionsRounds,
// null when this save carries no new actions data) + the previously
// stored rounds underneath, deduped by room + draw instant — except
// an authoritative preprocessed list (actionsPreprocessed, i.e.
// merged_rounds + score + preprocessed_at with the 待查定性
// overrides already applied on Windows), which replaces the stored
// list outright: rounds the overrides removed must stay removed,
// not merge back in from storage. Joined is the stored list itself,
// so the today list, the counts and the 今日战绩 aggregate can
// never disagree.
async function saveSnapshotRows(
  ctx: Ctx,
  status: z.infer<typeof statusInput>,
  actionsRounds: TodayRoundInput[] | null,
  actionsMissed: number | null,
  fetchedAt: string | null,
  pollError: string | null,
  device: DeviceMeta,
  // When today's read is known incomplete (today_complete=false or an
  // actions error) and it brought no rounds, keep the previous today
  // list instead of letting a 0 masquerade as the complete today count.
  preserveTodayIfEmpty = false,
  // True only for an authoritative preprocessed list (merged_rounds
  // + score + preprocessed_at; see actionsDataOfSlice): actionsRounds
  // is then the settled today record verbatim — no stats rounds, no
  // previously stored rounds underneath, confirmed taken as-is.
  // The raw actions/stats merge underneath is only the fallback for
  // slices without preprocessing.
  actionsPreprocessed = false,
): Promise<void> {
  const db = ctx.db<typeof schema>();

  // All prizes are stored; the page filters to iPhone-only or shows
  // everything. Dedupe by room + prize + draw.
  const seen = new Set<string>();
  const queue = status.queue
    .filter((q) => {
      const key = `${q.room}|${q.prize}|${q.draw}`;
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    })
    .sort((a, b) => a.draw - b.draw);

  const today = shanghaiDayOf(new Date());
  const statsRounds = status.stats?.rounds ?? [];
  void preserveTodayIfEmpty;

  // The stored today list is the merged record: previous merged rounds
  // (so a runner restart resetting stats, or one source failing, never
  // drops a round already known) + fresh actions-log rounds + the
  // status record's stats rounds, deduped by room + draw instant.
  // actionsRounds=null means this save carries no new actions data —
  // the stored statistics keep their own day instead of being
  // relabeled; an empty array is a completed read that found none.
  const [prev] = await db
    .select()
    .from(schema.boardSnapshots)
    .where(deviceCondition(device.key))
    .orderBy(desc(schema.boardSnapshots.id))
    .limit(1);
  const prevRoundRows = prev
    ? await db
        .select()
        .from(schema.todayRounds)
        .where(eq(schema.todayRounds.snapshotId, prev.id))
        .orderBy(asc(schema.todayRounds.drawAt))
    : [];
  const prevRounds: TodayRoundInput[] = prevRoundRows.map((r) => ({
    room: r.room,
    prize: r.prize,
    draw_at: r.drawAt,
    result: r.result,
    confirmed: r.confirmed === 1,
    shot: r.shotId
      ? { id: r.shotId, ts: r.shotTs, available: r.shotAvailable !== 0 }
      : null,
    unconfirmed_shot: r.unconfirmedShotId
      ? {
          id: r.unconfirmedShotId,
          ts: r.unconfirmedShotTs,
          available: r.unconfirmedShotAvailable !== 0,
        }
      : null,
  }));
  const latestDayOf = (rounds: TodayRoundInput[]): string | null => {
    const days = rounds
      .map((r) => shanghaiDayOfIso(r.draw_at))
      .filter((d): d is string => d != null)
      .sort();
    return days[days.length - 1] ?? null;
  };
  const prevDay =
    actionsDateToDay(prev?.actionsDate) ?? latestDayOf(prevRounds);
  const incomingActionsDay =
    actionsRounds != null
      ? (actionsDateToDay(device.actionsDate) ??
        latestDayOf(actionsRounds) ??
        today)
      : null;
  // Actions data older than the stored statistics never rolls the
  // record back; it is treated as no new actions data.
  const fromActions =
    actionsRounds != null &&
    !(incomingActionsDay != null && prevDay != null && incomingActionsDay < prevDay);
  const roundsDay = fromActions
    ? (incomingActionsDay ?? today)
    : prevDay != null && prevDay >= today
      ? prevDay
      : statsRounds.some((r) => shanghaiDayOfIso(r.draw_at) === today)
        ? today
        : (prevDay ?? today);
  const actionInputs: TodayRoundInput[] = fromActions
    ? (actionsRounds ?? []).map((r) => ({
        ...r,
        result: bareResult(r.result),
        confirmed: r.confirmed === true,
      }))
    : [];
  // Fresh evidence for this save. An authoritative preprocessed list
  // already contains the settled rounds (overrides applied), so
  // adding stats rounds — or the previously stored rounds, which
  // still hold the pre-override verdicts — would recompute exactly
  // what the data layer settled; it replaces the stored list
  // outright. The fallback path (no preprocessing) still merges
  // actions + stats over the stored rounds here. Preprocessed data
  // older than the stored statistics is not accepted as actions
  // data at all (fromActions false), so it cannot block fresh
  // stats rounds from counting.
  const authoritative = actionsPreprocessed && fromActions;
  const freshRounds = authoritative
    ? actionInputs
    : [...actionInputs, ...statsRounds];
  const rounds = authoritative
    ? dedupeTodayRounds(device.key, freshRounds, roundsDay, true)
    : dedupeTodayRounds(
        device.key,
        [
          ...demoteStoredConfirmation(prevRounds, freshRounds, roundsDay),
          ...freshRounds,
        ],
        roundsDay,
      );

  // Effective provenance for the stored row: fresh actions data dates
  // the statistics; preserved statistics keep their own date/read-time
  // (the attempt date in device.actionsDate must not relabel them);
  // stats-only today rounds date themselves today.
  let effectiveActionsDate: string | null;
  let effectiveActionsFetchedAt: string | null;
  if (fromActions) {
    effectiveActionsDate = device.actionsDate ?? dayToActionsDate(roundsDay);
    effectiveActionsFetchedAt = device.actionsFetchedAt;
  } else if (prevDay === roundsDay && prev) {
    effectiveActionsDate = prev.actionsDate ?? dayToActionsDate(roundsDay);
    effectiveActionsFetchedAt =
      prev.actionsFetchedAt ?? device.actionsFetchedAt;
  } else if (rounds.length > 0) {
    effectiveActionsDate = dayToActionsDate(roundsDay);
    effectiveActionsFetchedAt = fetchedAt ?? device.actionsFetchedAt;
  } else {
    effectiveActionsDate = device.actionsDate;
    effectiveActionsFetchedAt = device.actionsFetchedAt;
  }

  // 今日台次就是合并后的轮次本身（已确认 + 状态不明），与今日记录列表
  // 和战绩总台次同口径；绝不用 stats 的 joined 计数（程序重启后清零，
  // 且不含状态不明轮次）。不报推算发现数；discovered 仅保留旧字段兼容。
  const joined = rounds.length;
  // Authoritative preprocessed data also settles the missed count;
  // the stored count must not outvote it back up.
  const missedCount = authoritative
    ? (actionsMissed ?? 0)
    : fromActions
      ? Math.max(
          actionsMissed ?? 0,
          prevDay === roundsDay ? (prev?.missedCount ?? 0) : 0,
        )
      : prevDay === roundsDay
        ? (prev?.missedCount ?? 0)
        : (status.stats?.missed?.length ?? 0);
  const discovered = joined + missedCount;
  const todaySource: "actions" | "stats" =
    fromActions ||
    (prevDay === roundsDay && prev?.todaySource === "actions")
      ? "actions"
      : "stats";

  const guard = status.guard ?? null;
  // One atomic batch: parent row + queue children + today children +
  // prune. The parent id is allocated as max+1 under the board lock
  // (withBoardLock serializes writers in this process; a cross-process
  // race would fail the whole batch on the primary key and leave the
  // previous complete version readable, never a half-written one).
  // Pruning removes only strictly older rows of this device — a newer
  // row written by another request is never deleted by an old one.
  const existing = await db
    .select({
      id: schema.boardSnapshots.id,
      deviceKey: schema.boardSnapshots.deviceKey,
    })
    .from(schema.boardSnapshots);
  const newId =
    existing.reduce((max, r) => Math.max(max, r.id), 0) + 1;
  const olderIds = existing
    .filter(
      (r) =>
        r.id < newId &&
        (r.deviceKey === device.key ||
          (device.key === "huawei" && r.deviceKey == null)),
    )
    .map((r) => r.id);

  const statements: BatchItem<"sqlite">[] = [
    db.insert(schema.boardSnapshots).values({
      id: newId,
      sourceTs: status.ts,
      room: status.room ?? null,
      doing: status.doing ?? null,
      last: status.last ?? null,
      guardJson: guard === null ? null : JSON.stringify(guard),
      guardShotJson: device.guardShot
        ? JSON.stringify(device.guardShot)
        : null,
      runStateJson: device.runState ? JSON.stringify(device.runState) : null,
      noRecord: device.noRecord ? 1 : 0,
      mode: status.mode ?? null,
      codeVer: status.code_ver ?? null,
      discovered,
      joined,
      missedCount,
      todaySource,
      fetchedAt,
      pollError,
      deviceKey: device.key,
      deviceLabel: device.label,
      deviceAlive: device.alive === null ? null : device.alive ? 1 : 0,
      deviceStatusAgeSecs: device.statusAgeSecs,
      runnerEnded: device.runnerEnded === null ? null : device.runnerEnded ? 1 : 0,
      stoppedEvidence: device.stoppedEvidence,
      errorCategory: device.errorCategory,
      lastSuccessAt: device.lastSuccessAt,
      actionsFetchedAt: effectiveActionsFetchedAt,
      actionsDate: effectiveActionsDate,
      actionsError: device.actionsError,
      todayComplete:
        device.todayComplete === null ? null : device.todayComplete ? 1 : 0,
      scoreConfirmed: device.scoreConfirmed,
    }),
  ];
  if (queue.length > 0) {
    statements.push(
      db.insert(schema.queueRounds).values(
        queue.map((q) => ({
          snapshotId: newId,
          room: q.room,
          prize: q.prize,
          drawAtMs: Math.round(q.draw * 1000),
          foundAt: q.found_at ?? null,
          sharedFrom: markerText(q.shared_from),
          claimBy: claimOf(q),
        })),
      ),
    );
  }
  if (rounds.length > 0) {
    statements.push(
      db.insert(schema.todayRounds).values(
        rounds.map((r) => {
          const shot = parseShotRef(r.shot);
          const unconfirmedShot = parseShotRef(r.unconfirmed_shot);
          return {
            snapshotId: newId,
            room: r.room,
            prize: r.prize,
            drawAt: r.draw_at,
            result: r.result ?? null,
            confirmed: r.confirmed ? 1 : 0,
            shotId: shot?.id ?? null,
            shotTs: shot?.ts ?? null,
            shotAvailable: shot ? (shot.available ? 1 : 0) : null,
            unconfirmedShotId: unconfirmedShot?.id ?? null,
            unconfirmedShotTs: unconfirmedShot?.ts ?? null,
            unconfirmedShotAvailable: unconfirmedShot
              ? unconfirmedShot.available
                ? 1
                : 0
              : null,
          };
        }),
      ),
    );
  }
  if (olderIds.length > 0) {
    statements.push(db.delete(schema.queueRounds).where(inArray(schema.queueRounds.snapshotId, olderIds)));
    statements.push(db.delete(schema.todayRounds).where(inArray(schema.todayRounds.snapshotId, olderIds)));
    statements.push(db.delete(schema.boardSnapshots).where(inArray(schema.boardSnapshots.id, olderIds)));
  }
  const [first, ...rest] = statements;
  if (first) {
    await db.batch([first, ...rest]);
  }
}

function emptyDeviceBoard(
  key: string,
  label: string,
  noRecord = false,
): DeviceBoard {
  return {
    key,
    label,
    hasData: false,
    noRecord,
    sourceTs: null,
    sourceHms: null,
    fetchedAt: null,
    room: null,
    doing: null,
    last: null,
    guarding: false,
    guard: null,
    guardShot: null,
    runState: null,
    mode: null,
    queue: [],
    todayRounds: [],
    todayDiscovered: 0,
    todayJoined: 0,
    todayJoinedIphone: 0,
    todayPending: 0,
    todayPendingIphone: 0,
    todayUnconfirmed: 0,
    todayUnconfirmedIphone: 0,
    todayRecord: emptyTodayRecord(),
    scoreConfirmed: null,
    todayMissed: 0,
    todaySource: "stats" as const,
    pollError: null,
    alive: null,
    statusAgeSecs: null,
    runnerEnded: null,
    stoppedEvidence: null,
    errorCategory: null,
    lastSuccessAt: null,
    actionsFetchedAt: null,
    actionsDate: null,
    actionsError: null,
    todayComplete: null,
  };
}

// The poller's error text is for logs, not people: it can carry SSH
// connection details (forwarded port, username, key path, the encoded
// command). The page gets a plain category instead — enough to say what
// kind of failure it was, nothing about the plumbing.
function cleanPollError(error: string | null): string | null {
  if (!error) return null;
  if (error.includes("暂无记录")) return "暂无记录/未开始";
  if (error.includes("停更")) return "记录停更";
  if (/timeout|timed out|超时/i.test(error)) return "读取超时";
  if (/refused|unreachable|no route|断开|连接/i.test(error)) return "连接不上";
  return "读取没成功";
}

// An error category from the collector, as plain words only. Known
// machine categories translate; a short plain-Chinese category passes;
// anything carrying raw detail (addresses, paths, exception text) is
// reduced to a generic category — plumbing never reaches the page.
const CATEGORY_PLAIN: Record<string, string> = {
  no_record: "暂无记录/未开始",
  stale: "记录停更",
  timeout: "读取超时",
  timed_out: "读取超时",
  connect: "连接不上",
  connection: "连接不上",
  refused: "连接不上",
  unreachable: "连接不上",
  windows_unreachable: "连接不上 Windows",
  // Partial failures are their own class: one part unread must never
  // be worded as the whole Windows source being unreachable.
  actions_partial: "今日记录没读全",
  status_partial: "有一台状态没读到",
  status_missing: "状态记录没读到",
  status_parse: "状态记录读不懂",
  clock_skew: "记录时间对不上",
  partial: "只读到部分记录",
  parse: "记录读不懂",
  missing: "记录不存在",
  unknown: "读取没成功",
  error: "读取没成功",
};
function plainCategory(category: string | null | undefined): string | null {
  if (!category) return null;
  const t = category.trim();
  if (!t) return null;
  const known = CATEGORY_PLAIN[t.toLowerCase()];
  if (known) return known;
  if (/^[\u4e00-\u9fff，。、：； ]{2,24}$/u.test(t)) return t;
  return cleanPollError(t);
}

// Build one device's board from its newest stored snapshot.
async function deviceBoardFromDb(ctx: Ctx, deviceKey: string): Promise<DeviceBoard> {
  const db = ctx.db<typeof schema>();
  const [snap] = await db
    .select()
    .from(schema.boardSnapshots)
    .where(deviceCondition(deviceKey))
    .orderBy(desc(schema.boardSnapshots.id))
    .limit(1);
  if (!snap) {
    // An older snapshot with only two phones (or a fresh database)
    // must not crash or hide the third phone: the iPhone reads as
    // 暂无记录/未开始 until its first record lands.
    return emptyDeviceBoard(
      deviceKey,
      deviceLabel(deviceKey),
      deviceKey === "iphone",
    );
  }
  if (snap.noRecord === 1) {
    // Placeholder row for a phone with no record yet: today counts
    // are a true 0, and nothing here may read as 停更 or a failure.
    return {
      ...emptyDeviceBoard(deviceKey, snap.deviceLabel ?? deviceLabel(deviceKey), true),
      fetchedAt: snap.fetchedAt,
      actionsDate: snap.actionsDate,
      errorCategory: "暂无记录/未开始",
    };
  }
  const queueRows = await db
    .select()
    .from(schema.queueRounds)
    .where(eq(schema.queueRounds.snapshotId, snap.id))
    .orderBy(asc(schema.queueRounds.drawAtMs));
  const roundRows = await db
    .select()
    .from(schema.todayRounds)
    .where(eq(schema.todayRounds.snapshotId, snap.id))
    .orderBy(asc(schema.todayRounds.drawAt));
  // Expired rounds are pruned here, server-side: a stopped phone's last
  // queue (e.g. 小米 17:44/17:49 rounds read at 20:43) must never reach
  // the page as if still upcoming, whatever the client does.
  const nowMs = Date.now();
  const rawGuard = parseGuardRound(snap.guardJson);
  const guardRound = rawGuard && rawGuard.drawAtMs > nowMs ? rawGuard : null;
  const guarding = guardRound != null;
  const queue: BoardResponse["queue"] = queueRows
    .filter((r) => r.drawAtMs > nowMs)
    .map((r) => {
      const room = cleanRoundRoom(r.room);
      const prize = cleanPrize(r.prize);
      // Joined-waiting only for the guard round itself: same room,
      // same prize, same draw instant (±2s reading jitter). The next
      // round in the same room is a different round — same room alone
      // must never mark it joined or swallow it from discovery.
      const isGuardRound =
        guardRound != null &&
        room === cleanRoundRoom(guardRound.room) &&
        prize === cleanPrize(guardRound.prize) &&
        Math.abs(r.drawAtMs - guardRound.drawAtMs) <= 2000;
      return {
        room,
        prize,
        drawAtMs: r.drawAtMs,
        drawHms: hmsOf(r.drawAtMs),
        foundAt: r.foundAt,
        status: isGuardRound
          ? ("joined_waiting" as const)
          : snap.room != null && r.room === snap.room
            ? ("current_room" as const)
            : ("not_joined" as const),
        sharedFrom: r.sharedFrom,
        claimBy: r.claimBy,
      };
    });
  // The joined round being waited on is often absent from the queue
  // (the queue empties once a round is joined). Merge it in so the
  // board always shows it, deduped against a queue entry for the same
  // room + prize + draw time.
  if (guardRound) {
    const dup = queue.some(
      (r) =>
        r.room === cleanRoundRoom(guardRound.room) &&
        r.prize === cleanPrize(guardRound.prize) &&
        Math.abs(r.drawAtMs - guardRound.drawAtMs) <= 2000,
    );
    if (!dup) {
      queue.push({
        room: cleanRoundRoom(guardRound.room),
        prize: cleanPrize(guardRound.prize),
        drawAtMs: guardRound.drawAtMs,
        drawHms: hmsOf(guardRound.drawAtMs),
        foundAt: null,
        status: "joined_waiting" as const,
        sharedFrom: null,
        claimBy: null,
      });
      queue.sort((a, b) => a.drawAtMs - b.drawAtMs);
    }
  }
  // 换日旧统计： statistics belonging to another day are not today's.
  // Blank the rounds/counts server-side; actionsDate/actionsFetchedAt
  // stay so the page can say when the old statistics were read. Rows
  // are also filtered to today by their own draw day, so a legacy row
  // mislabeled with today's actionsDate can never surface yesterday's
  // rounds as today's; when every stored row is another day's, the
  // effective actionsDate is that day, for honest old-statistics
  // labeling.
  const today = shanghaiDayOf(new Date());
  const todayKey = dayToActionsDate(today);
  const todayRows = roundRows.filter(
    (r) => shanghaiDayOfIso(r.drawAt) === today,
  );
  const roundsDay =
    roundRows.length > 0
      ? shanghaiDayOfIso(roundRows[roundRows.length - 1]?.drawAt)
      : null;
  const mislabeled =
    snap.actionsDate === todayKey &&
    roundRows.length > 0 &&
    todayRows.length === 0 &&
    roundsDay != null;
  const effectiveActionsDate = mislabeled
    ? dayToActionsDate(roundsDay)
    : snap.actionsDate;
  const staleDay =
    (effectiveActionsDate != null && effectiveActionsDate !== todayKey) ||
    (effectiveActionsDate == null &&
      roundsDay != null &&
      roundsDay !== today);
  const sourceMs = new Date(snap.sourceTs).getTime();
  // Row-by-row screenshot check at read time, so a stored picture
  // that does not fit its own row's key (same device + shot time
  // inside [draw-300s, draw+30s]) never reaches the page, and one
  // shot id is kept on exactly one row — the row whose draw follows
  // it most closely. A 状态不明 row (confirmed !== 1) never carries a
  // success screenshot at all, however well the picture fits: the
  // page shows 暂无成功截图 there and keeps saying 状态不明. Confirmed
  // rows that lose their picture show 暂无截图.
  const validatedShots: (ShotRef | null)[] = todayRows.map((r) => {
    if (r.confirmed !== 1) return null;
    const shot = r.shotId
      ? {
          id: r.shotId,
          ts: r.shotTs,
          available: r.shotAvailable !== 0,
        }
      : null;
    return shotFitsRound(deviceKey, new Date(r.drawAt).getTime(), shot)
      ? shot
      : null;
  });
  const bestRowByShotId = new Map<string, number>();
  validatedShots.forEach((shot, i) => {
    if (!shot) return;
    const shotMs = shotTimeMs(shot);
    const row = todayRows[i];
    if (shotMs == null || !row) return;
    const delta = Math.abs(new Date(row.drawAt).getTime() - shotMs);
    const best = bestRowByShotId.get(shot.id);
    if (best == null) {
      bestRowByShotId.set(shot.id, i);
      return;
    }
    const bestRow = todayRows[best];
    const bestDelta = bestRow
      ? Math.abs(new Date(bestRow.drawAt).getTime() - shotMs)
      : Infinity;
    if (delta < bestDelta) bestRowByShotId.set(shot.id, i);
  });
  validatedShots.forEach((shot, i) => {
    if (shot && bestRowByShotId.get(shot.id) !== i) {
      validatedShots[i] = null;
    }
  });
  // 核验未确认 pictures, same row key, shown only where no success
  // shot rides and never when the same id is another row's success
  // shot; one picture, one row, closest draw wins. This is what
  // keeps a verification-failed round from reading as 没截图 when
  // its screenshot was taken and returned (2026-12-19 13:17 王一楠：
  // coupon popup covered the panel, picture sat in
  // unconfirmed_shot while the page said 暂无截图）.
  const validatedUnconfirmedShots: (ShotRef | null)[] = todayRows.map(
    (r, i) => {
      if (validatedShots[i]) return null;
      const shot = r.unconfirmedShotId
        ? {
            id: r.unconfirmedShotId,
            ts: r.unconfirmedShotTs,
            available: r.unconfirmedShotAvailable !== 0,
          }
        : null;
      if (!shot || bestRowByShotId.has(shot.id)) return null;
      return shotFitsRound(deviceKey, new Date(r.drawAt).getTime(), shot)
        ? shot
        : null;
    },
  );
  const bestUnconfirmedRowByShotId = new Map<string, number>();
  validatedUnconfirmedShots.forEach((shot, i) => {
    if (!shot) return;
    const shotMs = shotTimeMs(shot);
    const row = todayRows[i];
    if (shotMs == null || !row) return;
    const delta = Math.abs(new Date(row.drawAt).getTime() - shotMs);
    const best = bestUnconfirmedRowByShotId.get(shot.id);
    if (best == null) {
      bestUnconfirmedRowByShotId.set(shot.id, i);
      return;
    }
    const bestRow = todayRows[best];
    const bestDelta = bestRow
      ? Math.abs(new Date(bestRow.drawAt).getTime() - shotMs)
      : Infinity;
    if (delta < bestDelta) bestUnconfirmedRowByShotId.set(shot.id, i);
  });
  validatedUnconfirmedShots.forEach((shot, i) => {
    if (shot && bestUnconfirmedRowByShotId.get(shot.id) !== i) {
      validatedUnconfirmedShots[i] = null;
    }
  });
  return {
    key: snap.deviceKey ?? "huawei",
    label: snap.deviceLabel ?? deviceLabel(deviceKey),
    hasData: true,
    noRecord: false,
    sourceTs: snap.sourceTs,
    sourceHms: Number.isFinite(sourceMs) ? hmsOf(sourceMs) : null,
    fetchedAt: snap.fetchedAt,
    // Display-cleaned copies: the stored values stay verbatim (the queue
    // status logic above compares against the raw room), but the page
    // only ever receives plain language — no raw record dumps, no
    // internal words, no non-room "rooms".
    room: cleanRoom(snap.room),
    doing: cleanDoing(snap.doing),
    last: cleanNote(snap.last),
    guarding,
    guard: guardRound
      ? {
          room: cleanRoundRoom(guardRound.room),
          prize: cleanPrize(guardRound.prize),
          drawAtMs: guardRound.drawAtMs,
          drawHms: hmsOf(guardRound.drawAtMs),
          state: guardRound.state,
        }
      : null,
    // The guard success screenshot only rides along while that guard
    // round is still ahead, its join is confirmed (state is not
    // "unconfirmed" — a 核验未确认 round shows 暂无成功截图 and keeps
    // saying unconfirmed), and the picture fits that round's own key
    // (same device, shot time inside [draw-300s, draw+30s]); an
    // expired or mismatched round's picture is never shown as this
    // round's. (The page additionally hides it for a stopped phone.)
    guardShot:
      guardRound && guardRound.state !== "unconfirmed"
        ? (() => {
            const shot = parseShotRef(
              snap.guardShotJson ? safeJsonParse(snap.guardShotJson) : null,
            );
            return shotFitsRound(deviceKey, guardRound.drawAtMs, shot)
              ? shot
              : null;
          })()
        : null,
    runState: parseRunState(
      snap.runStateJson ? safeJsonParse(snap.runStateJson) : null,
    ),
    mode: snap.mode,
    queue,
    todayRounds: (staleDay ? [] : todayRows).map((r, i) => ({
      room: cleanRoundRoom(r.room),
      drawAt: r.drawAt,
      // Normalized prize content, the same label the record panel
      // groups by, so list and 战绩 rows name the prize identically.
      prize: normalizeRecordPrize(r.prize).label,
      drawHms: hmsOf(new Date(r.drawAt).getTime()),
      resultText: resultText(r.result, r.confirmed === 1),
      confirmed: r.confirmed === 1,
      // Only the picture that passed this row's own matching key
      // (validatedShots above); anything else is 暂无截图.
      shot: validatedShots[i] ?? null,
      hasUnconfirmedShot: validatedUnconfirmedShots[i] != null,
    })),
    todayDiscovered: staleDay ? 0 : snap.discovered,
    // Joined is the merged today rows themselves (confirmed +
    // join-unconfirmed), so the count can never disagree with the
    // list under it or with the record total; iPhone, pending and
    // unconfirmed subsets use the same normalized prize the page
    // filters by.
    todayJoined: staleDay ? 0 : todayRows.length,
    todayJoinedIphone: staleDay
      ? 0
      : todayRows.filter((r) => isIphonePrize(normalizeRecordPrize(r.prize).label))
          .length,
    todayPending: staleDay
      ? 0
      : todayRows.filter((r) => isPendingResult(r.result)).length,
    todayPendingIphone: staleDay
      ? 0
      : todayRows.filter(
          (r) =>
            isIphonePrize(normalizeRecordPrize(r.prize).label) &&
            isPendingResult(r.result),
        ).length,
    todayUnconfirmed: staleDay
      ? 0
      : todayRows.filter((r) => r.confirmed !== 1).length,
    todayUnconfirmedIphone: staleDay
      ? 0
      : todayRows.filter(
          (r) =>
            r.confirmed !== 1 &&
            isIphonePrize(normalizeRecordPrize(r.prize).label),
        ).length,
    todayRecord: staleDay
      ? emptyTodayRecord()
      : recordOfRounds(
          todayRows.map((r) => ({
            prize: r.prize,
            result: r.result,
            confirmed: r.confirmed === 1,
          })),
        ),
    scoreConfirmed: snap.scoreConfirmed ?? null,
    todayMissed: staleDay ? 0 : snap.missedCount,
    todaySource: snap.todaySource === "actions" ? ("actions" as const) : ("stats" as const),
    pollError: plainCategory(snap.errorCategory) ?? cleanPollError(snap.pollError),
    alive: snap.deviceAlive === null ? null : snap.deviceAlive === 1,
    statusAgeSecs: snap.deviceStatusAgeSecs,
    runnerEnded: snap.runnerEnded === null ? null : snap.runnerEnded === 1,
    stoppedEvidence: snap.stoppedEvidence,
    errorCategory: plainCategory(snap.errorCategory),
    lastSuccessAt: snap.lastSuccessAt,
    actionsFetchedAt: snap.actionsFetchedAt,
    actionsDate: effectiveActionsDate,
    actionsError: plainCategory(snap.actionsError),
    todayComplete: snap.todayComplete === null ? null : snap.todayComplete === 1,
  };
}

// A phone whose own record says it is recovering a dropped channel /
// force-restarting Douyin is not "抽奖中" in any honest wording, even
// while its record is still fresh — that coarse label hid a 3.5-hour
// participation gap on 2026-12-18 （华为 doing=通道断恢复、
// last=强制停止抖音重开， page still said 抽奖中）. The doing field is
// the primary evidence. The recovery cycle also passes through
// doing=查房 with last=未在列表页，回列表 while still not in any
// room; when a participation gap over an hour proves the stall,
// that last-note evidence keeps the label 恢复连接中 instead of
// flipping back to 抽奖中 for one cycle. A restart note alone,
// without the gap, never overrides a normal current action. Same
// caliber as the page (App.tsx isRecovering).
const RECOVERY_DOING =
  /通道断|恢复连接|重新连接|重连|强制停止.*重开|重启抖音|抖音重开/;
const RECOVERY_LAST =
  /强制停止.*重开|重启抖音|抖音重开|未在列表页|回列表/;
function isRecovering(d: DeviceBoard, stalled = false): boolean {
  if (d.doing != null && RECOVERY_DOING.test(d.doing)) return true;
  return (
    stalled &&
    d.room == null &&
    d.guard == null &&
    d.last != null &&
    RECOVERY_LAST.test(d.last)
  );
}
function recoveryDetail(d: DeviceBoard): string {
  return [d.doing, d.last]
    .filter(
      (x): x is string =>
        x != null &&
        /通道断|恢复连接|重新连接|重连|强制停止|重开|重启|未在列表页|回列表/.test(x),
    )
    .filter((x, i, arr) => arr.indexOf(x) === i)
    .join("，");
}

// Participation gap: supposedly drawing, yet the most recent joined
// round drew over an hour ago. Stated only with complete today
// statistics, no guard round being waited on, no join in progress,
// and not while paused/ended — otherwise the "gap" could just be
// unread records or a phone legitimately waiting. A stale record's
// gap is aged to the record's own timestamp and worded 最后记录时已…,
// never dressed as current. The page shows the same line under the
// phone's status row (App.tsx participationGap); keep the two
// calibers identical.
const PARTICIPATION_GAP_MS = 60 * 60_000;
function participationGapText(
  d: DeviceBoard,
  servedAt: number,
  stale: boolean,
  staleDay: boolean,
): string | null {
  // Outside the golden periods no joins are expected at all; a
  // growing gap there is the schedule, not a stall.
  if (!isGoldenPeriod(servedAt)) return null;
  if (staleDay || d.runnerEnded === true) return null;
  if (d.todayComplete === false || d.actionsError) return null;
  if (
    d.key === "xiaomi" &&
    d.runState &&
    d.runState.desiredProfile !== "draw" &&
    d.runState.profile !== "draw"
  ) {
    return null;
  }
  const sourceMs = d.sourceTs ? new Date(d.sourceTs).getTime() : NaN;
  // Implausibly future / unreadable record time: freshness unknown,
  // no honest reference point for a gap.
  if (!Number.isFinite(sourceMs) || servedAt - sourceMs < -3 * 60_000) {
    return null;
  }
  const referenceMs = stale ? sourceMs : servedAt;
  if (d.guard && d.guard.drawAtMs > referenceMs) return null;
  if (d.room && d.doing && /参加|发表评论/.test(d.doing)) return null;
  let lastMs: number | null = null;
  let lastHms: string | null = null;
  for (const r of d.todayRounds) {
    const ms = new Date(r.drawAt).getTime();
    if (
      Number.isFinite(ms) &&
      ms <= referenceMs &&
      (lastMs == null || ms > lastMs)
    ) {
      lastMs = ms;
      lastHms = r.drawHms.slice(0, 5);
    }
  }
  if (lastMs == null) return null;
  const gapMs = referenceMs - lastMs;
  if (gapMs <= PARTICIPATION_GAP_MS) return null;
  const totalMin = Math.floor(gapMs / 60_000);
  const duration =
    totalMin >= 60
      ? `${Math.floor(totalMin / 60)} 小时 ${totalMin % 60} 分钟`
      : `${totalMin} 分钟`;
  return `断档提示：${stale ? "最后记录时已 " : "已 "}${duration}没参加到新轮次（最后一轮 ${lastHms ?? ""} 开奖）。`;
}

// Plain-text state for text-only readers: collection chain first, then
// one block per phone — record time and age at serve time, evidence
// wording identical in spirit to the page （停更不等于停抽/拔电）, current
// or last room, guard round, and today counts with when they were read.
// Today caliber: 参加记录 in 台次 (three phones joining one round is
// 3 台次 / 1 轮次； without dedupe proof no 轮次 total and no derived
// 发现数 is reported), 结果待查 separate, 错过记录 all-prizes unsplit.
function summaryTextOf(
  devices: DeviceBoard[],
  collection: z.infer<typeof collectionOut>,
  fromCache: boolean,
  servedAt: number,
  prizeSituation: PrizeSituation,
  validRooms: ValidRooms,
  historyCalendar: HistoryCalendar,
): string {
  const lines: string[] = [];
  const golden = isGoldenPeriod(servedAt);
  if (fromCache) lines.push("采集：快照文件读不到，以下是上次存下的数据，抽奖是否继续未知。");
  const snapshotMs = collection.snapshotAt
    ? new Date(collection.snapshotAt).getTime()
    : null;
  const snapshotAgeMs =
    snapshotMs != null && Number.isFinite(snapshotMs)
      ? servedAt - snapshotMs
      : null;
  // Three alert classes, never conflated: collection failure （读不到
  // Windows / 采集停了）, one phone's record stale (per-device lines
  // below), and today-statistics partial failure. A partial category
  // is not a Windows outage.
  const category = collection.errorCategory;
  const isPartialCategory =
    category === "今日记录没读全" ||
    category === "有一台状态没读到" ||
    category === "只读到部分记录";
  if (!golden) {
    // Off-golden the collector fetches only on a manual request, so
    // an old snapshot and whatever failure counters it froze with
    // are the expected state — say so neutrally with the data time
    // instead of dressing it as a collection failure.
    lines.push(
      `非黄金时段，不自动刷新；数据时间 ${collection.snapshotAt ?? "未知"}，手动点「重新获取」刷新。`,
    );
  } else if (snapshotAgeMs != null && snapshotAgeMs < -3 * 60_000) {
    lines.push(
      `采集：快照时间（${collection.snapshotAt}）与现在对不上，新鲜程度未知，以下数据不能当实时，抽奖是否继续未知。`,
    );
  } else if (snapshotAgeMs != null && snapshotAgeMs > 3 * 60_000) {
    lines.push(
      `采集：已 ${Math.floor(snapshotAgeMs / 60000)} 分钟没写入新快照（最后写入 ${collection.snapshotAt}），以下是旧数据，抽奖是否继续未知。`,
    );
  } else if (collection.consecutiveFailures > 0) {
    lines.push(
      `采集：读不到 Windows 记录，最后成功读取于 ${collection.lastWindowsSuccessAt ?? collection.lastSuccessAt ?? "未知"}，连续失败 ${collection.consecutiveFailures} 次，以下是旧数据，抽奖是否继续未知。`,
    );
  } else if (category && !isPartialCategory) {
    lines.push(
      `采集：读不到 Windows 记录，最后成功读取于 ${collection.lastWindowsSuccessAt ?? collection.lastSuccessAt ?? "未知"}（${category}），以下是旧数据，抽奖是否继续未知。`,
    );
  } else if (
    category === "今日记录没读全" &&
    devices.some(
      (d) => d.hasData && (d.todayComplete === false || d.actionsError),
    )
  ) {
    // A no-record phone alone （暂无记录/未开始， today truly 0) makes
    // the collector flag partial; that is not 今日记录没读全.
    lines.push(
      "采集：今日记录这次没读全，状态记录是新的；今日数不完整，见各台今日数说明。",
    );
  } else if (category === "有一台状态没读到") {
    lines.push(
      "采集：有一台的状态记录没读到，其他台不受影响；见各台记录说明。",
    );
  } else if (collection.partial) {
    lines.push("采集：这次只读到部分记录，下面有的数据可能不完整。");
  } else {
    lines.push(
      `采集：正常（来源 ${collection.source ?? "未知"}，最后成功读取 ${collection.lastWindowsSuccessAt ?? collection.lastSuccessAt ?? "未知"}）。`,
    );
  }
  for (const d of devices) {
    if (d.noRecord) {
      lines.push(
        `${d.label}：暂无记录/未开始，还没有抽奖记录，今日参加 0 台次（不是停更，也不是读取失败）。`,
      );
      continue;
    }
    if (!d.hasData) {
      lines.push(`${d.label}：还没有读到记录${d.pollError ? `（${d.pollError}）` : ""}。`);
      continue;
    }
    const sourceMs = d.sourceTs ? new Date(d.sourceTs).getTime() : null;
    const ageMs =
      sourceMs != null && Number.isFinite(sourceMs)
        ? servedAt - sourceMs
        : null;
    // Missing/illegal or implausibly future record time: freshness
    // unknown, never "正在更新", never a negative age.
    const timeUnknown = ageMs == null || ageMs < -3 * 60_000;
    const stale = timeUnknown || (ageMs != null && ageMs > 3 * 60_000);
    const ageMin =
      ageMs != null && ageMs >= 0 ? Math.floor(ageMs / 60000) : null;
    const state = timeUnknown
      ? `记录时间${d.sourceHms ? `（${d.sourceHms}）` : ""}读不清或与现在对不上，新鲜程度未知，不能当实时；${
          d.runnerEnded === true
            ? "状态写明抽奖程序已结束，是否拔电没有证据"
            : "原因未知，不能断定停抽或拔电"
        }`
      : stale
        ? golden
          ? `记录停在 ${d.sourceHms ?? "未知"}，已 ${ageMin ?? "?"} 分钟没更新；${
              d.runnerEnded === true
                ? "状态写明抽奖程序已结束，是否拔电没有证据"
                : "原因未知，不能断定停抽或拔电"
            }`
          : `记录停在 ${d.sourceHms ?? "未知"}（非黄金时段，不自动刷新）${
              d.runnerEnded === true
                ? "；状态写明抽奖程序已结束，是否拔电没有证据"
                : ""
            }`
        : d.runnerEnded === true
          ? `状态写明抽奖程序已结束（记录时间 ${d.sourceHms ?? "未知"}），是否拔电没有证据`
          : golden
            ? `记录正在更新（${d.sourceHms ?? "未知"}）`
            : `记录时间 ${d.sourceHms ?? "未知"}（非黄金时段，手动读到的）`;
    // Off-golden even a just-fetched record is a point-in-time
    // manual read, not a live feed: room/guard wording stays
    // 最后记录， never 现在.
    const last = stale || d.runnerEnded === true || !golden;
    const roomText = d.room
      ? `${last ? "最后记录在" : "现在在"}「${d.room}」直播间${d.doing ? `，${d.doing}` : ""}`
      : last
        ? "最后记录不在任何直播间"
        : "现在不在任何直播间";
    // A stale/ended phone's guard round is its last record, not a
    // current wait.
    const guardText = d.guard
      ? last
        ? `最后记录已参加守房：${d.guard.room} ${d.guard.prize}，${d.guard.drawHms} 开奖，现在是否还在守未知`
        : `已参加守房：${d.guard.room} ${d.guard.prize}，${d.guard.drawHms} 开奖`
      : last
        ? "最后记录没有参加中的轮次"
        : "没有参加中的轮次";
    const todayKey = shanghaiDayOf(new Date(servedAt)).replace(/-/g, "");
    const staleDay = d.actionsDate != null && d.actionsDate !== todayKey;
    const rec = d.todayRecord;
    const prizeText =
      rec.prizes.length > 0
        ? `；分奖品：${rec.prizes
            .map(
              (r) =>
                `${r.prize} ${r.total} 台次（中奖 ${r.wins}、未中 ${r.losses}、结果待查 ${r.pending}）`,
            )
            .join("，")}`
        : "";
    const todayText = staleDay
      ? `今日记录还没读到（旧统计是 ${d.actionsDate} ${d.actionsFetchedAt ?? "上次"} 读到的）`
      : `今日战绩（全部奖品）参加 ${rec.total} 台次（已确认参加 ${rec.confirmed}、状态不明 ${rec.unconfirmed}；其中 iPhone ${d.todayJoinedIphone} 台次），中奖 ${rec.wins}，未中 ${rec.losses}，结果待查 ${rec.pending}，错过记录 ${d.todayMissed}（全部奖品，未分奖品）${prizeText}` +
      (staleDay
        ? ""
        : d.todayComplete === false || d.actionsError
          ? `；今日数不完整，是 ${d.actionsFetchedAt ?? "上次"} 读到的，之后没读到新记录`
          : d.actionsFetchedAt
            ? `；今日数读于 ${d.actionsFetchedAt}`
            : "");
    const gapText = participationGapText(d, servedAt, stale, staleDay);
    // Recovery outranks the generic drawing label: a fresh record
    // that says 通道断恢复 is recovering, not drawing, and a stale
    // one says so as last-known instead of 状态未知 erasing it.
    const recovering =
      isRecovering(d, gapText != null) && d.runnerEnded !== true;
    const recoveryNote = recovering
      ? `（记录写明${recoveryDetail(d)}），不是正常抽奖`
      : "";
    const runTextGolden =
      d.key === "xiaomi"
        ? d.runState?.desiredProfile === "draw" || d.runState?.profile === "draw"
          ? recovering
            ? stale
              ? `运行状态：最后记录充电中但在恢复连接${recoveryNote}，之后记录停更，当前状态未知`
              : `运行状态：充电中，但正在恢复连接${recoveryNote}`
            : `运行状态：充电中抽奖（四条件满足，${d.runState.updatedAt ?? "时间未知"} 起）`
          : d.runState
            ? `运行状态：已暂停/已归还${d.runState.reason ? `（${d.runState.reason}）` : ""}，停抽时间 ${d.runState.updatedAt ?? "未知"}`
            : recovering
              ? stale
                ? `运行状态：最后记录在恢复连接${recoveryNote}，之后记录停更，当前状态未知`
                : `运行状态：恢复连接中${recoveryNote}`
              : "运行状态：状态未知（没读到小米充电/停抽记录）"
        : recovering
          ? stale
            ? `运行状态：最后记录在恢复连接${recoveryNote}，之后记录停更，当前状态未知`
            : `运行状态：恢复连接中${recoveryNote}`
          : !stale && d.runnerEnded !== true
            ? "运行状态：抽奖中"
            : d.runnerEnded === true
              ? `运行状态：已停抽（记录停在 ${d.sourceHms ?? "未知"}）`
              : "运行状态：状态未知（记录停更，不能断定停抽）";
    // Off-golden, 抽奖中/状态未知（记录停更） would both mislead: the
    // phones are off-schedule and the record is frozen by design.
    // Specific evidence still outranks the neutral label — Xiaomi
    // paused/returned with its reason, a record that says the
    // runner ended, or a recovery in progress.
    const xiaomiPaused =
      d.key === "xiaomi" &&
      d.runState != null &&
      d.runState.desiredProfile !== "draw" &&
      d.runState.profile !== "draw";
    const runText =
      !golden && !xiaomiPaused && !recovering && d.runnerEnded !== true
        ? `运行状态：非黄金时段，最后记录 ${d.sourceHms ?? "未知"}`
        : runTextGolden;
    lines.push(
      `${d.label}：${runText}。${state}。${roomText}。${guardText}。${todayText}。${gapText ?? ""}`,
    );
  }
  // 现在能抽的直播间： last-window confirmed rooms as the data layer
  // filtered them. Unavailable is said plainly, never as 还没确认到.
  if (!validRooms.available) {
    lines.push("现在能抽的直播间：暂时读不到。");
  } else if (validRooms.items.length === 0) {
    lines.push("现在能抽的直播间：最近半小时还没确认到能抽的直播间。");
  } else {
    const itemText = validRooms.items
      .map((item) => {
        const next = item.nextDrawAt
          ? `，下一轮 ${item.nextDrawAt} 开奖`
          : "";
        const seen = item.lastSeenAt ? `，${item.lastSeenAt} 看到` : "";
        const by =
          item.deviceLabels.length > 0
            ? `（${item.deviceLabels.join("/")}）`
            : "";
        return `「${item.room}」${item.prize}${next}${seen}${by}`;
      })
      .join("；");
    lines.push(
      `现在能抽的直播间（最近${validRooms.windowMinutes ?? 30}分钟巡房确认，共 ${validRooms.items.length} 间）：${itemText}。`,
    );
  }
  // 福袋情况： current golden period only, as the data layer filtered
  // it. Unavailable is said plainly, never as 本时段无变化.
  if (!prizeSituation.available) {
    lines.push("福袋情况：暂时读不到。");
  } else if (prizeSituation.items.length === 0) {
    lines.push(
      `福袋情况（本时段${prizeSituation.periodLabel ? ` ${prizeSituation.periodLabel}` : ""}）：本时段还没发现奖品变化。`,
    );
  } else {
    const itemText = prizeSituation.items
      .map((item) => {
        const change = item.oldPrize
          ? `${item.oldPrize} → ${item.newPrize}`
          : item.newPrize;
        const skip = item.skipUntil ? "，本时段跳过巡房" : "";
        const by = item.deviceLabel ? `（${item.deviceLabel}发现）` : "";
        return `${item.ts}「${item.room}」${change}${skip}${by}`;
      })
      .join("；");
    lines.push(
      `福袋情况（本时段${prizeSituation.periodLabel ? ` ${prizeSituation.periodLabel}` : ""}）：${itemText}。`,
    );
  }
  // 历史战绩： confirmed joins with a readable prize only
  // （状态不明与奖品没读清都不算）, per day split by
  // device. Only days with raw records exist; the text names the
  // most recent week of them and how many recorded days there are,
  // never filling in missing dates. Unavailable is said plainly.
  if (!historyCalendar.available) {
    lines.push("历史战绩：暂时读不到。");
  } else if (historyCalendar.days.length === 0) {
    lines.push("历史战绩：还没有有记录的日期。");
  } else {
    const recent = historyCalendar.days.slice(-7);
    const dayText = recent
      .map((day) => {
        const byDevice =
          day.devices.length > 0
            ? `（${day.devices.map((d) => `${d.label} ${d.count}`).join("、")}）`
            : "";
        return `${day.date} 确认参加成功且奖品读清 ${day.confirmed}${byDevice}`;
      })
      .join("；");
    lines.push(
      `历史战绩（仅确认参加成功且奖品读清，不含状态不明；今日数可小于今日战绩已确认，差的是奖品没读清的确认轮；共 ${historyCalendar.days.length} 天有记录，最近 ${recent.length} 天）：${dayText}。没有记录的日期不在里面，不代表那天抽了 0 次。`,
    );
  }
  return lines.join("\n");
}

// 今日战绩 已确认 caliber (2026-12-19, corrected same day): each
// phone's score.confirmed — ALL confirmed joins, including rounds
// whose prize was not read clearly. Never history_calendar's today
// entry: the calendar counts only confirmed joins with a readable
// prize （没读清的不进日历）, so its today number can be lower than
// 战绩 已确认 by exactly those unread-prize confirmed rounds, and
// substituting it would break the 战绩 caliber. Not the board's
// any-join-evidence count over stored rounds either
// (joinConfirmedEvidence also credits a read result popup /
// join_remaining on a confirmed=false round, which put 战绩 at 36
// against the data layer's 33). 状态不明 is then 参加台次 − 已确认，
// so the two always reconcile with the total. Only the 战绩
// summary numbers move: per-round confirmed flags in 今日记录，
// screenshots and every other area keep their existing caliber.
// When a phone has no score (older collector) its stored-round
// count stays — zeroing it, or borrowing the calendar's narrower
// number, would fabricate a caliber.
function alignRecordConfirmed(
  devices: DeviceBoard[],
  servedAt: number,
): void {
  const today = shanghaiDayOf(new Date(servedAt));
  const todayKey = dayToActionsDate(today);
  for (const d of devices) {
    if (!d.hasData || d.noRecord) continue;
    // Statistics belonging to another day are already blanked;
    // never dress them with today's confirmed count.
    if (d.actionsDate != null && d.actionsDate !== todayKey) continue;
    const confirmed = d.scoreConfirmed;
    if (confirmed == null) continue;
    d.todayRecord.confirmed = confirmed;
    d.todayRecord.unconfirmed = Math.max(
      0,
      d.todayRecord.total - confirmed,
    );
  }
}

// Assemble the full response: one board per phone （华为/小米/iPhone),
// with the top-level fields mirroring the Huawei board for the widget
// and older readers.
async function boardFromDb(ctx: Ctx, fromCache: boolean): Promise<BoardResponse> {
  const db = ctx.db<typeof schema>();
  const rows = await db
    .select({ deviceKey: schema.boardSnapshots.deviceKey })
    .from(schema.boardSnapshots);
  // Always all three phones in board order, even when an older
  // snapshot only carried two — the missing iPhone reads as
  // 暂无记录/未开始 (deviceBoardFromDb), never a crash or a gap.
  const keys = new Set<string>(DEVICE_ORDER);
  for (const r of rows) {
    if (r.deviceKey) keys.add(r.deviceKey);
  }
  const ordered = [
    ...DEVICE_ORDER,
    ...[...keys].filter((k) => !DEVICE_ORDER.includes(k)).sort(),
  ];
  const devices: DeviceBoard[] = [];
  for (const key of ordered) {
    devices.push(await deviceBoardFromDb(ctx, key));
  }
  const [collectionRow] = await db
    .select()
    .from(schema.boardCollection)
    .where(eq(schema.boardCollection.id, 1))
    .limit(1);
  const primary = devices[0] ?? emptyDeviceBoard("huawei", "华为");
  const servedAt = Date.now();
  const collection = {
      source: collectionRow?.source ?? null,
      snapshotAt: collectionRow?.snapshotAt ?? null,
      lastAttemptAt: collectionRow?.lastAttemptAt ?? null,
      lastSuccessAt: collectionRow?.lastSuccessAt ?? null,
      lastWindowsSuccessAt: collectionRow?.lastWindowsSuccessAt ?? null,
      consecutiveFailures: collectionRow?.consecutiveFailures ?? 0,
      fetchDurationMs: collectionRow?.fetchDurationMs ?? null,
    partial: collectionRow?.partial === 1,
    errorCategory: plainCategory(collectionRow?.errorCategory),
  };
  // Stored as the collector's raw prize_situation JSON; parsed (and
  // judged unavailable when missing/unreadable) on every read.
  let prizeSituation = PRIZE_SITUATION_UNAVAILABLE;
  if (collectionRow?.prizeSituationJson) {
    try {
      prizeSituation = prizeSituationOf(
        JSON.parse(collectionRow.prizeSituationJson),
      );
    } catch {
      prizeSituation = PRIZE_SITUATION_UNAVAILABLE;
    }
  }
  // Same for valid_rooms: stored raw, parsed on every read.
  let validRooms = VALID_ROOMS_UNAVAILABLE;
  if (collectionRow?.validRoomsJson) {
    try {
      validRooms = validRoomsOf(JSON.parse(collectionRow.validRoomsJson));
    } catch {
      validRooms = VALID_ROOMS_UNAVAILABLE;
    }
  }
  // Same for history_calendar: stored raw, parsed on every read.
  let historyCalendar = HISTORY_CALENDAR_UNAVAILABLE;
  if (collectionRow?.historyCalendarJson) {
    try {
      historyCalendar = historyCalendarOf(
        JSON.parse(collectionRow.historyCalendarJson),
      );
    } catch {
      historyCalendar = HISTORY_CALENDAR_UNAVAILABLE;
    }
  }
  // 战绩 已确认/状态不明 onto score.confirmed (all confirmed joins;
  // the history calendar's narrower today entry never substitutes)
  // before anything — page totals, per-phone blocks, summaryText —
  // reads them.
  alignRecordConfirmed(devices, servedAt);
  return {
    ...primary,
    devices,
    fromCache,
    servedAt,
    collection,
    prizeSituation,
    validRooms,
    historyCalendar,
    summaryText: summaryTextOf(
      devices,
      collection,
      fromCache,
      servedAt,
      prizeSituation,
      validRooms,
      historyCalendar,
    ),
    goldenPeriod: isGoldenPeriod(servedAt),
  };
}

// Snapshot version guard: an older snapshot file (a lagging copy, a
// restored backup, a slow request that read the file before a newer
// one landed) must never regress the board — neither the collection
// state nor any device row. Checked before any device write, so a
// rejected old version writes nothing at all. Equal version is an
// idempotent re-save of the same snapshot and is allowed.
async function snapshotVersionIsOlder(
  ctx: Ctx,
  snap: FileSnapshot,
): Promise<boolean> {
  const incomingAt = snap.snapshot_at ?? snap.fetched_at ?? null;
  const incomingMs = incomingAt ? new Date(incomingAt).getTime() : NaN;
  if (!Number.isFinite(incomingMs)) return false;
  const db = ctx.db<typeof schema>();
  const [prev] = await db
    .select()
    .from(schema.boardCollection)
    .where(eq(schema.boardCollection.id, 1))
    .limit(1);
  const prevMs = prev?.snapshotAt
    ? new Date(prev.snapshotAt).getTime()
    : NaN;
  return Number.isFinite(prevMs) && incomingMs < prevMs;
}

// The collection row is the commit marker for a snapshot version
// (device rows save first, saveCollection last), so an incoming
// version equal to the stored one is already fully stored and
// re-saving it would only write the database for nothing. Off-golden
// that write is not harmless: the poller reads a wal advance as a
// manual-refresh signal (see the file header), so an unchanged
// snapshot must never be re-saved in any period.
async function snapshotAlreadyStored(
  ctx: Ctx,
  snap: FileSnapshot,
): Promise<boolean> {
  const incomingAt = snap.snapshot_at ?? snap.fetched_at ?? null;
  const incomingMs = incomingAt ? new Date(incomingAt).getTime() : NaN;
  if (!Number.isFinite(incomingMs)) return false;
  const db = ctx.db<typeof schema>();
  const [prev] = await db
    .select({ snapshotAt: schema.boardCollection.snapshotAt })
    .from(schema.boardCollection)
    .where(eq(schema.boardCollection.id, 1))
    .limit(1);
  const prevMs = prev?.snapshotAt
    ? new Date(prev.snapshotAt).getTime()
    : NaN;
  return Number.isFinite(prevMs) && incomingMs === prevMs;
}

// Whether the database already holds a board worth showing. A bare
// manual-refresh marker row (board_collection with no snapshotAt and
// no device rows) is not a board.
async function hasStoredBoard(ctx: Ctx): Promise<boolean> {
  const db = ctx.db<typeof schema>();
  const [collection] = await db
    .select({ snapshotAt: schema.boardCollection.snapshotAt })
    .from(schema.boardCollection)
    .where(eq(schema.boardCollection.id, 1))
    .limit(1);
  if (collection?.snapshotAt) return true;
  const [row] = await db
    .select({ id: schema.boardSnapshots.id })
    .from(schema.boardSnapshots)
    .limit(1);
  return row != null;
}

// Store the collection-chain state. Called only after the device rows
// for this snapshot version are saved, so the collection row acts as
// the commit marker: a failure mid-save leaves the previous
// collection state (conservative, says old) rather than claiming a
// fresh read whose device rows never landed, and the next load
// re-saves the same version idempotently.
async function saveCollection(ctx: Ctx, snap: FileSnapshot): Promise<void> {
  const db = ctx.db<typeof schema>();
  const [prev] = await db
    .select()
    .from(schema.boardCollection)
    .where(eq(schema.boardCollection.id, 1))
    .limit(1);
  const incomingAt = snap.snapshot_at ?? snap.fetched_at ?? null;
  if (
    prev?.snapshotAt &&
    incomingAt &&
    new Date(incomingAt).getTime() < new Date(prev.snapshotAt).getTime()
  ) {
    return;
  }
  const values = {
    id: 1,
    snapshotAt: incomingAt,
    lastAttemptAt: snap.last_attempt_at ?? null,
    lastSuccessAt: snap.last_success_at ?? snap.fetched_at ?? null,
    lastWindowsSuccessAt: snap.last_windows_success_at ?? null,
    consecutiveFailures: snap.consecutive_failures ?? (snap.error ? 1 : 0),
    fetchDurationMs: snap.fetch_duration_ms ?? null,
    partial: snap.partial ? 1 : 0,
    errorCategory: snap.error_category ?? null,
    source: snap.source ?? null,
    // Stored verbatim (null when the snapshot carried no field) so a
    // collector that stops sending it reads as 暂时读不到 instead of
    // the last period's changes posing as current.
    prizeSituationJson:
      snap.prize_situation == null
        ? null
        : JSON.stringify(snap.prize_situation),
    // Same verbatim-or-null rule for valid_rooms.
    validRoomsJson:
      snap.valid_rooms == null ? null : JSON.stringify(snap.valid_rooms),
    // Same verbatim-or-null rule for history_calendar.
    historyCalendarJson:
      snap.history_calendar == null
        ? null
        : JSON.stringify(snap.history_calendar),
    savedAt: new Date(),
  };
  if (prev) {
    await db
      .update(schema.boardCollection)
      .set(values)
      .where(eq(schema.boardCollection.id, 1));
  } else {
    await db.insert(schema.boardCollection).values(values);
  }
}

function metaOfSlice(slice: DeviceSnapshot, fallbackKey: string): DeviceMeta {
  return {
    key: slice.key ?? fallbackKey,
    label: slice.label ?? deviceLabel(fallbackKey),
    alive: slice.alive ?? null,
    statusAgeSecs: slice.status_age_secs ?? null,
    runnerEnded: slice.runner_ended ?? null,
    stoppedEvidence: slice.stopped_evidence ?? null,
    errorCategory: slice.error_category ?? null,
    lastSuccessAt: slice.last_success_at ?? null,
    actionsFetchedAt: slice.actions_fetched_at ?? null,
    actionsDate: slice.actions_date ?? null,
    actionsError: slice.actions_error ?? null,
    todayComplete: slice.today_complete ?? null,
    guardShot: parseShotRef(slice.guard_shot),
    runState: parseRunState(slice.run_state),
    noRecord: slice.no_record === true,
    scoreConfirmed: scoreConfirmedOf(slice.score),
  };
}

// Store one phone's slice of the snapshot file under that phone's
// device key. Status and today statistics are judged and saved
// independently:
//   - a status older than the stored record never overwrites it, but
//     fresh actions data in the same slice still saves;
//   - a missing/unreadable status never blocks fresh actions data,
//     and never relabels stored statistics: actionsDate only moves
//     when new actions data (actionsDataOfSlice) actually arrives,
//     and older actions data never overwrites newer statistics.
// A slice with no usable status but with evidence/meta updates the
// stored row's meta only, so "程序已结束 / 读不到" still reaches the
// page without wiping the last real record.
async function saveDeviceSlice(
  ctx: Ctx,
  slice: DeviceSnapshot,
  fallbackKey: string,
): Promise<void> {
  const meta = metaOfSlice(slice, fallbackKey);
  // No record yet （暂无记录/未开始）: keep a placeholder row so the
  // phone appears on the board with a true today-0, refreshed only
  // when the day rolls. A phone that already has real records keeps
  // them — a later no_record must not erase known rounds; its record
  // simply ages and the staleness wording takes over. The
  // placeholder's sourceTs is the day's start, so the first real
  // status is always newer and saves immediately.
  if (meta.noRecord && slice.status == null) {
    const db0 = ctx.db<typeof schema>();
    const [prev0] = await db0
      .select()
      .from(schema.boardSnapshots)
      .where(deviceCondition(meta.key))
      .orderBy(desc(schema.boardSnapshots.id))
      .limit(1);
    if (prev0 && prev0.noRecord !== 1) return;
    const actionsDate =
      slice.actions_date ?? dayToActionsDate(shanghaiDayOf(new Date()));
    if (prev0 && prev0.actionsDate === actionsDate) return;
    const day = actionsDateToDay(actionsDate);
    await saveSnapshotRows(
      ctx,
      { ts: day ? `${day}T00:00:00+08:00` : (slice.fetched_at ?? new Date().toISOString()), queue: [] },
      [],
      0,
      slice.fetched_at ?? null,
      null,
      {
        ...meta,
        actionsDate,
        actionsError: null,
        todayComplete: true,
        errorCategory: "no_record",
        guardShot: null,
        runState: null,
      },
      false,
    );
    return;
  }
  const parsedStatus =
    slice.status == null ? null : statusInput.safeParse(slice.status);
  const status = parsedStatus?.success ? parsedStatus.data : null;
  if (slice.status != null && !status && !meta.errorCategory) {
    meta.errorCategory = "记录读不懂";
  }
  const db = ctx.db<typeof schema>();
  const [prev] = await db
    .select()
    .from(schema.boardSnapshots)
    .where(deviceCondition(meta.key))
    .orderBy(desc(schema.boardSnapshots.id))
    .limit(1);

  const incomingTs = status?.ts ?? slice.source_ts ?? null;
  const incomingMs = incomingTs ? new Date(incomingTs).getTime() : NaN;
  const prevMs = prev ? new Date(prev.sourceTs).getTime() : NaN;
  const statusStale =
    prev != null &&
    Number.isFinite(incomingMs) &&
    Number.isFinite(prevMs) &&
    incomingMs < prevMs;

  const actions = actionsDataOfSlice(slice, meta.key);
  const actionsFetchedMs = slice.actions_fetched_at
    ? new Date(slice.actions_fetched_at).getTime()
    : NaN;
  const prevActionsFetchedMs = prev?.actionsFetchedAt
    ? new Date(prev.actionsFetchedAt).getTime()
    : NaN;
  const actionsStale =
    prev != null &&
    actions != null &&
    ((prev.actionsDate != null && actions.date < prev.actionsDate) ||
      (actions.date === prev.actionsDate &&
        Number.isFinite(actionsFetchedMs) &&
        Number.isFinite(prevActionsFetchedMs) &&
        actionsFetchedMs < prevActionsFetchedMs));
  const effectiveActions = actionsStale ? null : actions;

  if (status && !statusStale) {
    if (effectiveActions) {
      await saveSnapshotRows(
        ctx,
        status,
        effectiveActions.rounds,
        effectiveActions.missed,
        slice.fetched_at ?? null,
        slice.error ?? null,
        { ...meta, actionsDate: effectiveActions.date },
        false,
        effectiveActions.preprocessed,
      );
    } else {
      // No new actions data in this slice: preserve the stored
      // statistics under their own date (saveSnapshotRows keeps the
      // previous actionsDate/read-time), however fresh the status is.
      await saveSnapshotRows(
        ctx,
        status,
        null,
        null,
        slice.fetched_at ?? null,
        slice.error ?? null,
        meta,
        true,
      );
    }
    return;
  }

  // No usable status (missing, unreadable, or older than stored):
  // save the actions part and the evidence meta independently.
  if (prev) {
    const set: Partial<typeof schema.boardSnapshots.$inferInsert> = {};
    if (!statusStale) {
      set.fetchedAt = slice.fetched_at ?? prev.fetchedAt;
      set.pollError = slice.error ?? prev.pollError;
      set.deviceAlive =
        meta.alive === null ? prev.deviceAlive : meta.alive ? 1 : 0;
      set.deviceStatusAgeSecs = meta.statusAgeSecs ?? prev.deviceStatusAgeSecs;
      set.runnerEnded =
        meta.runnerEnded === null
          ? prev.runnerEnded
          : meta.runnerEnded
            ? 1
            : 0;
      set.stoppedEvidence = meta.stoppedEvidence ?? prev.stoppedEvidence;
      set.errorCategory = meta.errorCategory ?? prev.errorCategory;
      set.lastSuccessAt = meta.lastSuccessAt ?? prev.lastSuccessAt;
      // The guard screenshot can become available while the status
      // record itself is missing/unreadable; keep it in step with the
      // collector's latest matching (null clears a stale picture).
      if (slice.guard_shot !== undefined) {
        set.guardShotJson = meta.guardShot
          ? JSON.stringify(meta.guardShot)
          : null;
      }
      if (slice.run_state !== undefined) {
        set.runStateJson = meta.runState
          ? JSON.stringify(meta.runState)
          : null;
      }
    }
    // Fresh raw actions data merges with the stored rounds, so
    // join-unconfirmed rounds only the status record knew about are
    // not dropped while the status itself is unreadable. An
    // authoritative preprocessed list instead replaces the stored
    // rounds outright — merging the pre-override stored rounds
    // underneath would resurrect rounds the overrides removed.
    let mergedActionRounds: TodayRoundInput[] = effectiveActions?.rounds ?? [];
    if (effectiveActions) {
      if (!effectiveActions.preprocessed) {
        const prevRoundRows = await db
          .select()
          .from(schema.todayRounds)
          .where(eq(schema.todayRounds.snapshotId, prev.id))
          .orderBy(asc(schema.todayRounds.drawAt));
        mergedActionRounds = dedupeTodayRounds(
          meta.key,
          [
            ...demoteStoredConfirmation(
              prevRoundRows.map((r) => ({
                room: r.room,
                prize: r.prize,
                draw_at: r.drawAt,
                result: r.result,
                confirmed: r.confirmed === 1,
                shot: r.shotId
                  ? { id: r.shotId, ts: r.shotTs, available: r.shotAvailable !== 0 }
                  : null,
                unconfirmed_shot: r.unconfirmedShotId
                  ? {
                      id: r.unconfirmedShotId,
                      ts: r.unconfirmedShotTs,
                      available: r.unconfirmedShotAvailable !== 0,
                    }
                  : null,
              })),
              effectiveActions.rounds,
              actionsDateToDay(effectiveActions.date),
            ),
            ...effectiveActions.rounds,
          ],
          actionsDateToDay(effectiveActions.date),
        );
      }
      set.joined = mergedActionRounds.length;
      set.missedCount = effectiveActions.preprocessed
        ? effectiveActions.missed
        : Math.max(
            effectiveActions.missed,
            prev.actionsDate === effectiveActions.date ? prev.missedCount : 0,
          );
      set.discovered = mergedActionRounds.length + set.missedCount;
      set.todaySource = "actions";
      set.actionsDate = effectiveActions.date;
      set.actionsFetchedAt =
        slice.actions_fetched_at ?? prev.actionsFetchedAt;
      set.actionsError = meta.actionsError;
      set.todayComplete =
        meta.todayComplete === null
          ? prev.todayComplete
          : meta.todayComplete
            ? 1
            : 0;
    } else if (!statusStale) {
      // No new actions data: rows, counts, actionsDate and read-time
      // stay exactly as stored (yesterday's statistics keep
      // yesterday's label); only the attempt outcome is recorded.
      set.actionsError = meta.actionsError;
      set.todayComplete =
        meta.todayComplete === null
          ? prev.todayComplete
          : meta.todayComplete
            ? 1
            : 0;
    }
    // score.confirmed rides with the today statistics: a slice whose
    // actions data is not stale carries the current data-layer
    // confirmed count even when its status was unusable.
    if (meta.scoreConfirmed !== null && !actionsStale) {
      set.scoreConfirmed = meta.scoreConfirmed;
    }
    if (Object.keys(set).length === 0) return;
    const statements: BatchItem<"sqlite">[] = [
      db
        .update(schema.boardSnapshots)
        .set(set)
        .where(eq(schema.boardSnapshots.id, prev.id)),
    ];
    if (effectiveActions) {
      statements.push(
        db
          .delete(schema.todayRounds)
          .where(eq(schema.todayRounds.snapshotId, prev.id)),
      );
      if (mergedActionRounds.length > 0) {
        statements.push(
          db.insert(schema.todayRounds).values(
            mergedActionRounds.map((r) => {
              const shot = parseShotRef(r.shot);
              const unconfirmedShot = parseShotRef(r.unconfirmed_shot);
              return {
                snapshotId: prev.id,
                room: r.room,
                prize: r.prize,
                drawAt: r.draw_at,
                result: r.result ?? null,
                confirmed: r.confirmed ? 1 : 0,
                shotId: shot?.id ?? null,
                shotTs: shot?.ts ?? null,
                shotAvailable: shot ? (shot.available ? 1 : 0) : null,
                unconfirmedShotId: unconfirmedShot?.id ?? null,
                unconfirmedShotTs: unconfirmedShot?.ts ?? null,
                unconfirmedShotAvailable: unconfirmedShot
                  ? unconfirmedShot.available
                    ? 1
                    : 0
                  : null,
              };
            }),
          ),
        );
      }
    }
    const [first, ...rest] = statements;
    if (first) {
      await db.batch([first, ...rest]);
    }
    return;
  }

  if (slice.source_ts || effectiveActions) {
    // Never read a full record for this phone, but the collector
    // knows its last record time and/or today's statistics: store
    // that much, marked incomplete, rather than pretending the phone
    // does not exist. Fresh actions save even with no status at all.
    const ts =
      slice.source_ts ??
      slice.actions_fetched_at ??
      slice.fetched_at ??
      new Date().toISOString();
    if (effectiveActions) {
      await saveSnapshotRows(
        ctx,
        { ts, queue: [] },
        effectiveActions.rounds,
        effectiveActions.missed,
        slice.fetched_at ?? null,
        slice.error ?? null,
        {
          ...meta,
          actionsDate: effectiveActions.date,
          todayComplete: meta.todayComplete ?? false,
        },
        false,
        effectiveActions.preprocessed,
      );
    } else {
      await saveSnapshotRows(
        ctx,
        { ts, queue: [] },
        null,
        null,
        slice.fetched_at ?? null,
        slice.error ?? null,
        { ...meta, todayComplete: meta.todayComplete ?? false },
        true,
      );
    }
  }
}

// How a load may treat the database. Off-golden the poller takes
// any wal advance as a manual-refresh signal, so who may write is
// the gate itself:
//   save             — golden period, or the manual refresh's final
//                      load: store a newer snapshot as usual.
//   readOnly         — scheduled refreshBoard off-golden: never
//                      write, return the stored board as-is, even
//                      when the snapshot file is newer (that newer
//                      file reaches the board on the next manual
//                      tap or golden period, not via the schedule).
//   saveOnlyWhenEmpty — getBoard off-golden: a page/widget read must
//                      not trigger a fetch, so it writes only when
//                      the database holds nothing yet and the board
//                      would otherwise be blank.
type BoardWritePolicy = "save" | "readOnly" | "saveOnlyWhenEmpty";

// One local read of the poller's snapshot file, stored per the
// write policy, then returned as the board. When the file cannot
// be read or does not parse, the last stored snapshots are returned
// with fromCache=true and the stored collection state still
// describes the last known read. A readable file whose version is
// older than — or already equal to — the stored one writes nothing
// and returns the stored version. Device rows save before the
// collection commit marker, so a failure mid-save never claims a
// fresh collection over stale devices; the next load re-saves the
// same version idempotently. The whole read-modify-write runs under
// withBoardLock, so concurrent refreshes are ordered and a reader
// never sees a half-saved version.
async function loadBoardLocked(
  ctx: Ctx,
  policy: BoardWritePolicy,
): Promise<BoardResponse> {
  const snap = await readFileSnapshot(ctx);
  if (!snap) return boardFromDb(ctx, true);
  if (policy === "readOnly") return boardFromDb(ctx, false);
  if (await snapshotVersionIsOlder(ctx, snap)) {
    return boardFromDb(ctx, false);
  }
  if (await snapshotAlreadyStored(ctx, snap)) {
    return boardFromDb(ctx, false);
  }
  if (policy === "saveOnlyWhenEmpty" && (await hasStoredBoard(ctx))) {
    return boardFromDb(ctx, false);
  }
  if (snap.devices && Object.keys(snap.devices).length > 0) {
    // Per-phone data: store each phone's slice under its own key. The
    // top-level fields mirror the Huawei slice, so the devices map is
    // authoritative when present.
    for (const [key, slice] of Object.entries(snap.devices)) {
      await saveDeviceSlice(ctx, slice, key);
    }
  } else if (snap.status) {
    // Older snapshot file without the devices map: the top level is
    // the Huawei line. An older status never overwrites a newer
    // stored record.
    const parsed = statusInput.safeParse(snap.status);
    if (parsed.success) {
      const db = ctx.db<typeof schema>();
      const [prev] = await db
        .select()
        .from(schema.boardSnapshots)
        .where(deviceCondition("huawei"))
        .orderBy(desc(schema.boardSnapshots.id))
        .limit(1);
      const incomingMs = new Date(parsed.data.ts).getTime();
      const prevMs = prev ? new Date(prev.sourceTs).getTime() : NaN;
      const statusStale =
        prev != null &&
        Number.isFinite(incomingMs) &&
        Number.isFinite(prevMs) &&
        incomingMs < prevMs;
      if (!statusStale) {
        await saveSnapshotRows(
          ctx,
          parsed.data,
          snap.today_rounds.map((r) => ({
            room: r.room,
            prize: r.prize,
            draw_at: r.draw_at,
            result: r.result ?? null,
            confirmed: r.confirmed === true,
            shot: r.shot ?? null,
            unconfirmed_shot: r.unconfirmed_shot ?? null,
          })),
          snap.today_missed,
          snap.fetched_at ?? null,
          snap.error ?? null,
          { ...HUAWEI_META, guardShot: parseShotRef(snap.guard_shot) },
        );
      }
    }
  }
  await saveCollection(ctx, snap);
  return boardFromDb(ctx, false);
}

function loadBoard(
  ctx: Ctx,
  policy: BoardWritePolicy,
): Promise<BoardResponse> {
  return withBoardLock(() => loadBoardLocked(ctx, policy));
}

// The manual-refresh signal the poller can actually see off-golden:
// one database write. Production testing (2026-12-19) showed the
// privileged trigger-file write does not land on the host in the
// invoke path, while a DB write advances app.db-wal there — so the
// poller watches the wal and fetches once when it advances. The
// write itself is a marker only: board_collection.savedAt moves to
// now (strictly increasing, so the row really changes); snapshotAt
// and every displayed field stay untouched, and saveCollection
// overwrites savedAt again when the fetched snapshot is stored.
// The trigger files are still written as a second signal for runs
// where that path does land.
async function writeManualRefreshMarker(ctx: Ctx): Promise<void> {
  const db = ctx.db<typeof schema>();
  const [prev] = await db
    .select({ savedAt: schema.boardCollection.savedAt })
    .from(schema.boardCollection)
    .where(eq(schema.boardCollection.id, 1))
    .limit(1);
  const prevMs = prev?.savedAt ? prev.savedAt.getTime() : 0;
  const markerAt = new Date(Math.max(Date.now(), prevMs + 1));
  if (prev) {
    await db
      .update(schema.boardCollection)
      .set({ savedAt: markerAt })
      .where(eq(schema.boardCollection.id, 1));
  } else {
    await db
      .insert(schema.boardCollection)
      .values({ id: 1, savedAt: markerAt });
  }
}

// Manual refresh: signal the poller for one fetch (database marker
// first — that is the signal that lands — then the trigger file),
// then wait for the snapshot file's snapshot_at to advance past
// the version that was current when the button was tapped. The
// poller checks its signals every ~5s off-golden and a fetch takes
// a few seconds, so the advance normally lands well inside the
// wait; on timeout (poller down, Windows unreachable — the poller
// still writes a failure snapshot then, which also advances
// snapshot_at) the existing data is returned as-is, never an
// error. The wait runs outside withBoardLock so the 2-minute
// schedule and page reads are not blocked behind it; only the
// marker write and the final loadBoard take the lock.
const MANUAL_REFRESH_WAIT_MS = 25_000;
const MANUAL_REFRESH_POLL_MS = 1_000;

function snapshotStampMs(snap: FileSnapshot | null): number | null {
  const stamp = snap?.snapshot_at ?? snap?.fetched_at ?? null;
  if (!stamp) return null;
  const ms = new Date(stamp).getTime();
  return Number.isFinite(ms) ? ms : null;
}

async function manualRefreshBoard(ctx: Ctx): Promise<BoardResponse> {
  const baselineMs = snapshotStampMs(await readFileSnapshot(ctx));
  try {
    await withBoardLock(() => writeManualRefreshMarker(ctx));
  } catch {
    // A failed marker write is not an error for the reader: the
    // trigger file below may still land, or another manual refresh
    // may be in flight. The wait still runs either way.
  }
  try {
    await ctx.executePrivileged(privileged.requestBoardRefresh, {});
  } catch {
    // A failed trigger write is not an error for the reader: the
    // wait below still runs (the write may have landed anyway, or
    // another manual refresh may be in flight), and on timeout the
    // existing data is returned with its data time showing.
  }
  const deadline = Date.now() + MANUAL_REFRESH_WAIT_MS;
  while (Date.now() < deadline) {
    await new Promise((resolve) =>
      setTimeout(resolve, MANUAL_REFRESH_POLL_MS),
    );
    const stampMs = snapshotStampMs(await readFileSnapshot(ctx));
    if (stampMs != null && (baselineMs == null || stampMs > baselineMs)) {
      break;
    }
  }
  // The manual load always saves: the snapshot this tap fetched
  // must reach the board even though it is off-golden.
  return loadBoard(ctx, "save");
}

// Backward compatibility for already-open pages (2026-12-18: pages
// open during a redeploy sat on old data). The page's requests are
// getBoard({}) / refreshBoard({}) / getShot({shotId, size}) in every
// shipped version, so: request schemas are looseObjects (unknown
// fields from another version are ignored, never rejected), and
// response fields are only ever added — never renamed or removed —
// so an older page retrying against a newer server still gets data
// it can render. The one failure this cannot fix server-side is the
// redeploy window itself, where the old build's route is gone and
// the client latches "space unavailable" before any request reaches
// here; the page handles that by reloading itself (boardRefresh.ts).
export const Actions = {
  getBoard: defineAction({
    description:
      "读取看板最新数据：直接读本地轮询快照文件（黄金时段每约 25 秒从 Windows 福袋记录更新一次，非黄金时段只在手动刷新时更新，普通读取不写库、不触发采集拉取），返回华为、小米、iPhone 三台手机各自正在守房的已参加轮次（guard）、已发现还没参加的队列轮次（每轮带奖品、几点开奖、sharedFrom 标明是哪台发现的、claimBy 标明哪台认领了去参加，没记录认领时为 null）、今天参加过的轮次和结果、各自的记录更新时间与是否还在更新（队列与今日轮次含全部奖品，页面可切换只看 iPhone 奖品或全部奖品；顶层字段是华为那台，devices 里是三台全量（旧快照只有两台时 iPhone 按暂无记录/未开始返回：noRecord=true、hasData=false、今日参加 0 台次，不是停更也不是读取失败，记录出现后自动有数据））；快照读不到时返回上次存下的数据并标明；summaryText 是纯文字版三台状态（停更证据、今日数与读取时间；记录写明通道断恢复/强制停止抖音重开时写恢复连接中、不写抽奖中，记录新鲜且今日数完整但超过 1 小时没参加到新轮次时带断档提示并写最后一轮开奖时间），todayJoined 是今日台次（快照含 preprocessed_at+merged_rounds+score 时以 Windows 预处理为准：merged_rounds 已合并今日记录与状态记录、贴好截图、带清洗后的房间/奖品名，且待查定性覆盖已应用——定性为没参加成功的轮次已剔除、通知确认的结果已写入，今日战绩与今日记录整份用 merged_rounds+score，不再用原始记录重算、也不把已存旧轮次垫回去；无预处理时才回退原始记录旧合并；含状态不明轮次；三台同轮算 3 台次，不报推算发现数/轮次总数），todayPending 是结果待查数，todayUnconfirmed 是参加未确认（状态不明）数，每台 todayRecord 是今日战绩（始终全部奖品：总台次/已确认/状态不明/中奖/未中/待查，以及按规范化奖品内容拆分的每行台次与中奖/未中/待查或状态不明数，已确认是该台 score.confirmed（全部确认参加，含奖品没读清的确认轮；不用 historyCalendar 今日条目代替，日历只算奖品读清的、今日数可小于已确认；也不按任一参加证据推算），状态不明=参加台次−已确认，分奖品行中奖+未中+结果待查=该行台次），actionsDate 不是今天时今日数已清零并须标旧统计日期。每台 guardShot 是当前守房轮次的参加成功截图引用（{id, ts, available}，华为/小米/iPhone 三台同口径，iPhone 参加成功截图同样返回看板），今日每轮 shot 同理；截图按同台（id 前缀=设备）+截图时间在开奖前 300 秒至开奖后 30 秒窗内+一张图只归一轮校验，不拿别台别轮的图冒充；核验未确认/状态不明轮次 shot/guardShot 一律 null、右侧继续状态不明，该轮截到并已返回的未确认图只以 hasUnconfirmedShot=true 标记、不返回图片 id、页面不显示（未确认不放图，图位写暂无成功截图），已确认但成功图匹配不上且也没有未确认图时 shot 为 null 且 hasUnconfirmedShot=false（页面显示暂无截图）；available=false 表示截图已匹配、图片还在后台读取中；图片本身用 getShot 按 id 读取，截图不改变参加/确认口径。prizeSituation 是福袋情况：本个黄金时段巡房发现的奖品变化（数据层已只留当前时段，periodLabel 是时段如 08:00–15:00，每条带发现时间、直播间、旧奖品→新奖品（旧奖品为 null 时只写新奖品，如电瓶车）、哪台发现的，skipUntil 非空表示这间本时段跳过巡房）；available=false 或字段缺失时 items 为空且须说福袋情况暂时读不到，不能说成本时段无变化，available=true 且 items 为空才是本时段还没发现奖品变化。validRooms 是现在能抽的直播间：最近 windowMinutes 分钟（现行 30 分钟）巡房确认、奖品在抽的范围的直播间（数据层已双台去重、本时段跳过的房间已排除、按下一轮开奖排序，每间带直播间名、奖品、最后看到时间、哪台看到的 deviceLabels、下一轮开奖时间 nextDrawAt，nextDrawAt 为 null 表示没有已知下一轮、不推算）；available=false 或字段缺失时 items 为空且须说现在能抽的直播间暂时读不到，不能说成最近半小时还没确认到，available=true 且 items 为空才是最近半小时还没确认到能抽的直播间。historyCalendar 是历史战绩日历：按日期汇总的确认参加成功且奖品读清的次数（按次数与按奖品同口径，状态不明与奖品没读清的确认轮都不进日历，所以日历今日数可小于今日战绩已确认，差的是奖品没读清的确认轮），days 只含 2026-12-13 起有原始记录的日期，每条带 date、confirmed 总数、devices 分设备次数（华为/小米，某台那天没记录就不出现，不代表记录为 0）、prizes 当日奖品构成（数据层已归一的短名 i17/i17pro/i18/iduo/华为/红米/小米/iPad/MacBook/平板等+数量，按数量降序，照样显示、无「奖品没读清」标签）；days 里没有的日期就是无数据（未来日期同样无数据），不能填数或推算；today 是数据层的今天（YYYY-MM-DD），日历高亮这一天；available=false 或字段缺失时 days 为空且须说历史战绩暂时读不到，不能说成没有历史记录。goldenPeriod 表示现在是否黄金时段（08:00–15:00、20:00–01:30）：非黄金时段采集不自动拉 Windows 记录，数据停在最后一次读到的时间、summaryText 明说非黄金时段不自动刷新，这是用户定的手动刷新口径、不是停更故障；要读最新记录用 refreshBoard 带 manual:true。",
    request: z.looseObject({}),
    response: boardResponse,
    privileged: [privileged.readBoardSnapshot],
    async handler(ctx): Promise<BoardResponse> {
      // Off-golden a plain read must not write the database: the
      // poller takes a wal advance as a manual-refresh signal, so
      // opening the page or the widget would itself trigger the
      // fetch the user said only a manual tap may trigger. The one
      // exception is an empty database, where not saving would
      // leave the board blank.
      return loadBoard(
        ctx,
        isGoldenPeriod(Date.now()) ? "save" : "saveOnlyWhenEmpty",
      );
    },
  }),

  getShot: defineAction({
    description:
      "读取一张截图：参数是 getBoard 返回的成功截图 shot.id（守房轮次的 guardShot 或今日某轮的成功截图 shot；核验未确认截图不返回 id、也拒绝读取）和 size（thumb 小图 / large 大图），返回可直接用作 img src 的 JPEG data URI；图片还在后台读取中或文件不存在时返回 ready=false，不抛错。只按严格校验过的截图 id 读采集程序的截图缓存目录，不接受任意路径。",
    request: z.looseObject({
      shotId: z.string().regex(shotIdPattern),
      size: z.enum(["thumb", "large"]),
    }),
    response: z.object({
      ready: z.boolean(),
      dataUri: z.string().nullable(),
    }),
    privileged: [privileged.readBoardShot],
    async handler(ctx, args) {
      // 未确认不放图 also at the API: an id that is only some round's
      // 核验未确认 screenshot (and no round's success shot) is refused,
      // even if a caller learned it some other way.
      try {
        const db = ctx.db<typeof schema>();
        const unconfirmed = await db
          .select({ id: schema.todayRounds.id })
          .from(schema.todayRounds)
          .where(eq(schema.todayRounds.unconfirmedShotId, args.shotId))
          .limit(1);
        if (unconfirmed.length > 0) {
          const success = await db
            .select({ id: schema.todayRounds.id })
            .from(schema.todayRounds)
            .where(eq(schema.todayRounds.shotId, args.shotId))
            .limit(1);
          if (success.length === 0) {
            return { ready: false, dataUri: null };
          }
        }
      } catch {
        // A failed check must not break success screenshots.
      }
      try {
        const res = await ctx.executePrivileged(privileged.readBoardShot, {
          shotId: args.shotId,
          size: args.size,
        });
        if (res.contentBase64) {
          return {
            ready: true,
            dataUri: `data:image/jpeg;base64,${res.contentBase64}`,
          };
        }
      } catch {
        // Fall through to not-ready: a missing picture must never
        // break the board.
      }
      return { ready: false, dataUri: null };
    },
  }),

  refreshBoard: defineAction({
    description:
      "重新读取看板数据并返回最新看板。黄金时段（08:00–15:00、20:00–01:30）采集每约 25 秒自动从 Windows 拉一次记录；非黄金时段不自动拉，数据停在最后一次读到的时间（返回的 goldenPeriod=false，summaryText 会明说非黄金时段不自动刷新，这不是故障）。带 manual:true 表示用户手动点了「重新获取」：会先写一笔标记请采集立刻拉一次 Windows 记录，等新快照落盘（最多约 25 秒，超时就返回现有数据不报错）再返回。不带 manual 或 manual:false（每 2 分钟的定时调用、旧页面）只在本地重读现有快照文件，非黄金时段只读返回、绝不写库触发采集拉取。返回字段与 getBoard 相同。",
    // looseObject: old pages send {} (treated as the scheduled
    // re-read, never a manual trigger) and must keep working.
    request: z.looseObject({ manual: z.boolean().optional() }),
    response: boardResponse,
    privileged: [privileged.readBoardSnapshot, privileged.requestBoardRefresh],
    async handler(ctx, args): Promise<BoardResponse> {
      const manual = args.manual === true;
      const golden = isGoldenPeriod(Date.now());
      // Scheduled call off-golden: read-only, never a database
      // write — a write would advance the wal and the poller would
      // take the 2-minute schedule itself as a manual signal.
      const board = manual
        ? await manualRefreshBoard(ctx)
        : await loadBoard(ctx, golden ? "save" : "readOnly");
      // Nothing changed on a scheduled off-golden call; don't poke
      // open pages into re-reading either.
      if (manual || golden) ctx.invalidateQueries();
      return board;
    },
  }),

  saveSnapshot: defineAction({
    description:
      "回存一份福袋记录快照（旧的后台刷新方式遗留，现已无人调用）：全部奖品轮次去重后存入看板。",
    request: snapshotInput,
    response: z.object({ ok: z.literal(true) }),
    async handler(ctx, args) {
      await withBoardLock(async () => {
        // An older snapshot never rolls the board back.
        const db = ctx.db<typeof schema>();
        const [prev] = await db
          .select()
          .from(schema.boardSnapshots)
          .where(deviceCondition("huawei"))
          .orderBy(desc(schema.boardSnapshots.id))
          .limit(1);
        const incomingMs = new Date(args.ts).getTime();
        const prevMs = prev ? new Date(prev.sourceTs).getTime() : NaN;
        if (
          prev != null &&
          Number.isFinite(incomingMs) &&
          Number.isFinite(prevMs) &&
          incomingMs < prevMs
        ) {
          return;
        }
        await saveSnapshotRows(
          ctx,
          args,
          args.actions_rounds ?? null,
          args.actions_missed ?? null,
          null,
          null,
          HUAWEI_META,
        );
      });
      ctx.invalidateQueries();
      return { ok: true as const };
    },
  }),
} satisfies ActionsModule;
