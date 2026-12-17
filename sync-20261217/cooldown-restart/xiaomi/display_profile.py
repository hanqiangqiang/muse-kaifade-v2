# -*- coding: utf-8 -*-
"""Xiaomi display profile switch (2026-12-16 user rule).

Draw profile while the Xiaomi is borrowed for lucky-bag drawing:
  720x1600 / density 293 / peak refresh 60Hz / animation scales 0.
Original profile restored on stop / unplug / return:
  1080x2400 / density 440 / peak refresh 120Hz / animation scales 1.0.

Every switch is read back from the phone and verified value by value.
The desired/verified state is persisted to state/display_profile.json so a
restore that could not run (phone unreachable) stays pending and is retried
by the watchdog instead of being silently dropped. A profile is only
recorded as verified after the readback matches; intent alone never counts.
"""
import datetime
import json
import os
import re
import subprocess
import time

PROFILES = {
    "draw": {
        "size": "720x1600",
        "density": 293,
        "peak_refresh_rate": 60.0,
        "animation_scale": 0.0,
    },
    "original": {
        "size": "1080x2400",
        "density": 440,
        "peak_refresh_rate": 120.0,
        "animation_scale": 1.0,
    },
}

ANIMATION_KEYS = (
    "window_animation_scale",
    "transition_animation_scale",
    "animator_duration_scale",
)

ALLOWED_FOREGROUND = (
    "com.ss.android.ugc.aweme",
    "com.miui.home",
    "com.android.systemui",
    "com.mi.android.globallauncher",
)

STATE_NAME = "display_profile.json"


def _iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def default_adb_path():
    for p in (r"C:\platform-tools\adb.exe",):
        if os.path.exists(p):
            return p
    return "adb"


def _default_run(args, timeout=15):
    r = subprocess.run(args, capture_output=True, timeout=timeout)
    return (
        r.returncode,
        (r.stdout or b"").decode(errors="ignore"),
        (r.stderr or b"").decode(errors="ignore"),
    )


def _shell(device, command, adb_path=None, run=None, timeout=15):
    run = run or _default_run
    return run([adb_path or default_adb_path(), "-s", device, "shell", command], timeout)


def commands_for(profile):
    """Shell commands that put the phone into the named profile."""
    if profile == "draw":
        cmds = ["wm size 720x1600", "wm density 293",
                "settings put system peak_refresh_rate 60"]
        cmds += ["settings put global %s 0" % k for k in ANIMATION_KEYS]
        return cmds
    if profile == "original":
        cmds = ["wm size reset", "wm density reset",
                "settings put system peak_refresh_rate 120"]
        cmds += ["settings put global %s 1.0" % k for k in ANIMATION_KEYS]
        return cmds
    raise ValueError("unknown display profile: %r" % (profile,))


def _to_float(text):
    try:
        return float(str(text).strip())
    except Exception:
        return None


def parse_display_state(wm_out, settings_out):
    """Parse `wm size; wm density` and the settings-get block into a dict.

    Effective size/density are the override when present, else physical.
    """
    state = {"size": None, "physical_size": None, "override_size": None,
             "density": None, "physical_density": None, "override_density": None,
             "peak_refresh_rate": None, "animation_scales": {}}
    m = re.search(r"Physical size:\s*(\d+x\d+)", wm_out or "")
    if m:
        state["physical_size"] = m.group(1)
    m = re.search(r"Override size:\s*(\d+x\d+)", wm_out or "")
    if m:
        state["override_size"] = m.group(1)
    state["size"] = state["override_size"] or state["physical_size"]
    m = re.search(r"Physical density:\s*(\d+)", wm_out or "")
    if m:
        state["physical_density"] = int(m.group(1))
    m = re.search(r"Override density:\s*(\d+)", wm_out or "")
    if m:
        state["override_density"] = int(m.group(1))
    state["density"] = state["override_density"] or state["physical_density"]
    lines = [ln.strip() for ln in (settings_out or "").strip().splitlines() if ln.strip() != ""]
    if len(lines) >= 1:
        state["peak_refresh_rate"] = _to_float(lines[0])
    for i, key in enumerate(ANIMATION_KEYS):
        if len(lines) >= 2 + i:
            state["animation_scales"][key] = _to_float(lines[1 + i])
    return state


def state_matches(state, profile):
    want = PROFILES[profile]
    if not state:
        return False
    if state.get("size") != want["size"]:
        return False
    if state.get("density") != want["density"]:
        return False
    if state.get("peak_refresh_rate") != want["peak_refresh_rate"]:
        return False
    scales = state.get("animation_scales") or {}
    return all(scales.get(k) == want["animation_scale"] for k in ANIMATION_KEYS)


def describe_state(state):
    if not state:
        return "unreadable"
    scales = state.get("animation_scales") or {}
    return ("size=%s density=%s peak_refresh_rate=%s animations=%s" % (
        state.get("size"), state.get("density"), state.get("peak_refresh_rate"),
        "/".join(str(scales.get(k)) for k in ANIMATION_KEYS)))


def read_display_state(device, adb_path=None, run=None):
    """Read the phone's current display values. Raises on adb failure."""
    rc, wm_out, wm_err = _shell(device, "wm size; wm density", adb_path, run)
    if rc != 0 or "size:" not in wm_out:
        raise RuntimeError("wm read failed rc=%s out=%s err=%s" % (rc, wm_out.strip()[:120], wm_err.strip()[:120]))
    cmd = "; ".join(["settings get system peak_refresh_rate"] +
                    ["settings get global %s" % k for k in ANIMATION_KEYS])
    rc, set_out, set_err = _shell(device, cmd, adb_path, run)
    if rc != 0 or not set_out.strip():
        raise RuntimeError("settings read failed rc=%s out=%s err=%s" % (rc, set_out.strip()[:120], set_err.strip()[:120]))
    return parse_display_state(wm_out, set_out)


def load_profile_state(state_dir):
    try:
        with open(os.path.join(state_dir, STATE_NAME), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_profile_state(state_dir, data):
    os.makedirs(state_dir, exist_ok=True)
    path = os.path.join(state_dir, STATE_NAME)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    return data


def mark_pending(state_dir, profile, reason, error=None):
    """Persist that a profile switch is still owed (e.g. phone unreachable)."""
    prev = load_profile_state(state_dir)
    data = {
        "desired_profile": profile,
        "profile": prev.get("profile"),
        "pending": True,
        "reason": reason,
        "error": error,
        "updated_at": _iso(),
        "verified_at": prev.get("verified_at"),
        "readback": prev.get("readback"),
    }
    try:
        _save_profile_state(state_dir, data)
    except Exception:
        pass
    return data


def apply_display_profile(device, profile, reason, state_dir, log=None,
                          adb_path=None, run=None, sleep=time.sleep, attempts=2):
    """Switch the phone to `profile` and verify by reading values back.

    Returns (ok, detail). On failure the desired profile stays pending in
    the state file so the watchdog retries it; ok is only True when the
    readback matches the profile value by value.
    """
    if profile not in PROFILES:
        raise ValueError("unknown display profile: %r" % (profile,))
    mark_pending(state_dir, profile, reason)
    last_error = None
    for attempt in range(1, attempts + 1):
        try:
            before = read_display_state(device, adb_path, run)
            if state_matches(before, profile):
                data = {
                    "desired_profile": profile, "profile": profile, "pending": False,
                    "reason": reason, "error": None, "updated_at": _iso(),
                    "verified_at": _iso(), "readback": before, "attempts": attempt,
                    "already_in_profile": True,
                }
                _save_profile_state(state_dir, data)
                if log:
                    log("display_profile", "already %s (%s) reason=%s" % (profile, describe_state(before), reason))
                return True, data
            cmd = "; ".join(commands_for(profile))
            rc, out, err = _shell(device, cmd, adb_path, run, timeout=20)
            if rc != 0:
                raise RuntimeError("apply rc=%s out=%s err=%s" % (rc, out.strip()[:160], err.strip()[:160]))
            sleep(1.0)
            after = read_display_state(device, adb_path, run)
            if state_matches(after, profile):
                data = {
                    "desired_profile": profile, "profile": profile, "pending": False,
                    "reason": reason, "error": None, "updated_at": _iso(),
                    "verified_at": _iso(), "readback": after, "attempts": attempt,
                    "already_in_profile": False,
                }
                _save_profile_state(state_dir, data)
                if log:
                    log("display_profile", "switched to %s verified readback %s reason=%s attempt=%d"
                        % (profile, describe_state(after), reason, attempt))
                return True, data
            last_error = "readback mismatch: %s" % describe_state(after)
            if log:
                log("display_profile", "attempt %d to %s not verified: %s reason=%s"
                    % (attempt, profile, last_error, reason))
        except Exception as e:
            last_error = str(e)
            if log:
                log("display_profile", "attempt %d to %s failed: %s reason=%s"
                    % (attempt, profile, last_error, reason))
        if attempt < attempts:
            sleep(1.0)
    data = mark_pending(state_dir, profile, reason, error=last_error)
    return False, data


def foreground_pkg(device, adb_path=None, run=None):
    try:
        rc, out, _err = _shell(
            device, "dumpsys window displays | grep -E 'mCurrentFocus|mFocusedApp'",  # Codex四轮实测: windows段无mCurrentFocus致前台恒None, displays段才有
            adb_path, run, timeout=12)
        m = re.search(r"mCurrentFocus=Window\{[^}]*\s([\w.]+)/", out or "")
        if m:
            return m.group(1)
        m = re.search(r"mFocusedApp=.*?([\w.]+)/", out or "")
        return m.group(1) if m else None
    except Exception:
        return None


def gate_check(device, adb_path=None, run=None):
    """Xiaomi start/stop four conditions (2026-12-16 user rule): home WiFi
    <HOME-WIFI-REDACTED> + charging + nobody using it (foreground not another app) +
    Windows LAN adb connected/authorized. Returns (ok, reason, adb_ok)."""
    run = run or _default_run
    adb = adb_path or default_adb_path()
    try:
        _rc, out, _err = run([adb, "-s", device, "get-state"], 10)
        if out.strip() != "device":
            return False, "Windows局域网adb未连通授权", False
        _rc, wifi, _err = _shell(device, "dumpsys wifi | grep -m1 -E 'mWifiInfo|SSID:'", adb_path, run)
        if "<HOME-WIFI-REDACTED>" not in wifi:
            return False, "不在家里WiFi(%s)" % wifi.strip()[:80], True
        _rc, bat, _err = _shell(device, "dumpsys battery | grep -E 'AC powered|USB powered|status:'", adb_path, run)
        if "AC powered: true" not in bat and "USB powered: true" not in bat:
            return False, "未充电(拔电)", True
        fg = foreground_pkg(device, adb_path, run)
        if not fg:
            # 前台未知不当空闲(Codex四轮: 16:21:38前台=None也启动开抽);
            # 未开抽等现有下一次检查, 不额外轮询
            return False, "前台未知, 不开抽等下一次检查", True
        if fg not in ALLOWED_FOREGROUND:
            return False, "有人在用其他应用(%s)" % fg, True
        return True, "四条件满足 wifi=<HOME-WIFI-REDACTED> 充电中 前台=%s adb=device" % fg, True
    except Exception as e:
        return False, "gate检查异常%s" % e, False
