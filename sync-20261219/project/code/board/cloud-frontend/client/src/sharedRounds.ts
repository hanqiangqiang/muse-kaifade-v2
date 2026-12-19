// Shared round logic for the board and the widget: both must pick the
// "next iPhone round" from exactly the same merged view of the three
// phones, so the widget can never headline a later round than the
// board's shared panel (or a phone's guard card) shows.

import { api, type ApiResponse } from "./api";
import { deviceFreshness } from "./freshness";

export type Board = ApiResponse<typeof api, "getBoard">;
export type DeviceBoard = Board["devices"][number];

// Prize names arrive glued together from panel OCR ("iPhone17256",
// "苹果18Pro", "iPhone17ProMax"). Insert the separators a reader
// expects — model, variant, then capacity as its own segment
// ("iPhone 17 · 256G") — so nothing runs into the draw time next to
// it. The model is one or two digits; matching more would swallow
// the capacity ("17256" as one number). Display only: scope checks
// use the raw prize. Shared by the board and the widget.
export function formatPrize(prize: string): string {
  const seg = (
    brand: string,
    model: string,
    variant?: string,
    capacity?: string,
  ) => {
    const head = [brand, model, variant?.replace(/\s+/g, " ")]
      .filter(Boolean)
      .join(" ");
    if (!capacity) return head;
    const cap = /^\d+$/.test(capacity) ? `${capacity}G` : capacity;
    return `${head} · ${cap}`;
  };
  return prize
    .replace(
      /iPhone\s*(\d{1,2})\s*(Pro\s*Max|Pro|Max|Plus|Air|Duo|mini)?\s*(256|512|128|64|1024|1TB|2TB)?/gi,
      (_m, model: string, variant?: string, capacity?: string) =>
        seg("iPhone", model, variant, capacity),
    )
    .replace(
      /苹果\s*(\d{1,2})\s*(Pro\s*Max|Pro|Max|Plus|Air|Duo|mini)?\s*(256|512|128|64|1024|1TB|2TB)?/g,
      (_m, model: string, variant?: string, capacity?: string) =>
        seg("苹果", model, variant, capacity),
    )
    .replace(/\s+/g, " ")
    .trim();
}

// Display scope: iPhone rounds only (the default) or every prize the
// records carry. Independent of the 华为/小米/总览 device switch.
export type Scope = "iphone" | "all";

// The one iPhone-prize caliber, identical to the server's
// isIphonePrize (actions.ts) and the Windows board: strip spaces,
// lowercase; accessories and non-phone Apple prizes never count
// (iPad / 手机壳 / 保护壳 / 保护套 / 耳机 / 手环 / MacBook); "iphone"
// counts; a Chinese model name counts too — 苹果18Pro> (a real sample
// the old iphone-only search excluded), 苹果18ProMX, 苹果Duo/Air/Pro/Max.
// Filtering, today counts, the shared panel and the widget all use
// this same judgment.
export function isIphonePrize(prize: string): boolean {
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

export function inScope(prize: string, scope: Scope): boolean {
  return scope === "all" || isIphonePrize(prize);
}

// A phone's data counts as not-current when its own record is stale
// (sourceTs aged at render time past 3 minutes), its record time is
// missing/illegal/implausibly future (freshness unknown), or the
// record itself says the runner ended. Such a phone's queue and guard
// never enter the shared panel or headline as current.
// fetchedAt/alive never decide this: the collector keeps re-reading a
// stopped phone's last record, so its fetch time stays fresh while
// the record ages.
export function isStopped(d: DeviceBoard, now: number): boolean {
  if (d.noRecord) return true;
  return d.hasData && !deviceFreshness(d, now).current;
}


// --- Shared discovered rounds -------------------------------------------
// All three phones' discovered-but-not-joined queue rounds, merged
// into one shared list. The same round often appears under truncated
// name variants across phones (陈三废姐弟 / 陈三废姐弟17, 国岳17号数字 /
// 国岳17号数) with draw times a fraction of a second apart (one phone's
// own reading vs the copy shared from the other), so entries merge only
// with evidence they are the same room (compatible names, one a
// truncation of the other) AND the same prize AND draw times within
// 2 seconds. Same prize at nearly the same time in different rooms is
// two rounds, never one — there is no time-only merge. Each merged
// round says
// which phone(s) discovered it and which phone claimed it, when the
// records say; with no claim recorded it says 未认领，待分工.

export type SharedRound = {
  key: string;
  room: string;
  aliases: string[];
  prize: string;
  drawAtMs: number;
  drawHms: string;
  foundAt: string | null;
  discoveredBy: string[];
  claimedBy: string[];
  joinedBy: string[];
  // Phones standing in this round's room with a joining action in
  // progress （正在参加 / 发表评论） but no guard record yet. The round
  // is not confirmed joined, but calling it 还没参加/未认领 while a
  // phone is visibly joining it contradicts that phone's own card.
  joiningBy: string[];
  presentBy: string[];
};

function normalizePrize(prize: string): string {
  // The same round's prize is read with and without capacity across
  // phones ("iPhone17 256" on the guard record, "iPhone17" in the
  // shared queue); capacity is a reading variant, not a different
  // round, so it never blocks a merge.
  return prize
    .toLowerCase()
    .replace(/\s+/g, "")
    .replace(/[>＞]+$/u, "")
    .replace(
      /(iphone|苹果)(\d{1,2})(promax|pro|max|plus|air|duo|mini)?(256|512|128|64|1024|1tb|2tb)g?/u,
      "$1$2$3",
    );
}

// Room name with the screen-reading tail stripped: parenthetical date
// fragments, truncation marks, trailing dates and prize digits.
function normalizeRoom(room: string): string {
  return room
    .trim()
    // Screen-reading fragments can lead the name (") 彩虹夫妇"); they
    // are never part of it and would break same-room matching.
    .replace(/^[\s）)】\]》〉·,，、:：;；.．\-—_>＞/／|\\]+/u, "")
    .toLowerCase()
    .replace(/[（(].*$/u, "")
    .replace(/(?:\.{2,}|…+)\s*$/u, "")
    .replace(/\d+\s*月\s*\d*\s*[日号]?\s*$/u, "")
    .replace(/\d+\s*$/u, "")
    .replace(/[\s·.\-—_]+$/u, "")
    .trim();
}

function roomsCompatible(a: string, b: string): boolean {
  const na = normalizeRoom(a);
  const nb = normalizeRoom(b);
  if (!na || !nb) return false;
  if (na === nb) return true;
  const [short, long] = na.length <= nb.length ? [na, nb] : [nb, na];
  return short.length >= 2 && long.startsWith(short);
}

type RoundLike = { room: string; prize: string; drawAtMs: number };

// Same round requires all three: same room (compatible names), same
// prize, draw times within 2 seconds. In particular a guard round
// never swallows the next round in the same room (different draw
// time), and same-prize rounds in different rooms at the same second
// stay separate.
export function sameRound(a: RoundLike, b: RoundLike): boolean {
  if (normalizePrize(a.prize) !== normalizePrize(b.prize)) return false;
  if (!roomsCompatible(a.room, b.room)) return false;
  return Math.abs(a.drawAtMs - b.drawAtMs) <= 2000;
}

// A discovery/claim marker ("peer", a device key, or a label) resolved
// to phone labels; unknown markers resolve to nothing rather than a guess.
// With three phones a bare "peer" no longer names one phone: when
// exactly one other phone is currently drawing it must be that one;
// otherwise it stays honestly unnamed （其他台） instead of crediting
// both others with a discovery only one of them made. A marker that
// names the device (key or label) always resolves exactly.
function resolveMarker(
  marker: string | null,
  self: DeviceBoard,
  devices: DeviceBoard[],
  now: number,
): string[] {
  if (!marker) return [];
  if (marker === "peer") {
    const others = devices.filter((d) => d.key !== self.key);
    const drawing = others.filter((d) => !isStopped(d, now) && d.hasData);
    return drawing.length === 1 && drawing[0]
      ? [drawing[0].label]
      : ["其他台"];
  }
  const hit = devices.find((d) => d.key === marker || d.label === marker);
  return hit ? [hit.label] : [];
}

export function sharedDiscovered(devices: DeviceBoard[], now: number, scope: Scope): SharedRound[] {
  type Group = {
    rooms: string[];
    prizes: string[];
    draws: { drawAtMs: number; drawHms: string }[];
    foundAt: string | null;
    discoveredBy: Set<string>;
    claimedBy: Set<string>;
    // Phones that know this round but have not joined it; a round every
    // phone has already joined is not a discovered-not-joined round.
    unjoinedBy: Set<string>;
  };
  const groups: Group[] = [];
  for (const d of devices) {
    // A stale / ended / time-unknown phone's queue is its last
    // record, not current rounds: never present it as
    // discovered-and-waiting now. (The other phone's own copy of the
    // same round still counts.)
    if (isStopped(d, now)) continue;
    for (const r of d.queue) {
      if (r.drawAtMs <= now || !inScope(r.prize, scope)) continue;
      // Merge only with same-room evidence + same prize + draw within
      // 2s of the group's earliest draw (no time-only merge, no
      // chain-merging across rounds).
      let group = groups.find((g) => {
        if (normalizePrize(g.prizes[0] ?? "") !== normalizePrize(r.prize)) {
          return false;
        }
        if (!g.rooms.some((room) => roomsCompatible(room, r.room))) {
          return false;
        }
        const earliest = Math.min(...g.draws.map((x) => x.drawAtMs));
        return Math.abs(earliest - r.drawAtMs) <= 2000;
      });
      if (!group) {
        group = {
          rooms: [],
          prizes: [],
          draws: [],
          foundAt: null,
          discoveredBy: new Set(),
          claimedBy: new Set(),
          unjoinedBy: new Set(),
        };
        groups.push(group);
      }
      if (!group.rooms.includes(r.room)) group.rooms.push(r.room);
      group.prizes.push(r.prize);
      group.draws.push({ drawAtMs: r.drawAtMs, drawHms: r.drawHms });
      if (r.foundAt && (!group.foundAt || r.foundAt < group.foundAt)) {
        group.foundAt = r.foundAt;
      }
      // Discovery credit: a shared-in entry credits the other phone; an
      // entry with no marker is this phone's own discovery.
      const discoverers = r.sharedFrom
        ? resolveMarker(r.sharedFrom, d, devices, now)
        : [d.label];
      for (const label of discoverers) group.discoveredBy.add(label);
      for (const label of resolveMarker(r.claimBy, d, devices, now)) {
        group.claimedBy.add(label);
      }
      const isOwnGuard = d.guard != null && sameRound(r, d.guard);
      if (!isOwnGuard) group.unjoinedBy.add(d.label);
    }
  }

  const rounds: SharedRound[] = [];
  for (const g of groups) {
    if (g.unjoinedBy.size === 0) continue;
    // Most readable room name: longer wins, a trailing prize digit
    // (陈三废姐弟17) loses to the clean name.
    const roomScore = (room: string) => room.length - (/\d$/.test(room) ? 3 : 0);
    const room = [...g.rooms].sort((a, b) => roomScore(b) - roomScore(a))[0] ?? "";
    // Aliases only when genuinely a different name, not a truncation.
    const aliases = g.rooms.filter(
      (r) => r !== room && !roomsCompatible(r, room),
    );
    const prizeCounts = new Map<string, number>();
    for (const p of g.prizes) prizeCounts.set(p, (prizeCounts.get(p) ?? 0) + 1);
    const prize =
      [...prizeCounts.entries()].sort(
        (a, b) => b[1] - a[1] || b[0].length - a[0].length,
      )[0]?.[0] ?? "";
    const firstDraw = [...g.draws].sort((a, b) => a.drawAtMs - b.drawAtMs)[0];
    if (!firstDraw) continue;
    const joinedBy: string[] = [];
    const joiningBy: string[] = [];
    const presentBy: string[] = [];
    for (const d of devices) {
      if (isStopped(d, now)) continue;
      if (
        d.guard &&
        d.guard.drawAtMs > now &&
        sameRound(d.guard, { room, prize, drawAtMs: firstDraw.drawAtMs })
      ) {
        joinedBy.push(d.label);
      } else if (d.room && g.rooms.some((r) => roomsCompatible(r, d.room ?? ""))) {
        // In the room and mid-join (the record's own doing words):
        // mark 正在参加 instead of 还没参加/未认领. Merely standing
        // in the room （查房） stays presentBy — joining is not assumed.
        if (d.doing && /参加|发表评论|守房/.test(d.doing)) {
          joiningBy.push(d.label);
        } else {
          presentBy.push(d.label);
        }
      }
    }
    rounds.push({
      key: `${normalizePrize(prize)}|${firstDraw.drawAtMs}|${normalizeRoom(room)}`,
      room,
      aliases,
      prize,
      drawAtMs: firstDraw.drawAtMs,
      drawHms: firstDraw.drawHms,
      foundAt: g.foundAt,
      discoveredBy: [...g.discoveredBy],
      claimedBy: [...g.claimedBy],
      joinedBy,
      joiningBy,
      presentBy,
    });
  }
  return rounds.sort((a, b) => a.drawAtMs - b.drawAtMs);
}


// The single "next iPhone round" caliber, shared by the widget and
// matching what the board shows: the earliest future iPhone round among
// all three phones' guard (already joined, staying in the room) rounds
// and the merged shared discovered-not-joined list — built from every
// phone's queue. A guard round only headlines when it draws
// earlier than the shared list's first round; when the guard round is
// the same round as the shared list's first (one phone joined, the
// other has not), the shared list's room/prize/draw wording wins so the
// widget matches the board's right column exactly, with joinedBy still
// naming the phone(s) already in. Null when no iPhone round is known —
// never an estimate.
export type NextIphoneRound = {
  room: string;
  prize: string;
  drawAtMs: number;
  drawHms: string;
  // Phones already joined and waiting on this round; empty when nobody
  // has joined it yet.
  joinedBy: string[];
  // Phones in the room mid-join, not yet confirmed joined.
  joiningBy: string[];
};

export function nextIphoneRound(
  devices: DeviceBoard[],
  now: number,
): NextIphoneRound | null {
  const sharedFirst = sharedDiscovered(devices, now, "iphone")[0] ?? null;
  const guards = devices
    .filter((d) => !isStopped(d, now))
    .flatMap((d) =>
      d.guard && d.guard.drawAtMs > now && isIphonePrize(d.guard.prize)
        ? [{ ...d.guard, label: d.label }]
        : [],
    )
    .sort((a, b) => a.drawAtMs - b.drawAtMs);
  const guardFirst = guards[0] ?? null;

  if (guardFirst && sharedFirst && sameRound(guardFirst, sharedFirst)) {
    const joinedBy = [...sharedFirst.joinedBy];
    for (const g of guards) {
      if (sameRound(g, sharedFirst) && !joinedBy.includes(g.label)) {
        joinedBy.push(g.label);
      }
    }
    return {
      room: sharedFirst.room,
      prize: sharedFirst.prize,
      drawAtMs: sharedFirst.drawAtMs,
      drawHms: sharedFirst.drawHms,
      joinedBy,
      joiningBy: sharedFirst.joiningBy.filter((l) => !joinedBy.includes(l)),
    };
  }
  if (guardFirst && (!sharedFirst || guardFirst.drawAtMs < sharedFirst.drawAtMs)) {
    return {
      room: guardFirst.room,
      prize: guardFirst.prize,
      drawAtMs: guardFirst.drawAtMs,
      drawHms: guardFirst.drawHms,
      joinedBy: guards
        .filter((g) => sameRound(g, guardFirst))
        .map((g) => g.label),
      joiningBy: [],
    };
  }
  if (sharedFirst) {
    return {
      room: sharedFirst.room,
      prize: sharedFirst.prize,
      drawAtMs: sharedFirst.drawAtMs,
      drawHms: sharedFirst.drawHms,
      joinedBy: sharedFirst.joinedBy,
      joiningBy: sharedFirst.joiningBy,
    };
  }
  return null;
}
