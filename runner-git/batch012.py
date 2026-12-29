# -*- coding: utf-8 -*-
"""Codex batch0-2 shared helpers: persistent fault ledger + small pure
decisions shared by runner/watchdog (spec 2.2-2.4, report batch2.4).

Fault counting rule: discovered/decided are recorded but NEVER count;
only an actual execution counts, atomically, under a shared fault id
(not a room name, not a per-entry category bucket). The 6th consecutive
execution of the same fault (limit 5, no recovery in between) is
prohibited across all entry points. A corrupt ledger blocks execution
(safe side) instead of resetting the count.
"""
import hashlib
import json
import os
import threading
import time

FAULT_LIMIT = 5
PHASES = ("discovered", "decided", "executed", "result", "recovered",
          "blocked_limit")


def make_fault_id(kind, device="", round_id=None, category=None):
    """Stable shared fault id. Room/host names are deliberately not an
    input: the same fault in different rooms/entries must share a count,
    and a room name must not mint a fresh budget."""
    if category == "popup_unresponsive": category = "unresponsive"
    if category == "unreadable": category = "unreadable_3"
    basis = "|".join(str(x or "") for x in
                     (kind, device, round_id or "", category or ""))
    return "%s:%s" % (kind, hashlib.sha256(basis.encode()).hexdigest()[:16])


class _FileLock:
    """Cross-process lock (msvcrt on Windows, fcntl elsewhere)."""

    def __init__(self, path):
        self.path = path
        self._fh = None

    def __enter__(self):
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        self._fh = open(self.path, "a+")
        try:
            import msvcrt
            for _ in range(100):
                try:
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
                    return self
                except OSError:
                    time.sleep(0.05)
            raise TimeoutError("fault ledger lock timeout")
        except ImportError:
            import fcntl
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
            return self

    def __exit__(self, *exc):
        try:
            try:
                import msvcrt
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
            except ImportError:
                import fcntl
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
        finally:
            self._fh.close()
        return False


class FaultLedger:
    def __init__(self, path, limit=FAULT_LIMIT):
        self.path = path
        self.limit = int(limit)
        self._thread_lock = threading.Lock()

    def _load(self):
        if not os.path.exists(self.path):
            return {"faults": {}}
        with open(self.path, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(
                data.get("faults"), dict):
            raise ValueError("fault_ledger_corrupt")
        return data

    def _save(self, data):
        tmp = "%s.%d.tmp" % (self.path, os.getpid())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        with open(tmp, encoding="utf-8") as f:
            if json.load(f) != data:
                raise ValueError("fault_ledger_readback_mismatch")
        os.replace(tmp, self.path)

    def _transact(self, fn):
        with self._thread_lock:
            with _FileLock(self.path + ".lock"):
                data = self._load()
                result = fn(data)
                self._save(data)
                return result

    @staticmethod
    def _rec(data, fault_id):
        return data["faults"].setdefault(fault_id, {
            "fault_id": fault_id, "executed_consecutive": 0,
            "executed_total": 0, "events": []})

    def record(self, fault_id, phase, entry_point=None, detail="",
               now=None):
        """Record discovered/decided/result/recovered. Never counts as
        an execution. Recovery resets the consecutive count."""
        if phase not in PHASES:
            raise ValueError("unknown fault phase %r" % phase)
        if phase == "executed":
            raise ValueError("use try_execute() for executions")
        now = time.time() if now is None else now

        def fn(data):
            rec = self._rec(data, fault_id)
            rec["events"].append({"phase": phase, "entry_point": entry_point,
                                  "detail": str(detail)[:300], "ts": now})
            rec["events"] = rec["events"][-200:]
            if phase == "recovered":
                rec["executed_consecutive"] = 0
                rec["recovered_at"] = now
                rec.pop("pending",None)
            return dict(rec)
        return self._transact(fn)

    def executed_count(self, fault_id):
        with self._thread_lock:
            with _FileLock(self.path + ".lock"):
                rec = self._load()["faults"].get(fault_id) or {}
                return int(rec.get("executed_consecutive") or 0)

    def can_execute(self, fault_id):
        try:
            return self.executed_count(fault_id) < self.limit
        except Exception:
            return False  # corrupt ledger: block, never reset

    def run_close(self, fault_id, entry, action, recheck):
        """One outstanding reservation across processes. Unknown stays blocked."""
        def reserve(data):
            rec = self._rec(data, fault_id)
            if rec.get("pending") or rec["executed_consecutive"] >= self.limit:
                return False
            rec["pending"] = {"entry_point":entry,"ts":time.time()}
            return True
        if not self._transact(reserve):
            return False
        result = {"dispatched":False}
        try:
            if recheck():
                result = None
                result = action()
        finally:
            def settle(data):
                rec=self._rec(data,fault_id)
                phase="unknown"
                if isinstance(result,dict):
                    if result.get("dispatched") is False or result.get("err")=="gate_busy":
                        phase="not_sent"
                    elif result.get("ok") is True or result.get("dispatched") is True:
                        phase="executed"
                        rec["executed_consecutive"]+=1
                        rec["executed_total"]+=1
                if phase!="unknown":rec.pop("pending",None)
                rec["events"].append(dict(phase=phase,entry_point=entry,ts=time.time()))
                rec["events"]=rec["events"][-200:]
                return phase
            phase=self._transact(settle)
        return phase=="executed" and result.get("ok") is True

    def try_execute(self, fault_id, entry_point=None, detail="",
                    now=None):
        """Atomically count one ACTUAL execution. Returns
        (allowed, consecutive_count_after_or_at_block). The 6th
        consecutive execution is refused and recorded as blocked_limit
        (not as an execution). Corrupt ledger refuses."""
        now = time.time() if now is None else now

        def fn(data):
            rec = self._rec(data, fault_id)
            if rec.get("pending") or rec["executed_consecutive"] >= self.limit:
                rec["events"].append({
                    "phase": "blocked_limit", "entry_point": entry_point,
                    "detail": str(detail)[:300], "ts": now})
                rec["events"] = rec["events"][-200:]
                return (False, rec["executed_consecutive"])
            rec["executed_consecutive"] += 1
            rec["executed_total"] += 1
            rec["events"].append({
                "phase": "executed", "entry_point": entry_point,
                "detail": str(detail)[:300], "ts": now,
                "count": rec["executed_consecutive"]})
            rec["events"] = rec["events"][-200:]
            return (True, rec["executed_consecutive"])
        try:
            return self._transact(fn)
        except Exception:
            return (False, self.limit)  # corrupt ledger: block


# ---------------------------------------------------------- coupon once --
class CouponOnce:
    """Coupon handling is once per (context, frame/request): a second
    layer seeing the same coupon frame must neither close it again nor
    clear/increment any streak; it continues the original action."""

    def __init__(self):
        self._seen = {}
        self._lock = threading.Lock()

    def claim(self, context, frame_key):
        """True = this caller handles the coupon; False = already
        handled for this frame, continue original action only."""
        key = (str(context), str(frame_key))
        with self._lock:
            if key in self._seen:
                return False
            self._seen[key] = time.time()
            if len(self._seen) > 512:
                for old in sorted(self._seen, key=self._seen.get)[:256]:
                    self._seen.pop(old, None)
            return True


def decide_coupon_once(already_handled, stop_can_launch=True):
    if not stop_can_launch:
        return {"action": "record_only_no_close",
                "reason": "stop_order_active_do_not_operate_coupon",
                "count_delta": 0, "reset_streak": False,
                "continue_original": False}
    if already_handled:
        return {"action": "continue_original_action",
                "reason": "coupon_already_handled_once_no_reclose_no_count_no_reset",
                "count_delta": 0, "reset_streak": False,
                "continue_original": True}
    return {"action": "close_coupon_only",
            "reason": "coupon_close_once_then_continue_original",
            "count_delta": 0, "reset_streak": False,
            "continue_original": True}


# ------------------------------------------------------------- reopen --
def decide_reopen_navigation(reopen_result, navigated_to=None,
                             fresh_card_coord=None,
                             fresh_from_post_reopen_frame=False):
    """After close/reopen the caller must navigate 我→关注→直播中 and
    re-find the card. Feed/live alone is not proof; failure forbids any
    old coordinate."""
    if not reopen_result or reopen_result.get("success") is None:
        return {"action": "reread_no_tap", "use_coord": None,
                "reason": "reopen_result_not_passed_back_old_coord_forbidden"}
    if not reopen_result.get("success"):
        return {"action": "record_and_reread_no_tap", "use_coord": None,
                "reason": "reopen_failed_old_coord_forbidden"}
    if navigated_to != "following_live_list":
        return {"action": "navigate_me_following_live_no_tap",
                "use_coord": None,
                "reason": "feed_or_live_not_proof_must_navigate_me_following_live"}
    if fresh_card_coord is None or not fresh_from_post_reopen_frame:
        return {"action": "refind_card_no_tap", "use_coord": None,
                "reason": "no_fresh_card_coord_old_coord_forbidden"}
    return {"action": "tap_fresh_card", "use_coord": fresh_card_coord,
            "reason": "reopen_ok_navigated_following_live_fresh_card"}
