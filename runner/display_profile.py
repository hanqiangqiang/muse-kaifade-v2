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
    """Xiaomi两条标准(2026-12-21用户改定, 覆盖2026-12-16四条件): 连家里WiFi
    Younger + 插电充电, 两条满足即可操作, 插电有人在用也接管控制权;
    Windows局域网adb连通只是技术前提。少一条安静不管。返回(ok, reason, adb_ok)。"""
    run = run or _default_run
    adb = adb_path or default_adb_path()
    try:
        _rc, out, _err = run([adb, "-s", device, "get-state"], 10)
        if out.strip() != "device":
            return False, "Windows局域网adb未连通(技术前提)", False
        _rc, wifi, _err = _shell(device, "dumpsys wifi | grep -m1 -E 'mWifiInfo|SSID:'", adb_path, run)
        if "Younger" not in wifi:
            return False, "不在家里WiFi(%s)" % wifi.strip()[:80], True
        _rc, bat, _err = _shell(device, "dumpsys battery | grep -E 'AC powered|USB powered|status:'", adb_path, run)
        if "AC powered: true" not in bat and "USB powered: true" not in bat:
            return False, "未插电充电", True
        return True, "两条标准满足 wifi=Younger的wifi_5G 插电充电中", True
    except Exception as e:
        return False, "gate检查异常%s" % e, False
class GateRevoked(BaseException):
    """两条使用标准已明确失效。"""

class GateUnknownTimeout(BaseException):
    """门禁未知超过等待上限。"""

def _gate_text(value):
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    return str(value or "")

def gate_check_battery(device, adb_path=None, run=None):
    run = run or _default_run
    adb = adb_path or default_adb_path()
    try:
        rc, out, err = run(
            [adb, "-s", device, "shell", "dumpsys battery"], 2
        )
        if rc != 0:
            return False, "门禁未知: 电池查询失败", False
        out = _gate_text(out)
        if "AC powered: true" in out or "USB powered: true" in out:
            return True, "插电充电中", True
        if ("AC powered: false" in out
                and "USB powered: false" in out):
            return False, "未插电充电", True
        return False, "门禁未知: 电池字段不完整", False
    except Exception as e:
        return False, "门禁未知: 电池检查异常 %s" % e, False

def gate_check_wifi(device, adb_path=None, run=None):
    import re
    run = run or _default_run
    adb = adb_path or default_adb_path()
    try:
        rc, out, err = run([adb, "-s", device, "get-state"], 2)
        if rc != 0 or _gate_text(out).strip() != "device":
            return False, "门禁未知: adb未连通", False
        rc, out, err = run(
            [adb, "-s", device, "shell",
                "dumpsys wifi | grep -m1 -E 'mWifiInfo|SSID:'"], 4
        )
        if rc != 0:
            return False, "门禁未知: WiFi读取失败", False
        out = _gate_text(out)
        if not out.strip():
            return False, "门禁未知: WiFi输出为空", False
        pos = out.find("Younger")
        while pos >= 0:
            prev = out[pos - 1] if pos > 0 else ""
            end = pos + len("Younger")
            next_char = out[end] if end < len(out) else ""
            prev_ok = not (prev and prev.isascii() and prev.isalnum())
            next_ok = not (next_char and ((next_char.isascii() and next_char.isalnum()) or next_char in "_-"))
            if prev_ok and next_ok:
                return True, "家庭WiFi确认", True
            pos = out.find("Younger", pos + 1)
        return False, "不在家里WiFi", True
    except Exception as e:
        return False, "门禁未知: WiFi检查异常 %s" % e, False

class GateGuard:
    def __init__(
        self,
        battery_probe,
        wifi_probe,
        initial_ok=False,
        battery_interval_s=1.0,
        wifi_interval_s=5.0,
        unknown_timeout_s=30.0,
    ):
        import threading
        import time
        self._time = time
        self._battery_probe = battery_probe
        self._wifi_probe = wifi_probe
        self._battery_interval = max(0.2, float(battery_interval_s))
        self._wifi_interval = max(1.0, float(wifi_interval_s))
        self._unknown_timeout = max(1.0, float(unknown_timeout_s))
        self._action_lock = threading.Lock()
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._stop_event = threading.Event()
        self._revoked = threading.Event()
        self._pending = threading.Event()
        now = time.monotonic()
        seed = bool(initial_ok)
        self._battery_ok = seed
        self._wifi_ok = seed
        self._last_battery = now if seed else 0.0
        self._last_wifi = now if seed else 0.0
        self._state = "ok" if seed else "unknown"
        self._reason = "启动检查已通过" if seed else "门禁尚未确认"
        self._unknown_since = None if seed else now
        self._pending_since = None
        self._revocation_reason = None
        self._thread = None
        self._started = False
        self._stopped = False

    @property
    def state(self):
        with self._lock:
            return self._state


    @property
    def reason(self):
        with self._lock:
            return self._revocation_reason or self._reason

    @property
    def revoked(self):
        return self._revoked.is_set()

    def _refresh_locked(self):
        if self._stopped:
            self._state = "stopped"
            return
        if self._revoked.is_set():
            self._state = "revoked"
            return
        if self._pending.is_set():
            self._state = "unknown"
            return
        if self._battery_ok and self._wifi_ok:
            self._state = "ok"
            self._unknown_since = None
            return
        self._state = "unknown"
        if self._unknown_since is None:
            self._unknown_since = self._time.monotonic()

    def _update(self, name, result):
        try:
            ok, reason, adb_ok = result
            ok = bool(ok)
            reason = str(reason)
            adb_ok = bool(adb_ok)
        except Exception as e:
            ok = False
            adb_ok = False
            reason = "门禁未知: 探测结果异常 %s" % e
        if not ok:
            with self._lock:
                now = self._time.monotonic()
                self._pending.set()
                self._pending_since = now
                self._reason = reason
                if self._unknown_since is None:
                    self._unknown_since = now
        with self._action_lock:
            with self._lock:
                if self._stopped:
                    self._pending.clear()
                    return
                if name == "battery":
                    self._battery_ok = ok
                    if ok:
                        self._last_battery = self._time.monotonic()
                elif name == "wifi":
                    self._wifi_ok = ok
                    if ok:
                        self._last_wifi = self._time.monotonic()
                if not ok and adb_ok:
                    self._revocation_reason = reason
                    self._revoked.set()
                self._reason = reason
                self._pending.clear()
                self._pending_since = None
                self._refresh_locked()
                self._condition.notify_all()

    def _call_probe(self, probe):
        try:
            result = probe()
            ok, reason, adb_ok = result
            return bool(ok), str(reason), bool(adb_ok)
        except Exception as e:
            return False, "门禁未知: 探测异常 %s" % e, False

    def _run(self):
        next_battery = self._time.monotonic()
        next_wifi = next_battery + self._wifi_interval
        while not self._stop_event.is_set():
            now = self._time.monotonic()
            if now >= next_battery:
                try:
                    result = self._battery_probe()
                except Exception as e:
                    result = (False, "门禁未知: 电池探测异常 %s" % e, False)
                self._update("battery", result)
                next_battery = self._time.monotonic() + self._battery_interval
                if self._revoked.is_set():
                    return
            now = self._time.monotonic()
            if now >= next_wifi:
                try:
                    result = self._wifi_probe()
                except Exception as e:
                    result = (False, "门禁未知: WiFi探测异常 %s" % e, False)
                self._update("wifi", result)
                next_wifi = self._time.monotonic() + self._wifi_interval
                if self._revoked.is_set():
                    return
            delay = max(0.01, min(next_battery, next_wifi) - self._time.monotonic())
            self._stop_event.wait(min(0.1, delay))

    def start(self):
        if self._started or self._stopped:
            return
        self._started = True
        import threading
        self._thread = threading.Thread(
            target=self._run,
            name="fudai-gate-guard",
            daemon=True,
        )
        self._thread.start()

    def stop(self):
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
            self._refresh_locked()
            self._condition.notify_all()
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=0.2)


    def _remaining(self, deadline, cap=None):
        if deadline is None:
            return cap
        left = deadline - self._time.time()
        if left <= 0:
            raise TimeoutError("gate_deadline")
        return min(left, cap) if cap is not None else left

    def _wait_ready(self, deadline=None):
        while not self._check():
            with self._condition:
                self._condition.wait(timeout=self._remaining(deadline, 0.1))
        self._remaining(deadline)

    class _Action:
        def __init__(self, guard, deadline): self.guard, self.held, self.deadline = guard, False, deadline
        def __enter__(self):
            while True:
                self.guard._wait_ready(self.deadline)
                left = self.guard._remaining(self.deadline)
                if not self.guard._action_lock.acquire(timeout=-1 if left is None else left):
                    raise TimeoutError("action_lock_deadline")
                try:
                    if self.guard._check():
                        self.held = True
                        return self
                except BaseException:
                    self.guard._action_lock.release()
                    raise
                self.guard._action_lock.release()
        def __exit__(self, *exc):
            if self.held: self.held = False; self.guard._action_lock.release()
            return False

    def action(self, deadline=None):
        return self._Action(self, deadline)

    def checkpoint(self):
        self._wait_ready()

    def wait(self, seconds, deadline=None):
        end = self._time.monotonic() + max(0.0, float(seconds))
        while True:
            self._wait_ready(deadline)
            remaining = end - self._time.monotonic()
            if remaining <= 0: return
            with self._condition:
                self._condition.wait(timeout=self._remaining(deadline, min(0.1, remaining)))
    def _check(self):
        with self._lock:
            if self._stopped: raise GateRevoked("门禁看守器已停止")
            if self._revoked.is_set(): raise GateRevoked(self._revocation_reason or self._reason)
            self._refresh_locked()
            if self._state == "ok" and not self._pending.is_set():
                return True
            since = self._pending_since if self._pending.is_set() else self._unknown_since
            if since is not None and self._time.monotonic() - since >= self._unknown_timeout:
                raise GateUnknownTimeout("门禁未知超过30秒: %s" % self._reason)
            return False

    def call_readonly(self, func, *args, deadline=None, **kwargs):
        import threading
        self._wait_ready(deadline)
        done = threading.Event()
        result = []
        def worker():
            try:
                result.append((True, func(*args, **kwargs)))
            except BaseException as e:
                result.append((False, e))
            finally:
                done.set()
        thread = threading.Thread(target=worker, name="fudai-readonly-http", daemon=True)
        thread.start()
        while not done.wait(self._remaining(deadline, 0.1)):
            self._wait_ready(deadline)
        self._wait_ready(deadline)
        ok, value = result[0]
        if not ok:
            raise value
        return value
