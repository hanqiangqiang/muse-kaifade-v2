# -*- coding: utf-8 -*-
"""Batch1 raw events + three-layer denominators (runner side).
Spec 1.3 + Codex #2/#4. Recording only: nothing here alarms, blocks, or
changes a formal action.

- Raw step events are structured and NEVER throttled (the old alog
  throttle is exactly why old denominators have gaps; replaying old
  logs marks throttled-away counts as unknown, never invents them).
- Three denominators are kept separately:
    layer1 = valid room-entry attempts
    layer2 = rounds eligible to join (has a compliant prize/bag);
             no-bag or non-compliant prize stops at layer1 only
    layer3 = rounds that should be re-opened and verified after joining
  Join feedback is success / failure / unknown; dedupe key is
  (device, account, round_id) so comment top-ups and restart-resume
  guarding never double count.
- Consecutive-unconfirmed counter: only distinct valid rounds that were
  actually joined and then verify-unconfirmed; no-bag / not-joined /
  non-compliant never count; persisted across restarts; a confirmed
  success clears it; this batch only records, no alarm.
- Hourly 30-confirmed-rounds target is recomputable per clock hour:
  confirmed device-rounds, cross-device deduped rounds, online minutes,
  effective supply, unconfirmed reasons. Unknown supply is labelled
  unknown, never inferred.
"""
import json
import os
import threading
import time
from datetime import datetime, timezone

LAYER1 = "layer1_entry"
LAYER2 = "layer2_join_eligible"
LAYER3 = "layer3_verify"

OUTCOME_NO_BAG = "no_bag"
OUTCOME_NONCOMPLIANT = "prize_noncompliant"
OUTCOME_ENTERED = "entered"
OUTCOME_ENTRY_FAILED = "entry_failed"
JOIN_SUCCESS = "success"
JOIN_FAILURE = "failure"
JOIN_UNKNOWN = "unknown"
VERIFY_CONFIRMED = "confirmed"
VERIFY_UNCONFIRMED = "unconfirmed"
VERIFY_UNKNOWN = "unknown"

UNKNOWN = "unknown"


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).astimezone().isoformat(
        timespec="milliseconds")


class RawEventLog:
    """Append-only JSONL, one line per step, no throttle. Write failure
    is reported to the caller as False and counted; it never raises
    into the formal flow."""

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        self.written = 0
        self.write_failed = 0

    def emit(self, event):
        rec = dict(event)
        rec.setdefault("ts", time.time())
        rec["ts_iso"] = _iso(rec["ts"])
        line = json.dumps(rec, ensure_ascii=False, default=str) + "\n"
        try:
            with self._lock:
                d = os.path.dirname(os.path.abspath(self.path))
                os.makedirs(d, exist_ok=True)
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(line)
            self.written += 1
            return True
        except Exception:
            self.write_failed += 1
            return False

    def step(self, room, action, expected=None, actual=None, layer=None,
             frame=None, request_id=None, round_id=None, device=None,
             account=None, **kw):
        """One raw step event with frame/request correlation so a
        failure can be traced to frame state + reason (Codex #2)."""
        frame = frame or {}
        return self.emit({
            "kind": "step", "room": room, "action": action,
            "device": device, "account": account,
            "expected": expected, "actual": actual, "layer": layer,
            "round_id": round_id,
            "request_id": request_id or frame.get("request_id"),
            "frame_id": frame.get("frame_id"),
            "frame_path": frame.get("frame_path"),
            "frame_save_state": frame.get("frame_save_state")
            or frame.get("save_state") or UNKNOWN,
            "frame_kind": frame.get("frame_kind"),
            **kw,
        })


class ThreeLayerTracker:
    """In-memory three-layer accounting with optional JSON persistence
    for the consecutive-unconfirmed counter (survives restart)."""

    def __init__(self, state_path=None, device="", account=""):
        self.state_path = state_path
        self.device = device
        self.account = account
        self._lock = threading.Lock()
        # round_key -> record
        self.rounds = {}
        self.independent_events = []
        self.consecutive_unconfirmed = 0
        self._unconfirmed_round_keys = []
        self._load_state()

    # ----- persistence (counter only; rounds are recomputable) -----
    def _load_state(self):
        if not self.state_path:
            return
        try:
            with open(self.state_path, encoding="utf-8") as f:
                st = json.load(f)
            self.consecutive_unconfirmed = int(
                st.get("consecutive_unconfirmed", 0))
            self._unconfirmed_round_keys = list(
                st.get("unconfirmed_round_keys", []))
            # Full round reconstruction across restart (Codex batch1.2):
            # rounds + independent events persist, not just the counter.
            for kstr, r in (st.get("rounds") or {}).items():
                if isinstance(r, dict):
                    key = tuple(kstr.split("|", 2))
                    if len(key) == 3:
                        self.rounds[key] = r
            self.independent_events = list(st.get("independent_events") or [])
        except Exception:
            pass  # missing/corrupt state starts empty, never crashes

    def _save_state(self):
        if not self.state_path:
            return False
        try:
            d = os.path.dirname(os.path.abspath(self.state_path))
            os.makedirs(d, exist_ok=True)
            tmp = self.state_path + ".%d.tmp" % os.getpid()
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({
                    "consecutive_unconfirmed":
                        self.consecutive_unconfirmed,
                    "unconfirmed_round_keys":
                        self._unconfirmed_round_keys,
                    "rounds": {"|".join(k): v
                               for k, v in self.rounds.items()},
                    "independent_events": self.independent_events[-5000:],
                    "saved_at": _iso(time.time()),
                }, f, ensure_ascii=False)
                f.flush(); os.fsync(f.fileno())
            os.replace(tmp, self.state_path)
            return True
        except Exception:
            return False

    def _key(self, round_id, device=None, account=None):
        return (device or self.device, account or self.account,
                str(round_id))

    def _round(self, round_id, room, ts, device=None, account=None):
        key = self._key(round_id, device, account)
        r = self.rounds.get(key)
        if r is None:
            r = {"round_id": str(round_id), "room": room,
                 "device": key[0], "account": key[1],
                 "layer1": None, "layer2": None, "layer3": None,
                 "join_feedback": None, "clicked_join": False,
                 "dispatched": False, "dispatched_ts": None,
                 "feedback_ts": None, "should_verify_ts": None,
                 "verify_ts": None, "actions": [],
                 "verify": None, "unconfirmed_reason": None,
                 "first_ts": ts, "confirmed_ts": None}
            self.rounds[key] = r
        return key, r

    # ----- layer recording: independent events at each place -----
    EVENT_KINDS = ("valid_request", "eligible", "dispatched", "feedback",
                   "should_verify", "verify_result")

    def record_event(self, kind, round_id, room, outcome=None, ts=None,
                     device=None, account=None, action=None, frame=None,
                     request_id=None, reason=None, **kw):
        """One independent denominator event. Kinds: valid_request
        (layer1), eligible (layer2), dispatched (actual tap sent),
        feedback (success/failure/unknown), should_verify (layer3),
        verify_result (confirmed/unconfirmed/unknown). Device/account/
        stable round/action/frame are carried on every event; no-bag /
        non-compliant rounds stop at layer1 and later kinds are recorded
        as blocked, never counted. Restart/comment-top-up duplicates of
        the same kind+outcome are flagged deduped and do not create a
        second denominator entry."""
        if kind not in self.EVENT_KINDS:
            raise ValueError("unknown denominator event %r" % kind)
        ts = time.time() if ts is None else ts
        frame = frame or {}
        with self._lock:
            key, r = self._round(round_id, room, ts, device, account)
            blocked = r["layer1"] in (OUTCOME_NO_BAG, OUTCOME_NONCOMPLIANT) \
                and kind != "valid_request"
            dedupe_key = (key, kind, outcome)
            deduped = any(
                (tuple(e.get("_key") or ()), e.get("kind"),
                 e.get("outcome")) == dedupe_key
                and not e.get("blocked")
                for e in self.independent_events)
            event = {"kind": kind, "outcome": outcome, "room": room,
                     "device": key[0], "account": key[1],
                     "round_id": str(round_id), "action": action,
                     "frame_id": frame.get("frame_id"),
                     "request_id": request_id or frame.get("request_id"),
                     "reason": reason, "ts": ts, "blocked": bool(blocked),
                     "deduped": bool(deduped), "_key": list(key), **kw}
            self.independent_events.append(event)
            if action and action not in r["actions"]:
                r["actions"].append(action)
            if not blocked:
                if kind == "valid_request":
                    if r["layer1"] is None:
                        r["layer1"] = outcome or "attempt"
                        r["layer1_ts"] = ts
                    elif r["layer1"] == "attempt" and outcome not in (
                            None, "attempt"):
                        r["layer1"] = outcome
                elif kind == "eligible":
                    if r["layer2"] is None:
                        r["layer2"] = "eligible"
                        r["layer2_ts"] = ts
                elif kind == "dispatched":
                    if not r["dispatched"]:
                        r["dispatched"] = True
                        r["dispatched_ts"] = ts
                    r["clicked_join"] = True
                elif kind == "feedback":
                    if outcome in (JOIN_SUCCESS, JOIN_FAILURE, JOIN_UNKNOWN):
                        if r["join_feedback"] in (None, JOIN_UNKNOWN) \
                                or outcome != JOIN_UNKNOWN:
                            r["join_feedback"] = outcome
                            r["feedback_ts"] = ts
                elif kind == "should_verify":
                    if r["layer3"] is None:
                        r["layer3"] = "should_verify"
                        r["layer3_ts"] = ts
                    r["should_verify_ts"] = r.get("should_verify_ts") or ts
                elif kind == "verify_result":
                    self._apply_verify(key, r, outcome, reason, ts)
            self._save_state()
            out = dict(r)
            out["_event"] = {k: v for k, v in event.items() if k != "_key"}
            return out

    def _apply_verify(self, key, r, outcome, reason, ts):
        if outcome == VERIFY_CONFIRMED:
            if r["verify"] != VERIFY_CONFIRMED:
                r["verify"] = VERIFY_CONFIRMED
                r["confirmed_ts"] = ts
                r["verify_ts"] = ts
            self.consecutive_unconfirmed = 0
            self._unconfirmed_round_keys = []
        elif outcome == VERIFY_UNCONFIRMED:
            if r["verify"] != VERIFY_CONFIRMED:
                r["verify"] = VERIFY_UNCONFIRMED
                r["unconfirmed_reason"] = reason or UNKNOWN
                r["verify_ts"] = ts
            kstr = "|".join(key)
            if r["clicked_join"] and r["verify"] == VERIFY_UNCONFIRMED \
                    and kstr not in self._unconfirmed_round_keys:
                self._unconfirmed_round_keys.append(kstr)
                self.consecutive_unconfirmed = len(
                    self._unconfirmed_round_keys)
        elif outcome == VERIFY_UNKNOWN:
            if r["verify"] is None:
                r["verify"] = VERIFY_UNKNOWN
                r["unconfirmed_reason"] = reason or UNKNOWN
                r["verify_ts"] = ts

    def record_valid_request(self, round_id, room, outcome="attempt",
                             **kw):
        return self.record_event("valid_request", round_id, room,
                                 outcome=outcome, **kw)

    def record_entry(self, round_id, room, outcome, ts=None,
                     device=None, account=None, **kw):
        return self.record_event("valid_request", round_id, room,
                                 outcome=outcome, ts=ts, device=device,
                                 account=account, **kw)

    def record_eligible(self, round_id, room, **kw):
        return self.record_event("eligible", round_id, room,
                                 outcome="eligible", **kw)

    def record_join_eligible(self, round_id, room, ts=None,
                             device=None, account=None, **kw):
        return self.record_event("eligible", round_id, room,
                                 outcome="eligible", ts=ts, device=device,
                                 account=account, **kw)

    def record_dispatched(self, round_id, room, action="join_tap", **kw):
        return self.record_event("dispatched", round_id, room,
                                 outcome="dispatched", action=action, **kw)

    def record_feedback(self, round_id, room, feedback=JOIN_UNKNOWN, **kw):
        return self.record_event("feedback", round_id, room,
                                 outcome=feedback, **kw)

    def record_join_click(self, round_id, room, feedback=JOIN_UNKNOWN,
                          ts=None, device=None, account=None, **kw):
        # Actual dispatch + its feedback are separate events; a comment
        # top-up re-click dedupes at round level.
        self.record_event("dispatched", round_id, room,
                          outcome="dispatched", ts=ts, device=device,
                          account=account, action="join_tap", **kw)
        return self.record_event("feedback", round_id, room,
                                 outcome=feedback, ts=ts, device=device,
                                 account=account, **kw)

    def record_should_verify(self, round_id, room, **kw):
        return self.record_event("should_verify", round_id, room,
                                 outcome="should_verify", **kw)

    def record_verify_result(self, round_id, room, outcome, reason=None,
                             **kw):
        return self.record_event("verify_result", round_id, room,
                                 outcome=outcome, reason=reason, **kw)

    def record_verify(self, round_id, room, outcome, reason=None,
                      ts=None, device=None, account=None, **kw):
        self.record_event("should_verify", round_id, room,
                          outcome="should_verify", ts=ts, device=device,
                          account=account, **kw)
        return self.record_event("verify_result", round_id, room,
                                 outcome=outcome, reason=reason, ts=ts,
                                 device=device, account=account, **kw)

    # ----- recompute -----
    def summary(self):
        with self._lock:
            rounds = list(self.rounds.values())
        l1 = [r for r in rounds if r["layer1"] is not None]
        l2 = [r for r in rounds if r["layer2"] is not None]
        l3 = [r for r in rounds if r["layer3"] is not None]
        clicked = [r for r in rounds if r["clicked_join"]]
        confirmed = [r for r in rounds
                     if r["verify"] == VERIFY_CONFIRMED]
        return {
            "layer1_denominator": len(l1),
            "layer1_no_bag": sum(1 for r in l1
                                 if r["layer1"] == OUTCOME_NO_BAG),
            "layer1_noncompliant": sum(
                1 for r in l1 if r["layer1"] == OUTCOME_NONCOMPLIANT),
            "layer2_denominator": len(l2),
            "layer3_denominator": len(l3),
            "clicked_join": len(clicked),
            "dispatched": sum(1 for r in rounds if r.get("dispatched")),
            "verify_outcomes": {
                k: sum(1 for r in rounds if r["verify"] == k)
                for k in (VERIFY_CONFIRMED, VERIFY_UNCONFIRMED,
                          VERIFY_UNKNOWN)},
            "independent_events": len(self.independent_events),
            "join_feedback": {
                k: sum(1 for r in clicked if r["join_feedback"] == k)
                for k in (JOIN_SUCCESS, JOIN_FAILURE, JOIN_UNKNOWN)},
            "confirmed": len(confirmed),
            "unconfirmed": sum(1 for r in rounds
                               if r["verify"] == VERIFY_UNCONFIRMED),
            "unknown": sum(1 for r in rounds
                           if r["verify"] == VERIFY_UNKNOWN),
            "confirmed_over_clicked": (
                sum(r["verify"] == VERIFY_CONFIRMED for r in clicked) / len(clicked) if clicked else None),
            "consecutive_unconfirmed": self.consecutive_unconfirmed,
        }

    def hourly(self, online_minutes=None, effective_supply=None):
        """Per clock-hour recompute: three denominators, dispatched /
        clicked-join, full confirmed, confirmed device-rounds (台次),
        cross-device deduped rounds, online minutes, effective supply
        (unknown when not supplied, never inferred), unconfirmed
        reasons. Each layer is counted in its own event hour."""
        with self._lock:
            rounds = list(self.rounds.values())

        def hour_of(ts):
            return datetime.fromtimestamp(ts).strftime("%Y-%m-%dT%H:00")

        hours = {}

        def bucket(hour):
            return hours.setdefault(hour, {
                "hour": hour, "layer1_denominator": 0,
                "layer2_denominator": 0, "layer3_denominator": 0,
                "dispatched": 0, "clicked_join": 0,
                "confirmed_device_rounds": 0, "_dedup": set(),
                "unconfirmed": 0, "unconfirmed_reasons": {},
                "unknown": 0, "unknown_reasons": {},
                "_cohort_confirmed": 0})

        for r in rounds:
            if r.get("layer1_ts"):
                bucket(hour_of(r["layer1_ts"]))["layer1_denominator"] += 1
            if r.get("layer2_ts"):
                bucket(hour_of(r["layer2_ts"]))["layer2_denominator"] += 1
            if r.get("layer3_ts"):
                bucket(hour_of(r["layer3_ts"]))["layer3_denominator"] += 1
            if r.get("dispatched_ts"):
                h = bucket(hour_of(r["dispatched_ts"]))
                h["dispatched"] += 1
                h["clicked_join"] += 1
            if r["verify"] == VERIFY_CONFIRMED and r.get("confirmed_ts"):
                h = bucket(hour_of(r["confirmed_ts"]))
                h["confirmed_device_rounds"] += 1
                # cross-device dedupe by room + draw identity in round_id
                rid = str(r["round_id"])
                draw_part = rid.rsplit("@", 1)[-1] if "@" in rid else rid
                h["_dedup"].add((r["room"], draw_part))
            # 未确认/未知与应核验(layer3)同cohort对账(2027-01-02
            # dot157: hourly只统计显式unconfirmed漏unknown, 三小时
            # 未确认全0)。按layer3_ts归小时, unknown单列带原因;
            # confirmed cohort同口径供对账, 不改confirmed_ts的
            # confirmed_device_rounds既有口径。
            if r["verify"] in (VERIFY_CONFIRMED, VERIFY_UNCONFIRMED,
                               VERIFY_UNKNOWN):
                ts = r.get("layer3_ts") or r.get("verify_ts") \
                    or r.get("layer1_ts") or r["first_ts"]
                h = bucket(hour_of(ts))
                if r["verify"] == VERIFY_CONFIRMED:
                    h["_cohort_confirmed"] += 1
                else:
                    _k = ("unconfirmed" if r["verify"] == VERIFY_UNCONFIRMED
                          else "unknown")
                    h[_k] += 1
                    reason = r.get("unconfirmed_reason") or UNKNOWN
                    h[_k + "_reasons"][reason] = \
                        h[_k + "_reasons"].get(reason, 0) + 1
        out = []
        for hour in sorted(hours):
            h = hours[hour]
            out.append({
                "hour": hour,
                "layer1_denominator": h["layer1_denominator"],
                "layer2_denominator": h["layer2_denominator"],
                "layer3_denominator": h["layer3_denominator"],
                "dispatched": h["dispatched"],
                "clicked_join": h["clicked_join"],
                "confirmed": h["confirmed_device_rounds"],
                "confirmed_device_rounds": h["confirmed_device_rounds"],
                "confirmed_dedup_rounds": len(h["_dedup"]),
                "online_minutes": (online_minutes or {}).get(
                    hour, UNKNOWN),
                "effective_supply": (effective_supply or {}).get(
                    hour, UNKNOWN),
                "supply_unknown": (effective_supply or {}).get(
                    hour) is None,
                "unconfirmed": h["unconfirmed"],
                "unconfirmed_reasons": h["unconfirmed_reasons"],
                "unknown": h["unknown"],
                "unknown_reasons": h["unknown_reasons"],
                "verify_cohort_confirmed": h["_cohort_confirmed"],
                "verify_cohort_pending": max(
                    0, h["layer3_denominator"] - h["_cohort_confirmed"]
                    - h["unconfirmed"] - h["unknown"]),
                "verify_cohort_reconciled": (
                    h["_cohort_confirmed"] + h["unconfirmed"]
                    + h["unknown"] <= h["layer3_denominator"]),
                "confirmed_per_online_hour": (
                    round(h["confirmed_device_rounds"] * 60.0 / om, 2)
                    if isinstance((om := (online_minutes or {}).get(hour)), (int, float)) and om > 0
                    else UNKNOWN),
                "target_30_met": h["confirmed_device_rounds"] >= 30,
                "target_30_met_online": (
                    h["confirmed_device_rounds"] * 60.0 / om >= 30
                    if isinstance((om := (online_minutes or {}).get(hour)), (int, float)) and om > 0
                    else UNKNOWN),
            })
        return out

def frame_fields_from_response(d):
    """Runner-side extraction with old-bridge compatibility: a response
    without frame fields yields save_state='unknown', never a crash and
    never an invented path."""
    if not isinstance(d, dict) or "frame_id" not in d:
        return {"request_id": (d or {}).get("request_id")
                if isinstance(d, dict) else None,
                "frame_id": None, "frame_path": None,
                "frame_captured_at": None,
                "frame_save_state": UNKNOWN, "frame_kind": None,
                "frame_region": None}
    return {
        "request_id": d.get("request_id"),
        "frame_id": d.get("frame_id"),
        "frame_path": d.get("frame_path") or None,
        "frame_captured_at": d.get("frame_captured_at"),
        "frame_save_state": d.get("frame_save_state") or UNKNOWN,
        "frame_kind": d.get("frame_kind"),
        "frame_region": d.get("frame_region"),
    }
