"""Validate a single complete profile before publishing it to a device client."""
import re
import os
import hashlib
import json
import time
from pathlib import Path

BOUND = ("device_id","device","bridge","bridge_token_script","bridge_task","runner_task","browse_task")
class EndpointChanged(ValueError): pass

# --- Codex batch0/switch review: strict switches, dependencies, module
# path/version preflight, process status. A switch is on ONLY when it is
# the boolean True; "false"/"true"/1/0 are configuration errors, never
# truthy/falsy coercions.
BATCH_SWITCHES = ("batch1_shadow_enabled", "batch1_events_enabled",
                  "batch2_enabled", "batch3_enabled", "batch4_enabled",
                  "batch5_enabled", "batch6_enabled", "batch7_enabled")
SWITCH_DEPENDENCIES = {"batch3_enabled": ("batch2_enabled",),
                       "batch5_enabled": ("batch4_enabled",),
                       "batch6_enabled": ("batch5_enabled",)}
SWITCH_MODULES = {
    "batch1_shadow_enabled": ("shadow",),
    "batch1_events_enabled": ("events", "shadow"),
    "batch2_enabled": ("stopguard", "shadow", "batch012"),
    "batch3_enabled": ("payconfirm", "stopguard"),
    "batch4_enabled": ("entry", "shadow"),
    "batch5_enabled": ("schedule", "entry"),
    "batch6_enabled": ("patrol",),
    "batch7_enabled": ("brushboard",),
}
_PROCESS_STARTED_AT = time.time()

def strict_switches(raw):
    """(effective, errors): effective switch->bool (only True is on);
    errors lists non-boolean values / unmet dependencies. Invalid or
    dependency-blocked switches are effective False, never silently on."""
    raw = raw if isinstance(raw, dict) else {}
    effective, errors = {}, []
    for key in BATCH_SWITCHES:
        value = raw.get(key, False)
        if type(value) is not bool:
            errors.append("%s:not_bool:%r" % (key, value))
            effective[key] = False
        else:
            effective[key] = value
    for key in raw:
        if isinstance(key, str) and key.startswith("batch") \
                and key.endswith("_enabled") and key not in BATCH_SWITCHES:
            errors.append("%s:unknown_switch" % key)
    for key, deps in SWITCH_DEPENDENCIES.items():
        if effective.get(key):
            for dep in deps:
                if not effective.get(dep):
                    errors.append("%s:requires:%s" % (key, dep))
                    effective[key] = False
    return effective, errors

def switch_on(raw, key):
    effective, errors = strict_switches(raw)
    return bool(effective.get(key)) and not any(
        e.startswith(key + ":") for e in errors)

def required_modules(raw):
    effective, _errors = strict_switches(raw)
    mods = []
    for key in BATCH_SWITCHES:
        if effective.get(key):
            for name in SWITCH_MODULES.get(key, ()):
                if name not in mods:
                    mods.append(name)
    return mods

def module_report(root, names):
    """Actual loaded-file identity: resolved path, size, sha256.
    Missing/empty/uncompilable modules are reported, not hidden."""
    root = Path(root)
    out = {}
    for name in names:
        path = (root / (name + ".py")).resolve()
        try:
            code = path.read_bytes()
            compile(code, str(path), "exec")
            out[name] = {"path": str(path), "exists": True,
                         "size": len(code),
                         "sha256": hashlib.sha256(code).hexdigest(),
                         "sha256_12": hashlib.sha256(code).hexdigest()[:12]}
        except Exception as exc:
            out[name] = {"path": str(path), "exists": False,
                         "error": type(exc).__name__ + ":" + str(exc)[:200]}
    return out

def preflight_report(entry, profile=None):
    """Full preflight without importing client modules. Raises on any
    strict-switch, dependency, or enabled-module problem so a caller
    blocks dangerous actions instead of falling back to old logic."""
    root = Path(entry).resolve().parent
    path = Path(profile) if profile else root / "config.json"
    raw = validate(json.loads(path.read_bytes()), str(root.parent))
    effective, errors = strict_switches(raw)
    if errors:
        raise ValueError("switch_config_invalid:" + ";".join(errors))
    files = ["config_check", "runner", "watchdog", "maint", "log_throttle",
             "device_lock", "coord", "launch_runner"]
    files.append("display_profile" if raw["device_id"] == "xiaomi" else "browse")
    for name in required_modules(raw):
        if name not in files:
            files.append(name)
    modules = module_report(root, files)
    missing = [n for n, r in modules.items() if not r.get("exists")]
    if missing:
        raise ImportError("enabled_module_missing_or_invalid:" + ",".join(missing))
    return {"config": raw, "config_path": str(path),
            "effective_switches": effective, "switch_errors": errors,
            "modules": modules, "root": str(root)}

def dangerous_action_gate(raw, root, switch):
    """(allowed, reason): switch on but dependency/module missing ->
    not allowed (caller must alarm + block, never run old logic)."""
    effective, errors = strict_switches(raw)
    if switch not in BATCH_SWITCHES:
        return False, "unknown_switch:%s" % switch
    if any(e.startswith(switch + ":") for e in errors):
        return False, "switch_invalid:" + ";".join(
            e for e in errors if e.startswith(switch + ":"))
    if not effective.get(switch):
        return False, "switch_off"
    modules = module_report(root, SWITCH_MODULES.get(switch, ()))
    missing = [n for n, r in modules.items() if not r.get("exists")]
    if missing:
        return False, "enabled_module_missing:" + ",".join(missing)
    return True, "ok"

def process_status(process_name, module_files=(), raw_config=None,
                   started_at=None, entry_file=None):
    """Batch0 process report: actual module paths + sha256, start time,
    pid, and effective (strict) switches. Usable by runner/maint/
    watchdog/coord/board without changing their business logic."""
    started = _PROCESS_STARTED_AT if started_at is None else float(started_at)
    files = {}
    names = list(module_files or ())
    if entry_file:
        names = [entry_file] + [n for n in names if n != entry_file]
    for item in names:
        path = Path(item)
        if path.suffix != ".py":
            path = path.with_suffix(".py")
        if not path.is_absolute():
            path = Path(__file__).resolve().parent / path
        path = path.resolve()
        try:
            code = path.read_bytes()
            files[path.name] = {"path": str(path), "exists": True,
                                "size": len(code),
                                "sha256": hashlib.sha256(code).hexdigest()}
        except Exception as exc:
            files[path.name] = {"path": str(path), "exists": False,
                                "error": type(exc).__name__}
    effective, errors = strict_switches(raw_config or {})
    return {"process": str(process_name), "pid": os.getpid(),
            "started_at_epoch": started,
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z",
                                        time.localtime(started)),
            "modules": files, "effective_switches": effective,
            "switch_errors": errors}

def write_process_status(state_dir, process_name, module_files=(),
                         raw_config=None, started_at=None, entry_file=None):
    """Atomically write state/process-status-<name>.json + read back.
    Returns (path, status) or (None, status) on write failure."""
    status = process_status(process_name, module_files, raw_config,
                            started_at, entry_file)
    try:
        folder = Path(state_dir); folder.mkdir(parents=True, exist_ok=True)
        dest = folder / ("process-status-%s.json" % process_name)
        tmp = dest.with_name(dest.name + ".%d.tmp" % os.getpid())
        tmp.write_text(json.dumps(status, ensure_ascii=False), encoding="utf-8")
        if json.loads(tmp.read_text(encoding="utf-8")) != status:
            raise ValueError("process_status_readback_mismatch")
        os.replace(tmp, dest)
        return str(dest), status
    except Exception as exc:
        status = dict(status, write_error=type(exc).__name__ + ":" + str(exc)[:200])
        return None, status



def validate(raw, root, previous=None):
    if type(raw) is not dict:
        raise TypeError("profile")
    if previous and any(previous.get(k) != raw.get(k) for k in BOUND):
        raise EndpointChanged("restart required")
    for key in BOUND:
        if type(raw.get(key)) is not str or (key != "browse_task" and not raw[key].strip()):
            raise TypeError(key)
    device = raw["device_id"]
    target = {"fudai":"huawei", "fudai-xiaomi":"xiaomi"}.get(os.path.basename(root).lower())
    if device not in ("huawei","xiaomi") or (target and device != target):
        raise ValueError("device_id")
    if raw.get("mode") not in ("live","readonly"):
        raise ValueError("mode")
    if not re.fullmatch(r"http://127\.0\.0\.1:\d{1,5}",raw["bridge"]) or not 0<int(raw["bridge"].split(":")[-1])<=65535:
        raise ValueError("bridge")
    for key in ("run_minutes","max_joins","return_lead_s","join_at_s","icon_wait_s",
                "icon_wait_extend_s","browse_interval_s"):
        if type(raw.get(key)) is not int or raw[key] < (0 if key=="icon_wait_extend_s" else 1):
            raise TypeError(key)
    for key in ("all_prizes","four_conditions","display_profile","low_value_gate","gap_browse","prefer_peer"):
        if type(raw.get(key)) is not bool:
            raise TypeError(key)
    if type(raw.get("member_special_allow",False)) is not bool:
        raise TypeError("member_special_allow")
    _eff, _switch_errors = strict_switches(raw)
    if _switch_errors:
        raise ValueError("switch_config_invalid:" + ";".join(_switch_errors))
    for key in ("skip_rooms","followed_rooms","a_rooms"):
        if key=="a_rooms" and key not in raw: continue
        if type(raw.get(key)) is not list or not all(type(v) is str and v.strip() for v in raw[key]):
            raise TypeError(key)
    for key in ("organize_start","organize_end","gap_start","gap_end","night_gap_start","night_gap_end"):
        if key.startswith("night_") and key not in raw: continue
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d",raw.get(key,"")):
            raise ValueError(key)
    geo = raw.get("geometry")
    if type(geo) is not dict: raise TypeError("geometry")
    if device=="xiaomi" and (not raw["four_conditions"] or not raw["display_profile"] or
                             not {"icon_y","exit_xy","icon_fallback_xy"} <= geo.keys()):
        raise ValueError("incomplete Xiaomi profile")
    for key,value in geo.items():
        if key.endswith("_xy") or key in ("icon_y","live_tab2_y"):
            if type(value) is not list or len(value)!=2 or not all(type(x) is int and 0<=x<1600 for x in value):
                raise TypeError(key)
            if (key.endswith("_xy") and value[0]>=720) or (key.endswith("_y") and value[0]>=value[1]):
                raise ValueError(key)
        elif key=="icon_tap_dy":
            # Tap dy offset may be negative (xiaomi -37, 2026-12-30 panel fix);
            # old >=0 check rejected xiaomi config, runner could not start (2026-12-31).
            if type(value) is not int or not -200<=value<=200:
                raise TypeError(key)
        elif type(value) is not int or not 0<=value<1600:
            raise TypeError(key)
    return raw

def preflight(entry, profile=None):
    """Check local dependencies and complete device profile without importing any client."""
    from pathlib import Path
    import json
    import datetime
    root = Path(entry).resolve().parent
    path = Path(profile) if profile else root / "config.json"
    try:
        report = preflight_report(entry, profile)
        return report["config"]
    except Exception as exc:
        row = dict(kind="CONFIG_LOAD_FAILED", entry=Path(entry).name, path=str(path),
                   error=type(exc).__name__, ts=datetime.datetime.now().isoformat())
        if profile is None:
            folder = root.parent / "logs"
            folder.mkdir(exist_ok=True)
            with (folder / ("alerts-" + row["ts"][:10].replace("-", "") + ".jsonl")).open("a",encoding="utf8") as fp:
                fp.write(json.dumps(row, ensure_ascii=False) + "\n")
        raise

if __name__ == "__main__":
    import sys
    print("PASS", preflight(__file__, sys.argv[1] if len(sys.argv)>1 else None)["device_id"])
