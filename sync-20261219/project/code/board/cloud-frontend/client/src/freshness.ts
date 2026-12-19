// Freshness and alert wording, pure and testable.
//
// The one rule everything here follows: a phone's record is stale only
// by its OWN timestamp (sourceTs) aged at render time. fetchedAt /
// snapshotAt say when the collector last read or wrote — they keep
// advancing while re-reading a stopped phone's last record, so they
// must never clear or mask staleness. Likewise 停更 is not evidence of
// 停抽 or 拔电： only runnerEnded === true (the record itself says the
// runner ended) may be stated, and even then 是否拔电没有证据.

export const STALE_MS = 3 * 60 * 1000;

export type FreshnessDevice = {
  label: string;
  hasData: boolean;
  // 暂无记录/未开始 (e.g. the iPhone before its first run): never
  // stale, never alerted — no record is not a stopped record.
  noRecord?: boolean;
  sourceTs: string | null;
  sourceHms: string | null;
  runnerEnded: boolean | null;
  // Today-statistics provenance, for the partial-failure alert class.
  actionsDate?: string | null;
  actionsFetchedAt?: string | null;
  actionsError?: string | null;
  todayComplete?: boolean | null;
};

// Shanghai calendar day key (YYYYMMDD) at an instant, for judging
// whether stored today statistics still belong to today on a
// long-open page that crossed midnight.
export function shanghaiDayKey(nowMs: number): string {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  })
    .format(new Date(nowMs))
    .replace(/-/g, "");
}

export type CollectionState = {
  source: string | null;
  snapshotAt: string | null;
  lastAttemptAt: string | null;
  lastSuccessAt: string | null;
  lastWindowsSuccessAt: string | null;
  consecutiveFailures: number;
  fetchDurationMs: number | null;
  partial: boolean;
  errorCategory: string | null;
};

export type DeviceFreshness = {
  // Current age of the record itself, computed at render time.
  sourceAgeMs: number | null;
  // Record timestamp missing/illegal, or implausibly in the future
  // (clock disagreement): freshness is unknown, never "fresh".
  timeUnknown: boolean;
  stale: boolean;
  ended: boolean;
  alert: boolean;
  // Safe to present as current: fresh record and runner not ended.
  current: boolean;
};

export function deviceFreshness(
  d: FreshnessDevice,
  nowMs: number,
): DeviceFreshness {
  const sourceMs = d.sourceTs ? new Date(d.sourceTs).getTime() : null;
  const sourceAgeMs =
    sourceMs != null && Number.isFinite(sourceMs) ? nowMs - sourceMs : null;
  // Missing/illegal timestamp, or a record dated more than 3 minutes
  // in the future (clock disagreement), means freshness cannot be
  // proven: unknown and alerted, never presented as fresh, and a
  // negative age is never dressed up as "不到 10 秒".
  const timeUnknown =
    d.hasData && (sourceAgeMs == null || sourceAgeMs < -STALE_MS);
  const stale =
    d.hasData && (timeUnknown || (sourceAgeMs != null && sourceAgeMs > STALE_MS));
  const ended = d.runnerEnded === true && !d.noRecord;
  if (d.noRecord) {
    return {
      sourceAgeMs: null,
      timeUnknown: false,
      stale: false,
      ended: false,
      alert: false,
      current: false,
    };
  }
  return {
    sourceAgeMs,
    timeUnknown,
    stale,
    ended,
    alert: d.hasData && (stale || ended),
    current: d.hasData && !stale && !ended,
  };
}

// How long ago, as a plain duration: "不到 10 秒" / "45 秒" / "3 分钟" /
// "3 小时 2 分钟".
export function ageText(ageMs: number): string {
  const sec = Math.max(0, Math.floor(ageMs / 1000));
  if (sec < 10) return "不到 10 秒";
  if (sec < 60) return `${sec} 秒`;
  const min = Math.floor(sec / 60);
  if (min < 60) return `${min} 分钟`;
  const h = Math.floor(min / 60);
  return `${h} 小时 ${min % 60} 分钟`;
}

// HH:MM:SS out of an ISO string (already Shanghai time).
export function hmsOfIso(iso: string | null): string | null {
  if (!iso || iso.length < 19) return null;
  return iso.slice(11, 19);
}

// One phone's alert sentence, or null when its record is current.
// Each phone gets its own sentence — one fresh phone never covers for
// the other's old record.
export function deviceAlertLine(
  d: FreshnessDevice,
  nowMs: number,
): string | null {
  const f = deviceFreshness(d, nowMs);
  if (!f.alert) return null;
  const stoppedAt = d.sourceHms;
  if (f.timeUnknown) {
    return (
      `${d.label}记录时间${stoppedAt ? `（${stoppedAt}）` : ""}读不清或与现在对不上，新鲜程度未知，不能当实时` +
      `；${f.ended ? "状态写明抽奖程序已结束，是否拔电没有证据" : "原因未知，不能断定停抽或拔电"}。下面${d.label}那块是最后读到的数据。`
    );
  }
  if (f.stale) {
    const head =
      `${d.label}记录停在 ${stoppedAt ?? "未知时间"}` +
      (f.sourceAgeMs != null ? `，已 ${ageText(f.sourceAgeMs)}没更新` : "");
    const why = f.ended
      ? "状态写明抽奖程序已结束，是否拔电没有证据"
      : "原因未知，不能断定停抽或拔电";
    return `${head}；${why}。下面${d.label}那块是最后读到的旧数据。`;
  }
  // Fresh record that itself says the runner ended.
  return (
    `${d.label}状态写明抽奖程序已结束` +
    (stoppedAt ? `（记录时间 ${stoppedAt}）` : "") +
    "；是否拔电没有证据。"
  );
}

// Today-statistics partial-failure lines, the third alert class:
// one phone's today log unread/incomplete while its status record may
// be perfectly fresh. This is never a Windows outage and never the
// other phone's problem. Another day's statistics are handled by the
// stale-day wording in the today section, not here.
export function todayAlertLines(
  devices: FreshnessDevice[],
  nowMs: number,
): string[] {
  const todayKey = shanghaiDayKey(nowMs);
  const lines: string[] = [];
  for (const d of devices) {
    if (!d.hasData || d.noRecord) continue;
    if (d.actionsDate && d.actionsDate !== todayKey) continue;
    if (d.todayComplete === false || d.actionsError) {
      const readAt = hmsOfIso(d.actionsFetchedAt ?? null);
      lines.push(
        `${d.label}今日记录这次没读全，今日数不完整` +
          (readAt ? `，是 ${readAt} 读到的` : "") +
          "；状态记录不受影响。",
      );
    }
  }
  return lines;
}

// Collection-chain alert lines, kept separate from per-device lines
// and from today-statistics partial failures: only a genuine
// collection failure （读不到 Windows / 采集停了 / 快照读不到） may be
// worded as such, and it says nothing about whether drawing
// continues. Partial categories (actions_partial / status_partial,
// already translated to plain words by the server) are their own
// class and must never be dressed up as a Windows outage; one
// phone's stale record likewise never becomes a collection line.
export function collectionAlertLines(
  collection: CollectionState | null,
  fromCache: boolean,
  nowMs: number,
): string[] {
  const lines: string[] = [];
  if (fromCache) {
    lines.push(
      "看板快照文件这次读不到，下面是上次存下的数据，抽奖是否继续未知。",
    );
  }
  if (!collection) return lines;
  const snapshotMs = collection.snapshotAt
    ? new Date(collection.snapshotAt).getTime()
    : null;
  const snapshotAgeMs =
    snapshotMs != null && Number.isFinite(snapshotMs)
      ? nowMs - snapshotMs
      : null;
  const failures = collection.consecutiveFailures;
  const lastWindows = hmsOfIso(
    collection.lastWindowsSuccessAt ?? collection.lastSuccessAt,
  );
  const category = collection.errorCategory;
  const isActionsPartial =
    category === "actions_partial" || category === "今日记录没读全";
  const isStatusPartial =
    category === "status_partial" || category === "有一台状态没读到";
  const isGenericPartial =
    collection.partial || category === "只读到部分记录";

  if (snapshotAgeMs != null && snapshotAgeMs < -STALE_MS) {
    // Implausibly future snapshot time: freshness unknown, never a
    // negative age and never "fresh".
    lines.push(
      "采集快照时间与现在对不上，新鲜程度未知，下面数据不能当实时，抽奖是否继续未知。",
    );
    return lines;
  }
  if (snapshotAgeMs != null && snapshotAgeMs > STALE_MS) {
    // The collector itself has stopped writing (cloud restart, poller
    // down): even its failure counter is frozen, so this line — aged
    // live at render time — is the only honest signal.
    lines.push(
      `采集已 ${ageText(snapshotAgeMs)}没写入新快照` +
        (hmsOfIso(collection.snapshotAt)
          ? `（最后写入 ${hmsOfIso(collection.snapshotAt)}）`
          : "") +
        "，下面是旧数据，抽奖是否继续未知。",
    );
    return lines;
  }
  if (failures > 0) {
    if (collection.source === "cloud") {
      lines.push(
        "现在读不到 Windows 记录，下面是云端应急记录" +
          (lastWindows ? `，最后成功读 Windows 于 ${lastWindows}` : "") +
          `，连续失败 ${failures} 次，抽奖是否继续未知。`,
      );
    } else {
      lines.push(
        "读不到 Windows 记录" +
          (lastWindows ? `，最后成功读取于 ${lastWindows}` : "") +
          `，连续失败 ${failures} 次，下面是旧数据，抽奖是否继续未知。`,
      );
    }
    return lines;
  }
  if (isActionsPartial) {
    lines.push(
      "今日记录这次没读全，状态记录是新的；今日数不完整，见各台今日数说明。",
    );
  } else if (isStatusPartial) {
    lines.push("有一台的状态记录没读到，其他台不受影响；见各台记录说明。");
  } else if (category) {
    lines.push(
      "读不到 Windows 记录" +
        (lastWindows ? `，最后成功读取于 ${lastWindows}` : "") +
        `（${category}），下面是旧数据，抽奖是否继续未知。`,
    );
  } else if (collection.source === "cloud") {
    lines.push("现在显示的是云端应急记录，不是 Windows 记录。");
  } else if (collection.source === "none") {
    lines.push("现在没有可读的记录来源，下面是旧数据，抽奖是否继续未知。");
  } else if (isGenericPartial) {
    lines.push("这次只读到部分记录，下面有的数据可能不完整。");
  }
  return lines;
}
