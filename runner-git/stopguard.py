# -*- coding: utf-8 -*-
"""Batch 2 pure decisions: stop orders, guard protection, force-stop exits.

Spec: windows-spec-20261228/spec-readback-blurfix.md sections 2.1-2.4.
Offline / side-effect free by default: every function takes plain data
(dicts / strings / numbers) and returns plain data.  The runner (or
maint.py / watchdog.py) owns all file IO, tapping, adb and logging; it
feeds file *contents* in and acts on the returned decision.  The only
IO helpers are read_stop_files()/plan_stop_file_writes(), which merely
read / describe writes -- plan_* never writes.

Dependency (spec 1.2): page categories come from batch-1 shadow
classification (shadow.py classify(): popup_unresponsive, popup_coupon,
entered_live_room, still_on_list, unreadable, ...).  This module never
re-classifies a screenshot itself; an unknown/missing category defaults
to "do not close Douyin, record only".
"""

import copy
import json
import os
import threading
import time
from datetime import datetime, timezone

# ---------------------------------------------------------------- 2.1 --
# Dual stop files (spec 2.1): user stop and maintenance pause live in
# separate files and never overwrite each other.  The legacy single
# file "stop" is still read for migration / rollback compatibility.
USER_STOP_FILE = "stop_user.json"
MAINT_STOP_FILE = "stop_maintenance.json"
LEGACY_STOP_FILE = "stop"


def _parse_ts(value):
    """Epoch float from epoch number or ISO-8601 string; None if absent/bad."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        pass
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def parse_stop_content(raw, source="legacy"):
    """Parse one stop file's *content* (spec 2.1 migration compatibility).

    raw: None = file absent; str/bytes = file content; dict = already
    parsed JSON.  source: "user" | "maintenance" | "legacy".

    Returns dict: present, kind ("user"|"maintenance"|None), meta,
    deadline (epoch|None), task_id, corrupt (bool), reason.

    Compatibility rules mirror the old watchdog stop_info(): legacy
    kind=user -> user; kind=maintenance or a deadline/task_id present
    -> maintenance; empty / unparseable / unknown-kind legacy content
    -> corrupt, treated on the safe side as a user stop (never launch).
    In the dual files the file itself declares the kind, so a user file
    holding maintenance JSON (or vice versa) is corrupt, not silently
    reinterpreted.
    """
    out = {"present": raw is not None, "kind": None, "meta": {},
           "deadline": None, "task_id": None, "corrupt": False,
           "source": source, "reason": "absent"}
    if raw is None:
        return out
    meta = raw
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        if not raw.strip():
            out.update(corrupt=True, kind="user",
                       reason="empty_stop_file_default_no_launch")
            return out
        try:
            meta = json.loads(raw)
        except Exception:
            out.update(corrupt=True, kind="user",
                       reason="unparseable_stop_file_default_no_launch")
            return out
    if not isinstance(meta, dict):
        out.update(corrupt=True, kind="user",
                   reason="stop_file_not_object_default_no_launch")
        return out
    out["meta"] = meta
    out["deadline"] = _parse_ts(meta.get("deadline"))
    out["task_id"] = meta.get("task_id")
    kind = meta.get("kind")
    if source in ("user", "maintenance"):
        if kind is not None and kind != source:
            out.update(corrupt=True, kind="user",
                       reason="kind_mismatch_in_%s_file_default_no_launch" % source)
            return out
        out.update(kind=source, reason="dual_file_%s" % source)
        if source == "maintenance" and not meta.get("task_id"):
            out["missing_task_id"] = True
        return out
    # legacy single file: WHITELIST migration only (Codex batch2.1).
    # Whitelisted old formats: kind=user; kind=maintenance;
    # no kind but BOTH task_id and deadline (old maint writer shape).
    # Any other kind (e.g. kind=bad with a deadline) is corrupt and
    # blocks launching -- a deadline alone never makes it maintenance.
    if kind == "user":
        out.update(kind="user", reason="legacy_kind_user")
    elif kind == "maintenance":
        out.update(kind="maintenance", reason="legacy_maintenance")
    elif kind is None and meta.get("task_id") and meta.get("deadline"):
        out.update(kind="maintenance",
                   reason="legacy_whitelist_task_id_deadline_maintenance")
    else:
        out.update(corrupt=True, kind="user",
                   reason="legacy_unknown_kind_default_no_launch")
    return out


def _stop_active(parsed, now):
    """A parsed stop blocks launching at `now` (spec 2.1).

    User stop: active until its deadline/condition is cleared by an
    explicit resume -- a deadline in the file means "stop until then";
    no deadline means stop until explicitly lifted.  Maintenance:
    active until its deadline (no deadline = still paused, safe side).
    Corrupt content is always active (default: do not launch).
    """
    if not parsed["present"]:
        return False
    if parsed["corrupt"]:
        return True
    if parsed["deadline"] is not None:
        return now < parsed["deadline"]
    return True


def evaluate_stop_state(user_raw=None, maint_raw=None, legacy_raw=None,
                        now=None):
    """Unified stop judgement for runner/watchdog/maint/startup (2.1).

    User stop has priority over maintenance; either one blocks launch.
    Legacy content is honoured only as migration input: if a dual file
    already carries that kind, the dual file wins for that kind, but a
    corrupt legacy file still blocks (safe side) until migrated/cleared
    deliberately -- it is never silently ignored.
    """
    now = time.time() if now is None else now
    user = parse_stop_content(user_raw, "user")
    maint = parse_stop_content(maint_raw, "maintenance")
    legacy = parse_stop_content(legacy_raw, "legacy")
    if legacy["present"]:
        if legacy["kind"] == "user" and not user["present"]:
            user = legacy
        elif legacy["kind"] == "maintenance" and not maint["present"]:
            maint = legacy
        elif legacy["corrupt"]:
            # keep corrupt legacy visible even if dual files exist
            if not user["present"]:
                user = legacy
            else:
                user = dict(user, corrupt=True,
                            reason="corrupt_legacy_stop_also_present")
    user_active = _stop_active(user, now)
    maint_active = _stop_active(maint, now)
    corrupt = bool(user["corrupt"] or maint["corrupt"] or legacy["corrupt"])
    if user_active:
        blocking, reason = "user", user["reason"]
    elif maint_active:
        blocking, reason = "maintenance", maint["reason"]
    else:
        blocking, reason = None, "no_active_stop"
    return {
        "can_launch": blocking is None,
        "blocking_kind": blocking,
        "user_active": user_active,
        "maintenance_active": maint_active,
        "corrupt": corrupt,
        "record": corrupt,          # spec: corrupt -> do not launch + record
        "reason": reason,
        "user": user, "maintenance": maint, "legacy": legacy,
        "now": now,
    }


def decide_maintenance_resume(state, task_id=None, now=None):
    """May a maintenance resume relaunch? (spec 2.1)

    Only the pause belonging to the *current* maintenance task may be
    lifted; a late resume from an old task must not lift a newer pause
    or a user stop.  Even a matching resume does not relaunch while a
    user stop (or corrupt stop file) is present.
    `state` is an evaluate_stop_state() result.
    """
    now = time.time() if now is None else now
    maint = state["maintenance"]
    if state["corrupt"]:
        return {"resume_maintenance": False, "can_launch": False,
                "reason": "corrupt_stop_file_default_no_launch_record"}
    if maint["present"] and (not task_id or not maint.get("task_id")
                             or maint.get("task_id") != task_id):
        # Missing task_id on either side never lifts a pause: only the
        # exact maintenance task that wrote it may clear it.
        return {"resume_maintenance": False, "can_launch": False,
                "reason": "maintenance_resume_requires_exact_task_id"}
    if state["user_active"]:
        return {"resume_maintenance": True, "can_launch": False,
                "reason": "maintenance_lifted_but_user_stop_still_active"}
    return {"resume_maintenance": True, "can_launch": True,
            "reason": "maintenance_lifted_no_user_stop"}


def decide_user_stop_scope(duration_s=None, condition=None,
                           generic_pause=False, phone_clear=False,
                           next_golden_epoch=None, now=None):
    """How long a user stop lasts (spec 2.1 last sentences).

    Explicit duration -> that long; explicit condition (e.g. tonight)
    -> until the condition, lifted explicitly; a bare "pause the draw"
    with the phone clearly idle -> until the next golden period (the
    caller supplies that epoch; this module invents no schedule);
    anything unclear -> ask the user, do not guess a duration.
    """
    now = time.time() if now is None else now
    if duration_s is not None and duration_s > 0:
        return {"action": "stop_until", "deadline": now + duration_s,
                "condition": None, "reason": "explicit_duration"}
    if condition:
        return {"action": "stop_until_condition", "deadline": None,
                "condition": condition, "reason": "explicit_condition"}
    if generic_pause and phone_clear and next_golden_epoch:
        return {"action": "stop_until", "deadline": float(next_golden_epoch),
                "condition": None,
                "reason": "generic_pause_phone_clear_until_next_golden"}
    return {"action": "ask_user", "deadline": None, "condition": None,
            "reason": "stop_scope_unclear_ask_first"}


# Pure state transitions so the seven cross cases (spec 2.1 proof) are
# testable without files.  A state is {"user": raw|None, "maint": raw|None,
# "legacy": raw|None} holding file *contents* (dicts or strings).
def apply_user_stop(state, meta):
    s = copy.deepcopy(state)
    s["user"] = dict(meta, kind="user")   # never touches maintenance file
    return s


def apply_maintenance_pause(state, meta):
    s = copy.deepcopy(state)
    s["maint"] = dict(meta, kind="maintenance")  # never touches user file
    return s


def apply_maintenance_resume(state, task_id=None, now=None):
    """Returns (new_state, decision).  Only clears the matching pause."""
    ev = evaluate_stop_state(state.get("user"), state.get("maint"),
                             state.get("legacy"), now=now)
    dec = decide_maintenance_resume(ev, task_id=task_id, now=now)
    s = copy.deepcopy(state)
    if dec["resume_maintenance"]:
        s["maint"] = None
        if isinstance(s.get("legacy"), dict) \
                and s["legacy"].get("kind") == "maintenance":
            s["legacy"] = None
    return s, dec


def apply_user_resume(state):
    """Explicit user resume lifts only the user stop, not maintenance."""
    s = copy.deepcopy(state)
    s["user"] = None
    if isinstance(s.get("legacy"), dict) \
            and s["legacy"].get("kind") == "user":
        s["legacy"] = None
    return s


def extend_user_stop(state, new_deadline=None, extra_s=None, now=None):
    """User extends the pause; a later maintenance resume must not undo it."""
    now = time.time() if now is None else now
    s = copy.deepcopy(state)
    cur = s.get("user") if isinstance(s.get("user"), dict) else {}
    deadline = new_deadline
    if deadline is None and extra_s is not None:
        base = _parse_ts(cur.get("deadline")) or now
        deadline = max(base, now) + extra_s
    s["user"] = dict(cur, kind="user", deadline=deadline)
    return s


def simulate_restart(state, now=None):
    """Computer restart: judgement is re-derived from the files as-is."""
    return evaluate_stop_state(state.get("user"), state.get("maint"),
                               state.get("legacy"), now=now)


def plan_stop_file_writes(state, only=None):
    """Describe (never perform) the dual-file writes for a state (2.1).

    Migration: a legacy stop is rewritten into its dual file and the
    legacy file removed only after the dual write is confirmed by the
    caller; rollback = restore the legacy single file from the dual
    content (kind field preserved) and delete the dual files.
    """
    writes = []
    # Codex batch2.1: a plan must never carry a delete for the other
    # stop type based on a stale read. Without `only`, only types
    # explicitly present (non-None) in state are planned; deletions
    # require only=<type> from a locked re-read transaction.
    for key, fname in (("user", USER_STOP_FILE),
                       ("maint", MAINT_STOP_FILE)):
        if only is not None and key != only:
            continue
        if only is None and state.get(key) is None:
            continue
        raw = state.get(key)
        writes.append({"file": fname,
                       "action": "write" if raw is not None else "delete",
                       "content": raw})
    if state.get("legacy") is not None:
        writes.append({"file": LEGACY_STOP_FILE,
                       "action": "delete_after_dual_write_confirmed",
                       "content": None})
    return writes


def read_stop_files(state_dir):
    """Read the three stop files' contents (None when absent).  IO only;
    judgement stays in evaluate_stop_state()."""
    out = {}
    for key, fname in (("user", USER_STOP_FILE),
                       ("maint", MAINT_STOP_FILE),
                       ("legacy", LEGACY_STOP_FILE)):
        try:
            with open(os.path.join(state_dir, fname), encoding="utf-8") as f:
                out[key] = f.read()
        except FileNotFoundError:
            out[key] = None
        except OSError as exc:      # unreadable = corrupt = do not launch
            out[key] = "\x00unreadable:%s" % exc
    return out


# ------------------------------------------------------- guard (2.2) --
_GUARD_STATES = {"joined", "confirmed", "possibly_joined", "unknown",
                 "unconfirmed", "maybe_joined"}


def guard_protection(guard=None, guards=None, load_error=False, now=None):
    """Is a joined / possibly-joined round being guarded? (spec 2.2)

    Protected: already joined, possibly joined, state unknown, and the
    post-draw 10-second cleanup until cleanup is done.  A guard-state
    read error / corrupt file defaults to protected (do not close,
    screenshot + record first) -- the old guarding_future() returned
    False on exception, which is exactly what 2.2 reverses.
    guard/guards: dict(s) like GUARD / possibly_joined rows
    {state, draw_epoch, cleanup_done}.  cleanup_done=None (legacy rows
    without the flag) protects until draw+10s; explicit False protects
    until the caller reports cleanup done.
    """
    now = time.time() if now is None else now
    if load_error:
        return {"protected": True, "reason": "guard_state_unreadable_default_no_close",
                "record": True, "screenshot": True}
    rows = list(guards or [])
    if guard:
        rows.append(guard)
    _non_guard = {"queued", "not_joined", "finished", "idle", "none"}
    for row in rows:
        if row is None:
            continue
        if not isinstance(row, dict):
            return {"protected": True,
                    "reason": "guard_state_corrupt_default_no_close",
                    "record": True, "screenshot": True}
        state = row.get("state")
        if state in _non_guard and row.get("cleanup_done") is not False:
            continue                # e.g. queued/not-joined: not guarding
        if state not in _GUARD_STATES:
            # Missing/unknown state on a present record: most
            # conservative reading wins (memory/status/possibly_joined
            # are merged by callers); never close/maintain on it.
            return {"protected": True,
                    "reason": "guard_state_missing_or_unknown_default_no_close",
                    "record": True, "screenshot": True}

        draw = row.get("draw_epoch") or row.get("draw") or 0
        try:
            draw = float(draw)
        except (TypeError, ValueError):
            return {"protected": True,
                    "reason": "guard_draw_corrupt_default_no_close",
                    "record": True, "screenshot": True}
        if state == "unknown" or not (0 < draw < float("inf")):
            return {"protected": True, "reason": "guard_state_unknown",
                    "record": True, "screenshot": True}
        if now < draw + 10:
            return {"protected": True,
                    "reason": "guarding_until_draw_plus_10s_cleanup",
                    "record": False, "screenshot": False}
        # Past draw+10: only cleanup WITH evidence releases protection.
        # cleanup_done missing/False, or True without evidence fields
        # when the record carries an evidence slot, stays protected.
        if row.get("cleanup_done") is True and row.get("cleanup_evidence") is True:
            continue
        return {"protected": True,
                "reason": "post_draw_cleanup_unfinished_or_no_evidence",
                "record": True, "screenshot": True}
    return {"protected": False, "reason": "not_guarding",
            "record": False, "screenshot": False}


# --------------------------------------------- force-stop paths (2.2-2.4)
# Batch-1 shadow categories (shadow.py) plus legacy runner result names.
_CATEGORY_ALIASES = {
    "ui_unresolved": "unreadable",
    "ui_unresolved_list": "still_on_list",
    "wrong_identity": "identity_mismatch",
    "identity_mismatch": "identity_mismatch",
    "wrong_room": "identity_mismatch",
    "network_error": "network_error",
    "verify_failed": "verify_failed",
    "应用无响应": "popup_unresponsive",
    "优惠券": "popup_coupon",
}
_READABLE_RESET = {"still_on_list", "entered_live_room", "wrong_page",
                   "lock_screen", "login_page", "payment_page"}
# Entry points that used to force-stop on their own; under 2.2 none of
# them is a third path -- they all funnel into the two paths below.
FORCE_STOP_ENTRY_POINTS = (
    "exit_coupon_fail", "exit_fallback", "list_entry_fail_3",
    "unreadable_3", "panel_fail_2", "probe_no_progress",
    "watchdog_stuck", "return_room", "enter_room", "open_panel",
    "verify", "navigate",
)


def decide_force_stop(category=None, popup_kinds=(), entry_point=None,
                      unreadable_streak_before=0, independent_failure=True,
                      guard=None, guards=None, guard_load_error=False,
                      stop_state=None, expected_draw=None, queue_draws=(),
                      is_return_round=False, coupon_close_fails=0,
                      panel_fail_streak=0, verify_click_fails=0,
                      legit_wait=False, now=None, button_xy=None,
                      coupon_already_handled=False):
    """The only two ways Douyin may be closed (spec 2.2), pure function.

    Path 1: a recognised "Douyin not responding" popup -> tap 关闭应用,
    reopen, return via 我→关注→直播中.  Path 2: truly unreadable page
    (cannot tell which page) for 3 independent failures -> close and
    reopen.  Everything else never closes Douyin: still-on-list (go to
    next room, no counting -- the old list-3 exit is cancelled),
    entered room, coupon popup (close coupon only, continue the
    original action, no counting/reset/force-stop: 2.4), verify clicks
    failing, panel-open failures (check + alert only), legitimate
    cooldown/queue/browse waits, lock/login/payment pages.

    No 60-second protection and no near-round deferral (2.3): an
    unjoined return round unreadable 3 times restarts however few
    seconds remain, and a near queue round -- even when the near round
    *is* this return round -- does not block it.  Other joined rounds
    still block via guard protection.  Every entry point re-checks
    guard + stop order first (2.2): guarding/corrupt-guard/active stop
    -> record only, handle after draw cleanup / after the stop lifts.

    Returns dict: action, close_douyin, path, unreadable_streak (new),
    count_delta, reset_streak, reason, next_steps, record, alert.
    """
    now = time.time() if now is None else now
    cat = _CATEGORY_ALIASES.get(category, category)
    kinds = set(popup_kinds or ())
    if "应用无响应" in kinds or "popup_unresponsive" in kinds:
        cat = "popup_unresponsive"      # foreground popup wins (1.2)
    elif cat is None and ("优惠券" in kinds or "popup_coupon" in kinds):
        cat = "popup_coupon"
    elif cat == "multi_popup" and ("优惠券" in kinds or "popup_coupon" in kinds):
        cat = "popup_coupon"

    def out(action, reason, close=False, path=None, streak=None,
            delta=0, reset=False, steps=(), record=True, alert=False):
        return {"action": action, "close_douyin": close, "path": path,
                "execution_method": ("tap_close_app" if path == "unresponsive"
                                     else "force_stop" if close else None),
                "button_xy": button_xy,
                "category": cat, "entry_point": entry_point,
                "unreadable_streak": (unreadable_streak_before
                                      if streak is None else streak),
                "count_delta": delta, "reset_streak": reset,
                "reason": reason, "next_steps": list(steps),
                "record": record, "alert": alert}

    # Coupon first among non-closing actions: closing a coupon is not
    # closing Douyin, so guard protection does not block it (2.4), and
    # it neither counts nor resets the unreadable streak.
    if cat == "popup_coupon":
        if coupon_already_handled:
            return out("continue_original_action",
                       "coupon_already_handled_once_no_reclose_no_count_no_reset",
                       steps=("continue_original_action",))
        if stop_state and not stop_state.get("can_launch", True):
            return out("record_only_no_close",
                       "stop_order_active_do_not_operate_coupon",
                       steps=("record", "wait_for_stop_lift"))
        return out("close_coupon_only",
                   "coupon_popup_close_coupon_continue_original_no_count_no_reset_no_force_stop",
                   steps=("close_coupon", "continue_original_action"))

    guard_dec = guard_protection(guard, guards, guard_load_error, now)
    stop_block = bool(stop_state and not stop_state.get("can_launch", True))
    wants_close = cat == "popup_unresponsive" or (
        cat == "unreadable"
        and independent_failure
        and unreadable_streak_before + 1 >= 3)
    if wants_close and guard_dec["protected"]:
        return out("record_only_no_close",
                   "guarding_or_guard_unknown:%s" % guard_dec["reason"],
                   steps=("record", "screenshot", "handle_after_draw_cleanup"),
                   alert=guard_dec["record"])
    if wants_close and stop_block:
        return out("record_only_no_close",
                   "stop_order_active_do_not_close_or_relaunch",
                   steps=("record", "wait_for_stop_lift"))

    if cat == "popup_unresponsive":
        if button_xy is False:
            return out("record_only_no_close",
                       "unresponsive_button_not_locatable_no_tap_no_force_stop",
                       steps=("record", "screenshot", "reread"))
        return out("close_app_and_reopen", "unresponsive_popup_path1",
                   close=True, path="unresponsive", streak=0, reset=True,
                   steps=("tap_close_app_never_wait", "reopen_douyin",
                          "navigate_me_following_live"),
                   alert=True)
    if cat == "identity_mismatch":
        return out("go_next_room",
                   "identity_mismatch_readable_not_unreadable_no_close",
                   streak=0, reset=True, steps=("next_room",))
    if cat == "network_error" or cat == "empty_frame":
        return out("record_only_no_close",
                   "network_or_empty_frame_no_picture_not_unreadable_no_count",
                   steps=("record", "reread"))
    if cat in ("loading_unreadable", "blur_loading"):
        return out("continue_waiting",
                   "loading_frame_recognised_legit_wait_no_count",
                   steps=("wait", "reread"))
    if cat == "verify_failed":
        return out("check_and_alert_only",
                   "verify_failed_never_force_stop", alert=True,
                   steps=("screenshot", "alert"))
    if cat == "unreadable":
        if not independent_failure:
            return out("record_only_no_close",
                       "same_failure_not_independent_no_count")
        streak = unreadable_streak_before + 1
        if streak >= 3:
            near = (expected_draw is not None and expected_draw - now < 60) \
                or any(q - now < 360 for q in (queue_draws or ()))
            return out("close_app_and_reopen",
                       "true_unreadable_3_path2_no_60s_no_near_round_block"
                       + ("_near_round_ignored" if near else ""),
                       close=True, path="unreadable_3", streak=0, reset=True,
                       steps=("force_stop_douyin", "reopen_douyin",
                              "navigate_me_following_live",
                              "return_reopen_result_to_caller"),
                       alert=True)
        return out("record_only_no_close", "true_unreadable_counting",
                   streak=streak, delta=1)
    if cat == "still_on_list":
        return out("go_next_room", "clearly_on_list_no_close_no_count",
                   streak=0, reset=True, steps=("next_room",))
    if panel_fail_streak >= 2 or entry_point == "panel_fail_2":
        return out("check_and_alert_only",
                   "panel_open_failures_never_force_stop", alert=True,
                   steps=("screenshot", "alert", "diagnose_tap_swallowed"))
    if verify_click_fails or entry_point == "verify":
        return out("check_and_alert_only",
                   "verify_click_failures_never_force_stop", alert=True,
                   steps=("screenshot", "alert", "diagnose_tap_swallowed"))
    if cat == "entered_live_room":
        return out("continue", "clearly_in_live_room_no_close",
                   streak=0, reset=True)
    if legit_wait:
        return out("continue_waiting", "legitimate_wait_never_force_stop")
    if cat in _READABLE_RESET:
        return out("record_only_no_close", "readable_page_no_close",
                   streak=0, reset=True)
    if cat in ("other_popup", "multi_popup"):
        return out("record_only_no_close", "other_popup_no_close")
    # Unknown / missing shadow category: never invent a reason to close.
    return out("record_only_no_close",
               "unknown_category_default_no_close_record", alert=True)


def decide_coupon_handling(context, category="popup_coupon",
                           coupon_close_fails=0, **kw):
    """Unified coupon handling for exit/return/enter/panel/verify/
    navigate/probe (spec 2.4): same judgement everywhere, close the
    coupon only, then continue the original action.  Repeated coupon
    close failures still never force-stop (the old exit-room 2-fail
    force-stop is removed); open_panel's inner coupon/slot records are
    kept by the caller -- this outer layer only decides + records so
    the coupon is not closed twice."""
    dec = decide_force_stop(category=category, entry_point=context,
                            coupon_close_fails=coupon_close_fails, **kw)
    dec["context"] = context
    dec["double_close_guard"] = "outer_decides_records_inner_closes_once"
    return dec


# -------------------------------------- reopen result / fresh coords --
def make_reopen_result(success, stage="reopen", category_after=None,
                       fresh_coord=None, detail=""):
    """Result object the reopen path must hand back to its caller (2.2/2.3).
    success=None means the result was not passed back / is unknown."""
    return {"success": success, "stage": stage,
            "category_after": category_after,
            "fresh_coord": fresh_coord, "detail": detail}


def decide_after_reopen(reopen_result, old_coord=None, fresh_coord=None,
                        fresh_coord_from_post_reopen_frame=False):
    """After a force-stop/reopen, may the caller tap? (spec 2.2/2.3)

    The reopen result must reach the upper layer; without it, or when
    reopening failed, or when no *fresh* coordinate was read from a
    post-reopen frame, the old coordinate must never be reused --
    re-read the page instead.
    """
    if not reopen_result or reopen_result.get("success") is None:
        return {"action": "reread_no_tap", "use_coord": None,
                "reason": "reopen_result_not_passed_back_old_coord_forbidden"}
    if not reopen_result.get("success"):
        return {"action": "record_and_reread_no_tap", "use_coord": None,
                "reason": "reopen_failed_old_coord_forbidden"}
    coord = fresh_coord if fresh_coord is not None \
        else reopen_result.get("fresh_coord")
    if coord is None or not fresh_coord_from_post_reopen_frame:
        return {"action": "reread_for_fresh_coord", "use_coord": None,
                "reason": "no_fresh_coord_old_coord_forbidden"}
    if old_coord is not None and tuple(coord) == tuple(old_coord) \
            and not fresh_coord_from_post_reopen_frame:
        return {"action": "reread_for_fresh_coord", "use_coord": None,
                "reason": "coord_not_proven_fresh"}
    return {"action": "tap_fresh_coord", "use_coord": coord,
            "reason": "reopen_ok_fresh_coord_from_new_frame"}


def decide_return_retry(retry_condition_met, force_stop_decision=None,
                        reopen_result=None, old_coord=None,
                        fresh_coord=None,
                        fresh_coord_from_post_reopen_frame=False):
    """Return-room retry (spec 2.3): the retry condition itself is kept,
    but it neither blocks the unreadable-3 restart (its 60s window does
    not defer path 2) nor may it tap an old coordinate after a reopen.
    """
    if force_stop_decision and force_stop_decision.get("close_douyin"):
        after = decide_after_reopen(
            reopen_result, old_coord, fresh_coord,
            fresh_coord_from_post_reopen_frame)
        return {"action": "restart_first_then_retry_with_fresh_read",
                "retry_after_reopen": bool(retry_condition_met),
                "after_reopen": after,
                "reason": "return_retry_60s_does_not_block_restart"}
    if not retry_condition_met:
        return {"action": "no_retry", "retry_after_reopen": False,
                "reason": "return_retry_condition_not_met"}
    if fresh_coord is None or not fresh_coord_from_post_reopen_frame:
        # A retry after any reopen/navigation needs a fresh read; the
        # pre-retry coordinate is stale by definition here.
        if reopen_result is not None:
            after = decide_after_reopen(
                reopen_result, old_coord, fresh_coord,
                fresh_coord_from_post_reopen_frame)
            return {"action": after["action"], "retry_after_reopen": True,
                    "after_reopen": after, "reason": after["reason"]}
    return {"action": "retry", "retry_after_reopen": False,
            "use_coord": fresh_coord, "reason": "return_retry_condition_met"}


# --------------------------------- locked dual-file transactions (2.1) --
# All writers share ONE lock file. It is deliberately NOT named
# "stop.lock": a zero-byte stop.lock is a lock artefact, never a stop
# order, and read_stop_files() never reads it.
STOP_LOCK_FILE = "stop-files.lock"
_stop_thread_lock = threading.Lock()


class _StopFileLock:
    def __init__(self, state_dir):
        self.path = os.path.join(state_dir, STOP_LOCK_FILE)
        self._fh = None

    def __enter__(self):
        os.makedirs(os.path.dirname(os.path.abspath(self.path)),
                    exist_ok=True)
        self._fh = open(self.path, "a+")
        try:
            import msvcrt
            for _ in range(200):
                try:
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
                    return self
                except OSError:
                    time.sleep(0.05)
            raise TimeoutError("stop files lock timeout")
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


def _atomic_write_json(path, content):
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(content, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    with open(tmp, encoding="utf-8") as f:
        if json.load(f) != content:
            raise IOError("stop file readback mismatch: %s" % path)
    os.replace(tmp, path)
    with open(path, encoding="utf-8") as f:
        if json.load(f) != content:
            raise IOError("stop file post-replace readback mismatch: %s" % path)


def _migrate_legacy_locked(state_dir, raw):
    """Whitelist legacy migration under the common lock, from a fresh
    re-read. Writes the migrated dual file verbatim (only if absent),
    verifies by readback, then removes legacy. Corrupt legacy is kept
    untouched. Returns True if legacy was migrated away."""
    if raw.get("legacy") is None:
        return False
    parsed = parse_stop_content(raw["legacy"], "legacy")
    if parsed["corrupt"]:
        return False
    key = "user" if parsed["kind"] == "user" else "maint"
    fname = USER_STOP_FILE if key == "user" else MAINT_STOP_FILE
    if raw.get(key) is None:
        _atomic_write_json(os.path.join(state_dir, fname), parsed["meta"])
    # dual file now carries this kind (pre-existing or just migrated);
    # only then may the legacy file go.
    os.remove(os.path.join(state_dir, LEGACY_STOP_FILE))
    return True


def locked_stop_update(state_dir, kind, action, meta=None, task_id=None,
                       now=None):
    """The only dual-file write path (Codex batch2.1).

    kind: "user" | "maintenance"; action: "write" | "clear" |
    "clear_expired". Under the common lock: re-read all files, migrate
    whitelisted legacy, modify ONLY this kind, write/delete only this
    kind's file with readback. A stop of the other kind written at any
    moment before the lock is therefore never deleted by a stale plan.
    Maintenance clear requires the exact task_id; clear_expired also
    re-checks expiry + task_id inside the lock and refuses while a user
    stop / corrupt file is present.
    Returns {"ok", "reason", "state", "evaluation"}; state/evaluation
    are re-read after the update. Raises only on IO failure.
    """
    if kind not in ("user", "maintenance"):
        raise ValueError("unknown stop kind %r" % kind)
    key = "user" if kind == "user" else "maint"
    fname = USER_STOP_FILE if kind == "user" else MAINT_STOP_FILE
    now = time.time() if now is None else now
    with _stop_thread_lock:
        with _StopFileLock(state_dir):
            raw = read_stop_files(state_dir)
            _migrate_legacy_locked(state_dir, raw)
            raw = read_stop_files(state_dir)
            ev = evaluate_stop_state(user_raw=raw.get("user"),
                                     maint_raw=raw.get("maint"),
                                     legacy_raw=raw.get("legacy"),
                                     now=now)
            ok, reason = True, "ok"
            if action == "write":
                content = dict(meta or {}, kind=kind)
                _atomic_write_json(os.path.join(state_dir, fname), content)
                reason = "written_%s" % fname
            elif action == "clear":
                if kind == "maintenance":
                    dec = decide_maintenance_resume(ev, task_id=task_id,
                                                    now=now)
                    if not dec["resume_maintenance"]:
                        ok, reason = False, dec["reason"]
                    else:
                        path = os.path.join(state_dir, fname)
                        if os.path.exists(path):
                            os.remove(path)
                        reason = "maintenance_cleared_exact_task"
                else:
                    if ev["corrupt"]:
                        ok, reason = False, \
                            "corrupt_stop_file_default_no_launch_record"
                    else:
                        path = os.path.join(state_dir, fname)
                        if os.path.exists(path):
                            os.remove(path)
                        reason = "user_stop_cleared_explicit"
            elif action == "clear_expired":
                if kind != "maintenance":
                    raise ValueError("clear_expired is maintenance only")
                maint = ev["maintenance"]
                if ev["corrupt"] or ev["user_active"]:
                    ok, reason = False, "user_or_corrupt_stop_present_no_clear"
                elif not maint["present"]:
                    ok, reason = False, "no_maintenance_stop_present"
                elif not task_id or maint.get("task_id") != task_id:
                    ok, reason = False, \
                        "expired_clear_requires_exact_task_id_recheck"
                elif ev["maintenance_active"]:
                    ok, reason = False, "maintenance_not_expired_recheck"
                else:
                    path = os.path.join(state_dir, fname)
                    if os.path.exists(path):
                        os.remove(path)
                    reason = "expired_maintenance_cleared_exact_task"
            else:
                raise ValueError("unknown stop action %r" % action)
            raw_after = read_stop_files(state_dir)
            ev_after = evaluate_stop_state(
                user_raw=raw_after.get("user"),
                maint_raw=raw_after.get("maint"),
                legacy_raw=raw_after.get("legacy"), now=now)
            return {"ok": ok, "reason": reason, "state": raw_after,
                    "evaluation": ev_after}


def can_launch_from_dir(state_dir, now=None):
    """Boot-recovery / scheduled-entry precheck: same dual-file
    judgement as every other entry. Any exception = do not launch."""
    try:
        raw = read_stop_files(state_dir)
        return evaluate_stop_state(user_raw=raw.get("user"),
                                   maint_raw=raw.get("maint"),
                                   legacy_raw=raw.get("legacy"), now=now)
    except Exception as exc:
        return {"can_launch": False, "blocking_kind": "user",
                "user_active": True, "maintenance_active": False,
                "corrupt": True, "record": True,
                "reason": "stop_check_exception_no_launch:%s"
                          % type(exc).__name__}


# -------------------------------------- guard recovery decision (2.2) --
def guard_recovery_decision(rows, load_error=False, now=None,
                            cleanup_evidence=False):
    """Restart recovery for joined/possibly-joined rounds.

    Most conservative row wins. Draw already passed is NOT enough:
    continue guarding until draw+10s, and only clean up after that
    with cleanup evidence. Corrupt/missing fields/unknown state keep
    guarding (result-popup path retained) and forbid close/maintain.
    Returns {action: continue_guard|stay_unknown|cleanup|none,
    guard_until, protected, reason, record, screenshot}."""
    now = time.time() if now is None else now
    rows = [r for r in (rows or []) if r is not None]
    if load_error:
        return {"action": "stay_unknown", "guard_until": None,
                "protected": True, "record": True, "screenshot": True,
                "reason": "guard_state_unreadable_continue_guard_no_close"}
    if not rows:
        return {"action": "none", "guard_until": None, "protected": False,
                "record": False, "screenshot": False, "reason": "no_guard"}
    dec = guard_protection(guards=rows, now=now)
    # pick the row with the latest draw for the guard-until instant
    draws = []
    unknown = False
    for r in rows:
        if not isinstance(r, dict) or r.get("state") not in _GUARD_STATES:
            unknown = True
            continue
        try:
            d = float(r.get("draw_epoch") or r.get("draw") or 0)
        except (TypeError, ValueError):
            unknown = True
            continue
        if r.get("state") == "unknown" or not (0 < d < float("inf")):
            unknown = True
        else:
            draws.append(d)
    if unknown:
        return {"action": "stay_unknown", "guard_until": None,
                "protected": True, "record": True, "screenshot": True,
                "reason": "guard_unknown_or_missing_fields_keep_result_path"}
    guard_until = max(draws) + 10
    if now < guard_until:
        return {"action": "continue_guard", "guard_until": guard_until,
                "protected": True, "record": False, "screenshot": False,
                "reason": "restart_continue_guard_until_draw_plus_10s"}
    if cleanup_evidence and not dec["protected"]:
        return {"action": "cleanup", "guard_until": guard_until,
                "protected": False, "record": False, "screenshot": False,
                "reason": "draw_plus_10s_and_cleanup_evidence"}
    return {"action": "continue_guard", "guard_until": guard_until,
            "protected": True, "record": True, "screenshot": True,
            "reason": "past_draw_plus_10s_but_no_cleanup_evidence_keep_guard"}


def prepare_legacy_rollback(state_dir, *, now=None):
    """Required before disabling/removing batch 2, with all writers quiesced.

    A single, representable stop is transferred by same-directory rename.
    Ambiguous states abort the rollback. Never synthesize a resume or delete
    an independent stop. Errors propagate and prohibit switching versions.
    """
    import math
    if not os.path.isdir(state_dir):
        raise FileNotFoundError(state_dir)
    with _stop_thread_lock, _StopFileLock(state_dir):
        raw = read_stop_files(state_dir)
        present = [k for k, text in raw.items() if text is not None]
        if not present:
            return "empty"
        if len(present) != 1:
            raise ValueError("multiple stops cannot be represented by legacy stop")
        key = present[0]
        src = {"user": USER_STOP_FILE, "maint": MAINT_STOP_FILE, "legacy": LEGACY_STOP_FILE}[key]
        path = os.path.join(state_dir, src)
        target = os.path.join(state_dir, LEGACY_STOP_FILE)
        if os.path.islink(path) or not os.path.isfile(path):
            raise ValueError("invalid stop path")
        data = parse_stop_content(raw[key], "legacy")
        kind, meta = data["kind"], data["meta"]
        if data["corrupt"] or (key != "legacy" and kind != {"maint":"maintenance","user":"user"}[key]):
            raise ValueError("invalid stop kind")
        deadline = data["deadline"]
        if kind == "maintenance":
            if (not isinstance(data["task_id"], str) or not data["task_id"].strip()
                    or isinstance(meta.get("deadline"), bool) or deadline is None
                    or not math.isfinite(deadline) or deadline <= (time.time() if now is None else now)):
                raise ValueError("maintenance requires a valid active deadline and task id")
        elif kind != "user" or meta.get("deadline") is not None:
            # Old watchdog has no expiry for a user stop.
            raise ValueError("legacy watchdog cannot honor timed user stops")
        if key != "legacy":
            if os.path.lexists(target):
                raise FileExistsError(target)
            os.rename(path, target)
        after = read_stop_files(state_dir)
        if after != {"legacy": raw[key], "user": None, "maint": None}:
            raise OSError("legacy stop readback mismatch")
        return kind
