// The widget: one glanceable thing — the next known iPhone lucky-bag draw,
// which room it is in, and how long is left, all from the board's stored
// snapshot. No controls: tapping the widget opens the board.
//
// "Next" uses the board's own caliber (nextIphoneRound in sharedRounds):
// the earliest future iPhone round across all three phones — their guard
// (already joined) rounds and the merged shared discovered-not-joined
// list built from every phone's queue — so the widget always headlines the same
// round the board's right column or guard card shows first, never a
// later one only the Huawei line happened to know about.

import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { widgetId } from "./spaceTarget";
import { Glance, useWidgetSize, WidgetFrame } from "./widget-kit";
import { api } from "./api";
import { formatPrize, nextIphoneRound } from "./sharedRounds";
import { deviceFreshness } from "./freshness";

function pad(n: number): string {
  return String(n).padStart(2, "0");
}

function countdownText(msLeft: number): string {
  if (msLeft <= 0) return "已开奖";
  const totalSec = Math.floor(msLeft / 1000);
  const h = Math.floor(totalSec / 3600);
  const m = Math.floor((totalSec % 3600) / 60);
  const s = totalSec % 60;
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}

export function Widget() {
  return (
    <WidgetFrame>
      <WidgetBody />
    </WidgetFrame>
  );
}

// Inside WidgetFrame so useWidgetSize reads the real box size.
function WidgetBody() {
  const size = useWidgetSize();
  const board = useQuery({
    queryKey: ["board"],
    queryFn: () => api.getBoard({}),
    refetchInterval: 30_000,
    refetchOnReconnect: true,
  });
  // Tick every second like the board, so the countdown shown here is the
  // same number the board shows for the same round. Corrected by the
  // server's servedAt so a skewed clock cannot fake freshness.
  const clockOffsetRef = useRef(0);
  const [nowMs, setNowMs] = useState(() => Date.now());
  useEffect(() => {
    const tick = () => setNowMs(Date.now() + clockOffsetRef.current);
    tick();
    const t = setInterval(tick, 1000);
    return () => clearInterval(t);
  }, []);
  useEffect(() => {
    if (board.data?.servedAt && board.dataUpdatedAt) {
      clockOffsetRef.current = board.data.servedAt - board.dataUpdatedAt;
      setNowMs(Date.now() + clockOffsetRef.current);
    }
  }, [board.data?.servedAt, board.dataUpdatedAt]);

  const data = board.data;
  const devices = data?.devices ?? [];
  const hasData = devices.some((d) => d.hasData);
  // Earliest future iPhone-prize round across all three phones (guard rounds and
  // the shared discovered list); null when none is known.
  const next = data ? nextIphoneRound(devices, nowMs) : null;
  const joined = (next?.joinedBy.length ?? 0) > 0;
  const joining = !joined && (next?.joiningBy.length ?? 0) > 0;
  // Per-phone record times for the note line, each judged on its own
  // record age: one phone's fresh time never covers the other's stale
  // record, and staleness is never worded as 停抽/拔电 without evidence.
  const deviceNote = devices
    .filter((d) => d.hasData)
    .map((d) => {
      const f = deviceFreshness(d, nowMs);
      if (f.timeUnknown) return `${d.label}记录时间对不上`;
      if (f.stale) return `${d.label}记录停在 ${d.sourceHms ?? "未知"}`;
      if (f.ended) return `${d.label}程序已结束`;
      // Fresh record that says it is recovering a dropped channel /
      // restarting Douyin: name it, never dress it as normal drawing
      // (same caliber as the board's status row, including the
      // recovery cycle's 查房/回列表页 pass when a participation gap
      // over an hour proves the stall).
      const lastDrawMs = d.todayRounds.reduce((max, r) => {
        const ms = new Date(r.drawAt).getTime();
        return Number.isFinite(ms) && ms <= nowMs && ms > max ? ms : max;
      }, -Infinity);
      const stalled =
        d.todayComplete !== false &&
        !d.actionsError &&
        !(d.guard && d.guard.drawAtMs > nowMs) &&
        Number.isFinite(lastDrawMs) &&
        nowMs - lastDrawMs > 60 * 60_000;
      if (
        (d.doing &&
          /通道断|恢复连接|重新连接|重连|强制停止.*重开|重启抖音|抖音重开/.test(
            d.doing,
          )) ||
        (stalled &&
          d.room == null &&
          d.guard == null &&
          d.last != null &&
          /强制停止.*重开|重启抖音|抖音重开|未在列表页|回列表/.test(d.last))
      ) {
        return `${d.label}恢复连接中`;
      }
      return `${d.label}记录 ${d.sourceHms ?? ""}`.trim();
    })
    .join(" · ");
  // The small box is narrow: room name only on the label line, and for a
  // joined round the caption is just the waiting state (the draw clock
  // time still shows at medium/large and on the board itself).
  const small = size === "small" || size === "watch" || size === "watch_round";

  return (
    <div data-widget={widgetId ?? "default"} style={{ display: "contents" }}>
      {!data ? (
        <Glance label="iPhone 福袋" value="…" caption="正在读记录" />
      ) : !hasData ? (
        <Glance label="iPhone 福袋" value="—" caption="还没有读到记录" />
      ) : next ? (
        <Glance
          label={small ? next.room : `${next.room} · ${formatPrize(next.prize)}`}
          value={countdownText(next.drawAtMs - nowMs)}
          caption={
            joined
              ? small
                ? "已参加等开奖"
                : `${next.drawHms} 开奖 · ${next.joinedBy.join("、")}已参加等开奖`
              : joining
                ? small
                  ? `${next.joiningBy.join("、")}正在参加`
                  : `${next.drawHms} 开奖 · ${next.joiningBy.join("、")}正在参加`
                : small
                  ? "还没参加"
                  : `${next.drawHms} 开奖 · 还没参加`
          }
          note={deviceNote || undefined}
        />
      ) : (
        <Glance
          label="iPhone 福袋"
          value="暂无"
          caption="无已知轮次"
          note={
            deviceNote
              ? `现在没有已知的 iPhone 福袋 · ${deviceNote}`
              : "现在没有已知的 iPhone 福袋"
          }
        />
      )}
    </div>
  );
}
