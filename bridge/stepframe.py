# -*- coding: utf-8 -*-
"""Batch1 step-frame store (bridge side). Offline-developed 2026-12-28.

Whole frame exists only on the bridge; this module asynchronously saves a
JPG (quality 75) copy of each /ocr frame into a dedicated directory so a
failed step always has evidence. Design constraints (spec 1.1 + Codex #2):

- Bounded in-memory queue: max items + max single-frame bytes + max total
  queued bytes. Overflow drops the frame and counts it; the OCR request
  path never waits for compression/disk.
- Save state machine per frame: pending -> saved | dropped | failed,
  plus capture_failed when the screenshot itself failed (no fake path).
- request_id + frame_id are recorded here and returned to the runner, so
  a runner event can be correlated to the frame state and failure reason.
- The saver thread is independent: it never acquires the bridge device
  lock or OCR lock, and compression/writes happen without holding any
  bridge lock.
- Retention: per-device cap (default 15 GB) and max age (default 14
  days), whichever bites first; oldest step frames are deleted first.
  Cleanup only ever touches files matching step-*.jpg inside the step
  frame directory itself -- shots/ success/problem images are never
  touched (different directory, and a hard name-pattern guard).
- Switchable: STEPFRAME_ENABLED=0 restores the pre-batch1 behaviour
  (bridge adds no fields, saves nothing).

Per-device configuration via environment (each bridge instance sets its
own): STEPFRAME_ENABLED, STEPFRAME_DIR, STEPFRAME_MAX_QUEUE_ITEMS,
STEPFRAME_MAX_FRAME_BYTES, STEPFRAME_MAX_QUEUE_BYTES, STEPFRAME_CAP_BYTES,
STEPFRAME_MAX_AGE_DAYS, STEPFRAME_JPEG_QUALITY, STEPFRAME_LOG.
"""
import io
import json
import os
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone

STATE_PENDING = "pending"
STATE_SAVED = "saved"
STATE_DROPPED = "dropped"
STATE_FAILED = "failed"
STATE_CAPTURE_FAILED = "capture_failed"
STATE_DISABLED = "disabled"
STATE_UNKNOWN = "unknown"  # old bridge / missing field, runner side

_GB = 1024 ** 3


def _env_int(name, default, lo, hi):
    try:
        v = int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    return v if lo <= v <= hi else default


def _env_bool(name, default=False):
    v = os.environ.get(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def percentile(values, pct):
    """Nearest-rank percentile; None for empty input. Acceptance uses
    P95/P99, not just the mean (Codex #2)."""
    if not values:
        return None
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    rank = max(1, int(round(pct / 100.0 * len(s))))
    return s[min(rank, len(s)) - 1]


def latency_summary(values_ms):
    if not values_ms:
        return {"n": 0, "mean_ms": None, "p50_ms": None,
                "p95_ms": None, "p99_ms": None, "max_ms": None}
    return {
        "n": len(values_ms),
        "mean_ms": round(sum(values_ms) / len(values_ms), 3),
        "p50_ms": percentile(values_ms, 50),
        "p95_ms": percentile(values_ms, 95),
        "p99_ms": percentile(values_ms, 99),
        "max_ms": max(values_ms),
    }


class StepFrameStore:
    """Bounded async JPG saver. All public methods are non-blocking for
    the request path except explicit test/maintenance helpers."""

    def __init__(self, directory, enabled=True, max_queue_items=64,
                 max_frame_bytes=4 * 1024 * 1024,
                 max_queue_bytes=64 * 1024 * 1024,
                 cap_bytes=15 * _GB, max_age_days=14, jpeg_quality=75,
                 log_path=None, registry_keep=5000, clock=time.time,
                 writer=None, device=None):
        self.directory = directory
        self.device = device or os.environ.get("STEPFRAME_DEVICE") or None
        self.enabled = bool(enabled)
        self.max_queue_items = max(1, int(max_queue_items))
        self.max_frame_bytes = max(1, int(max_frame_bytes))
        self.max_queue_bytes = max(1, int(max_queue_bytes))
        self.cap_bytes = max(0, int(cap_bytes))
        self.max_age_s = max(0, float(max_age_days)) * 86400.0
        self.jpeg_quality = int(jpeg_quality)
        self.log_path = log_path
        self.registry_keep = max(16, int(registry_keep))
        self._clock = clock
        # writer(png_bytes, dest_path, quality) -> jpg_bytes_written;
        # injectable for offline tests (disk-full etc.).
        self._writer = writer or self._write_jpg
        self._cond = threading.Condition()
        self._queue = deque()          # items: dict with png bytes
        self._queued_bytes = 0
        self._inflight = 0             # popped but not yet saved
        self._registry = {}            # frame_id -> record (no png bytes)
        self._registry_order = deque()
        self._seq = 0
        self._worker = None
        self._stop = False
        self.counters = {STATE_SAVED: 0, STATE_DROPPED: 0, STATE_FAILED: 0,
                         STATE_CAPTURE_FAILED: 0, "enqueued": 0,
                         "cleaned_files": 0, "cleaned_bytes": 0}
        self.save_latency_ms = deque(maxlen=2000)   # enqueue->saved
        self.write_latency_ms = deque(maxlen=2000)  # compress+write only
        self._log_lock = threading.Lock()
        if self.enabled:
            os.makedirs(self.directory, exist_ok=True)
            self._start_worker()

    # ---------- configuration ----------
    @classmethod
    def from_env(cls, default_dir):
        return cls(
            directory=os.environ.get("STEPFRAME_DIR", default_dir),
            enabled=_env_bool("STEPFRAME_ENABLED", False),
            max_queue_items=_env_int("STEPFRAME_MAX_QUEUE_ITEMS", 64, 1, 100000),
            max_frame_bytes=_env_int("STEPFRAME_MAX_FRAME_BYTES",
                                     4 * 1024 * 1024, 1024, 64 * 1024 * 1024),
            max_queue_bytes=_env_int("STEPFRAME_MAX_QUEUE_BYTES",
                                     64 * 1024 * 1024, 1024, 1024 * 1024 * 1024),
            cap_bytes=_env_int("STEPFRAME_CAP_BYTES", 15 * _GB, 0, 10 * 1024 * _GB),
            max_age_days=_env_int("STEPFRAME_MAX_AGE_DAYS", 14, 0, 3650),
            jpeg_quality=_env_int("STEPFRAME_JPEG_QUALITY", 75, 1, 100),
            log_path=os.environ.get("STEPFRAME_LOG") or None,
            device=os.environ.get("STEPFRAME_DEVICE") or None,
        )

    # ---------- ids / records ----------
    def new_request_id(self):
        return uuid.uuid4().hex

    def _next_frame_id(self, captured_at):
        with self._cond:
            self._seq += 1
            seq = self._seq
        stamp = datetime.fromtimestamp(captured_at).strftime("%Y%m%d%H%M%S")
        return "f%s-%06d-%s" % (stamp, seq, uuid.uuid4().hex[:8])

    def _register(self, rec):
        with self._cond:
            self._registry[rec["frame_id"]] = rec
            self._registry_order.append(rec["frame_id"])
            while len(self._registry_order) > self.registry_keep:
                old = self._registry_order.popleft()
                r = self._registry.get(old)
                # never evict a still-pending record: failure correlation
                # for in-flight frames must survive.
                if r is not None and r["save_state"] == STATE_PENDING:
                    self._registry_order.append(old)
                    break
                self._registry.pop(old, None)

    def record(self, frame_id):
        with self._cond:
            r = self._registry.get(frame_id)
            return dict(r) if r else None

    def _update(self, frame_id, **fields):
        with self._cond:
            r = self._registry.get(frame_id)
            if r is not None:
                r.update(fields)
                return dict(r)
        return None

    def _log(self, rec):
        """Append one JSONL state record; logging failure never breaks
        saving or the request path, but is counted in the record."""
        if not self.log_path:
            return
        try:
            line = json.dumps(rec, ensure_ascii=False, default=str) + "\n"
            with self._log_lock:
                with open(self.log_path, "a", encoding="utf-8") as f:
                    f.write(line)
        except Exception:
            pass  # state still lives in the registry + counters

    # ---------- request-path API (non-blocking) ----------
    def capture_failed(self, request_id, reason, captured_at=None):
        """Screenshot itself failed: record capture_failed, empty path,
        never fabricate a frame_path."""
        if not self.enabled:
            return None
        ts = self._clock() if captured_at is None else captured_at
        rec = {
            "frame_id": self._next_frame_id(ts),
            "request_id": request_id,
            "captured_at": ts,
            "captured_at_iso": _iso(ts),
            "frame_kind": "full",
            "frame_path": "",
            "save_state": STATE_CAPTURE_FAILED,
            "reason": str(reason)[:300],
        }
        self._register(rec)
        with self._cond:
            self.counters[STATE_CAPTURE_FAILED] += 1
        self._log(rec)
        return dict(rec)

    def enqueue(self, png_bytes, request_id, captured_at=None,
                frame_kind="full", region=None, device=None):
        """Queue one frame for async JPG saving. Returns the public
        record immediately (state pending/dropped); never blocks on
        compression or disk. frame_kind='region' marks a cropped frame
        that must not be used as full-page evidence."""
        if not self.enabled:
            return None
        ts = self._clock() if captured_at is None else captured_at
        frame_id = self._next_frame_id(ts)
        dev = device or self.device
        parts = [self.directory]
        if dev:
            # dual-device separation even under one configured root
            parts.append("".join(c if c.isalnum() or c in "-_" else "_"
                                 for c in str(dev)))
        parts.append(datetime.fromtimestamp(ts).strftime("%Y%m%d"))
        day_dir = os.path.join(*parts)
        fname = "step-%s.jpg" % frame_id
        rec = {
            "frame_id": frame_id,
            "request_id": request_id,
            "captured_at": ts,
            "captured_at_iso": _iso(ts),
            "frame_kind": frame_kind, "device": dev,
            "region": list(region) if region else None,
            "frame_path": os.path.join(day_dir, fname),
            "save_state": STATE_PENDING,
            "reason": None,
            "png_bytes": len(png_bytes or b""),
        }
        drop_reason = None
        if not png_bytes:
            drop_reason = "empty_frame_bytes"
        elif len(png_bytes) > self.max_frame_bytes:
            drop_reason = "frame_too_large:%d>%d" % (
                len(png_bytes), self.max_frame_bytes)
        with self._cond:
            if drop_reason is None:
                if len(self._queue) >= self.max_queue_items:
                    drop_reason = "queue_full_items:%d" % self.max_queue_items
                elif self._queued_bytes + len(png_bytes) > self.max_queue_bytes:
                    drop_reason = "queue_full_bytes:%d+%d>%d" % (
                        self._queued_bytes, len(png_bytes),
                        self.max_queue_bytes)
            if drop_reason is not None:
                rec["save_state"] = STATE_DROPPED
                rec["reason"] = drop_reason
                rec["frame_path"] = ""
                self.counters[STATE_DROPPED] += 1
            else:
                self._queue.append({"rec": rec, "png": bytes(png_bytes),
                                    "enqueued_at": self._clock()})
                self._queued_bytes += len(png_bytes)
                self.counters["enqueued"] += 1
                self._cond.notify()
        self._register(rec)
        if rec["save_state"] == STATE_DROPPED:
            self._log(rec)
        return dict(rec)

    def note_ocr_result(self, frame_id, ok, error=None):
        """Failure association: OCR outcome is attached to the frame
        record so an event can be traced frame->state->reason. The frame
        file is kept either way (screenshot ok, OCR failed: keep both
        the image and the reason)."""
        if not self.enabled or not frame_id:
            return None
        rec = self._update(frame_id, ocr_ok=bool(ok),
                           ocr_error=(str(error)[:300] if error else None))
        if rec is not None:
            self._log(rec)
        return rec

    # ---------- worker (independent thread, holds no bridge locks) ----------
    def _start_worker(self):
        self._worker = threading.Thread(
            target=self._worker_loop, name="stepframe-saver", daemon=True)
        self._worker.start()

    def _worker_loop(self):
        last_cleanup = 0.0
        while True:
            with self._cond:
                while not self._queue and not self._stop:
                    self._cond.wait(timeout=5.0)
                    if self._clock() - last_cleanup > 3600:
                        break
                if self._stop and not self._queue:
                    return
                item = self._queue.popleft() if self._queue else None
                if item is not None:
                    self._queued_bytes -= len(item["png"])
                    self._inflight += 1
            if item is not None:
                try:
                    self._save_one(item)
                finally:
                    with self._cond:
                        self._inflight -= 1
            if self._clock() - last_cleanup > 3600:
                last_cleanup = self._clock()
                try:
                    self.cleanup()
                except Exception:
                    pass  # cleanup failure must not kill the saver

    def _save_one(self, item):
        rec = item["rec"]
        t0 = time.time()
        try:
            os.makedirs(os.path.dirname(rec["frame_path"]), exist_ok=True)
            n = self._writer(item["png"], rec["frame_path"],
                             self.jpeg_quality)
            done = self._clock()
            self._update(rec["frame_id"], save_state=STATE_SAVED,
                         jpg_bytes=n, saved_at=done)
            with self._cond:
                self.counters[STATE_SAVED] += 1
                self.save_latency_ms.append(
                    int((done - item["enqueued_at"]) * 1000))
                self.write_latency_ms.append(int((time.time() - t0) * 1000))
        except Exception as e:  # conversion failed: keep the original
            try:
                orig_path = rec["frame_path"][:-4] + ".png" \
                    if rec["frame_path"].endswith(".jpg") \
                    else rec["frame_path"] + ".png"
                tmp = orig_path + ".tmp"
                with open(tmp, "wb") as f:
                    f.write(item["png"])
                os.replace(tmp, orig_path)
                self._update(rec["frame_id"], save_state=STATE_SAVED,
                             frame_path=orig_path,
                             saved_format="original_png",
                             reason="conversion_failed_original_kept:%s:%s"
                             % (type(e).__name__, str(e)[:160]))
                with self._cond:
                    self.counters[STATE_SAVED] += 1
            except Exception:
                self._update(rec["frame_id"], save_state=STATE_FAILED,
                             frame_path="", reason="%s:%s" % (
                                 type(e).__name__, str(e)[:200]))
                with self._cond:
                    self.counters[STATE_FAILED] += 1
        finally:
            item["png"] = b""  # release memory promptly
            final = self.record(rec["frame_id"])
            if final is not None:
                self._log(final)

    @staticmethod
    def _write_jpg(png_bytes, dest_path, quality):
        from PIL import Image
        im = Image.open(io.BytesIO(png_bytes))
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        tmp = dest_path + ".tmp"
        im.save(tmp, format="JPEG", quality=int(quality))
        os.replace(tmp, dest_path)
        return os.path.getsize(dest_path)

    # ---------- retention: cap + age, step frames only ----------
    def _step_files(self):
        out = []
        if not os.path.isdir(self.directory):
            return out
        for root, _dirs, files in os.walk(self.directory):
            for name in files:
                if "shots" in root.split(os.sep):
                    continue
                if name.startswith("step-") and (
                        name.endswith(".jpg") or name.endswith(".png")):
                    p = os.path.join(root, name)
                    try:
                        st = os.stat(p)
                    except OSError:
                        continue
                    out.append((st.st_mtime, st.st_size, p))
        out.sort()  # oldest first
        return out

    def cleanup(self, now=None):
        """Delete oldest step frames until both the age limit and the
        byte cap hold. Only step-*.jpg under self.directory is ever
        removed; anything else (shots/, success/problem images, other
        files in the tree) is untouched. Returns a report dict."""
        now = self._clock() if now is None else now
        files = self._step_files()
        total = sum(sz for _mt, sz, _p in files)
        deleted, deleted_bytes = [], 0
        for mtime, size, path in files:
            too_old = self.max_age_s > 0 and (now - mtime) > self.max_age_s
            over_cap = self.cap_bytes > 0 and total > self.cap_bytes
            if not (too_old or over_cap):
                break  # sorted oldest-first: the rest are newer/smaller
            # hard guard: never delete outside the step-frame directory
            real_dir = os.path.realpath(self.directory)
            real_path = os.path.realpath(path)
            if os.path.commonpath([real_dir, real_path]) != real_dir:
                continue
            try:
                os.remove(path)
            except OSError:
                continue
            deleted.append(path)
            deleted_bytes += size
            total -= size
        with self._cond:
            self.counters["cleaned_files"] += len(deleted)
            self.counters["cleaned_bytes"] += deleted_bytes
        return {"deleted": deleted, "deleted_bytes": deleted_bytes,
                "remaining_files": len(files) - len(deleted),
                "remaining_bytes": total}

    # ---------- introspection / tests ----------
    def stats(self):
        with self._cond:
            return {
                "enabled": self.enabled,
                "directory": self.directory,
                "queue_items": len(self._queue),
                "queue_bytes": self._queued_bytes,
                "max_queue_items": self.max_queue_items,
                "max_frame_bytes": self.max_frame_bytes,
                "max_queue_bytes": self.max_queue_bytes,
                "cap_bytes": self.cap_bytes,
                "max_age_days": self.max_age_s / 86400.0,
                "counters": dict(self.counters),
                "save_latency": latency_summary(list(self.save_latency_ms)),
                "write_latency": latency_summary(list(self.write_latency_ms)),
            }

    def wait_idle(self, timeout=10.0):
        """Test helper: wait until the queue drains."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self._cond:
                if not self._queue and not self._inflight:
                    return True
            time.sleep(0.01)
        return False

    def shutdown(self, timeout=5.0):
        with self._cond:
            self._stop = True
            self._cond.notify_all()
        if self._worker is not None:
            self._worker.join(timeout=timeout)


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).astimezone().isoformat(
        timespec="milliseconds")


def public_fields(rec):
    """Fields merged into the /ocr JSON response. Empty when disabled,
    so the disabled response is byte-identical in shape to pre-batch1."""
    if not rec:
        return {}
    return {
        "request_id": rec.get("request_id"),
        "frame_id": rec.get("frame_id"),
        "frame_path": rec.get("frame_path") or "",
        "frame_captured_at": rec.get("captured_at_iso"),
        "frame_save_state": rec.get("save_state"),
        "frame_kind": rec.get("frame_kind"),
        "frame_region": rec.get("region"),
    }
