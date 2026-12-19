#!/usr/bin/env python3
"""福袋机械预计算：拉双台原始 actions 日志，算指标/待查清单/Excel 数字。
agent 只读输出摘要做判断，不再通读原始日志。
用法: precompute.py --window day|night|today [--date YYYY-MM-DD] [--excel] [--out DIR]
窗口: day=当日08:00-15:00, night=前日20:00-当日01:30, today=当日00:00-现在
口径: 参加台次=守房/开奖, 确认=轮次汇总, 状态不明=台次-确认(同设备同窗口)
"""
import argparse, collections, datetime, json, os, re, statistics, subprocess, sys

TZ = datetime.timezone(datetime.timedelta(hours=8))
DEVICES = {"huawei": "C:/fudai", "xiaomi": "C:/fudai-xiaomi"}
SCP = ["scp", "-i", os.path.expanduser("~/.ssh/id_ed25519"), "-P", "15564",
       "-o", "ConnectTimeout=8", "-o", "BatchMode=yes"]


def fetch(dev, date, cache):
    fn = os.path.join(cache, f"{dev}-{date:%Y%m%d}.jsonl")
    if os.path.exists(fn) and __import__("time").time() - os.path.getmtime(fn) < 600:
        rows = []
        for line in open(fn, encoding="utf-8", errors="replace"):
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except Exception:
                    pass
        return rows, None
    src = f"18501@127.0.0.1:{DEVICES[dev]}/logs/actions-{date:%Y%m%d}.jsonl"
    r = subprocess.run(SCP + [src, fn], capture_output=True, timeout=120)
    if r.returncode != 0 or not os.path.exists(fn):
        return [], f"{dev} {date} 拉取失败 rc={r.returncode}"
    rows = []
    for line in open(fn, encoding="utf-8", errors="replace"):
        line = line.strip()
        if line:
            try:
                rows.append(json.loads(line))
            except Exception:
                pass
    return rows, None


def ts(r):
    try:
        return datetime.datetime.fromisoformat(r["ts_start"])
    except Exception:
        return None


def prize_short(p):
    p = str(p)
    for pat, name in [(r"iPhone\s*18\s*Pro", "i18pro"), (r"iPhone\s*18", "i18"),
                      (r"iPhone\s*17\s*Pro", "i17pro"), (r"iPhone\s*17", "i17"),
                      (r"iPhone\s*Duo|iDuo", "iduo"), (r"iPhone", "iPhone其他"),
                      (r"红米|Redmi", "红米"), (r"华为|Mate|nova|Pura", "华为"),
                      (r"小米", "小米"), (r"iPad|平板", "平板"), (r"MacBook", "MacBook")]:
        if re.search(pat, p, re.I):
            return name
    return "其他/未读清"


def summarize(rows, w0, w1):
    win = [r for r in rows if ts(r) and w0 <= ts(r) <= w1]
    attempts = [r for r in win if r.get("action") == "守房/开奖"]
    confirmed = [r for r in win if r.get("action") == "轮次汇总"]
    hourly = collections.Counter()
    for r in attempts:
        hourly[ts(r).strftime("%H")] += 1
    prizes = collections.Counter()
    results = collections.Counter()
    for r in confirmed:
        m = re.match(r"^(.*?)\s+开奖", str(r.get("result", "")))
        prizes[prize_short(m.group(1) if m else "")] += 1
        results["中奖" if "中奖" in str(r.get("result")) and "未中奖" not in str(r.get("result"))
                else "未中" if "未中" in str(r.get("result")) else "其他"] += 1
    pending = [{"room": r.get("room"), "draw_or_guard_ts": r["ts_start"],
                "result": str(r.get("result"))[:80]}
               for r in attempts if "待查" in str(r.get("result"))]
    durations = {}
    for act in ["进房", "等图标", "点图标", "退房", "确认", "参加", "查房", "返房"]:
        ds = [r["dur_ms"] / 1000 for r in win if r.get("action") == act and r.get("dur_ms")]
        if ds:
            durations[act] = {"n": len(ds), "median_s": round(statistics.median(ds), 1),
                              "max_s": round(max(ds), 1)}
    rooms_enter = collections.Counter(r.get("room") for r in win if r.get("action") == "进房")
    skips = collections.Counter(str(r.get("result", ""))[:40] for r in win if r.get("action") in ("跳过", "错过"))
    return {
        "actions_in_window": len(win),
        "attempts": len(attempts), "confirmed": len(confirmed),
        "unknown": len(attempts) - len(confirmed),
        "hourly_attempts": dict(sorted(hourly.items())),
        "prizes_confirmed": dict(prizes), "results_confirmed": dict(results),
        "pending_count": len(pending), "pending": pending,
        "durations": durations,
        "top_enter_rooms": rooms_enter.most_common(8),
        "skip_missed_reasons": skips.most_common(8),
        "action_counts": dict(collections.Counter(r.get("action") for r in win)),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--window", choices=["day", "night", "today"], default="today")
    ap.add_argument("--date", default=None)
    ap.add_argument("--excel", action="store_true")
    ap.add_argument("--out", default=os.path.dirname(os.path.abspath(__file__)))
    a = ap.parse_args()
    now = datetime.datetime.now(TZ)
    date = datetime.date.fromisoformat(a.date) if a.date else now.date()
    if a.window == "day":
        w0 = datetime.datetime.combine(date, datetime.time(8), TZ)
        w1 = datetime.datetime.combine(date, datetime.time(15), TZ)
    elif a.window == "night":
        w0 = datetime.datetime.combine(date - datetime.timedelta(1), datetime.time(20), TZ)
        w1 = datetime.datetime.combine(date, datetime.time(1, 30), TZ)
    else:
        w0 = datetime.datetime.combine(date, datetime.time(0), TZ)
        w1 = now
    cache = os.path.join(a.out, "cache")
    os.makedirs(cache, exist_ok=True)
    dates = sorted({w0.date(), w1.date()})
    out = {"window": a.window, "from": w0.isoformat(), "to": w1.isoformat(),
           "generated_at": now.isoformat(), "errors": [], "devices": {}}
    for dev in DEVICES:
        rows = []
        for d in dates:
            r, err = fetch(dev, d, cache)
            rows += r
            if err:
                out["errors"].append(err)
        out["devices"][dev] = summarize(rows, w0, w1)
    tot = {k: sum(out["devices"][d][k] for d in DEVICES)
           for k in ("attempts", "confirmed", "unknown", "pending_count")}
    out["total"] = tot
    fn = os.path.join(a.out, f"metrics-{a.window}-{date:%Y%m%d}.json")
    json.dump(out, open(fn, "w"), ensure_ascii=False, indent=1)
    print(f"窗口 {a.window} {w0:%m-%d %H:%M}~{w1:%H:%M} 汇总 台次{tot['attempts']} 确认{tot['confirmed']} 不明{tot['unknown']} 待查{tot['pending_count']}")
    for dev, s in out["devices"].items():
        print(f"{dev}: 台次{s['attempts']} 确认{s['confirmed']} 不明{s['unknown']} 待查{s['pending_count']} "
              f"奖品{s['prizes_confirmed']} 逐小时{s['hourly_attempts']}")
    if out["errors"]:
        print("拉取错误:", out["errors"])
    print("明细:", fn)
    if a.excel:
        import openpyxl
        for p in [os.path.expanduser("~/workspace/goals/douyin-lucky-bag-drawing/files/抖音福袋记录.xlsx"),
                  os.path.expanduser("~/workspace/douyin-fudai/抖音福袋记录.xlsx")]:
            if not os.path.exists(p):
                continue
            wb = openpyxl.load_workbook(p)
            ws = wb["汇总"]
            for row in ws.iter_rows(min_row=4):
                if str(row[0].value)[:10] == str(date):
                    row[1].value = tot["attempts"]; row[2].value = tot["confirmed"]
                    row[5].value = tot["unknown"]; row[6].value = tot["pending_count"]
                    break
            wb.save(p)
            print("Excel 已更新:", p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
