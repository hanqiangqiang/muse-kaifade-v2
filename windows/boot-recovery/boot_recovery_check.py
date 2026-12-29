# -*- coding: utf-8 -*-
"""Boot-recovery / legacy scheduled-entry dual stop-file precheck.

Source: Codex review batch2.1 -- C:\\fudai\\boot-recovery\\
boot_recovery.ps1:125-128,142-156 could auto-connect and request a
task start with no dual-file precheck; runner's later check is too
late. This isolated-copy script is the shared precheck that entry
must run BEFORE connecting/launching anything. It never launches,
connects, or writes stop files itself.

Usage: python boot_recovery_check.py --state-dir C:\\fudai\\state
Exit 0 = can_launch, 2 = blocked (user/maintenance/corrupt stop).
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--state-dir", required=True)
    ap.add_argument("--now", type=float, default=None)
    args = ap.parse_args(argv)
    try:
        import stopguard
        ev = stopguard.can_launch_from_dir(args.state_dir, now=args.now)
    except Exception as exc:  # missing module = do not launch, alarm
        print(json.dumps({"can_launch": False, "corrupt": True,
                          "reason": "stopguard_unavailable_no_launch:%s"
                                    % type(exc).__name__}))
        return 2
    print(json.dumps({k: ev.get(k) for k in (
        "can_launch", "blocking_kind", "user_active",
        "maintenance_active", "corrupt", "reason")}, ensure_ascii=False))
    return 0 if ev.get("can_launch") else 2


if __name__ == "__main__":
    sys.exit(main())
