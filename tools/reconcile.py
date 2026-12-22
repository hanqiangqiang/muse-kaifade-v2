#!/usr/bin/env python3
"""只读对账：只发现，不自动修、不操作手机、不动停令、不重启进程。

在家里 Windows 上跑：
  python tools\\reconcile.py --out C:\\fudai\\reconcile-result.json
输出 JSON + 同名 .md。结果分：正常 / 异常 / 未知 / 计划内。
计划内 = 用户停令期间执行器没跑、小米未加载新版等已知状态，不算故障。
看不清写未知，不写一致。
"""
import argparse, hashlib, json, os, subprocess, sys
from datetime import datetime, timezone, timedelta

CST = timezone(timedelta(hours=8))
REPO = r"C:\fudai\github-repo"
GIT_DIRS = [
    ("正式仓克隆", REPO),
    ("华为执行器", r"C:\fudai\runner"),
    ("小米", r"C:\fudai-xiaomi"),
    ("看板", r"C:\fudai-board"),
    ("iPhone", r"C:\fudai-iphone"),
    ("临时仓克隆", r"C:\fudai\github-temp-repo"),
]
CORE_FILES = ["runner.py", "coord.py", "watchdog.py", "maint.py", "device_lock.py"]
HW_RUNNER = r"C:\fudai\runner"
XM_RUNNER = r"C:\fudai-xiaomi\runner"
STOP_FILES = [("华为停令", r"C:\fudai\state\stop"), ("小米停令", r"C:\fudai-xiaomi\state\stop")]
STATUS_FILES = [("华为状态", r"C:\fudai\state\status-now.json"),
                ("小米状态", r"C:\fudai-xiaomi\state\status-now.json")]

items = []  # (类别, 项目, 详情) 类别: 正常/异常/未知/计划内
def add(cat, name, detail): items.append({"category": cat, "item": name, "detail": detail})

def run(cmd, cwd=None):
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=60)
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except Exception as e:
        return -1, "", str(e)

def sha256_12(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""): h.update(chunk)
    return h.hexdigest()[:12]

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="reconcile-result.json")
    args = ap.parse_args()
    now = datetime.now(CST).isoformat(timespec="seconds")

    # 1. GitHub 各分支头（经正式仓克隆 ls-remote，只读）
    remote = {}
    rc, out, err = run(["git", "ls-remote", "--heads", "origin"], cwd=REPO)
    if rc != 0:
        add("未知", "GitHub分支头", f"ls-remote失败: {err[:200]}")
    else:
        for line in out.splitlines():
            sha, ref = line.split()
            remote[ref.replace("refs/heads/", "")] = sha[:7]
        add("正常", "GitHub分支头", "; ".join(f"{k}={v}" for k, v in sorted(remote.items())))

    # 2. Windows 各目录提交与未提交文件，与对应远端分支比
    branch_map = {"正式仓克隆": "main", "华为执行器": "windows-runner-live",
                  "小米": "xiaomi-runner", "看板": "board", "iPhone": "iphone"}
    for name, path in GIT_DIRS:
        if not os.path.isdir(path):
            add("未知", name, f"目录不存在 {path}"); continue
        rc, head, err = run(["git", "-C", path, "rev-parse", "--short=7", "HEAD"])
        rc2, status, _ = run(["git", "-C", path, "status", "--porcelain"])
        dirty = [l for l in status.splitlines() if l.strip()]
        detail = f"HEAD={head or '未知'} 未提交文件={len(dirty)}"
        if dirty: detail += " 例:" + ";".join(dirty[:5])
        expect_branch = branch_map.get(name)
        if expect_branch and expect_branch in remote and head:
            if remote[expect_branch] == head and not dirty:
                add("正常", name, detail + f" 与GitHub {expect_branch}一致")
            elif remote[expect_branch] != head:
                add("异常", name, detail + f" GitHub {expect_branch}={remote[expect_branch]} 对不上")
            else:
                add("异常", name, detail + " 有未提交文件")
        elif dirty:
            add("异常", name, detail)
        elif head:
            add("正常", name, detail + " 工作区干净（远端分支未核对）")
        else:
            add("未知", name, detail + f" {err[:150]}")

    # 3. 双台核心文件哈希
    for fn in CORE_FILES:
        hp, xp = os.path.join(HW_RUNNER, fn), os.path.join(XM_RUNNER, fn)
        try:
            hh, xh = sha256_12(hp), sha256_12(xp)
            if hh == xh: add("正常", f"双台核心文件 {fn}", f"哈希一致 {hh}")
            else: add("异常", f"双台核心文件 {fn}", f"华为{hh} 小米{xh} 不一致")
        except Exception as e:
            add("未知", f"双台核心文件 {fn}", f"读不到: {e}")

    # 4. 停令状态
    stop_user = {}
    for name, path in STOP_FILES:
        try:
            with open(path, encoding="utf-8", errors="replace") as f: content = f.read().strip()
            kind = ""
            try: kind = json.loads(content).get("kind", "")
            except Exception: kind = content[:60]
            stop_user[name] = (kind == "user")
            if kind == "user": add("计划内", name, "用户停令在位，执行器没跑属计划内")
            else: add("异常", name, f"停令kind={kind!r} 不是用户停令，需核查")
        except FileNotFoundError:
            stop_user[name] = False
            add("未知", name, "无停令文件")
        except Exception as e:
            add("未知", name, f"读不到: {e}")

    # 5. 进程实际加载证据（只读列进程命令行）
    rc, out, err = run(["powershell", "-NoProfile", "-Command",
        "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'runner\\.py|watchdog\\.py|bridge\\.py|board_server|board_preprocess' } "
        "| ForEach-Object { '{0}|{1}|{2}' -f $_.ProcessId, $_.CreationDate, $_.CommandLine }"])
    procs = [l for l in out.splitlines() if l.strip()] if rc == 0 else []
    if rc != 0:
        add("未知", "进程证据", f"列进程失败: {err[:200]}")
    else:
        runner_procs = [p for p in procs if "runner.py" in p and "watchdog" not in p]
        add("正常" if procs else "未知", "在跑进程",
            f"共{len(procs)}个相关进程; " + " ;; ".join(p[:160] for p in procs[:10]))
        if not runner_procs and any(stop_user.values()):
            add("计划内", "执行器进程", "双台用户停令期间执行器无进程，属计划内；加载版本无新证据")
        elif runner_procs:
            add("正常", "执行器进程", f"{len(runner_procs)}个在跑")
        else:
            add("异常", "执行器进程", "无执行器进程且无用户停令解释")

    # 6. 状态文件 code_ver（文件哈希前缀，不是提交号）
    for name, path in STATUS_FILES:
        try:
            with open(path, encoding="utf-8", errors="replace") as f: d = json.load(f)
            add("计划内" if any(stop_user.values()) else "正常", name,
                f"ts={d.get('ts')} code_ver={d.get('code_ver')}（哈希前缀非提交号）")
        except Exception as e:
            add("未知", name, f"读不到: {e}")

    summary = {c: sum(1 for i in items if i["category"] == c) for c in ["正常", "异常", "未知", "计划内"]}
    result = {"generated_at": now, "summary": summary, "items": items,
              "note": "只读对账，只发现不自动修；未知不等于正常；计划内不当故障"}
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    md = [f"# 对账结果 {now}", "", f"正常{summary['正常']} 异常{summary['异常']} 未知{summary['未知']} 计划内{summary['计划内']}", ""]
    for cat in ["异常", "未知", "计划内", "正常"]:
        md.append(f"## {cat}")
        for i in items:
            if i["category"] == cat: md.append(f"- {i['item']}：{i['detail']}")
        md.append("")
    with open(os.path.splitext(args.out)[0] + ".md", "w", encoding="utf-8") as f:
        f.write("\n".join(md))
    print(json.dumps(summary, ensure_ascii=False))
    return 0

if __name__ == "__main__":
    sys.exit(main())
