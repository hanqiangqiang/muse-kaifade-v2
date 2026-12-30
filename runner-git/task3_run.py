"""Task3 scheduled entry: screenshot binding + usable-time efficiency.

Read-only over actions logs; writes only C:\\fudai\\state\\task3-bound-<day>.json
(via task3_metrics) and appends one JSON line per run to
C:\\fudai\\state\\task3-run.log. No phone actions, no runner restart.

Scheduled outside golden windows (daily 15:10 / 01:40 / 07:35, see
install_task3_schedule.ps1). Guard: if a delayed/catch-up run lands inside
a golden window (08:00-15:00, 20:00-01:30) it skips and logs the skip,
unless --force is given (manual verification only).
Each run recomputes yesterday and today so the 01:40 run covers the
previous evening and the 00:00-01:30 tail, and 07:35 finalises both
before the next golden window.
"""
import datetime
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import task3_metrics

RUN_LOG = r"C:\fudai\state\task3-run.log"
CHECKLIST = r"C:\fudai\state\patrol_checklist.json"


def in_golden(now):
    m = now.hour * 60 + now.minute
    return (8 * 60 <= m < 15 * 60) or m >= 20 * 60 or m < 90


def patrol_snapshot():
    """Supply snapshot from the latest patrol checklist (not a day total)."""
    try:
        d = json.load(open(CHECKLIST, encoding="utf-8"))
        entries = d.get("entries") or []
        states = {}
        for e in entries:
            states[e.get("state", "?")] = states.get(e.get("state", "?"), 0) + 1
        return {
            "round_id": d.get("round_id"),
            "started_at": d.get("started_at"),
            "entries": len(entries),
            "states": states,
            "iphone_prize_entries": sum(
                1 for e in entries if "iphone" in str(e.get("prize", "")).lower()
            ),
        }
    except Exception as exc:  # snapshot is best-effort, never block metrics
        return {"error": str(exc)}


def log_line(rec):
    os.makedirs(os.path.dirname(RUN_LOG), exist_ok=True)
    with open(RUN_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def main(argv):
    force = "--force" in argv
    days = [a for a in argv if a.isdigit() and len(a) == 8]
    now = datetime.datetime.now().astimezone()
    if in_golden(now) and not force:
        rec = {"ts": now.isoformat(), "skipped": "golden_window"}
        log_line(rec)
        print(json.dumps(rec, ensure_ascii=False))
        return 0
    if not days:
        today = now.date()
        days = [
            (today - datetime.timedelta(days=1)).strftime("%Y%m%d"),
            today.strftime("%Y%m%d"),
        ]
    results = []
    for day in days:
        out = task3_metrics.main(day)
        results.append(
            {
                "day": day,
                "rows": out["rows"],
                "shots": out["shots"],
                "bound_shots": out["bound_shots"],
                "unbound_shots": out["unbound_shots"],
                "joined_markers": out["joined_markers"],
                "confirmed_shots": out["confirmed_shots"],
                "usable_hours": out["usable_hours"],
                "confirmed_per_usable_hour": out["confirmed_per_usable_hour"],
                "dest": os.path.join(r"C:\fudai\state", f"task3-bound-{day}.json"),
            }
        )
    rec = {
        "ts": now.isoformat(),
        "force": force,
        "results": results,
        "patrol_snapshot": patrol_snapshot(),
    }
    log_line(rec)
    print(json.dumps(rec, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
