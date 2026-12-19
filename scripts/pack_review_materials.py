#!/usr/bin/env python3
"""四家复盘材料打包脚本（2026-12-19 用户定：打包改脚本、复盘每2天一次）。
覆盖最近2天：台账当天段、双台原始日志摘要/问题清单、代码版本与git/GitHub提交、
预计算指标、现行统一规则。输出本地 evidence 目录 + 清单，--push 同步 GitHub
正式仓库 reviews/ 讨论材料目录并读回。只陈述事实，不写结论。不含密钥（打包后扫描）。
用法: pack_review_materials.py [--end YYYY-MM-DD] [--days 2] [--push]
  --end 为复盘运行日（01:40），覆盖 end-days .. end-1 两天。
"""
import argparse, collections, datetime, hashlib, json, os, re, shutil, subprocess, sys

TZ = datetime.timezone(datetime.timedelta(hours=8))
BASE = os.path.expanduser("~/workspace/douyin-fudai")
PRECOMPUTE = os.path.expanduser(
    "~/workspace/goals/douyin-lucky-bag-drawing/hidden_files/mechanical-to-script-20261219/precompute.py")
SSH = ["ssh", "-i", os.path.expanduser("~/.ssh/id_ed25519"), "-p", "15564",
       "-o", "ConnectTimeout=10", "-o", "BatchMode=yes", "18501@127.0.0.1"]
SCP = ["scp", "-i", os.path.expanduser("~/.ssh/id_ed25519"), "-P", "15564",
       "-o", "ConnectTimeout=10", "-o", "BatchMode=yes"]
DEVICES = {"huawei": "C:/fudai", "xiaomi": "C:/fudai-xiaomi"}
REPOS = {"huawei": r"C:\fudai\runner", "xiaomi": r"C:\fudai-xiaomi",
         "board": r"C:\fudai-board", "github": r"C:\fudai\github-repo"}
SECRET_RE = re.compile(r"(?i)(api[_-]?key|secret|password|passwd|token|private[_-]?key|BEGIN [A-Z ]*PRIVATE KEY)\s*[:=]\s*\S{8,}")


def run(cmd, timeout=180):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def ledger_sections(dates):
    path = os.path.join(BASE, "ledger.md")
    lines = open(path, encoding="utf-8", errors="replace").read().splitlines()
    out, cur, keep = [], [], False
    for ln in lines + ["# __END__"]:
        if ln.startswith("#"):
            if keep and cur:
                out.extend(cur)
            cur, keep = [ln], any(d.isoformat() in ln for d in dates)
        else:
            cur.append(ln)
    return "\n".join(out)


def log_summary(dev, date, dest):
    """拉原始 actions 日志，存摘要+问题行（失败/异常/不明），原文行数入清单。"""
    tmp = os.path.join(dest, f".tmp-{dev}-{date:%Y%m%d}.jsonl")
    src = f"18501@127.0.0.1:{DEVICES[dev]}/logs/actions-{date:%Y%m%d}.jsonl"
    rc, msg = run(SCP + [src, tmp], 120)
    if rc != 0 or not os.path.exists(tmp):
        return f"{dev} {date} 原始日志拉取失败 rc={rc}\n", 0
    rows, bad = [], []
    for line in open(tmp, encoding="utf-8", errors="replace"):
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
        except Exception:
            continue
        rows.append(r)
        blob = json.dumps(r, ensure_ascii=False)
        if re.search(r"fail|error|异常|失败|不明|超时|timeout|miss|漏", blob, re.I):
            bad.append(line)
    os.remove(tmp)
    kinds = collections.Counter(str(r.get("kind") or r.get("action") or r.get("event") or "?") for r in rows)
    head = [f"# {dev} {date} 原始日志摘要", f"总行数 {len(rows)}，问题相关行 {len(bad)}",
            "事件类型计数: " + json.dumps(dict(kinds.most_common(30)), ensure_ascii=False),
            "", "## 问题相关原始行（原文）"] + bad[:2000]
    return "\n".join(head) + "\n", len(rows)


def versions():
    parts = []
    for name, path in REPOS.items():
        cmd = (f"powershell -NoProfile -Command \"git -C {path} log --oneline -5; "
               f"git -C {path} status --porcelain | Select-Object -First 10\"")
        rc, out = run(SSH + [cmd], 60)
        parts.append(f"## {name} {path} rc={rc}\n{out.strip()}\n")
    return "# 代码版本与 git/GitHub 提交（打包时实测）\n\n" + "\n".join(parts)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--end", default=None, help="复盘运行日 YYYY-MM-DD，默认今天")
    ap.add_argument("--days", type=int, default=2)
    ap.add_argument("--push", action="store_true")
    a = ap.parse_args()
    end = datetime.date.fromisoformat(a.end) if a.end else datetime.datetime.now(TZ).date()
    dates = [end - datetime.timedelta(days=i) for i in range(a.days, 0, -1)]
    dest = os.path.join(BASE, f"evidence-{end:%Y%m%d}-nightly")
    os.makedirs(dest, exist_ok=True)
    files = {}

    def put(name, text):
        p = os.path.join(dest, name)
        open(p, "w", encoding="utf-8").write(text)
        files[name] = {"bytes": os.path.getsize(p),
                       "sha256": hashlib.sha256(text.encode()).hexdigest()[:16]}

    put("README-材料说明.md",
        f"# 四家复盘材料包（讨论材料，非正式项目代码）\n\n"
        f"复盘运行日 {end} 01:40，覆盖 {dates[0]} 至 {dates[-1]} 共 {a.days} 天。\n"
        f"脚本 pack_review_materials.py 自动打包，只陈述事实不写结论。\n"
        f"内容：台账当天段、双台原始日志摘要与问题行、预计算指标、代码版本与提交、现行统一规则。\n")
    put("ledger-sections.md", ledger_sections(dates) or "（台账无对应日期段）\n")
    for d in dates:
        for dev in DEVICES:
            text, n = log_summary(dev, d, dest)
            put(f"logs-{dev}-{d:%Y%m%d}.md", text)
        rc, out = run([sys.executable, PRECOMPUTE, "--window", "today",
                       "--date", d.isoformat(), "--out", dest], 300)
        put(f"precompute-{d:%Y%m%d}.txt", f"rc={rc}\n{out}")
        mf = os.path.join(dest, f"metrics-today-{d:%Y%m%d}.json")
        if os.path.exists(mf):
            t = open(mf, encoding="utf-8", errors="replace").read()
            files[os.path.basename(mf)] = {"bytes": os.path.getsize(mf),
                "sha256": hashlib.sha256(t.encode()).hexdigest()[:16]}
    put("versions.md", versions())
    rules = os.path.join(BASE, "unified-rules-20261218.md")
    if os.path.exists(rules):
        put("unified-rules.md", open(rules, encoding="utf-8", errors="replace").read())

    hits = []
    for name in files:
        t = open(os.path.join(dest, name), encoding="utf-8", errors="replace").read()
        if SECRET_RE.search(t):
            hits.append(name)
    manifest = {"end": str(end), "cover": [str(d) for d in dates], "files": files,
                "secret_scan_hits": hits,
                "packed_at": datetime.datetime.now(TZ).isoformat()}
    put("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1))
    print(json.dumps(manifest, ensure_ascii=False, indent=1))
    if hits:
        print("密钥扫描命中，停止推送:", hits); return 2

    if a.push:
        rel = f"reviews/{end.isoformat()}-four-ai-pack"
        win_dest = "C:/fudai/github-repo/" + rel
        rc, out = run(SSH + [f"powershell -NoProfile -Command \"New-Item -ItemType Directory -Force '{win_dest}' | Out-Null\""], 60)
        for name in files:
            rc, out = run(SCP + [os.path.join(dest, name), f"18501@127.0.0.1:{win_dest}/{name}"], 120)
            if rc != 0:
                print("scp 失败", name, out); return 3
        ps = (f"git -C C:\\fudai\\github-repo add {rel}; "
              f"git -C C:\\fudai\\github-repo commit -m 'four-ai review pack {end} cover {dates[0]}..{dates[-1]} (discussion material)'; "
              f"git -C C:\\fudai\\github-repo push origin main; "
              f"git -C C:\\fudai\\github-repo log --oneline -1; "
              f"git -C C:\\fudai\\github-repo ls-remote origin main")
        rc, out = run(SSH + [f"powershell -NoProfile -Command \"{ps}\""], 300)
        print(out)
        print(f"GitHub: https://github.com/hanqiangqiang/muse-kaifade-v2/tree/main/{rel}")
        return 0 if rc == 0 else 4
    return 0


if __name__ == "__main__":
    sys.exit(main())
