// Privileged handlers for the iPhone 福袋看板.
//
// The board's only outside data source is now a local snapshot file that a
// read-only poller (systemd service fudai-board-poller, outside this space)
// rewrites about every 40 seconds from the Windows runner's records. Action
// code cannot touch the filesystem, so reading that file goes through this
// privileged contract. All parsing and validation happens in the action.
//
// The handler tries two fixed paths, in order:
//   1. A copy inside this space's own directory — the artifact server's
//      filesystem view is rooted at the space directory, so this is the
//      copy the running page can actually read. The poller writes this
//      copy as well.
//   2. The poller's original copy under the goal's hidden_files directory
//      (readable when the handler runs with a full host view).
// When both copies read, it returns the NEWER one (by snapshot_at, else
// fetched_at): a lagging copy must never dress old records up as live.
// Null when neither can be read.
//
// Manual refresh (2026-12-19 user: 黄金时段结束之后不用刷新看板了，
// 手动点才刷新）: outside the golden periods (08:00–15:00,
// 20:00–01:30 Asia/Shanghai) the poller no longer fetches on its
// own; it fetches once on a manual signal. The primary signal is
// a database write from the action (app.db-wal advancing on the
// host — see writeManualRefreshMarker in actions.ts): production
// testing on 2026-12-19 showed this trigger-file write does not
// land on the host in the invoke path (neither copy's mtime moved,
// manual refresh returned the frozen snapshot), while the DB write
// did. The trigger files stay as a second signal for runs where
// the write does land; the poller watches both. No caller-supplied
// path ever reaches the filesystem, and nothing here operates the
// phone or the drawing program.
import { readFile, writeFile } from "node:fs/promises";
import {
definePrivilegedContracts,
definePrivilegedHandlers,
z,
} from "@hatch/space-sdk";

const SNAPSHOT_PATHS = [
  "/home/hatch/workspace/ts-spaces/iphone-fu-dai-kan-ban/board-snapshot.json",
  "/home/hatch/workspace/goals/douyin-lucky-bag-drawing/hidden_files/board-snapshot.json",
];

// Join screenshots: the collector incrementally caches compressed
// copies (<id>-thumb.jpg 320 wide, <id>-large.jpg 720 wide) into its
// board-shots directory. The board only ever reads a file whose name
// is built here from a strictly validated shot id — no caller-supplied
// path ever reaches the filesystem. The space-local directory is a
// fallback mirror location, same filename rules.
const SHOT_DIRS = [
  "/home/hatch/workspace/goals/douyin-lucky-bag-drawing/hidden_files/board-shots",
  "/home/hatch/workspace/ts-spaces/iphone-fu-dai-kan-ban/board-shots",
];
const SHOT_ID_PATTERN = /^(huawei|xiaomi|iphone)-\d{8}-\d{6}-[0-9a-f]{8}$/;

// The poller's manual-refresh trigger files. Writing the current
// epoch seconds here is the whole request; the poller compares the
// files' mtimes against its last fetch and pulls Windows once.
// Space directory first: that is the copy this server can write.
// The douyin-fudai copy stays as a second target for host-view
// runs; the poller watches both.
const REFRESH_TRIGGER_PATHS = [
  "/home/hatch/workspace/ts-spaces/iphone-fu-dai-kan-ban/board-refresh-trigger",
  "/home/hatch/workspace/douyin-fudai/board-refresh-trigger",
];

export const privileged = definePrivilegedContracts({
  readBoardSnapshot: {
    request: z.object({}),
    response: z.object({ content: z.string().nullable() }),
    timeoutMs: 10_000,
  },
  readBoardShot: {
    request: z.object({
      shotId: z.string().regex(/^(huawei|xiaomi|iphone)-\d{8}-\d{6}-[0-9a-f]{8}$/),
      size: z.enum(["thumb", "large"]),
    }),
    response: z.object({ contentBase64: z.string().nullable() }),
    timeoutMs: 10_000,
  },
  // Ask the poller for one fetch now (manual 「重新获取」). Takes no
  // arguments: the trigger path is fixed above. ok=false when the
  // write failed; the action still waits briefly for a snapshot
  // advance and otherwise returns the existing data, never an error.
  requestBoardRefresh: {
    request: z.object({}),
    response: z.object({ ok: z.boolean() }),
    timeoutMs: 10_000,
  },
});

export const privilegedHandlers = definePrivilegedHandlers(privileged, {
  async readBoardSnapshot() {
    let best: { content: string; atMs: number } | null = null;
    for (const path of SNAPSHOT_PATHS) {
      try {
        const content = await readFile(path, "utf8");
        if (!content) continue;
        let atMs = -1;
        try {
          const parsed = JSON.parse(content) as {
            snapshot_at?: unknown;
            fetched_at?: unknown;
          };
          const stamp =
            typeof parsed.snapshot_at === "string"
              ? parsed.snapshot_at
              : typeof parsed.fetched_at === "string"
                ? parsed.fetched_at
                : null;
          if (stamp) atMs = new Date(stamp).getTime() || -1;
        } catch {
          // Unparseable copy: keep it only if nothing better reads; the
          // action's validation will reject it and fall back to cache.
        }
        if (!best || atMs > best.atMs) best = { content, atMs };
      } catch {
        // Try the next candidate path.
      }
    }
    return { content: best?.content ?? null };
  },

  // One join screenshot as base64 JPEG. Null when the file is not in
  // the cache yet (the collector reads images in the background) or
  // the id does not match the strict shape — the action turns that
  // into a plain not-ready answer, never an error page.
  async readBoardShot({ shotId, size }) {
    if (!SHOT_ID_PATTERN.test(shotId)) return { contentBase64: null };
    const filename = `${shotId}-${size}.jpg`;
    for (const dir of SHOT_DIRS) {
      try {
        const bytes = await readFile(`${dir}/${filename}`);
        if (bytes.length > 0) {
          return { contentBase64: bytes.toString("base64") };
        }
      } catch {
        // Try the next candidate directory.
      }
    }
    return { contentBase64: null };
  },

  async requestBoardRefresh() {
    // Write every fixed trigger path; any one landing is enough
    // (the poller watches both). ok=false only when all fail.
    const stamp = String(Math.floor(Date.now() / 1000));
    let ok = false;
    for (const path of REFRESH_TRIGGER_PATHS) {
      try {
        await writeFile(path, stamp, "utf8");
        ok = true;
      } catch {
        // Try the next candidate path.
      }
    }
    return { ok };
  },
});
