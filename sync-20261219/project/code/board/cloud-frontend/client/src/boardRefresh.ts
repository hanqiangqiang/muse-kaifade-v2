// Board refresh scheduling: golden-period cadence, failure backoff,
// and the stale-page recovery rule. Pure functions so the
// failure/recovery sequence can be simulated without a browser.
//
// Golden periods (2026-12-19 user: 黄金时段结束之后不用刷新看板了，
// 手动点才刷新）: 08:00–15:00 and 20:00–01:30 Asia/Shanghai the
// collector fetches Windows records about every 25s and the page
// re-reads every 15s. Outside them the collector does not fetch at
// all unless the page's manual 「重新获取」 asks for one fetch, so
// the page stops its automatic re-reads too — re-reading a frozen
// snapshot every 15s would only dress old data as live — and wakes
// itself when the next golden period starts. First load and
// failure recovery still fetch in any period: showing nothing, or
// never recovering a failed page, is not what 手动才刷新 means.
//
// Why this exists (2026-12-18, twice in one evening): while the board
// was being redeployed, an already-open page's data request failed
// once and the page then sat on old data for 10+ minutes even though
// collection and drawing never stopped. The action client latches a
// "space unavailable" 404 (the old build's route is gone mid-deploy)
// and every later call in that page throws immediately without
// reaching the network, so plain interval refetching can never
// recover that page — only loading the new bundle can. Hence two
// layers here:
//   1. Transient failures (network drop, 5xx, timeout): retry with
//      5/10/20/30s backoff, capped at 30s, never give up.
//   2. Permanent-looking failures (400/401/403/404/409/422 — version
//      mismatch, expired session assertion, latched unavailable):
//      after 30s of continuous failure, reload the page once to pick
//      up the current bundle, at most once per 2 minutes so a truly
//      gone space cannot reload-loop.

export const NORMAL_REFRESH_MS = 15_000;

// Minutes since Shanghai midnight at an instant. The board's clock
// is server-corrected before this is called, so a skewed phone clock
// cannot move the golden boundary.
const shanghaiTimeFmt = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Shanghai",
  hourCycle: "h23",
  hour: "2-digit",
  minute: "2-digit",
});
export function shanghaiMinutesOfDay(nowMs: number): number {
  const parts = shanghaiTimeFmt.formatToParts(new Date(nowMs));
  const hour = Number(parts.find((p) => p.type === "hour")?.value ?? "0");
  const minute = Number(parts.find((p) => p.type === "minute")?.value ?? "0");
  return (hour % 24) * 60 + minute;
}

// 08:00–15:00 and 20:00–01:30 (the evening period runs past
// midnight). Same boundaries as the collector's is_golden.
export function isGoldenPeriod(nowMs: number): boolean {
  const mins = shanghaiMinutesOfDay(nowMs);
  return (mins >= 8 * 60 && mins < 15 * 60) || mins >= 20 * 60 || mins < 90;
}

// How long until the next golden period starts (0 while inside
// one), so an open page can sleep through the off period and resume
// automatic refresh on its own at 08:00 / 20:00. Shanghai's offset
// is a whole number of hours, so the seconds within the minute are
// the epoch's own.
export function msUntilGoldenStart(nowMs: number): number {
  if (isGoldenPeriod(nowMs)) return 0;
  const mins = shanghaiMinutesOfDay(nowMs);
  const target = mins < 8 * 60 ? 8 * 60 : 20 * 60;
  const secWithinMinute = Math.floor(nowMs / 1000) % 60;
  return ((target - mins) * 60 - secWithinMinute) * 1000 - (nowMs % 1000);
}

// Delay before retry N (1-based failure count): 5s, 10s, 20s, then
// 30s forever.
export const RETRY_BACKOFF_MS = [5_000, 10_000, 20_000, 30_000] as const;

export function retryDelayMs(failureCount: number): number {
  const idx = Math.min(
    Math.max(failureCount - 1, 0),
    RETRY_BACKOFF_MS.length - 1,
  );
  return RETRY_BACKOFF_MS[idx] ?? 30_000;
}

// HTTP statuses that retrying the same request from the same page
// cannot fix: the page bundle or its session is stale relative to
// the server (redeploy 404 latch, schema 400, auth 401/403, conflict
// 409, unprocessable 422). Reloading fetches the current bundle and a
// fresh session; if the space is genuinely gone the reload cooldown
// below keeps this from looping.
export const PERMANENT_FAILURE_STATUSES = new Set([
  400, 401, 403, 404, 409, 422,
]);

export function errorStatus(error: unknown): number | null {
  if (error != null && typeof error === "object" && "status" in error) {
    const status = (error as { status: unknown }).status;
    if (typeof status === "number" && Number.isFinite(status)) return status;
  }
  return null;
}

// Continuous permanent failure for this long before reloading: long
// enough for a redeploy to finish, short enough that the page does
// not sit on old data for minutes.
export const RELOAD_AFTER_PERMANENT_FAILURE_MS = 30_000;
// Minimum gap between automatic reloads (persisted in sessionStorage
// across the reload itself).
export const RELOAD_COOLDOWN_MS = 120_000;
export const RELOAD_STORAGE_KEY = "board-auto-reload-at";

export function shouldAutoReload(args: {
  status: number | null;
  firstFailureAtMs: number | null;
  nowMs: number;
  lastReloadAtMs: number | null;
  visible: boolean;
}): boolean {
  if (!args.visible) return false;
  if (args.status == null || !PERMANENT_FAILURE_STATUSES.has(args.status)) {
    return false;
  }
  if (args.firstFailureAtMs == null) return false;
  if (args.nowMs - args.firstFailureAtMs < RELOAD_AFTER_PERMANENT_FAILURE_MS) {
    return false;
  }
  if (
    args.lastReloadAtMs != null &&
    args.nowMs - args.lastReloadAtMs < RELOAD_COOLDOWN_MS
  ) {
    return false;
  }
  return true;
}
