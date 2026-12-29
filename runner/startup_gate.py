"""Read-only precheck. A missing or invalid profile never permits a launch."""
from pathlib import Path
import json
import config_check
import stopguard

def allowed(folder):
    profile = json.loads((folder/"config.json").read_bytes())
    if config_check.strict_switches(profile)[1]:
        return False
    state = folder.parent/"state"
    return state.is_dir() and stopguard.can_launch_from_dir(str(state))["can_launch"]

if __name__=="__main__":
    try:
        ok = allowed(Path(__file__).resolve().parent)
    except Exception:
        ok = False
    raise SystemExit(0 if ok else 2)
