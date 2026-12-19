import { useEffect, useRef, useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { SafeAreaTopScrim } from "@hatch/space-sdk/client";
import { api } from "./api";
import {
formatPrize,
inScope,
isStopped,
sameRound,
sharedDiscovered,
type Board,
type DeviceBoard,
type Scope,
type SharedRound,
} from "./sharedRounds";
import {
ageText,
deviceFreshness,
hmsOfIso,
shanghaiDayKey,
type CollectionState,
} from "./freshness";
import {
errorStatus,
isGoldenPeriod,
msUntilGoldenStart,
NORMAL_REFRESH_MS,
RELOAD_STORAGE_KEY,
retryDelayMs,
shouldAutoReload,
} from "./boardRefresh";


// Today's joined count under the current scope: all prizes uses the
// merged total; iPhone-only uses the iPhone subset of today's rounds.
// The total includes join-unconfirmed rounds （状态不明）, which are
// always named separately next to it. Counts are 台次： three phones
// joining the same round is 3 台次， and without dedupe proof the
// board reports no 轮次 total and no derived 发现数.
function joinedCount(d: DeviceBoard, scope: Scope): number {
  return scope === "all" ? d.todayJoined : d.todayJoinedIphone;
}
function unconfirmedCount(d: DeviceBoard, scope: Scope): number {
  return scope === "all" ? d.todayUnconfirmed : d.todayUnconfirmedIphone;
}

// Statistics belonging to another day are not today's (server already
// blanks the counts; the page says when the old statistics were read).
function isStaleDay(d: DeviceBoard, now: number): boolean {
  if (!d.actionsDate) return false;
  return d.actionsDate !== shanghaiDayKey(now);
}
function staleDayNote(d: DeviceBoard): string {
  const date = d.actionsDate
    ? `${d.actionsDate.slice(4, 6)}-${d.actionsDate.slice(6, 8)}`
    : "旧日期";
  return `${d.label}今日记录还没读到，今日数不完整（旧统计是 ${date} ${hmsOfIso(d.actionsFetchedAt) ?? ""} 读到的）`;
}

function pad(n: number): string {
  return String(n).padStart(2, "0");
}

// HH:MM:SS in Asia/Shanghai for an epoch-ms instant (the corrected
// last-successful-refresh time shown in the retry banner).
const shanghaiHmsFmt = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  hourCycle: "h23",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
});
function hmsOfMs(ms: number): string {
  return shanghaiHmsFmt.format(new Date(ms));
}

// Countdown text from milliseconds remaining: 1:02:03 / 02:03.
function countdownText(msLeft: number): string {
  const totalSec = Math.max(0, Math.floor(msLeft / 1000));
  const h = Math.floor(totalSec / 3600);
  const m = Math.floor((totalSec % 3600) / 60);
  const s = totalSec % 60;
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}

// Phone widths get a stacked, content-height layout instead of the
// desktop columns squeezed side by side; JS needs to know because
// list capacities differ, not just styling.
function useIsMobile(): boolean {
  const [mobile, setMobile] = useState(
    () =>
      typeof window !== "undefined" &&
      window.matchMedia("(max-width: 1023px)").matches,
  );
  useEffect(() => {
    const mq = window.matchMedia("(max-width: 1023px)");
    const update = () => setMobile(mq.matches);
    update();
    mq.addEventListener("change", update);
    return () => mq.removeEventListener("change", update);
  }, []);
  return mobile;
}

// The doing text after 「，」: ongoing actions (进房、守房等开奖) read
// naturally with 正在 in front; a finished state (抽奖程序已结束) is
// stated as-is.
// Internal action words from the runner records, said plainly.
const DOING_PLAIN: Record<string, string> = {
  通道断恢复: "恢复连接",
  查房发现: "查房找福袋",
  返房: "回直播间",
  轮次汇总: "记录开奖结果",
  点图标: "点福袋图标",
  进房: "进直播间",
  进房查福袋: "查房找福袋",
  参加成功截图: "参加成功",
  关弹窗: "关弹窗",
};

function doingPhrase(doing: string, past = false): string {
  const plain = DOING_PLAIN[doing] ?? doing;
  if (plain.includes("已结束")) return plain;
  // Last-record wording must not imply it is still happening now.
  return past ? `当时${plain}` : `正在${plain}`;
}

// Words the records put in the room field that are not a live room.
const NON_ROOM_WORDS = new Set([
  "通道",
  "汇总",
  "列表页",
  "列表房间",
  "直播列表",
  "主页推荐",
  "主页",
  "首页",
  "关注页",
  "推荐页",
]);

function displayRoom(room: string | null): string | null {
  return room && !NON_ROOM_WORDS.has(room.trim()) ? room : null;
}

// The main area shows one thing only: the round this phone has already
// joined and is staying in the room for (the guard round), when it is
// still ahead and inside the current prize scope. Discovered-but-not-
// joined queue rounds never headline here — they live in the shared
// panel on the right, clearly marked 还没参加.
function guardHero(d: DeviceBoard, now: number, scope: Scope) {
  // A stopped phone's recorded guard round is history, not a live wait.
  if (isStopped(d, now)) return null;
  return d.guard && d.guard.drawAtMs > now && inScope(d.guard.prize, scope) ? d.guard : null;
}

// A joined round outside the current prize scope (e.g. guarding a Redmi
// round while the page shows iPhone only), so the empty main area can
// say so instead of looking like nothing is joined at all.
function guardOutOfScope(d: DeviceBoard, now: number, scope: Scope) {
  if (isStopped(d, now)) return null;
  return d.guard && d.guard.drawAtMs > now && !inScope(d.guard.prize, scope) ? d.guard : null;
}

// --- Dashboard presentation ---------------------------------------------
// 信息层级（2026-12-18 用户批准版）：当前和未来在前，历史折叠。
// 手机单列：切换器 → 最近一轮大倒计时 → 三台各一行状态 →
// 接下来可参加至少四轮 → 今日战绩折叠 → 今日记录折叠。
// 电脑：三台各一行状态条（守房中展开大倒计时+截图，没参加不占
// 大面积），主区接下来可参加占主要宽度，右上今日战绩保留集群
// 分组（每台分开+按奖品拆），底部今日记录全宽双列，整页一屏。
// 告警只在顶部说一次。浅色体系，状态色固定：等开奖蓝、
// 待分配/发现琥珀、守房/中奖绿、停更红、未中灰。

const cardCls =
  "rounded-2xl border border-[var(--border)] bg-[var(--surface)] shadow-[0_1px_3px_rgba(16,24,40,0.05)]";

// Measure a container's height so lists can fit exactly the rows the
// available space allows instead of scrolling or overflowing.
function useMeasuredHeight(initial: number) {
  const ref = useRef<HTMLDivElement | null>(null);
  const [height, setHeight] = useState(initial);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setHeight(el.clientHeight));
    ro.observe(el);
    setHeight(el.clientHeight);
    return () => ro.disconnect();
  }, []);
  return { ref, height };
}

// Countdown digits turn amber inside 30s and red inside 10s; only the
// digit color changes, never a background block.
function urgencyColor(msLeft: number, base: string): string {
  if (msLeft <= 10_000) return "var(--bad)";
  if (msLeft <= 30_000) return "var(--amber)";
  return base;
}

function Countdown({
  msLeft,
  base,
  size,
  longSize,
  label,
}: {
  msLeft: number;
  base: string;
  size: string;
  longSize: string;
  label: string;
}) {
  const text = countdownText(msLeft);
  return (
    <p
      className={`${text.length > 5 ? longSize : size} whitespace-nowrap font-bold leading-none tracking-tight tabular-nums`}
      style={{ color: urgencyColor(msLeft, base) }}
      aria-label={label}
    >
      {text}
    </p>
  );
}

// One segmented control in the top row; the selected segment is a
// white pill on the light track (approved mockup style).
function Segmented<T extends string>({
  options,
  value,
  onChange,
  ariaLabel,
  className = "",
}: {
  options: { value: T; label: string }[];
  value: T;
  onChange: (v: T) => void;
  ariaLabel: string;
  className?: string;
}) {
  return (
    <div
      role="tablist"
      aria-label={ariaLabel}
      className={`flex rounded-full bg-[var(--track)] p-1 ${className}`}
    >
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          role="tab"
          aria-selected={value === o.value}
          onClick={() => onChange(o.value)}
          className={`h-8 min-h-8 flex-none whitespace-nowrap rounded-full px-1.5 text-[12px] lg:px-4 lg:text-[13px] ${
            value === o.value
              ? "bg-[var(--surface)] font-bold text-[var(--text)] shadow-[0_1px_3px_rgba(16,24,40,0.14)]"
              : "font-medium text-[var(--dim)]"
          }`}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

// --- Join success screenshots ------------------------------------------
// A success screenshot the collector matched to a confirmed round
// (guard round or a today
// round). The image is fetched once per shot id + size and cached in
// the query cache forever, so the board's 15-second refresh never
// re-pulls pictures; a new id (next round) or available flipping
// false -> true is what triggers a fetch. The large image is only
// read when the thumbnail is tapped.
type Shot = NonNullable<DeviceBoard["guardShot"]>;
type OpenShot = { shot: Shot; label: string };

function useShotImage(shot: Shot | null, size: "thumb" | "large") {
  return useQuery({
    queryKey: ["shot", shot?.id ?? "none", size],
    queryFn: () => api.getShot({ shotId: shot?.id ?? "", size }),
    enabled: shot != null && shot.available,
    staleTime: Infinity,
    gcTime: Infinity,
    retry: 1,
    // Matched but the file is not in the cache yet: retry on the
    // board's own refresh cadence until it lands, then stop.
    refetchInterval: (query) =>
      query.state.data && !query.state.data.ready ? 15_000 : false,
  });
}

// Vertical phone-screenshot thumbnail at its round's place. While the
// image is still being read (available=false, or the file not ready
// yet) a same-size placeholder says so — never another round's
// picture, never a broken-image icon.
function ShotThumb({
  shot,
  label,
  boxClass,
  placeholderText,
  onOpen,
}: {
  shot: Shot;
  label: string;
  boxClass: string;
  placeholderText: string;
  onOpen: (open: OpenShot) => void;
}) {
  const image = useShotImage(shot, "thumb");
  const dataUri = image.data?.ready ? image.data.dataUri : null;
  if (!dataUri) {
    return (
      <div
        className={`${boxClass} flex shrink-0 items-center justify-center rounded-md bg-[var(--gray-soft)] px-0.5 text-center text-[10px] leading-tight text-[var(--faint)]`}
        aria-label={`${label}截图读取中`}
      >
        {placeholderText}
      </div>
    );
  }
  return (
    <button
      type="button"
      onClick={() => onOpen({ shot, label })}
      aria-label={`查看${label}的成功截图大图`}
      className="shrink-0 rounded-md"
    >
      <img
        src={dataUri}
        alt={`${label}成功截图`}
        className={`${boxClass} rounded-md border border-[var(--border)] object-cover`}
      />
    </button>
  );
}

// Large view of a tapped screenshot; backdrop tap, the close button,
// or Escape dismisses it.
function ShotLightbox({
  open,
  onClose,
}: {
  open: OpenShot | null;
  onClose: () => void;
}) {
  const image = useShotImage(open?.shot ?? null, "large");
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);
  if (!open) return null;
  const dataUri = image.data?.ready ? image.data.dataUri : null;
  const shotHms = hmsOfIso(open.shot.ts);
  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={`${open.label}成功截图大图`}
      className="fixed inset-0 z-50 flex flex-col items-center justify-center gap-2 bg-black/85 p-4"
      onClick={onClose}
    >
      <button
        type="button"
        onClick={onClose}
        aria-label="关闭大图"
        className="absolute right-3 top-3 rounded-full bg-white/15 px-3 py-1 text-xs font-semibold text-white"
      >
        关闭
      </button>
      {dataUri ? (
        <img
          src={dataUri}
          alt={`${open.label}成功截图`}
          className="max-h-[82dvh] w-auto max-w-full rounded-lg object-contain"
          onClick={(e) => e.stopPropagation()}
        />
      ) : (
        <p className="text-sm text-white/80">大图读取中…</p>
      )}
      <p className="text-xs text-white/80">
        {open.label}
        {shotHms ? ` · 截图 ${shotHms}` : ""}
      </p>
    </div>
  );
}

const STALE_ALERT_MS = 3 * 60_000;

// Top-of-board prompt, said once at the top and nowhere below. Page
// offline / refresh overdue never masks a phone's own staleness: each
// problem gets its own short line in the one banner (断网 + 小米停更
// 59 分钟 both stated, red). Ages recompute from sourceTs every tick,
// so durations keep growing on a long-open page; only the record
// actually advancing clears its line. 停更超 3 分钟必带停在几点与
// 已多久没更新。
// Page-level refresh failure state, shown in the banner's first line:
// how old the on-screen data is and when the next automatic retry
// fires. Null when the last refresh succeeded.
export type RetryNotice = {
  failures: number;
  // Seconds until the next automatic retry; null while a retry is in
  // flight right now.
  nextInSec: number | null;
  inFlight: boolean;
  reloading: boolean;
  // When the on-screen data was read (HH:MM:SS), and its age.
  lastSuccessHms: string | null;
  ageMs: number | null;
};

function AlertBanner({
  devices,
  now,
  collection,
  fromCache,
  offline,
  refreshAgeMs,
  retry,
}: {
  devices: DeviceBoard[];
  now: number;
  collection: CollectionState | null;
  fromCache: boolean;
  offline: boolean;
  refreshAgeMs: number | null;
  retry: RetryNotice | null;
}) {
  const hm = (iso: string | null | undefined) =>
    hmsOfIso(iso ?? null)?.slice(0, 5) ?? null;
  const lines: string[] = [];
  let badCount = 0;
  let neutralCount = 0;
  const bad = (text: string) => {
    badCount += 1;
    lines.push(text);
  };
  const golden = isGoldenPeriod(now);

  // Refresh failure is stated with the old data's read time, how long
  // it has been since a successful refresh, and the automatic retry
  // countdown — old data is never dressed as live, and the user can
  // see the page is recovering on its own.
  const retryText = retry?.reloading
    ? "页面版本可能已更新，正在自动重新加载"
    : retry?.inFlight
      ? "正在自动重试…"
      : retry?.nextInSec != null
        ? `正在自动重试，${retry.nextInSec} 秒后再试`
        : "正在自动重试";
  const oldDataText =
    retry?.lastSuccessHms != null
      ? `显示的是 ${retry.lastSuccessHms} 读到的旧数据${
          retry.ageMs != null
            ? `，已 ${ageText(retry.ageMs)}没刷新成功`
            : ""
        }`
      : "显示的是旧数据";
  if (offline) {
    bad(
      retry && retry.failures > 0
        ? `页面断网，${oldDataText}，${retryText}`
        : "页面断网，显示的是最后读到的数据",
    );
  } else if (retry && retry.failures > 0) {
    bad(`页面刷新失败，${oldDataText}，${retryText}`);
  } else if (refreshAgeMs != null) {
    bad(`页面已 ${ageText(refreshAgeMs)}没刷新成功，显示的是旧数据`);
  }

  const snapshotAgeMs = collection?.snapshotAt
    ? now - new Date(collection.snapshotAt).getTime()
    : null;
  const category = collection?.errorCategory;
  const partialCategory =
    category === "今日记录没读全" ||
    category === "actions_partial" ||
    category === "有一台状态没读到" ||
    category === "status_partial" ||
    category === "只读到部分记录";
  const collectionHard =
    !offline &&
    refreshAgeMs == null &&
    !(retry && retry.failures > 0) &&
    (fromCache ||
      (collection != null &&
        (collection.consecutiveFailures > 0 ||
          collection.source === "none" ||
          (snapshotAgeMs != null && Math.abs(snapshotAgeMs) > STALE_ALERT_MS) ||
          (category != null && !partialCategory))));
  const alertDevices = devices.filter((d) => deviceFreshness(d, now).alert);
  const updating = devices.filter((d) => deviceFreshness(d, now).current);

  if (!golden) {
    // Off-golden the collector fetches only when the user taps
    // 「重新获取」, so a frozen snapshot / stale phone records are
    // the expected state, not a fault: one neutral line with the
    // data time instead of the red staleness wording. Page-level
    // offline / refresh-failure lines above still show — those are
    // about this page, not the schedule.
    const dataHms =
      hmsOfIso(collection?.snapshotAt ?? null) ??
      devices
        .map((d) => d.sourceHms)
        .filter((t): t is string => t != null)
        .sort()
        .at(-1) ??
      null;
    neutralCount += 1;
    lines.push(
      `非黄金时段，不自动刷新${dataHms ? ` · 数据时间 ${dataHms}` : ""} · 手动点「重新获取」刷新`,
    );
  } else if (collectionHard) {
    if (collection?.source === "cloud" && collection.consecutiveFailures > 0) {
      bad("读不到 Windows 记录，显示的是云端应急记录，抽奖是否继续未知");
    } else {
      const stoppedAt =
        hm(collection?.snapshotAt) ??
        hm(collection?.lastWindowsSuccessAt ?? collection?.lastSuccessAt) ??
        devices
          .map((d) => hm(d.sourceTs))
          .filter((t): t is string => t != null)
          .sort()
          .at(-1) ??
        null;
      bad(
        stoppedAt
          ? `数据停在 ${stoppedAt}${snapshotAgeMs != null && snapshotAgeMs > STALE_ALERT_MS ? `，已 ${ageText(snapshotAgeMs)}没更新` : ""}，抽奖是否继续未知`
          : "读不到新记录，抽奖是否继续未知",
      );
    }
  } else {
    // Each stale/ended phone its own line, even while the page itself
    // is offline — one problem never covers another.
    for (const d of alertDevices) {
      const f = deviceFreshness(d, now);
      const other =
        updating.length > 0 && alertDevices.length < devices.length
          ? offline || refreshAgeMs != null || (retry && retry.failures > 0)
            ? // Page itself is not refreshing: the other phone's last
              // record time is all that can be claimed, not 正在更新.
              updating
                .map((x) => `${x.label}最后记录 ${x.sourceHms ?? "未知"}`)
                .join("、")
            : `${updating.map((x) => x.label).join("、")}正在更新`
          : null;
      if (f.ended && !f.stale) {
        bad(`${d.label}抽奖程序已结束${other ? `，${other}` : ""}`);
      } else if (f.timeUnknown) {
        bad(`${d.label}记录时间对不上，不能当实时${other ? `，${other}` : ""}`);
      } else {
        const stoppedAt = hm(d.sourceTs);
        const age =
          f.sourceAgeMs != null && f.sourceAgeMs > STALE_ALERT_MS
            ? `，已 ${ageText(f.sourceAgeMs)}没更新`
            : "";
        bad(
          `${d.label}数据停在 ${stoppedAt ?? "未知时间"}${age}，${other ?? "抽奖是否继续未知"}`,
        );
      }
    }
    if (lines.length === 0 && collection?.source === "cloud") {
      lines.push("现在显示的是云端应急记录，不是 Windows 记录");
    } else if (lines.length === 0) {
      const todayKey = shanghaiDayKey(now);
      const incompleteDevices = devices.filter(
        (d) =>
          d.hasData &&
          !d.noRecord &&
          !(d.actionsDate && d.actionsDate !== todayKey) &&
          (d.todayComplete === false || d.actionsError),
      );
      if (incompleteDevices.length > 0) {
        const readAt = incompleteDevices
          .map((d) => hm(d.actionsFetchedAt))
          .filter((t): t is string => t != null)
          .sort()[0];
        lines.push(
          `${incompleteDevices.map((d) => d.label).join("、")}今日数不完整` +
            (readAt ? `，是 ${readAt} 读到的` : ""),
        );
      } else if (category === "有一台状态没读到" || category === "status_partial") {
        lines.push("有一台的状态记录没读到");
      }
    }
  }

  if (lines.length === 0) return null;
  return (
    <div
      role="alert"
      className="mt-1.5 rounded-lg px-3 py-1.5 text-[12.5px] font-medium leading-snug lg:mt-2 lg:py-2 lg:text-[13px]"
      style={{
        backgroundColor:
          badCount > 0
            ? "var(--bad-soft)"
            : neutralCount === lines.length
              ? "var(--gray-soft)"
              : "var(--amber-soft)",
        color:
          badCount > 0
            ? "var(--bad)"
            : neutralCount === lines.length
              ? "var(--dim)"
              : "var(--amber)",
      }}
    >
      {lines.map((line) => (
        <p key={line}>{line}</p>
      ))}
    </div>
  );
}

// A phone whose own record says it is recovering a dropped channel /
// force-restarting Douyin is not 抽奖中， even while its record is
// fresh — that coarse label hid Huawei's 2026-12-18 evening gap
// (doing=通道断恢复、last=强制停止抖音重开， page said 抽奖中 for
// hours). The doing field is the primary evidence. The recovery
// cycle also passes through doing=查房 with last=未在列表页，回列表
// while still not in any room; when a participation gap over an
// hour proves the stall, that last-note evidence keeps the label
// 恢复连接中 instead of flipping back to 抽奖中 for one cycle. A
// restart note alone, without the gap, never overrides a normal
// current action. Same caliber as the server's summaryText
// (actions.ts isRecovering).
const RECOVERY_DOING =
  /通道断|恢复连接|重新连接|重连|强制停止.*重开|重启抖音|抖音重开/;
const RECOVERY_LAST =
  /强制停止.*重开|重启抖音|抖音重开|未在列表页|回列表/;
function isRecovering(d: DeviceBoard, stalled = false): boolean {
  if (d.doing != null && RECOVERY_DOING.test(d.doing)) return true;
  return (
    stalled &&
    displayRoom(d.room) == null &&
    d.guard == null &&
    d.last != null &&
    RECOVERY_LAST.test(d.last)
  );
}

// Participation gap: supposedly drawing, yet the most recent joined
// round drew over an hour ago. Shown under the phone's status row so
// a silent stall is visible at a glance. Suppressed whenever the gap
// could be an artifact: today statistics incomplete or from another
// day, phone paused/ended, a guard round being waited on, or a join
// in progress. When the page or the record is stale the gap is aged
// to the record's own timestamp and worded 最后记录时已… — still true
// as of that record, never dressed as current. Same caliber as the
// server's summaryText (actions.ts participationGapText).
const PARTICIPATION_GAP_MS = 60 * 60_000;
function participationGap(
  d: DeviceBoard,
  now: number,
  pageStale: boolean,
): { gapMs: number; lastDrawHm: string; asOfLastRecord: boolean } | null {
  // Off-golden no joins are expected; the growing gap is the
  // schedule, not a stall (same caliber as summaryText).
  if (!isGoldenPeriod(now)) return null;
  if (!d.hasData || isStaleDay(d, now) || d.runnerEnded === true) return null;
  const f = deviceFreshness(d, now);
  if (f.timeUnknown) return null;
  if (d.todayComplete === false || d.actionsError) return null;
  if (
    d.key === "xiaomi" &&
    d.runState &&
    d.runState.desiredProfile !== "draw" &&
    d.runState.profile !== "draw"
  ) {
    return null;
  }
  const asOfLastRecord = pageStale || !f.current;
  const sourceMs = d.sourceTs ? new Date(d.sourceTs).getTime() : NaN;
  const referenceMs = asOfLastRecord ? sourceMs : now;
  if (!Number.isFinite(referenceMs)) return null;
  if (d.guard && d.guard.drawAtMs > referenceMs) return null;
  if (displayRoom(d.room) && d.doing && /参加|发表评论/.test(d.doing)) {
    return null;
  }
  let lastMs: number | null = null;
  let lastDrawHm: string | null = null;
  for (const r of d.todayRounds) {
    const ms = new Date(r.drawAt).getTime();
    if (
      Number.isFinite(ms) &&
      ms <= referenceMs &&
      (lastMs == null || ms > lastMs)
    ) {
      lastMs = ms;
      lastDrawHm = r.drawHms.slice(0, 5);
    }
  }
  if (lastMs == null || lastDrawHm == null) return null;
  const gapMs = referenceMs - lastMs;
  return gapMs > PARTICIPATION_GAP_MS
    ? { gapMs, lastDrawHm, asOfLastRecord }
    : null;
}

// 运行状态标（2026-12-18 用户要求）：小米暂停充电要标出来。小米以
// Windows 触发检查记录（display_profile）为准——四条件满足开抽为
// 充电中抽奖，拔电/有人用/停抽归还为已暂停/已归还+停抽时间；
// 读不到写状态未知，不编。华为记录正在更新且动作正常=抽奖中，
// 记录写明通道断恢复/强制停止抖音重开=恢复连接中（不笼统写抽奖中），
// 记录写明程序结束=已停抽，只是停更=状态未知（不把停更说成停抽）。
// hideSentence marks labels whose whereabouts sentence would
// contradict them （已暂停/已归还时不说在哪个直播间）; recovery keeps
// its sentence （不在直播间，抖音重开中）.
function runStateLabel(
  d: DeviceBoard,
  now: number,
  pageStale: boolean,
): { text: string; tone: "good" | "amber" | "gray"; hideSentence?: boolean } {
  if (d.noRecord) {
    return { text: "暂无记录/未开始", tone: "gray", hideSentence: true };
  }
  const f = deviceFreshness(d, now);
  const fresh = d.hasData && f.current && !pageStale && d.runnerEnded !== true;
  const recovering =
    isRecovering(d, participationGap(d, now, pageStale) != null) &&
    d.runnerEnded !== true;
  if (!isGoldenPeriod(now)) {
    // Off-golden: 抽奖中（最后记录）/状态未知 would both mislead —
    // the phones are off-schedule and the record is frozen by
    // design until a manual refresh. Specific evidence still
    // outranks the neutral label: Xiaomi paused/returned with its
    // reason, a record that says the runner ended, or a recovery.
    if (d.key === "xiaomi" && d.runState) {
      const rs = d.runState;
      if (rs.desiredProfile === "draw" || rs.profile === "draw") {
        return recovering
          ? { text: "恢复连接中（最后记录）", tone: "amber" }
          : {
              text: "非黄金时段 · 最后记录充电中",
              tone: "gray",
              hideSentence: true,
            };
      }
      const reason = rs.reason ?? "";
      const base = reason.includes("未充电")
        ? "未充电已暂停"
        : reason.includes("有人在用")
          ? "有人在用已归还"
          : reason.includes("不在家里WiFi")
            ? "不在家里WiFi已暂停"
            : reason.includes("stop")
              ? "已停抽"
              : "已暂停";
      const at = hmsOfIso(rs.updatedAt)?.slice(0, 5);
      return {
        text: at ? `${base} · ${at}停抽` : base,
        tone: "gray",
        hideSentence: true,
      };
    }
    if (d.runnerEnded === true) {
      const at = d.sourceHms?.slice(0, 5);
      return { text: at ? `已停抽 · ${at}` : "已停抽", tone: "gray" };
    }
    if (recovering) {
      return { text: "恢复连接中（最后记录）", tone: "amber" };
    }
    return { text: "非黄金时段", tone: "gray", hideSentence: true };
  }
  if (d.key === "xiaomi") {
    const rs = d.runState;
    if (rs && (rs.desiredProfile === "draw" || rs.profile === "draw")) {
      if (recovering) {
        return fresh
          ? { text: "充电中 · 恢复连接中", tone: "amber" }
          : { text: "充电中 · 恢复连接中（最后记录）", tone: "amber" };
      }
      // Stale/page-offline: the last record still says charging and
      // drawing — say so as last-known instead of 状态未知 contradicting
      // the guard card; the top banner carries the staleness alert.
      return fresh
        ? { text: "充电中 · 抽奖中", tone: "good" }
        : { text: "充电中 · 抽奖中（最后记录）", tone: "gray" };
    }
    if (rs) {
      const reason = rs.reason ?? "";
      const base = reason.includes("未充电")
        ? "未充电已暂停"
        : reason.includes("有人在用")
          ? "有人在用已归还"
          : reason.includes("不在家里WiFi")
            ? "不在家里WiFi已暂停"
            : reason.includes("stop")
              ? "已停抽"
              : "已暂停";
      const at = hmsOfIso(rs.updatedAt)?.slice(0, 5);
      return {
        text: at ? `${base} · ${at}停抽` : base,
        tone: "amber",
        hideSentence: true,
      };
    }
    if (recovering) {
      return fresh
        ? { text: "恢复连接中", tone: "amber" }
        : { text: "恢复连接中（最后记录）", tone: "amber" };
    }
    return fresh
      ? { text: "抽奖中 · 充电状态未知", tone: "gray" }
      : { text: "状态未知", tone: "gray" };
  }
  if (fresh) {
    return recovering
      ? { text: "恢复连接中", tone: "amber" }
      : { text: "抽奖中", tone: "good" };
  }
  if (d.hasData && d.runnerEnded !== true && !deviceFreshness(d, now).timeUnknown) {
    return recovering
      ? { text: "恢复连接中（最后记录）", tone: "amber" }
      : { text: "抽奖中（最后记录）", tone: "gray" };
  }
  if (d.runnerEnded === true) {
    const at = d.sourceHms?.slice(0, 5);
    return { text: at ? `已停抽 · ${at}` : "已停抽", tone: "amber" };
  }
  return { text: "状态未知", tone: "gray" };
}

// 接下来可参加： all three phones' shared discovered rounds in
// draw-time order, in every view. At least four rows whenever four
// are known （至少四轮）; fewer known says 只发现 N 轮 and
// never invents the rest. Each row: countdown, room, prize, draw
// time, who discovered it, and who is going （谁去 / 待分配）. The hero
// round stays in the list marked 上面那轮， so the count is honest and
// the same round never reads as two.
function NextSection({
  rounds,
  hero,
  now,
  anyCurrent,
  pageStale = false,
  mobile = false,
}: {
  rounds: SharedRound[];
  hero: HeroRound | null;
  now: number;
  anyCurrent: boolean;
  pageStale?: boolean;
  mobile?: boolean;
}) {
  const visible = Math.min(rounds.length, mobile ? 4 : 6);
  const hidden = rounds.length - visible;
  return (
    <section className={`${cardCls} shrink-0 px-3.5 py-2 lg:px-4 lg:py-2.5`}>
      <div className="flex items-baseline gap-2">
        <h2 className="shrink-0 text-[15px] font-bold">接下来可参加</h2>
        <span className="min-w-0 flex-1 truncate text-[12px] text-[var(--faint)]">
          三台发现 · 还没参加
        </span>
        <span
          className={`shrink-0 text-[12px] tabular-nums ${
            rounds.length < 4 && isGoldenPeriod(now)
              ? "font-semibold text-[var(--amber)]"
              : "text-[var(--dim)]"
          }`}
        >
          {rounds.length < 4 ? `只发现 ${rounds.length} 轮` : `共 ${rounds.length} 轮`}
          {hidden > 0 ? ` · 还有 ${hidden} 轮` : ""}
        </span>
      </div>
      {rounds.length === 0 ? (
        <p className="mt-1 text-[12.5px] leading-snug text-[var(--dim)]">
          {!isGoldenPeriod(now)
            ? "非黄金时段，现在没有可参加的轮次。手动点「重新获取」读一次最新记录。"
            : pageStale || !anyCurrent
              ? "最后读到的数据里没有发现未参加轮次，当前情况未知。"
              : "现在没有发现了还没参加的轮次，发现了会列在这里，不推算下一轮。"}
        </p>
      ) : (
        <ul className="mt-1 divide-y divide-[var(--border)]">
          {rounds.slice(0, visible).map((r) => {
            const claimants = r.claimedBy.filter(
              (l) => !r.joinedBy.includes(l) && !r.joiningBy.includes(l),
            );
            const discovered =
              r.discoveredBy.length > 0
                ? `${r.discoveredBy.join("、")}发现`
                : "发现来源没记录";
            const pill =
              r.joinedBy.length > 0
                ? {
                    text: `${r.joinedBy.join("、")}已参加`,
                    cls: "bg-[var(--good-soft)] text-[var(--good)]",
                  }
                : r.joiningBy.length > 0
                  ? {
                      text: `${r.joiningBy.join("、")}正在参加`,
                      cls: "bg-[var(--wait-soft)] text-[var(--wait)]",
                    }
                  : claimants.length > 0
                    ? {
                        text: `${claimants.join("、")}去`,
                        cls: "bg-[var(--wait-soft)] text-[var(--wait)]",
                      }
                    : {
                        text: "待分配",
                        cls: "bg-[var(--amber-soft)] text-[var(--amber)]",
                      };
            const isHero = hero != null && sameRound(r, hero);
            return (
              <li
                key={r.key}
                className="grid grid-cols-[58px_minmax(0,1fr)_auto] items-center gap-x-3 py-2.5 lg:grid-cols-[68px_minmax(0,1fr)_auto] lg:py-2"
              >
                <div>
                  <Countdown
                    msLeft={r.drawAtMs - now}
                    base="var(--text)"
                    size="text-[21px] lg:text-[24px]"
                    longSize="text-[17px] lg:text-[19px]"
                    label={`${r.room}距离开奖还剩 ${countdownText(r.drawAtMs - now)}，${pill.text}`}
                  />
                  <p className="mt-0.5 text-[11px] text-[var(--faint)]">后开奖</p>
                </div>
                <div className="min-w-0">
                  <p className="flex items-center gap-1.5 text-[15px] font-semibold leading-snug">
                    <span className="min-w-0 truncate">{r.room}</span>
                    {isHero && (
                      <span className="shrink-0 rounded-full bg-[var(--wait-soft)] px-1.5 py-px text-[10.5px] font-semibold text-[var(--wait)] lg:hidden">
                        上面那轮
                      </span>
                    )}
                  </p>
                  <p className="mt-0.5 truncate text-[12.5px] leading-snug">
                    <span className="font-semibold text-[var(--wait)]">
                      {formatPrize(r.prize)}
                    </span>
                    <span className="text-[var(--dim)]">
                      {" · "}
                      {discovered}
                      {r.presentBy.length > 0
                        ? ` · ${r.presentBy.join("、")}在房`
                        : ""}
                      {r.aliases.length > 0
                        ? ` · 也叫「${r.aliases.join("」「")}」`
                        : ""}
                    </span>
                  </p>
                </div>
                <div className="text-right">
                  <span
                    className={`inline-block whitespace-nowrap rounded-full px-2 py-0.5 text-[11.5px] font-semibold ${pill.cls}`}
                  >
                    {pill.text}
                  </span>
                  <p className="mt-1 whitespace-nowrap text-[11.5px] tabular-nums text-[var(--faint)]">
                    {r.drawHms} 开奖
                  </p>
                </div>
              </li>
            );
          })}
        </ul>
      )}
      {rounds.length > 0 && rounds.length < 4 && (
        <p className="pt-1 text-[11.5px] text-[var(--faint)]">
          只发现这 {rounds.length} 轮，没有更多已知的，不推算下一轮。
        </p>
      )}
      {!mobile && rounds.length >= 4 && (
        <p className="pt-2 text-[11.5px] text-[var(--faint)]">
          只列已经发现的真实轮次，不推算下一轮；奖品读不清会直说「奖品没读清」。
        </p>
      )}
    </section>
  );
}

// 现在能抽的直播间 (2026-12-19): rooms confirmed while patrolling in
// the last 30 minutes whose prize is in the drawn scope, between the
// phone status rows and 福袋情况. Pure display of the data layer's
// list (already deduped across phones, period-skipped rooms excluded,
// sorted by next draw): room, prize, next known draw with countdown,
// and when/which phone last saw it. available=false says 暂时读不到，
// never 还没确认到； no nextDrawAt means no known next round, not
// estimated.
function ValidRoomsSection({
  validRooms,
  now,
}: {
  validRooms: Board["validRooms"] | null | undefined;
  now: number;
}) {
  const available = validRooms?.available === true;
  const items = available ? (validRooms?.items ?? []) : [];
  const visible = items.slice(0, 4);
  const hidden = items.length - visible.length;
  const windowMinutes = validRooms?.windowMinutes ?? 30;
  // Compact strip under the phone status card — desktop left column
  // at left-column width, phone single column right after the status
  // rows before 福袋情况 (2026-12-19 user: 红色区域应该在蓝色区域
  // 这里，不要底部全宽整行）: one title line plus at most four
  // single-line rooms, whole section under ~132px, so it never
  // pushes the other columns or 福袋情况 down a row.
  return (
    <section className={`${cardCls} max-h-[132px] shrink-0 overflow-hidden px-3.5 py-1.5 lg:px-4 lg:py-2`}>
      <div className="flex items-baseline gap-2">
        <h2 className="shrink-0 text-[13.5px] font-bold leading-[18px]">
          现在能抽的直播间{available ? ` · ${items.length}间` : ""}
        </h2>
        <span className="min-w-0 flex-1 truncate text-[11.5px] leading-[18px] text-[var(--faint)]">
          最近{windowMinutes}分钟巡房确认 · 奖品在抽的范围
        </span>
        {hidden > 0 && (
          <span className="shrink-0 whitespace-nowrap text-[11.5px] leading-[18px] text-[var(--faint)]">
            另有{hidden}间
          </span>
        )}
      </div>
      {!available ? (
        <p className="mt-0.5 text-[12px] leading-[17px] text-[var(--dim)]">
          现在能抽的直播间暂时读不到。
        </p>
      ) : items.length === 0 ? (
        <p className="mt-0.5 text-[12px] leading-[17px] text-[var(--dim)]">
          最近半小时还没确认到能抽的直播间。
        </p>
      ) : (
        <ul className="mt-0.5">
          {visible.map((item, i) => {
            const nextMs = item.nextDrawAt
              ? new Date(item.nextDrawAt).getTime()
              : NaN;
            const msLeft = Number.isFinite(nextMs) ? nextMs - now : null;
            const seenHm = item.lastSeenAt
              ? hmsOfIso(item.lastSeenAt)?.slice(0, 5)
              : null;
            return (
              <li
                key={`${item.room}-${item.prize}-${i}`}
                className="grid grid-cols-[minmax(0,1fr)_auto] items-baseline gap-x-2 py-[2px] text-[12.5px] leading-[17px]"
              >
                <p className="min-w-0 truncate">
                  <span className="font-semibold">{item.room}</span>
                  <span className="text-[var(--dim)]">
                    {" · "}
                    {formatPrize(item.prize)}
                    {item.nextDrawAt && msLeft != null && msLeft > 0 && hmsOfIso(item.nextDrawAt) && (
                      <>
                        {" · "}
                        <span className="tabular-nums">
                          {hmsOfIso(item.nextDrawAt)}
                        </span>
                        开奖
                      </>
                    )}
                  </span>
                </p>
                {(seenHm || item.deviceLabels.length > 0) && (
                  <span className="whitespace-nowrap text-[11px] tabular-nums text-[var(--faint)]">
                    {seenHm ? `${seenHm}看到` : ""}
                    {seenHm && item.deviceLabels.length > 0 ? "·" : ""}
                    {item.deviceLabels.join("/")}
                  </span>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

// 福袋情况 (2026-12-19): prize changes found while patrolling in the
// current golden period, between the phone status rows and 今日记录.
// Pure display of the data layer's current-period items: which room
// changed from what to what （电瓶车就写电瓶车）, when it was found, and
// 本时段跳过巡房 when the prize turned into something not drawn.
// available=false says 暂时读不到， never 本时段无变化.
function PrizeSituationSection({
  situation,
}: {
  situation: Board["prizeSituation"] | null | undefined;
}) {
  const available = situation?.available === true;
  const items = available ? (situation?.items ?? []) : [];
  const visible = items.slice(0, 4);
  const hidden = items.length - visible.length;
  return (
    <section className={`${cardCls} shrink-0 px-3.5 py-2 lg:px-4 lg:py-2.5`}>
      <div className="flex items-baseline gap-2">
        <h2 className="shrink-0 text-[15px] font-bold">福袋情况</h2>
        <span className="min-w-0 flex-1 truncate text-[12px] text-[var(--faint)]">
          {available && situation?.periodLabel
            ? `本时段 ${situation.periodLabel} · 巡房发现`
            : "巡房发现"}
        </span>
      </div>
      {!available ? (
        <p className="mt-2 text-[12.5px] leading-relaxed text-[var(--dim)]">
          福袋情况暂时读不到。
        </p>
      ) : items.length === 0 ? (
        <p className="mt-2 text-[12.5px] leading-relaxed text-[var(--dim)]">
          本时段还没发现奖品变化。
        </p>
      ) : (
        <>
          <ul className="mt-1 divide-y divide-[var(--border)]">
            {visible.map((item, i) => (
              <li
                key={`${item.ts}-${item.room}-${i}`}
                className="grid grid-cols-[44px_minmax(0,1fr)_auto] items-center gap-x-3 py-1.5"
              >
                <span className="text-[12.5px] tabular-nums text-[var(--faint)]">
                  {hmsOfIso(item.ts)?.slice(0, 5) ?? "--:--"}
                </span>
                <div className="min-w-0">
                  <p className="truncate text-[14px] font-semibold leading-snug">
                    {item.room}
                  </p>
                  <p className="mt-0.5 truncate text-[12.5px] leading-snug">
                    <span className="font-semibold text-[var(--amber)]">
                      {item.oldPrize
                        ? `${formatPrize(item.oldPrize)} → ${formatPrize(item.newPrize)}`
                        : formatPrize(item.newPrize)}
                    </span>
                    {item.deviceLabel && (
                      <span className="text-[var(--dim)]">
                        {" · "}
                        {item.deviceLabel}发现
                      </span>
                    )}
                  </p>
                </div>
                {item.skipUntil && (
                  <span className="inline-block whitespace-nowrap rounded-full bg-[var(--amber-soft)] px-2 py-0.5 text-[11.5px] font-semibold text-[var(--amber)]">
                    本时段跳过巡房
                  </span>
                )}
              </li>
            ))}
          </ul>
          {hidden > 0 && (
            <p className="pt-1 text-[11.5px] text-[var(--faint)]">
              另有 {hidden} 间没列出。
            </p>
          )}
        </>
      )}
    </section>
  );
}

// --- Phone layout: one question, one hero ------------------------------
// Mobile logic (not shrunk desktop): the page answers one question at a
// glance — when is the next draw, where, for what, and is a phone on
// it — so the nearest round is the only hero. Everything else is
// demoted by how often it is needed: each phone becomes one status
// sentence, discovered-not-joined rounds appear only while they are an
// opportunity, and 今日战绩 / 今日记录 fold into one-line summaries
// that expand on tap. Alerts are said once at the top (AlertBanner);
// nothing below repeats them.

type HeroRound = {
  room: string;
  prize: string;
  drawAtMs: number;
  drawHms: string;
  joinedBy: string[];
  joiningBy: string[];
  discoveredBy: string[];
  unconfirmed: boolean;
  shot: Shot | null;
  shotLabel: string;
  // When the round was first discovered, for the progress bar's
  // start point when there is no join screenshot to date it from.
  foundAt: string | null;
};

// Whether a shared round is this phone's own business: it joined it,
// is joining it, discovered it, or claimed it. In the single-phone
// view only such rounds may headline — a round only the other phone
// discovered must not take the big countdown, or it reads as this
// phone having entered that room early (2026-12-18: 小米 view
// headlined 华为发现的彩虹夫妇 08:59 while 小米 was out 查房）.
function roundInvolves(r: SharedRound, label: string): boolean {
  return (
    r.joinedBy.includes(label) ||
    r.joiningBy.includes(label) ||
    r.discoveredBy.includes(label) ||
    r.claimedBy.includes(label)
  );
}

// The nearest known round in scope: a phone's joined guard round or
// the earliest discovered-not-joined round, whichever draws first.
// The same round seen both ways merges, so the hero never contradicts
// the shared list about whether somebody is on it. In the
// single-phone view the caller passes only that phone's own shared
// rounds (roundInvolves), so the hero is its guard / joining /
// nearest queue round and nothing of the other phone's.
function computeHero(
  devices: DeviceBoard[],
  shared: SharedRound[],
  now: number,
  scope: Scope,
): HeroRound | null {
  const guards = devices
    .filter((d) => !isStopped(d, now))
    .flatMap((d) => {
      const g = guardHero(d, now, scope);
      return g ? [{ d, g }] : [];
    })
    .sort((a, b) => a.g.drawAtMs - b.g.drawAtMs);
  const guardFirst = guards[0] ?? null;
  const sharedFirst = shared[0] ?? null;
  // A success screenshot only ever comes from a phone whose join of
  // this round is confirmed. A 核验未确认 guard round contributes no
  // picture （暂无成功截图 in its place), and another phone's confirmed
  // picture is labeled with that phone, never borrowed silently.
  const confirmedShotFor = (round: { room: string; prize: string; drawAtMs: number }) =>
    guards.find(
      ({ d, g }) =>
        sameRound(g, round) &&
        g.state !== "unconfirmed" &&
        d.guardShot != null,
    ) ?? null;
  const allUnconfirmedFor = (round: { room: string; prize: string; drawAtMs: number }) => {
    const matching = guards.filter(({ g }) => sameRound(g, round));
    return (
      matching.length > 0 &&
      matching.every(({ g }) => g.state === "unconfirmed")
    );
  };

  if (guardFirst && sharedFirst && sameRound(guardFirst.g, sharedFirst)) {
    const joinedBy = [...sharedFirst.joinedBy];
    for (const { d } of guards) {
      if (sameRound(d.guard ?? guardFirst.g, sharedFirst) && !joinedBy.includes(d.label)) {
        joinedBy.push(d.label);
      }
    }
    const shotGuard = confirmedShotFor(sharedFirst);
    return {
      room: sharedFirst.room,
      prize: sharedFirst.prize,
      drawAtMs: sharedFirst.drawAtMs,
      drawHms: sharedFirst.drawHms,
      joinedBy,
      joiningBy: sharedFirst.joiningBy.filter((l) => !joinedBy.includes(l)),
      discoveredBy: sharedFirst.discoveredBy,
      unconfirmed: allUnconfirmedFor(sharedFirst),
      shot: shotGuard?.d.guardShot ?? null,
      shotLabel: shotGuard
        ? `${shotGuard.d.label} ${shotGuard.g.room} ${shotGuard.g.drawHms.slice(0, 5)}开奖守房`
        : `${guardFirst.d.label} ${guardFirst.g.room} ${guardFirst.g.drawHms.slice(0, 5)}开奖守房`,
      foundAt: sharedFirst.foundAt,
    };
  }
  if (guardFirst && (!sharedFirst || guardFirst.g.drawAtMs < sharedFirst.drawAtMs)) {
    const shotGuard = confirmedShotFor(guardFirst.g);
    return {
      room: guardFirst.g.room,
      prize: guardFirst.g.prize,
      drawAtMs: guardFirst.g.drawAtMs,
      drawHms: guardFirst.g.drawHms,
      joinedBy: guards
        .filter(({ g }) => sameRound(g, guardFirst.g))
        .map(({ d }) => d.label),
      joiningBy: [],
      discoveredBy: [],
      unconfirmed: allUnconfirmedFor(guardFirst.g),
      shot: shotGuard?.d.guardShot ?? null,
      shotLabel: shotGuard
        ? `${shotGuard.d.label} ${shotGuard.g.room} ${shotGuard.g.drawHms.slice(0, 5)}开奖守房`
        : `${guardFirst.d.label} ${guardFirst.g.room} ${guardFirst.g.drawHms.slice(0, 5)}开奖守房`,
      foundAt: null,
    };
  }
  if (sharedFirst) {
    const shotGuard = confirmedShotFor(sharedFirst);
    return {
      room: sharedFirst.room,
      prize: sharedFirst.prize,
      drawAtMs: sharedFirst.drawAtMs,
      drawHms: sharedFirst.drawHms,
      joinedBy: sharedFirst.joinedBy,
      joiningBy: sharedFirst.joiningBy,
      discoveredBy: sharedFirst.discoveredBy,
      unconfirmed:
        sharedFirst.joinedBy.length > 0 && allUnconfirmedFor(sharedFirst),
      shot: shotGuard?.d.guardShot ?? null,
      shotLabel: shotGuard
        ? `${shotGuard.d.label} ${sharedFirst.room} ${sharedFirst.drawHms.slice(0, 5)}开奖守房`
        : "",
      foundAt: sharedFirst.foundAt,
    };
  }
  return null;
}

function MobileHero({
  hero,
  devices,
  focusDevice,
  now,
  scope,
  pageStale,
  onOpenShot,
}: {
  hero: HeroRound | null;
  devices: DeviceBoard[];
  // The single phone in view, or null in 总览. With a focus phone the
  // hero speaks only for that phone; the other phone's discoveries
  // appear only in the joinable list below, labeled as its finds.
  focusDevice: DeviceBoard | null;
  now: number;
  scope: Scope;
  pageStale: boolean;
  onOpenShot: (open: OpenShot) => void;
}) {
  if (!hero) {
    const outGuard = devices
      .map((d) => ({ d, g: guardOutOfScope(d, now, scope) }))
      .find((x) => x.g != null);
    const anyCurrent = devices.some((d) => deviceFreshness(d, now).current);
    if (focusDevice) {
      const d = focusDevice;
      if (d.noRecord) {
        return (
          <section className={`${cardCls} shrink-0 px-3.5 py-3.5`}>
            <p className="text-[17px] font-semibold leading-snug">
              {d.label} 暂无记录/未开始
            </p>
            <p className="mt-1 text-[13px] leading-relaxed text-[var(--dim)]">
              还没有抽奖记录，开始抽了这里会显示它守着的轮次和倒计时。
            </p>
          </section>
        );
      }
      const current = deviceFreshness(d, now).current && !pageStale;
      const room = displayRoom(d.room);
      const action = !d.hasData
        ? "还没有读到记录。"
        : !current
          ? isGoldenPeriod(now)
            ? "数据不是最新的，当前情况未知。"
            : "非黄金时段，这是最后读到的数据，手动点「重新获取」刷新。"
          : d.guarding && !outGuard?.g
            ? "已参加，留在房间等开奖。"
            : room
              ? `现在在「${room}」直播间${d.doing ? `，${doingPhrase(d.doing)}` : ""}。`
              : `不在直播间${d.doing ? `，${doingPhrase(d.doing)}` : ""}。`;
      // Joining evidence without a known round (in the room, doing
      // says 参加， but no guard/queue round to count down): the title
      // must not claim 没有参加中 against its own action line.
      const joiningNow =
        current && room != null && d.doing != null && /参加|发表评论/.test(d.doing);
      return (
        <section className={`${cardCls} shrink-0 px-3.5 py-3.5`}>
          <p className="text-[17px] font-semibold leading-snug">
            {current && d.guarding && !outGuard?.g
              ? `${d.label}已参加，守着等开奖`
              : joiningNow
                ? `${d.label}正在参加`
                : `${d.label}没有参加中的${scope === "iphone" ? " iPhone 奖品" : ""}轮次`}
          </p>
          <p className="mt-1 text-[13px] leading-relaxed text-[var(--dim)]">
            {outGuard?.g
              ? `参加中的是「${outGuard.g.room}」的${formatPrize(outGuard.g.prize)}，点「全部奖品」能看到。`
              : action}
          </p>
        </section>
      );
    }
    if (outGuard?.g) {
      return (
        <section className={`${cardCls} shrink-0 px-3.5 py-3.5`}>
          <p className="text-[17px] font-semibold leading-snug">
            {outGuard.d.label}参加中的不在当前范围
          </p>
          <p className="mt-1 text-[13px] leading-relaxed text-[var(--dim)]">
            参加中的是「{outGuard.g.room}」的{formatPrize(outGuard.g.prize)}
            ，点「全部奖品」能看到。
          </p>
        </section>
      );
    }
    void anyCurrent;
    return null;
  }
  const joined = hero.joinedBy.length > 0;
  const joining = !joined && hero.joiningBy.length > 0;
  // 接下来可参加为主角： an unjoined round never takes the big
  // countdown card (it would duplicate the list's first row). Only a
  // joined/joining guard round expands here.
  if (!joined && !joining) return null;
  const statusPill = joined
    ? hero.unconfirmed
      ? {
          text: `${hero.joinedBy.join("、")}参加未确认 · 守房中`,
          cls: "bg-[var(--amber-soft)] text-[var(--amber)]",
        }
      : {
          text: `${hero.joinedBy.join("、")}已参加 · 守房中`,
          cls: "bg-[var(--good-soft)] text-[var(--good)]",
        }
    : joining
      ? {
          text: `${hero.joiningBy.join("、")}正在参加`,
          cls: "bg-[var(--wait-soft)] text-[var(--wait)]",
        }
      : {
          text:
            "还没参加" +
            (hero.discoveredBy.length > 0
              ? ` · ${hero.discoveredBy.join("、")}发现`
              : ""),
          cls: "bg-[var(--amber-soft)] text-[var(--amber)]",
        };
  const msLeft = hero.drawAtMs - now;
  // Progress from a real start point only: the join screenshot's
  // time, else when the round was first discovered. No start
  // evidence, no bar — never a made-up scale.
  const startMs = hero.shot?.ts
    ? new Date(hero.shot.ts).getTime()
    : hero.foundAt
      ? new Date(hero.foundAt).getTime()
      : null;
  const progress =
    startMs != null && Number.isFinite(startMs) && hero.drawAtMs > startMs
      ? Math.min(1, Math.max(0, (now - startMs) / (hero.drawAtMs - startMs)))
      : null;
  const shotRemainingMs = hero.shot?.ts
    ? hero.drawAtMs - new Date(hero.shot.ts).getTime()
    : null;
  const leftText = `还剩 ${Math.floor(msLeft / 60_000)} 分 ${pad(Math.floor((msLeft % 60_000) / 1000))} 秒`;
  return (
    <section className={`${cardCls} shrink-0 px-4 py-3.5`}>
      <div className="flex items-center justify-between gap-3">
        <p className="shrink-0 text-[13px] font-bold text-[var(--wait)]">
          最近一轮开奖
        </p>
        <span
          className={`min-w-0 truncate rounded-full px-2.5 py-1 text-[12px] font-semibold ${statusPill.cls}`}
        >
          {statusPill.text}
        </span>
      </div>
      <div className="mt-2 flex items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <Countdown
            msLeft={msLeft}
            base="var(--text)"
            size="text-[62px]"
            longSize="text-[46px]"
            label={`${hero.room}距离开奖还剩 ${countdownText(msLeft)}，${statusPill.text}`}
          />
          <p className="mt-2 truncate text-[20px] font-bold leading-snug">
            {hero.room}
          </p>
          <p className="mt-0.5 truncate text-[13.5px] text-[var(--dim)]">
            奖品{" "}
            <span className="font-semibold text-[var(--text)]">
              {formatPrize(hero.prize)}
            </span>
            {" · "}
            <span className="tabular-nums">{hero.drawHms} 开奖</span>
          </p>
          <div className="mt-2.5 flex flex-wrap gap-1.5">
            {joined ? (
              <span className="rounded-full bg-[var(--wait-soft)] px-2.5 py-1 text-[12px] font-semibold text-[var(--wait)]">
                {hero.joinedBy.join("、")}守着
              </span>
            ) : joining ? (
              <span className="rounded-full bg-[var(--wait-soft)] px-2.5 py-1 text-[12px] font-semibold text-[var(--wait)]">
                {hero.joiningBy.join("、")}正在参加
              </span>
            ) : (
              <span className="rounded-full bg-[var(--amber-soft)] px-2.5 py-1 text-[12px] font-semibold text-[var(--amber)]">
                还没参加
              </span>
            )}
            {shotRemainingMs != null && shotRemainingMs > 0 && (
              <span className="rounded-full bg-[var(--gray-soft)] px-2.5 py-1 text-[12px] font-medium tabular-nums text-[var(--dim)]">
                成功截图时还剩 {countdownText(shotRemainingMs)}
              </span>
            )}
          </div>
        </div>
        {hero.shot ? (
          <div className="shrink-0 text-center">
            <ShotThumb
              shot={hero.shot}
              label={hero.shotLabel}
              boxClass="h-[118px] w-[59px]"
              placeholderText="截图读取中"
              onOpen={onOpenShot}
            />
            <p className="mt-1 whitespace-nowrap text-[10.5px] leading-tight tabular-nums text-[var(--faint)]">
              成功截图 {hmsOfIso(hero.shot.ts) ?? ""}
            </p>
          </div>
        ) : joined || joining ? (
          // No success screenshot in this round's place, never another
          // round's picture: a 核验未确认 round says 暂无成功截图 (it
          // must not look like a confirmed join), a confirmed round
          // whose picture did not match says 暂无截图.
          <div className="shrink-0 text-center">
            <div className="flex h-[118px] w-[59px] items-center justify-center rounded-md bg-[var(--gray-soft)] px-1 text-center text-[10.5px] leading-tight text-[var(--faint)]">
              {hero.unconfirmed ? "暂无成功截图" : "暂无截图"}
            </div>
            <p className="mt-1 whitespace-nowrap text-[10.5px] leading-tight text-[var(--faint)]">
              成功截图
            </p>
          </div>
        ) : null}
      </div>
      {progress != null && (
        <div className="mt-3">
          <div
            className="h-1.5 overflow-hidden rounded-full bg-[var(--track)]"
            role="progressbar"
            aria-label={leftText}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(progress * 100)}
          >
            <div
              className="h-full rounded-full"
              style={{
                width: `${Math.round(progress * 100)}%`,
                backgroundColor: joined || joining ? "var(--wait)" : "var(--amber)",
              }}
            />
          </div>
          <div className="mt-1 flex justify-between text-[11.5px] text-[var(--faint)]">
            <span>{joined ? "已参加" : joining ? "正在参加" : "还没参加"}</span>
            <span className="tabular-nums">{leftText}</span>
          </div>
        </div>
      )}
    </section>
  );
}

// Each phone demoted to one status row: run state first （华为抽奖中/
// 恢复连接中/已停抽；小米充电中·抽奖中/未充电已暂停+停抽时间/
// 有人在用已归还）, then where it is, with its own record time at
// the right as quiet evidence. A participation gap over an hour
// （记录新鲜却没参加到新轮次） gets its own amber line under the row.
// The staleness alert itself is said once at the top, never repeated
// here.
function MobileDeviceRows({
  devices,
  now,
  scope,
  pageStale,
}: {
  devices: DeviceBoard[];
  now: number;
  scope: Scope;
  pageStale: boolean;
}) {
  return (
    <section className={`${cardCls} shrink-0 px-4`}>
      <ul className="divide-y divide-[var(--border)]">
        {devices.map((d) => {
          const f = deviceFreshness(d, now);
          const guard = guardHero(d, now, scope);
          const outGuard = guardOutOfScope(d, now, scope);
          const room = displayRoom(d.room);
          const current = f.current && !pageStale;
          const run = runStateLabel(d, now, pageStale);
          const gap = participationGap(d, now, pageStale);
          const recovering =
            isRecovering(d, gap != null) && d.runnerEnded !== true;
          // The label already says 恢复连接中； the sentence adds where
          // it is and the restart detail instead of repeating 正在恢复连接.
          const restartDetail =
            d.last && /强制停止.*重开|重启抖音|抖音重开/.test(d.last)
              ? "抖音重开中"
              : d.last && /未在列表页|回列表/.test(d.last)
                ? "回列表页中"
                : null;
          // Staleness is only an alert inside a golden period;
          // off-golden the frozen record is expected and the top
          // banner already says so neutrally.
          const alertRed = f.alert && isGoldenPeriod(now);
          const sentence = !d.hasData
            ? "还没有读到记录"
            : guard
              ? `${guard.room}守房`
              : outGuard
                ? `${outGuard.room}守房（不在当前范围）`
                : d.guarding && f.current
                  ? "留在房间等开奖"
                  : recovering
                    ? room
                      ? `${current ? "在" : "最后在"}「${room}」${restartDetail ? `，${restartDetail}` : ""}`
                      : `${current ? "不在直播间" : "最后记录不在直播间"}${restartDetail ? `，${restartDetail}` : ""}`
                    : room
                      ? current
                        ? `在「${room}」${d.doing ? `，${doingPhrase(d.doing)}` : ""}`
                        : `最后在「${room}」`
                      : d.doing && current
                        ? doingPhrase(d.doing)
                        : "不在直播间";
          return (
            <li key={d.key} className="py-2">
              <div className="flex items-center gap-2.5">
                <span
                  className="h-2.5 w-2.5 shrink-0 rounded-full"
                  style={{
                    backgroundColor: alertRed
                      ? "var(--bad)"
                      : run.tone === "amber"
                        ? "var(--amber)"
                        : current && isGoldenPeriod(now)
                          ? "var(--good)"
                          : "var(--faint)",
                  }}
                />
                <span className="shrink-0 text-[15px] font-bold">{d.label}</span>
                <span
                  className="shrink-0 whitespace-nowrap text-[13.5px] font-semibold"
                  style={{
                    color:
                      run.tone === "amber"
                        ? "var(--amber)"
                        : run.tone === "gray"
                          ? "var(--dim)"
                          : "var(--text)",
                  }}
                >
                  {run.text}
                </span>
                <span className="min-w-0 flex-1 truncate text-[13px] text-[var(--dim)]">
                  {/* Recovery gets its own line below: the long label
                      （恢复连接中（最后记录）) would truncate the
                      whereabouts sentence to nothing inline. */}
                  {run.hideSentence || recovering ? "" : `· ${sentence}`}
                </span>
                {!d.noRecord && (
                  <span className="shrink-0 text-right">
                    <span className="block text-[10px] leading-tight text-[var(--faint)]">
                      数据
                    </span>
                    <span
                      className={`block text-[13px] font-semibold leading-tight tabular-nums ${
                        alertRed ? "text-[var(--bad)]" : "text-[var(--text)]"
                      }`}
                    >
                      {d.sourceHms ?? "—"}
                    </span>
                  </span>
                )}
              </div>
              {recovering && !run.hideSentence && (
                <p className="mt-1 pl-5 text-[12.5px] leading-snug text-[var(--dim)]">
                  {sentence}
                </p>
              )}
              {gap && (
                <p className="mt-1 pl-5 text-[12px] font-semibold leading-snug tabular-nums text-[var(--amber)]">
                  {gap.asOfLastRecord ? "最后记录时已 " : "已 "}
                  {ageText(gap.gapMs)}没参加到新轮次 · 最后一轮{" "}
                  {gap.lastDrawHm} 开奖
                </p>
              )}
              {d.pollError && !f.alert && (
                <p className="mt-1 line-clamp-2 pl-5 text-[11px] font-medium leading-snug text-[var(--bad)]">
                  {d.pollError}
                </p>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

// Progressive disclosure: history （战绩/记录） is a one-line summary
// until tapped. The summary carries the numbers a glance needs; the
// detail is one tap away instead of competing with the live round.
function MobileFold({
  title,
  summary,
  children,
}: {
  title: string;
  summary: ReactNode;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  return (
    <section className={`${cardCls} shrink-0`}>
      <button
        type="button"
        aria-expanded={open}
        aria-label={`${open ? "收起" : "展开"}${title}`}
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center gap-2 px-4 py-2 text-left"
      >
        <span className="shrink-0 text-[15px] font-bold">{title}</span>
        <span className="flex min-w-0 flex-1 items-center gap-2 text-[12.5px] tabular-nums text-[var(--dim)]">
          {summary}
        </span>
        <span
          aria-hidden="true"
          className={`shrink-0 text-[16px] leading-none text-[var(--faint)] transition-transform ${open ? "rotate-90" : ""}`}
        >
          ›
        </span>
      </button>
      {open && <div className="px-4 pb-3.5">{children}</div>}
    </section>
  );
}

// Thumbnail inside the 今日记录 fold summary: the most recent
// round's screenshot at a glance. Not a button (it sits inside the
// fold's own button); expanding the fold makes thumbnails tappable.
function SummaryThumb({ shot, label }: { shot: Shot; label: string }) {
  const image = useShotImage(shot, "thumb");
  const dataUri = image.data?.ready ? image.data.dataUri : null;
  if (!dataUri) return null;
  return (
    <img
      src={dataUri}
      alt={`${label}成功截图`}
      className="h-9 w-[18px] shrink-0 rounded border border-[var(--border)] object-cover"
    />
  );
}

// --- 今日战绩 ---------------------------------------------------------
// Always all prizes and always all three phones — the prize toggle
// and the single-phone view never change its caliber; the selected
// phone's block is highlighted instead. Cluster grouping is kept in
// full (user, 2026-12-18): each phone separate with 参加台次 /
// 已确认 / 状态不明 / 中奖 / 未中 / 待查， then prize rows split by
// content. Totals reconcile: 已确认 + 状态不明 = 参加台次， and each
// prize row's 中 + 未 + 待 = that row's 台次， rows summing to the
// total. Desktop: right column. Phone: inside the fold.
function RecordDeviceBlock({
  d,
  now,
  selected,
  capacity,
}: {
  d: DeviceBoard;
  now: number;
  selected: boolean;
  capacity: number;
}) {
  const rec = d.todayRecord;
  const stale = isStaleDay(d, now);
  const visible = rec.prizes.slice(0, capacity);
  const hidden = rec.prizes.slice(capacity);
  const hiddenTotal = hidden.reduce((sum, r) => sum + r.total, 0);
  const num = (v: number, tone?: string) => (
    <span
      className="font-bold tabular-nums text-[var(--text)]"
      style={tone ? { color: tone } : undefined}
    >
      {v}
    </span>
  );
  return (
    <div
      aria-label={`${d.label}今日战绩`}
      className={`min-w-0 rounded-xl border px-3 py-1.5 ${
        selected
          ? "border-[var(--accent)] bg-[var(--wait-soft)]"
          : "border-[var(--border)]"
      }`}
    >
      <div className="flex items-center gap-1.5">
        <h3 className="shrink-0 text-[13.5px] font-bold">{d.label}</h3>
        {selected && (
          <span className="shrink-0 rounded-full bg-[var(--accent)] px-1.5 py-px text-[10px] font-semibold text-[var(--on-accent)]">
            当前查看
          </span>
        )}
        <span className="min-w-0 flex-1 truncate text-right text-[10.5px] text-[var(--faint)]">
          {hidden.length > 0 ? `另有 ${hidden.length} 类 · ${hiddenTotal} 台次` : null}
        </span>
      </div>
      {d.noRecord ? (
        <>
          <p className="mt-0.5 text-[11.5px] leading-[17px] tabular-nums text-[var(--dim)]">
            参加台次 {num(0)} · 已确认 {num(0)} · 状态不明 {num(0)}
            <br />
            中奖 {num(0)} · 未中 {num(0)} · 待查 {num(0)}
          </p>
          <p className="pt-1 text-xs text-[var(--dim)]">
            暂无记录/未开始，今天还没有参加记录。
          </p>
        </>
      ) : !d.hasData ? (
        <p className="pt-1 text-xs text-[var(--dim)]">还没有读到这台的记录。</p>
      ) : stale ? (
        <p className="pt-1 text-xs leading-relaxed text-[var(--bad)]">
          今日记录还没读到，旧统计不算今日。
        </p>
      ) : (
        <>
          <p className="mt-0.5 text-[11.5px] leading-[17px] tabular-nums text-[var(--dim)]">
            参加台次 {num(rec.total)} · 已确认 {num(rec.confirmed)} · 状态不明{" "}
            {num(rec.unconfirmed, rec.unconfirmed > 0 ? "var(--amber)" : undefined)}
            <br />
            中奖 {num(rec.wins, rec.wins > 0 ? "var(--good)" : undefined)} · 未中{" "}
            {num(rec.losses)} · 待查{" "}
            {num(rec.pending, rec.pending > 0 ? "var(--amber)" : undefined)}
          </p>
          {rec.prizes.length === 0 ? (
            <p className="pt-1 text-xs text-[var(--dim)]">今天还没有参加记录。</p>
          ) : (
            <ul className="mt-1 border-t border-[var(--border)] pt-1">
              {visible.map((r) => (
                <li
                  key={r.prize}
                  className="flex min-h-[19px] items-center justify-between gap-2 text-[11.5px]"
                >
                  <span className="min-w-0 flex-1 break-words font-medium leading-tight">{r.prize}</span>
                  <span className="shrink-0 tabular-nums text-[var(--dim)]">
                    <span className="font-semibold text-[var(--text)]">{r.total}台</span>
                    {" · "}
                    <span
                      className={r.wins > 0 ? "font-bold" : undefined}
                      style={r.wins > 0 ? { color: "var(--good)" } : undefined}
                    >
                      中{r.wins}
                    </span>
                    {" · 未"}
                    {r.losses}
                    {" · "}
                    <span
                      className={r.pending > 0 ? "font-semibold" : undefined}
                      style={r.pending > 0 ? { color: "var(--amber)" } : undefined}
                    >
                      待{r.pending}
                    </span>
                  </span>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </div>
  );
}

// --- 历史战绩 · 日历视图 ----------------------------------------------
// Replaces the 今日战绩 area when the 历史 entry is tapped; 返回今日
// brings the today clusters back. Two calibers over the same calendar
// skeleton: 按次数 (confirmed joins per day, split by phone) and
// 按奖品 (that day's prizes as small pills). Only confirmed joins
// with a readable prize count, in both modes — 状态不明 and
// prize-unread confirmed rounds never enter these numbers, so
// today's calendar number can be lower than 今日战绩's 已确认
// (score.confirmed, all confirmed). Prize names are the data
// layer's short names (i17 / i17pro / i18 / iduo / 华为 / 红米 /
// 小米 / iPad / MacBook / 平板） and are shown exactly as given. Days the data
// layer has no record for (including future dates) show the date
// only, weakened; nothing is filled in or estimated. A phone missing
// from a day's split had no record that day (小米 starts 2026-12-16),
// which is not a recorded zero, so no line is shown for it.
type HistoryMode = "count" | "prize";
const HISTORY_WEEKDAYS = ["一", "二", "三", "四", "五", "六", "日"];
const HISTORY_DEVICE_DOT: Record<string, string> = {
  huawei: "var(--good)",
  xiaomi: "var(--amber)",
  iphone: "var(--accent)",
};
const HISTORY_DEVICE_SHORT: Record<string, string> = {
  huawei: "华",
  xiaomi: "小",
  iphone: "iPhone",
};

function HistoryCalendarPanel({
  history,
  now,
  mode,
  onModeChange,
  month,
  onMonthChange,
  onBack,
}: {
  history: Board["historyCalendar"] | null | undefined;
  now: number;
  mode: HistoryMode;
  onModeChange: (mode: HistoryMode) => void;
  // "YYYY-MM" being viewed; null opens on today's month.
  month: string | null;
  onMonthChange: (month: string) => void;
  onBack: () => void;
}) {
  const available = history?.available === true;
  const todayKey = history?.today ?? shanghaiDayKey(now);
  const viewMonth = month ?? todayKey.slice(0, 7);
  const [year = 2026, monthNum = 1] = viewMonth.split("-").map(Number);
  const leadingBlanks = (new Date(year, monthNum - 1, 1).getDay() + 6) % 7;
  const daysInMonth = new Date(year, monthNum, 0).getDate();
  const trailingBlanks =
    (7 - ((leadingBlanks + daysInMonth) % 7)) % 7;
  const byDate = new Map((history?.days ?? []).map((d) => [d.date, d]));
  const shiftMonth = (delta: number) => {
    const next = new Date(year, monthNum - 1 + delta, 1);
    onMonthChange(
      `${next.getFullYear()}-${pad(next.getMonth() + 1)}`,
    );
  };
  return (
    <div>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1.5">
        <h2 className="shrink-0 text-[15px] font-bold">历史战绩</h2>
        <Segmented
          ariaLabel="切换历史战绩汇总方式"
          value={mode}
          onChange={onModeChange}
          className="flex-none"
          options={[
            { value: "count", label: "按次数" },
            { value: "prize", label: "按奖品" },
          ]}
        />
        <button
          type="button"
          onClick={onBack}
          className="ml-auto h-8 min-h-8 shrink-0 rounded-full px-2 text-[13px] font-semibold text-[var(--accent)]"
        >
          返回今日
        </button>
      </div>
      {!available ? (
        <p className="mt-2 text-[12.5px] leading-relaxed text-[var(--dim)]">
          历史战绩暂时读不到。
        </p>
      ) : (
        <>
          <div className="mt-1 flex items-center justify-center gap-1">
            <button
              type="button"
              aria-label="上一月"
              onClick={() => shiftMonth(-1)}
              className="h-8 min-h-8 w-8 shrink-0 rounded-full text-[16px] leading-none text-[var(--dim)]"
            >
              ‹
            </button>
            <span className="min-w-[92px] text-center text-[14px] font-bold tabular-nums">
              {year}年{monthNum}月
            </span>
            <button
              type="button"
              aria-label="下一月"
              onClick={() => shiftMonth(1)}
              className="h-8 min-h-8 w-8 shrink-0 rounded-full text-[16px] leading-none text-[var(--dim)]"
            >
              ›
            </button>
          </div>
          <div
            aria-hidden="true"
            className="mt-0.5 grid grid-cols-7 text-center text-[11px] text-[var(--faint)]"
          >
            {HISTORY_WEEKDAYS.map((day) => (
              <span key={day} className="py-0.5">
                {day}
              </span>
            ))}
          </div>
          <div className="grid grid-cols-7 gap-1">
            {Array.from({ length: leadingBlanks }, (_, i) => (
              <div
                key={`lead-${i}`}
                aria-hidden="true"
                className="min-h-[54px] rounded-lg bg-[var(--gray-soft)] lg:min-h-[60px]"
              />
            ))}
            {Array.from({ length: daysInMonth }, (_, i) => i + 1).map(
              (dayNum) => {
                const dateKey = `${year}-${pad(monthNum)}-${pad(dayNum)}`;
                const day = byDate.get(dateKey);
                const isToday = dateKey === todayKey;
                const visiblePrizes = day?.prizes.slice(0, 4) ?? [];
                const hiddenPrizes =
                  (day?.prizes.length ?? 0) - visiblePrizes.length;
                return (
                  <div
                    key={dateKey}
                    aria-label={
                      day
                        ? `${monthNum}月${dayNum}日，确认参加成功且奖品读清 ${day.confirmed} 次${day.devices
                            .map((d) => `，${d.label} ${d.count} 次`)
                            .join("")}`
                        : `${monthNum}月${dayNum}日，无记录`
                    }
                    className={`min-h-[54px] rounded-lg border px-1 py-1 lg:min-h-[60px] ${
                      isToday
                        ? "border-[var(--accent)] bg-[var(--wait-soft)]"
                        : day
                          ? "border-[var(--border)] bg-[var(--gray-soft)]"
                          : "border-[var(--border)]"
                    }`}
                  >
                    <p
                      className={`text-[12px] font-semibold leading-tight tabular-nums ${
                        isToday
                          ? "text-[var(--accent)]"
                          : day
                            ? "text-[var(--text)]"
                            : "text-[var(--faint)]"
                      }`}
                    >
                      {dayNum}
                      {isToday && (
                        <span className="ml-0.5 text-[10px] font-semibold">
                          今天
                        </span>
                      )}
                    </p>
                    {day &&
                      (mode === "count" ? (
                        <>
                          <p className="mt-0.5 text-[11px] font-bold leading-tight tabular-nums">
                            确认 {day.confirmed}
                          </p>
                          {day.devices.map((d) => (
                            <p
                              key={d.key}
                              className="mt-px flex items-center gap-1 text-[10.5px] leading-tight tabular-nums text-[var(--dim)]"
                            >
                              <span
                                aria-hidden="true"
                                className="h-1.5 w-1.5 shrink-0 rounded-full"
                                style={{
                                  background:
                                    HISTORY_DEVICE_DOT[d.key] ??
                                    "var(--faint)",
                                }}
                              />
                              <span className="whitespace-nowrap">
                                {d.label} {d.count}
                              </span>
                            </p>
                          ))}
                        </>
                      ) : (
                        <>
                          <div className="mt-0.5 flex flex-wrap gap-0.5">
                            {visiblePrizes.map((p) => (
                              <span
                                key={p.prize}
                                className="inline-block rounded-full border border-[var(--border)] bg-[var(--surface)] px-1 py-px text-[10px] leading-tight tabular-nums text-[var(--dim)]"
                              >
                                {p.prize}{" "}
                                <span className="font-bold text-[var(--text)]">
                                  ×{p.count}
                                </span>
                              </span>
                            ))}
                            {hiddenPrizes > 0 && (
                              <span className="inline-block px-0.5 py-px text-[10px] leading-tight text-[var(--faint)]">
                                另{hiddenPrizes}类
                              </span>
                            )}
                          </div>
                          {day.devices.length > 0 && (
                            <p className="mt-0.5 text-[10.5px] leading-tight tabular-nums text-[var(--faint)]">
                              {day.devices
                                .map(
                                  (d) =>
                                    `${HISTORY_DEVICE_SHORT[d.key] ?? d.label} ${d.count}`,
                                )
                                .join(" · ")}
                            </p>
                          )}
                        </>
                      ))}
                  </div>
                );
              },
            )}
            {Array.from({ length: trailingBlanks }, (_, i) => (
              <div
                key={`trail-${i}`}
                aria-hidden="true"
                className="min-h-[54px] rounded-lg bg-[var(--gray-soft)] lg:min-h-[60px]"
              />
            ))}
          </div>
          <p className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[11px] leading-snug text-[var(--faint)]">
            {mode === "count" && (
              <>
                <span className="flex items-center gap-1">
                  <span
                    aria-hidden="true"
                    className="h-1.5 w-1.5 rounded-full"
                    style={{ background: "var(--good)" }}
                  />
                  华为
                </span>
                <span className="flex items-center gap-1">
                  <span
                    aria-hidden="true"
                    className="h-1.5 w-1.5 rounded-full"
                    style={{ background: "var(--amber)" }}
                  />
                  小米
                </span>
                <span>仅确认参加成功且奖品读清，不含状态不明</span>
              </>
            )}
            {mode === "prize" && (
              <span>
                仅确认参加成功且奖品读清的奖品汇总，不含状态不明
              </span>
            )}
          </p>
        </>
      )}
    </div>
  );
}

function TodayRecordSection({
  devices,
  now,
  selectedKey,
  history,
  mobile = false,
}: {
  devices: DeviceBoard[];
  now: number;
  selectedKey: string | null;
  history: Board["historyCalendar"] | null | undefined;
  // Phone fold: clusters only — the fold summary carries the totals.
  mobile?: boolean;
}) {
  // 历史战绩日历 replaces this area in place; mode/month survive the
  // trip back to 今日 so reopening lands where the reader left off.
  const [showHistory, setShowHistory] = useState(false);
  const [historyMode, setHistoryMode] = useState<HistoryMode>("count");
  const [historyMonth, setHistoryMonth] = useState<string | null>(null);
  const counted = devices.filter(
    (d) => d.noRecord || (d.hasData && !isStaleDay(d, now)),
  );
  const totals = {
    total: counted.reduce((s, d) => s + d.todayRecord.total, 0),
    confirmed: counted.reduce((s, d) => s + d.todayRecord.confirmed, 0),
    wins: counted.reduce((s, d) => s + d.todayRecord.wins, 0),
  };
  const incomplete = devices.some(
    (d) =>
      d.hasData &&
      !d.noRecord &&
      (isStaleDay(d, now) || d.todayComplete === false || d.actionsError),
  );
  if (showHistory) {
    return (
      <section
        aria-label="历史战绩日历"
        className={
          mobile
            ? "flex flex-col gap-2"
            : `${cardCls} flex min-h-0 flex-col px-3.5 py-2.5`
        }
      >
        <HistoryCalendarPanel
          history={history}
          now={now}
          mode={historyMode}
          onModeChange={setHistoryMode}
          month={historyMonth}
          onMonthChange={setHistoryMonth}
          onBack={() => setShowHistory(false)}
        />
      </section>
    );
  }
  const historyEntry = (
    <button
      type="button"
      aria-label="查看历史战绩"
      onClick={() => setShowHistory(true)}
      className="h-8 min-h-8 shrink-0 self-center rounded-full bg-[var(--track)] px-3 text-[12px] font-semibold text-[var(--text)]"
    >
      历史
    </button>
  );
  return (
    <section
      aria-label="今日战绩，全部奖品"
      className={
        mobile
          ? "flex flex-col gap-2"
          : `${cardCls} flex min-h-0 flex-col px-3.5 py-2.5`
      }
    >
      {mobile && (
        <div className="flex items-center justify-between gap-2">
          <span className="text-[11.5px] text-[var(--faint)]">
            全部奖品 · 每台分开
          </span>
          {historyEntry}
        </div>
      )}
      {!mobile && (
        <>
          <div className="flex items-baseline gap-2">
            <h2 className="shrink-0 text-[15px] font-bold">今日战绩</h2>
            <span className="min-w-0 flex-1 truncate text-[12px] text-[var(--faint)]">
              全部奖品口径 · 每台分开 · 按奖品内容
            </span>
            {historyEntry}
          </div>
          <div className="mt-2 grid grid-cols-3 gap-2">
            {(
              [
                ["参加台次", totals.total],
                ["已确认", totals.confirmed],
                ["中奖", totals.wins],
              ] as const
            ).map(([label, value]) => (
              <div
                key={label}
                className="rounded-xl bg-[var(--gray-soft)] px-2 py-1.5 text-center"
              >
                <p
                  className="text-[20px] font-bold leading-none tabular-nums"
                  style={
                    label === "中奖" && value > 0
                      ? { color: "var(--good)" }
                      : undefined
                  }
                >
                  {value}
                </p>
                <p className="mt-1 text-[11px] text-[var(--dim)]">
                  {label}
                  {label === "参加台次" && incomplete ? "（不完整）" : ""}
                </p>
              </div>
            ))}
          </div>
        </>
      )}
      <div
        className={
          mobile
            ? "flex flex-col gap-1.5"
            : "mt-2 grid grid-cols-2 items-start gap-1.5"
        }
      >
        {devices.map((d) => (
          <div
            key={d.key}
            className={!mobile && d.noRecord ? "col-span-2" : undefined}
          >
            <RecordDeviceBlock
              d={d}
              now={now}
              selected={selectedKey === d.key}
              capacity={mobile ? 99 : 6}
            />
          </div>
        ))}
      </div>
      <p className="mt-auto pt-1.5 text-[10.5px] leading-snug text-[var(--faint)]">
        {mobile ? "全部奖品 · " : ""}已确认含奖品没读清的，历史日历只算读清的，可差几轮；状态不明=参加台次−已确认；中+未+待=参加台次
      </p>
    </section>
  );
}

// Bottom strip: today's joined rounds across the phones in view, newest
// first. Its height follows the viewport and the row count adapts to the
// measured list height (3–6 rows); the rest is counted in the header.
function TodaySection({
  devices,
  scope,
  multi,
  now,
  onOpenShot,
  compact = false,
  embedded = false,
  rowLimit,
}: {
  devices: DeviceBoard[];
  scope: Scope;
  multi: boolean;
  now: number;
  onOpenShot: (open: OpenShot) => void;
  compact?: boolean;
  // Phone fold: rows only — the fold's summary line is the header,
  // and staleness is already said once in the top banner.
  embedded?: boolean;
  rowLimit?: number;
}) {
  const { ref, height } = useMeasuredHeight(162);
  // Crossed midnight on a long-open (possibly offline) page: a device
  // whose statistics belong to another day contributes nothing to
  // today's rows or counts — old rows are filtered out, not merely
  // footnoted. The server blanks them at fetch time; this covers the
  // page aging past midnight without a successful refetch.
  const staleDayDevices = devices.filter(
    (d) => d.hasData && !d.noRecord && isStaleDay(d, now),
  );
  const currentDevices = devices.filter((d) => !isStaleDay(d, now));
  const rows = currentDevices
    .flatMap((d) =>
      d.todayRounds
        .filter((r) => inScope(r.prize, scope))
        .map((r) => ({ ...r, deviceLabel: d.label })),
    )
    .sort(
      (a, b) =>
        (a.drawAt < b.drawAt ? 1 : a.drawAt > b.drawAt ? -1 : 0) ||
        a.deviceLabel.localeCompare(b.deviceLabel, "zh-CN"),
    );
  // Rows carry each round's join-screenshot thumbnail, so a row is
  // taller than the old text-only strip; the count adapts to the
  // measured list height and the rest is counted in the header.
  // Phone: exactly the three most recent rounds at a fixed row
  // height — more rows pushed the core status off one screen, and
  // stretched rows only added blank space.
  // Desktop: this panel fills the rest of the main column, so show
  // as many rows as its measured height holds (typically 8–12) at a
  // fixed 44px row — never two rows floating in a tall empty strip.
  const capacity =
    rowLimit ??
    (compact ? 3 : Math.min(20, Math.max(2, Math.floor(height / 40) * 2)));
  const visible = Math.min(rows.length, capacity);
  const hidden = rows.length - visible;

  return (
    <section
      className={
        embedded
          ? "flex min-h-0 flex-col"
          : `${cardCls} flex min-h-0 flex-col overflow-hidden px-2.5 py-1.5 lg:px-3 lg:py-2 ${compact ? "shrink-0" : "flex-1"}`
      }
    >
      {!embedded && (
      <div className="flex items-baseline gap-2">
        <h2 className="shrink-0 text-[15px] font-bold">
          {staleDayDevices.length > 0
            ? "今日记录 · 昨日旧记录未计入"
            : "今日记录"}
        </h2>
        <span className="hidden min-w-0 flex-1 truncate text-[12px] text-[var(--faint)] lg:block">
          点成功截图看大图 · 状态不明暂无成功截图
        </span>
        <p className="min-w-0 flex-1 truncate text-right text-[11.5px] tabular-nums text-[var(--faint)] lg:flex-none">
          {scope === "all" ? "全部奖品" : "只看 iPhone 奖品"} · 最近 {visible} 条 / 共 {rows.length} 条
        </p>
      </div>
      )}
      {!embedded && staleDayDevices.map((d) => (
        <p
          key={d.key}
          className="truncate text-[11px] font-medium leading-[15px] text-[var(--bad)]"
        >
          {staleDayNote(d)}
        </p>
      ))}
      <div ref={ref} className="min-h-0 flex-1">
        {rows.length > 0 ? (
          <ul
            className={`flex flex-col divide-y divide-[var(--border)] ${compact ? "" : "h-full lg:grid lg:grid-cols-2 lg:content-start lg:gap-x-8 lg:divide-y-0"}`}
            // Desktop two columns fill down the left column first, so
            // the visual order, the DOM order and the screenshot
            // order are the same chronological sequence — a row's
            // picture can never be read as the neighbouring row's.
            style={
              compact
                ? undefined
                : {
                    gridAutoFlow: "column",
                    gridTemplateRows: `repeat(${Math.max(1, Math.ceil(visible / 2))}, 40px)`,
                  }
            }
          >
            {rows.slice(0, visible).map((r, i) => (
              <li
                key={`${r.deviceLabel}|${r.room}|${r.drawHms}|${i}`}
                className={`flex items-center gap-2 text-xs lg:h-[40px] lg:flex-none lg:border-b lg:border-[var(--border)] ${compact ? "h-[42px] shrink-0" : "min-h-[26px] flex-1"}`}
              >
                {/* Desktop: screenshot first, then time / phone pill /
                    room / prize / result. Phone: same pieces, the
                    screenshot last so the text reads first. */}
                <span className="order-5 flex w-[42px] shrink-0 justify-center lg:order-1 lg:w-[48px]">
                  {r.shot && r.confirmed ? (
                    <ShotThumb
                      shot={r.shot}
                      label={`${r.deviceLabel} ${r.room} ${r.drawHms.slice(0, 5)}开奖`}
                      boxClass="h-9 w-[18px] lg:h-9 lg:w-[20px]"
                      placeholderText="读取中"
                      onOpen={onOpenShot}
                    />
                  ) : (
                    // Same words on phone and desktop: a 状态不明 /
                    // 核验未确认 round shows 暂无成功截图 and no
                    // picture at all (2026-12-19 user: 未确认就不要
                    // 放图 — the unconfirmed screenshot is never
                    // rendered; hasUnconfirmedShot only picks this
                    // label, e.g. a popup-confirmed round whose
                    // verification failed), a confirmed round with
                    // no matched picture shows 暂无截图.
                    <span className="flex h-9 items-center justify-center text-center text-[10px] leading-tight text-[var(--faint)] opacity-70">
                      {r.confirmed && !r.hasUnconfirmedShot ? (
                        "暂无截图"
                      ) : (
                        <>
                          暂无成功
                          <br />
                          截图
                        </>
                      )}
                    </span>
                  )}
                </span>
                <span className="order-1 w-[34px] shrink-0 tabular-nums text-[var(--faint)] lg:order-2 lg:w-[40px] lg:text-[13px]">
                  {r.drawHms.slice(0, 5)}
                </span>
                {multi && (
                  <span className="order-2 w-10 shrink-0 whitespace-nowrap text-[var(--dim)] lg:order-3 lg:w-auto lg:rounded-full lg:bg-[var(--gray-soft)] lg:px-2 lg:py-0.5 lg:text-[11.5px] lg:font-medium">
                    {r.deviceLabel}
                  </span>
                )}
                {/* Phone: room over prize, each its own line, so
                    neither is squeezed; desktop keeps one line. */}
                <span className="order-3 min-w-0 flex-1 lg:order-4 lg:flex lg:items-center lg:gap-2.5">
                  <span className="block truncate font-semibold lg:w-[140px] lg:shrink-0 lg:text-[13.5px]">
                    {r.room}
                  </span>
                  <span className="block truncate text-[11px] text-[var(--dim)] lg:min-w-0 lg:flex-1 lg:text-[12.5px]">
                    {formatPrize(r.prize)}
                  </span>
                </span>
                <span className="order-4 shrink-0 lg:order-5">
                  {!r.confirmed ? (
                    <span className="whitespace-nowrap text-right text-[11px] font-medium leading-tight lg:text-xs">
                      <span className="text-[var(--amber)]">状态不明</span>
                      <span className="text-[var(--faint)] lg:hidden">·</span>
                      <span className="hidden lg:inline"> </span>
                      <span
                        className={`inline lg:block ${
                          r.resultText.includes("待查")
                            ? "text-[var(--amber)]"
                            : "text-[var(--dim)]"
                        }`}
                      >
                        {r.resultText}
                      </span>
                    </span>
                  ) : r.resultText === "中奖了" ? (
                    <span className="rounded-full bg-[var(--good-soft)] px-1.5 py-px text-[11.5px] font-semibold text-[var(--good)]">
                      中奖了
                    </span>
                  ) : (
                    <span
                      className={`font-medium ${
                        r.resultText.includes("待查")
                          ? "text-[var(--amber)]"
                          : r.resultText.includes("等")
                            ? "text-[var(--wait)]"
                            : "text-[var(--dim)]"
                      }`}
                    >
                      {r.resultText}
                    </span>
                  )}
                </span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="pt-1 text-xs text-[var(--dim)]">
            {staleDayDevices.length > 0 && currentDevices.length === 0
              ? "今日记录还没读到，昨日旧记录不算今日。"
              : scope === "iphone"
                ? "今天还没有 iPhone 奖品参加记录。"
                : "今天还没有参加记录。"}
          </p>
        )}
        {embedded && hidden > 0 && (
          <p className="pt-1.5 text-[11.5px] text-[var(--faint)]">
            另有 {hidden} 条更早的记录
          </p>
        )}
      </div>
    </section>
  );
}

// A refresh that hangs must not freeze the board: after 12s the attempt
// counts as failed (the 1s tick keeps aging everything on screen), and
// a late response is dropped by the servedAt monotonic guard below.
// The manual 「重新获取」 gets longer: the server asks the collector
// for one fetch and waits up to ~25s for the new snapshot to land,
// so its timeout must clear that wait.
const FETCH_TIMEOUT_MS = 12_000;
const MANUAL_FETCH_TIMEOUT_MS = 35_000;
function withTimeout<T>(
  promise: Promise<T>,
  timeoutMs: number = FETCH_TIMEOUT_MS,
): Promise<T> {
  return Promise.race([
    promise,
    new Promise<never>((_, reject) =>
      setTimeout(() => reject(new Error("读取超时")), timeoutMs),
    ),
  ]);
}

export function App() {
  const queryClient = useQueryClient();
  // Clock correction: servedAt (server time) vs when the response landed
  // here. All ages/countdowns use corrected now, so a skewed phone
  // clock cannot make an old record look fresh (or vice versa).
  const clockOffsetRef = useRef(0);
  const [now, setNow] = useState(() => Date.now());
  // The 1-second tick runs no matter what the refresh is doing —
  // failed, hung, offline — so record ages and the stale banner keep
  // growing on a long-open page instead of freezing at last fetch.
  useEffect(() => {
    const tick = () => setNow(Date.now() + clockOffsetRef.current);
    tick();
    const t = setInterval(tick, 1000);
    return () => clearInterval(t);
  }, []);

  // The refresh scheduler below owns every board fetch (first load,
  // 15s cadence inside golden periods, failure backoff), so the
  // query itself never fetches
  // on its own: no interval, no built-in retry, no focus/reconnect
  // refetch racing the scheduler. Single-flight is enforced by
  // inFlightRef — a new attempt never starts while one is running.
  const board = useQuery({
    queryKey: ["board"],
    queryFn: async () => {
      const data = await withTimeout(api.getBoard({}));
      // 防旧响应覆盖： a slow earlier response must never replace newer
      // data already on screen.
      const cached = queryClient.getQueryData<typeof data>(["board"]);
      if (cached && data.servedAt < cached.servedAt) return cached;
      return data;
    },
    enabled: false,
    retry: false,
    refetchOnReconnect: false,
    refetchOnWindowFocus: false,
  });

  // Refresh failure recovery (2026-12-18: twice in one evening an
  // open page sat on old data for 10+ minutes during a redeploy
  // while collection kept running). Transient failures retry with
  // 5/10/20/30s backoff forever; permanent-looking failures (the
  // redeploy 404 latch, schema/auth mismatch — retrying the same
  // page can never succeed) reload the page once after 30s to pick
  // up the current bundle, at most once per 2 minutes. See
  // boardRefresh.ts for the rules.
  const [retryState, setRetryState] = useState<{
    failures: number;
    nextRetryAtMs: number | null;
    inFlight: boolean;
    reloading: boolean;
  }>({ failures: 0, nextRetryAtMs: null, inFlight: false, reloading: false });
  // Browser offline flag (online/offline events below). A successful
  // data request also clears it in registerSuccess: the browser does
  // not always fire an "online" event when connectivity returns
  // (2026-12-18 22:49 the data had advanced to 22:49:49 while the
  // banner still said 页面断网）, and a request that just succeeded is
  // direct proof the page is not offline.
  const [offline, setOffline] = useState(
    () => typeof navigator !== "undefined" && !navigator.onLine,
  );
  const failuresRef = useRef(0);
  const firstFailureAtRef = useRef<number | null>(null);
  const inFlightRef = useRef(false);
  const timerRef = useRef<number | null>(null);
  const mountedRef = useRef(false);
  const lastSuccessAtRef = useRef<number | null>(null);
  const boardRefetchRef = useRef(board.refetch);

  const clearTimer = () => {
    if (timerRef.current != null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  };
  // Schedule the next attempt; returns its corrected-clock instant
  // for the banner countdown.
  const schedule = (delayMs: number): number => {
    clearTimer();
    const nextRetryAtMs = Date.now() + clockOffsetRef.current + delayMs;
    timerRef.current = window.setTimeout(() => {
      timerRef.current = null;
      void attemptRef.current();
    }, delayMs);
    return nextRetryAtMs;
  };
  const registerSuccess = () => {
    failuresRef.current = 0;
    firstFailureAtRef.current = null;
    // Any successful data request proves connectivity, even when the
    // browser never fired an "online" event — clear the 页面断网
    // banner state together with the failure count.
    setOffline(false);
    lastSuccessAtRef.current = Date.now();
    // Golden period: keep the 15s cadence. Off-golden the collector
    // is not fetching, so automatic re-reads stop (manual
    // 「重新获取」 only) and the page wakes itself when the next
    // golden period starts.
    const correctedNow = Date.now() + clockOffsetRef.current;
    const nextRetryAtMs = schedule(
      isGoldenPeriod(correctedNow)
        ? NORMAL_REFRESH_MS
        : msUntilGoldenStart(correctedNow) + 1_000,
    );
    setRetryState({
      failures: 0,
      nextRetryAtMs,
      inFlight: false,
      reloading: false,
    });
  };
  const registerFailure = (error: unknown) => {
    failuresRef.current += 1;
    if (firstFailureAtRef.current == null) {
      firstFailureAtRef.current = Date.now();
    }
    let lastReloadAtMs: number | null = null;
    try {
      const raw = window.sessionStorage.getItem(RELOAD_STORAGE_KEY);
      const parsed = raw == null ? NaN : Number(raw);
      lastReloadAtMs = Number.isFinite(parsed) ? parsed : null;
    } catch {
      lastReloadAtMs = null;
    }
    if (
      shouldAutoReload({
        status: errorStatus(error),
        firstFailureAtMs: firstFailureAtRef.current,
        nowMs: Date.now(),
        lastReloadAtMs,
        visible: document.visibilityState === "visible",
      })
    ) {
      try {
        window.sessionStorage.setItem(
          RELOAD_STORAGE_KEY,
          String(Date.now()),
        );
      } catch {
        // Storage unavailable: the reload still happens once now;
        // without the timestamp a later page could reload again
        // sooner than the cooldown, which the 30s continuous-failure
        // requirement still bounds.
      }
      clearTimer();
      setRetryState({
        failures: failuresRef.current,
        nextRetryAtMs: null,
        inFlight: false,
        reloading: true,
      });
      window.setTimeout(() => window.location.reload(), 600);
      return;
    }
    const nextRetryAtMs = schedule(retryDelayMs(failuresRef.current));
    setRetryState({
      failures: failuresRef.current,
      nextRetryAtMs,
      inFlight: false,
      reloading: false,
    });
  };
  const attempt = async (): Promise<void> => {
    if (inFlightRef.current) return;
    // A normal-cadence attempt that lands after the golden period
    // ended does not fetch: off-golden only the manual button
    // refreshes. First load (nothing read yet) and failure retries
    // still fetch in any period. Sleep until the next golden start.
    const correctedNow = Date.now() + clockOffsetRef.current;
    if (
      failuresRef.current === 0 &&
      lastSuccessAtRef.current != null &&
      !isGoldenPeriod(correctedNow)
    ) {
      const nextRetryAtMs = schedule(
        msUntilGoldenStart(correctedNow) + 1_000,
      );
      setRetryState({
        failures: 0,
        nextRetryAtMs,
        inFlight: false,
        reloading: false,
      });
      return;
    }
    clearTimer();
    inFlightRef.current = true;
    setRetryState((s) => ({ ...s, inFlight: true, nextRetryAtMs: null }));
    let ok = false;
    let failure: unknown = null;
    try {
      const result = await boardRefetchRef.current();
      ok = !result.isError;
      failure = result.error;
    } catch (error) {
      failure = error;
    }
    inFlightRef.current = false;
    if (!mountedRef.current) return;
    if (ok) registerSuccess();
    else registerFailure(failure);
  };
  const attemptRef = useRef(attempt);
  useEffect(() => {
    attemptRef.current = attempt;
    boardRefetchRef.current = board.refetch;
  });

  // First load + scheduler lifetime.
  useEffect(() => {
    mountedRef.current = true;
    void attemptRef.current();
    return () => {
      mountedRef.current = false;
      clearTimer();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // A success that landed outside the scheduler (manual refresh,
  // host invalidation) also clears the failure state — and the
  // offline flag, which can be set with zero recorded failures —
  // and restores the normal cadence. Keyed on dataUpdatedAt only:
  // adding `offline` to the deps would clear the banner the moment
  // it appears, before any request has succeeded.
  useEffect(() => {
    if (
      board.dataUpdatedAt > 0 &&
      (failuresRef.current > 0 || offline) &&
      !inFlightRef.current
    ) {
      registerSuccess();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [board.dataUpdatedAt]);

  // Manual refresh shares the scheduler's single-flight lock: it
  // occupies inFlightRef while running (so a timer/visibility retry
  // cannot stack a second request), and the button checks the same
  // ref before starting (so it cannot stack onto a scheduled
  // attempt). Its outcome feeds the same success/failure handling.
  const refresh = useMutation({
    // manual:true is what makes the collector fetch once
    // off-golden; the scheduled 2-minute refreshBoard call never
    // carries it and so never triggers a fetch.
    mutationFn: () =>
      withTimeout(api.refreshBoard({ manual: true }), MANUAL_FETCH_TIMEOUT_MS),
    onMutate: () => {
      clearTimer();
      inFlightRef.current = true;
      setRetryState((s) => ({ ...s, inFlight: true, nextRetryAtMs: null }));
    },
    onError: (error) => {
      inFlightRef.current = false;
      registerFailure(error);
    },
    onSuccess: (data) => {
      inFlightRef.current = false;
      const cached = queryClient.getQueryData<typeof data>(["board"]);
      if (!cached || data.servedAt >= cached.servedAt) {
        queryClient.setQueryData(["board"], data);
      }
      registerSuccess();
    },
  });

  const data = board.data;
  useEffect(() => {
    if (data?.servedAt && board.dataUpdatedAt) {
      clockOffsetRef.current = data.servedAt - board.dataUpdatedAt;
      setNow(Date.now() + clockOffsetRef.current);
    }
  }, [data?.servedAt, board.dataUpdatedAt]);

  // Offline events + immediate retry on reconnect / returning to the
  // page, so recovery never waits out the backoff timer (background
  // timers are throttled on phones) and never needs a manual reload.
  // (The offline state itself is declared with the scheduler above,
  // because registerSuccess clears it on any successful request.)
  useEffect(() => {
    const attemptIfDue = () => {
      if (inFlightRef.current) return;
      const last = lastSuccessAtRef.current;
      // Returning to the page refreshes at once inside a golden
      // period; off-golden it does not — manual button only —
      // unless a failure is still being recovered or nothing has
      // loaded yet.
      if (
        failuresRef.current > 0 ||
        last == null ||
        (isGoldenPeriod(Date.now() + clockOffsetRef.current) &&
          Date.now() - last >= NORMAL_REFRESH_MS)
      ) {
        void attemptRef.current();
      }
    };
    const goOnline = () => {
      setOffline(false);
      attemptIfDue();
    };
    const goOffline = () => setOffline(true);
    const onVisible = () => {
      if (document.visibilityState === "visible") {
        setNow(Date.now() + clockOffsetRef.current);
        attemptIfDue();
      }
    };
    window.addEventListener("online", goOnline);
    window.addEventListener("offline", goOffline);
    window.addEventListener("focus", attemptIfDue);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.removeEventListener("online", goOnline);
      window.removeEventListener("offline", goOffline);
      window.removeEventListener("focus", attemptIfDue);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, []);

  // How long since the page last fetched successfully; only surfaced
  // once it is clearly overdue (two missed cycles), so normal jitter
  // does not flash a warning. Off-golden the page is not supposed to
  // fetch at all, so no age is ever overdue there.
  const refreshAgeMs =
    board.dataUpdatedAt > 0
      ? now - (board.dataUpdatedAt + clockOffsetRef.current)
      : null;
  const refreshOverdueMs =
    refreshAgeMs != null && refreshAgeMs > 35_000 && isGoldenPeriod(now)
      ? refreshAgeMs
      : null;
  // Banner retry line: present from the first failed refresh until a
  // success clears it, with the countdown recomputed every tick.
  const retryNotice: RetryNotice | null =
    retryState.failures > 0
      ? {
          failures: retryState.failures,
          nextInSec:
            retryState.nextRetryAtMs != null
              ? Math.max(
                  0,
                  Math.ceil((retryState.nextRetryAtMs - now) / 1000),
                )
              : null,
          inFlight: retryState.inFlight,
          reloading: retryState.reloading,
          lastSuccessHms:
            board.dataUpdatedAt > 0
              ? hmsOfMs(board.dataUpdatedAt + clockOffsetRef.current)
              : null,
          ageMs: refreshAgeMs,
        }
      : null;

  // Which view: "overview" (all three phones) or one phone's key.
  // Persisted in sessionStorage so an automatic stale-page reload
  // lands back on the same view instead of resetting the board.
  const [view, setView] = useState<string>(() => {
    try {
      return window.sessionStorage.getItem("board-view") ?? "overview";
    } catch {
      return "overview";
    }
  });
  // Prize scope: iPhone prizes only by default （只看 iPhone 奖品）,
  // or every prize in the records.
  const [scope, setScope] = useState<Scope>(() => {
    try {
      return window.sessionStorage.getItem("board-scope") === "all"
        ? "all"
        : "iphone";
    } catch {
      return "iphone";
    }
  });
  useEffect(() => {
    try {
      window.sessionStorage.setItem("board-view", view);
      window.sessionStorage.setItem("board-scope", scope);
    } catch {
      // Storage unavailable: view/scope simply reset on reload.
    }
  }, [view, scope]);
  const devices = data?.devices ?? [];
  const multi = devices.length > 1;
  const selected = devices.find((d) => d.key === view) ?? null;
  const activeView = !multi ? (devices[0]?.key ?? "overview") : selected ? view : "overview";
  const activeDevice =
    activeView === "overview"
      ? null
      : (devices.find((d) => d.key === activeView) ?? devices[0] ?? null);
  // The shared discovered section is the same merged list in every view
  // （总览 / 华为 / 小米 / iPhone）: all phones' discovered-not-joined rounds,
  // deduped, with discovery and claim markers.
  const sharedRounds = sharedDiscovered(devices, now, scope);
  const todayDevices = activeDevice ? [activeDevice] : devices;
  // Phone hero: the nearest known round is the page's one protagonist.
  // 总览 keeps the merged three-phones caliber; the single-phone view
  // headlines only that phone's own rounds (guard / joining / its
  // queue). The joinable list below the hero is the full shared list
  // in every view (single-phone included), at least four rows when
  // four are known, each row naming who discovered it and who is
  // going — the other phone's finds live there, labeled, never as
  // the big countdown.
  const ownSharedRounds = activeDevice
    ? sharedRounds.filter((r) => roundInvolves(r, activeDevice.label))
    : sharedRounds;
  const hero = computeHero(todayDevices, ownSharedRounds, now, scope);
  // The big countdown card only expands for a joined/joining guard
  // round; an unjoined nearest round lives solely as the first row of
  // 接下来可参加 (the protagonist), never duplicated above it.
  const heroExpanded =
    hero != null && (hero.joinedBy.length > 0 || hero.joiningBy.length > 0);
  const heroForList = heroExpanded ? hero : null;
  const pageStale = offline || refreshOverdueMs != null;
  // Fold summaries: the numbers a glance needs, detail on tap.
  // 战绩 summary is the three-phones total; 记录 summary is the most
  // recent round with its screenshot thumbnail.
  const recordDevices = devices.filter((d) => !isStaleDay(d, now));
  const recordSummary =
    `参加 ${recordDevices.reduce((sum, d) => sum + d.todayRecord.total, 0)}` +
    ` · 已确认 ${recordDevices.reduce((sum, d) => sum + d.todayRecord.confirmed, 0)}` +
    ` · 中奖 ${recordDevices.reduce((sum, d) => sum + d.todayRecord.wins, 0)}` +
    ` · 待查 ${recordDevices.reduce((sum, d) => sum + d.todayRecord.pending, 0)}` +
    (devices.some((d) => d.hasData && !d.noRecord && isStaleDay(d, now))
      ? " · 有一台今日没读到"
      : recordDevices.some(
            (d) =>
              d.hasData &&
              !d.noRecord &&
              (d.todayComplete === false || d.actionsError),
          )
        ? " · 今日数不完整"
        : "");
  const latestRound = todayDevices
    .filter((d) => !isStaleDay(d, now))
    .flatMap((d) =>
      d.todayRounds
        .filter((r) => inScope(r.prize, scope))
        .map((r) => ({ ...r, deviceLabel: d.label })),
    )
    .sort((a, b) => (a.drawAt < b.drawAt ? 1 : -1))[0];
  const todaySummary = latestRound ? (
    <>
      <span className="min-w-0 leading-snug">
        最近 {latestRound.drawHms.slice(0, 5)} {latestRound.deviceLabel}{" "}
        {latestRound.room} {formatPrize(latestRound.prize)} ·{" "}
        {latestRound.confirmed ? latestRound.resultText : `状态不明·${latestRound.resultText}`}
      </span>
      {latestRound.confirmed && latestRound.shot && (
        <SummaryThumb
          shot={latestRound.shot}
          label={`${latestRound.deviceLabel} ${latestRound.room} ${latestRound.drawHms.slice(0, 5)}开奖`}
        />
      )}
    </>
  ) : (
    <span>今天还没有{scope === "iphone" ? " iPhone 奖品" : ""}参加记录</span>
  );
  // Data update time for the header: when the collector last wrote
  // the snapshot (fallback: the newest device record time).
  const updateHms =
    hmsOfIso(data?.collection?.snapshotAt ?? null) ??
    devices
      .map((d) => d.sourceHms)
      .filter((t): t is string => t != null)
      .sort()
      .at(-1) ??
    null;
  // Tapped screenshot, shown large over the board.
  const [openShot, setOpenShot] = useState<OpenShot | null>(null);
  // Scroll position survives a reload: saved as the user slides,
  // restored once the board data is back on screen. The page's real
  // scroller is the host's fixed root element
  // ([data-generated-space-root], overflow:auto), not the window —
  // window.scrollY stays 0 here, which is also why the old inner
  // one-screen scroll area left the phone page feeling unscrollable.
  // Restoring is retried briefly because the first frames can still
  // be the short loading state (a scrollTo then clamps and is lost),
  // saving is held until the restore has run so the reload's initial
  // top position never overwrites the saved one, and any touch or
  // wheel from the user cancels the restore at once.
  const scrollRestoredRef = useRef(false);
  useEffect(() => {
    const scroller = () =>
      document.querySelector<HTMLElement>("[data-generated-space-root]") ??
      (document.scrollingElement as HTMLElement | null);
    let raf = 0;
    const save = () => {
      if (!scrollRestoredRef.current) return;
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => {
        try {
          window.sessionStorage.setItem(
            "board-scroll-y",
            String(Math.round(scroller()?.scrollTop ?? 0)),
          );
        } catch {
          // Storage unavailable: reload simply starts at the top.
        }
      });
    };
    // Capture: the root element's scroll does not reach window
    // listeners in every webview.
    window.addEventListener("scroll", save, {
      passive: true,
      capture: true,
    });
    return () => {
      cancelAnimationFrame(raf);
      window.removeEventListener("scroll", save, { capture: true });
    };
  }, []);
  useEffect(() => {
    if (scrollRestoredRef.current || !data || board.isPending) return;
    scrollRestoredRef.current = true;
    let y = 0;
    try {
      y = Number(window.sessionStorage.getItem("board-scroll-y"));
    } catch {
      return;
    }
    if (!Number.isFinite(y) || y <= 0) return;
    const scroller = () =>
      document.querySelector<HTMLElement>("[data-generated-space-root]") ??
      (document.scrollingElement as HTMLElement | null);
    let tries = 0;
    let cancelled = false;
    const cancel = () => {
      cancelled = true;
    };
    window.addEventListener("touchstart", cancel, { passive: true });
    window.addEventListener("wheel", cancel, { passive: true });
    const timer = window.setInterval(() => {
      tries += 1;
      const el = scroller();
      if (
        cancelled ||
        tries > 20 ||
        (el != null && Math.abs(el.scrollTop - y) <= 2)
      ) {
        window.clearInterval(timer);
        window.removeEventListener("touchstart", cancel);
        window.removeEventListener("wheel", cancel);
        return;
      }
      el?.scrollTo(0, y);
    }, 100);
    scroller()?.scrollTo(0, y);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("touchstart", cancel);
      window.removeEventListener("wheel", cancel);
    };
  }, [data, board.isPending]);
  const isMobile = useIsMobile();

  // Normal document flow: the page itself scrolls up/down (the old
  // fixed one-screen height with an inner scroll area left the phone
  // page unscrollable, 2026-12-19 user), so 福袋情况 and 今日记录 are
  // reachable by sliding, and the 1s tick / 15s refresh re-renders
  // never move the scroll position.
  return (
    <div className="bg-[var(--bg)]">
      <SafeAreaTopScrim backgroundColor="var(--bg)" />
      {/* Generous bottom padding on phones: scrolled to the end,
          the last fold （今日记录） must clear the phone's bottom
          bar (safe-area inset alone reads 0 on Android). */}
      <div className="mx-auto w-full max-w-[86rem] px-3 pb-24 text-[var(--text)] lg:pb-4">
        {board.isPending ? (
          <div>
            <p className="pt-6 text-sm text-[var(--dim)]">正在读记录…</p>
          </div>
        ) : board.isError && !data ? (
          <div>
            <p className="pt-6 text-sm font-medium text-[var(--bad)]">
              看板数据没读出来，
              {retryState.reloading
                ? "页面版本可能已更新，正在自动重新加载。"
                : retryState.inFlight
                  ? "正在自动重试…"
                  : retryNotice?.nextInSec != null
                    ? `正在自动重试，${retryNotice.nextInSec} 秒后再试。`
                    : "页面会自动重试。"}
            </p>
            <button
              type="button"
              onClick={() => {
                if (!refresh.isPending && !inFlightRef.current) {
                  refresh.mutate();
                }
              }}
              disabled={refresh.isPending}
              className="mt-3 h-8 shrink-0 rounded-full bg-[var(--accent)] px-3.5 text-xs font-semibold text-[var(--on-accent)] disabled:opacity-50"
            >
              {refresh.isPending ? "正在读…" : "重新获取"}
            </button>
          </div>
        ) : !data || devices.every((d) => !d.hasData && !d.noRecord) ? (
          <div>
            <section className="pt-6">
              <p className="text-sm font-semibold">还没有读到记录</p>
              <p className="mt-1 text-xs text-[var(--dim)]">
                点下面的「重新获取」读一次 Windows 上的福袋记录。
              </p>
              {devices.map(
                (d) =>
                  d.pollError && (
                    <p key={d.key} className="mt-1 text-xs font-medium text-[var(--bad)]">
                      {d.label}读取失败原因：{d.pollError}
                    </p>
                  ),
              )}
            </section>
          </div>
        ) : (
          <>
            {/* 顶部：标题 + 两组切换器（总览/华为/小米/iPhone、只看
                iPhone 奖品/全部奖品，默认总览+只看 iPhone 奖品） */}
            <header className="flex flex-wrap items-center gap-x-3 gap-y-1.5 pt-2 lg:gap-y-2 lg:pt-2.5">
              <h1 className="order-1 text-[19px] font-bold leading-none lg:text-[22px]">
                手机抽奖
              </h1>
              <div className="order-3 flex w-full flex-wrap gap-1.5 lg:order-2 lg:w-auto lg:flex-nowrap lg:gap-2">
                {multi && (
                  <Segmented
                    ariaLabel="切换看哪台手机"
                    value={activeView}
                    onChange={setView}
                    className="flex-none"
                    options={[
                      { value: "overview", label: "总览" },
                      ...devices.map((d) => ({ value: d.key, label: d.label })),
                    ]}
                  />
                )}
                <Segmented
                  ariaLabel="切换显示哪些奖品"
                  value={scope}
                  onChange={setScope}
                  className="flex-none"
                  options={[
                    { value: "iphone", label: "只看 iPhone 奖品" },
                    { value: "all", label: "全部奖品" },
                  ]}
                />
              </div>
              <div className="order-2 ml-auto flex items-center gap-2 lg:order-3">
                {retryState.failures > 0 ? (
                  <span className="text-[11.5px] font-medium text-[var(--bad)]">
                    刷新失败，正在自动重试
                  </span>
                ) : updateHms ? (
                  <span className="whitespace-nowrap text-[12px] tabular-nums text-[var(--faint)]">
                    <span className="lg:hidden">{updateHms.slice(0, 5)} 更新</span>
                    <span className="hidden lg:inline">
                      数据 {updateHms} 更新 ·{" "}
                      {isGoldenPeriod(now)
                        ? "每 15 秒刷新"
                        : "非黄金时段，手动刷新"}
                    </span>
                  </span>
                ) : null}
                <button
                  type="button"
                  onClick={() => {
                    // Single-flight: a scheduled attempt already
                    // running is the refresh; don't stack another.
                    if (!refresh.isPending && !inFlightRef.current) {
                      refresh.mutate();
                    }
                  }}
                  disabled={refresh.isPending}
                  className="h-8 shrink-0 rounded-full bg-[var(--accent)] px-3.5 text-xs font-semibold text-[var(--on-accent)] disabled:opacity-50"
                >
                  {refresh.isPending ? "正在读…" : "重新获取"}
                </button>
              </div>
            </header>

            <AlertBanner
              devices={devices}
              now={now}
              collection={data?.collection ?? null}
              fromCache={data?.fromCache ?? false}
              offline={offline}
              refreshAgeMs={refreshOverdueMs}
              retry={retryNotice}
            />

            <div className="py-1.5 lg:py-2">
              {isMobile ? (
                // 手机逻辑：一眼一个主角（最近一轮），三台降为状态行，
                // 下面可参加列表至少四轮（不足明说只发现几轮），
                // 战绩/记录折叠成摘要。
                <div className="flex flex-col gap-1.5 pb-1">
                  <MobileHero
                    hero={hero}
                    devices={todayDevices}
                    focusDevice={activeDevice}
                    now={now}
                    scope={scope}
                    pageStale={pageStale}
                    onOpenShot={setOpenShot}
                  />
                  <MobileDeviceRows
                    devices={devices}
                    now={now}
                    scope={scope}
                    pageStale={pageStale}
                  />
                  <ValidRoomsSection validRooms={data?.validRooms} now={now} />
                  <PrizeSituationSection situation={data?.prizeSituation} />
                  <NextSection
                    rounds={sharedRounds}
                    hero={heroForList}
                    now={now}
                    pageStale={pageStale}
                    mobile
                    anyCurrent={devices.some(
                      (d) => deviceFreshness(d, now).current,
                    )}
                  />
                  <MobileFold title="今日战绩" summary={recordSummary}>
                    <TodayRecordSection
                      devices={devices}
                      now={now}
                      selectedKey={activeDevice?.key ?? null}
                      history={data?.historyCalendar}
                      mobile
                    />
                  </MobileFold>
                  <MobileFold title="今日记录" summary={todaySummary}>
                    <TodaySection
                      devices={todayDevices}
                      scope={scope}
                      multi={multi}
                      now={now}
                      onOpenShot={setOpenShot}
                      compact
                      embedded
                      rowLimit={12}
                    />
                  </MobileFold>
                </div>
              ) : (
                <div className="flex flex-col gap-2">
                  {/* 电脑版与手机同逻辑（用户批准的示意结构）：左列
                      最近一轮大倒计时（单台视图只该台自己的轮次）
                      + 三台各一行状态，中列接下来可参加至少四轮，
                      右列今日战绩集群分组，底部今日记录全宽双列
                      填满剩余高度，整页一屏。面板高度随内容，
                      不拉伸出空白占位。 */}
                  <div
                    className={`grid shrink-0 items-start gap-2 ${
                      heroExpanded || activeDevice
                        ? "grid-cols-[minmax(300px,380px)_minmax(0,1fr)_minmax(380px,500px)]"
                        : "grid-cols-[minmax(280px,340px)_minmax(0,1fr)_minmax(380px,500px)]"
                    }`}
                  >
                    <div className="flex min-w-0 flex-col gap-2">
                      <MobileHero
                        hero={hero}
                        devices={todayDevices}
                        focusDevice={activeDevice}
                        now={now}
                        scope={scope}
                        pageStale={pageStale}
                        onOpenShot={setOpenShot}
                      />
                      <MobileDeviceRows
                        devices={devices}
                        now={now}
                        scope={scope}
                        pageStale={pageStale}
                      />
                      {/* 现在能抽的直播间 lives in the left column
                          under the phone status card, left-column
                          width (2026-12-19 user screenshot: 红色区域
                          应该在蓝色区域这里） — never a full-width
                          row at the bottom. */}
                      <ValidRoomsSection
                        validRooms={data?.validRooms}
                        now={now}
                      />
                    </div>
                    <NextSection
                      rounds={sharedRounds}
                      hero={heroForList}
                      now={now}
                      anyCurrent={devices.some(
                        (d) => deviceFreshness(d, now).current,
                      )}
                      pageStale={pageStale}
                    />
                    <TodayRecordSection
                      devices={devices}
                      now={now}
                      selectedKey={activeDevice?.key ?? null}
                      history={data?.historyCalendar}
                    />
                  </div>
                  <PrizeSituationSection situation={data?.prizeSituation} />
                  <TodaySection
                    devices={todayDevices}
                    scope={scope}
                    multi={multi}
                    now={now}
                    onOpenShot={setOpenShot}
                  />
                </div>
              )}
            </div>
          </>
        )}

      </div>
      <ShotLightbox open={openShot} onClose={() => setOpenShot(null)} />
    </div>
  );
}
