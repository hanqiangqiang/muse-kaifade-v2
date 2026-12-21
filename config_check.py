"""Validate a single complete profile before publishing it to a device client."""
import re
import os

BOUND = ("device_id","device","bridge","bridge_token_script","bridge_task","runner_task","browse_task")
class EndpointChanged(ValueError): pass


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
                "icon_wait_ordinary_s","icon_wait_focus_s","icon_wait_trio_s","icon_wait_extend_s","browse_interval_s"):
        if type(raw.get(key)) is not int or raw[key] < (0 if key=="icon_wait_extend_s" else 1):
            raise TypeError(key)
    for key in ("all_prizes","four_conditions","display_profile","low_value_gate","gap_browse","prefer_peer"):
        if type(raw.get(key)) is not bool:
            raise TypeError(key)
    if type(raw.get("member_special_allow",False)) is not bool:
        raise TypeError("member_special_allow")
    for key in ("focus_rooms","skip_rooms","followed_rooms","a_rooms"):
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
        raw = validate(json.loads(path.read_bytes()), str(root.parent))
        files = ["config_check", "runner", "watchdog", "maint", "log_throttle",
                 "device_lock", "coord", "launch_runner"]
        files.append("display_profile" if raw["device_id"] == "xiaomi" else "browse")
        for name in files:
            mod = root / (name + ".py")
            code = mod.read_bytes()
            if not code.strip():
                raise ImportError(name)
            compile(code, str(mod), "exec")
        return raw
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
