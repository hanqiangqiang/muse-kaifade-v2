#!/usr/bin/env python3
"""只读对账：只发现，不自动修、不操作手机、不动停令、不重启进程。
在家里 Windows 上跑: python tools\\reconcile.py --out C:\\fudai\\reconcile-result.json
分类: 正常/异常/未知/计划内。远端未核、查询失败、看不清一律未知，不判正常。
有异常退出码2、有未知退出码3，调用方必须读分类，不得只看进程退出。code_ver仅runner.py哈希前8位，无PID/启动时间/全模块版本，整套加载未证明（补证据属01单抽奖代码待办，本脚本不假装证明）。
"""
import argparse, hashlib, json, os, re, subprocess, sys
from datetime import datetime, timezone, timedelta
CST = timezone(timedelta(hours=8))
REPO = r"C:\fudai\github-repo"
GIT_DIRS = [("正式仓克隆", REPO, "main"), ("华为执行器", r"C:\fudai\runner", "windows-runner-live"),
            ("小米", r"C:\fudai-xiaomi", "xiaomi-runner"), ("看板", r"C:\fudai-board", "board"),
            ("iPhone", r"C:\fudai-iphone", "iphone"), ("临时仓克隆", r"C:\fudai\github-temp-repo", "main")]
CORE_FILES = ["runner.py", "coord.py", "watchdog.py", "maint.py", "device_lock.py"]
DEVICES = [("华为", r"C:\fudai\runner", r"C:\fudai\state\stop", r"C:\fudai\state\status-now.json"),
           ("小米", r"C:\fudai-xiaomi\runner", r"C:\fudai-xiaomi\state\stop", r"C:\fudai-xiaomi\state\status-now.json")]
items = []
def add(cat, name, detail): items.append({"category": cat, "item": name, "detail": detail})
def run(cmd, cwd=None):
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=60)
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except Exception as e:
        return -1, "", str(e)
def sha(path, n=64):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for c in iter(lambda: f.read(65536), b""): h.update(c)
    return h.hexdigest()[:n]

# --- 纯判断函数（离线测试覆盖报告反例） ---
def classify_git(head_rc, head, status_rc, dirty_count, remote_sha):
    """返回 (类别, 说明)。查询失败/远端未核 -> 未知，绝不正常。"""
    if head_rc != 0 or not head: return "未知", "HEAD查询失败"
    if status_rc != 0: return "未知", "git status查询失败，工作区干净与否未知"
    if remote_sha is None: return "未知", "远端未核对，不能判一致"
    if head != remote_sha: return "异常", f"HEAD={head} 远端={remote_sha} 对不上"
    if dirty_count: return "异常", f"与远端一致但有{dirty_count}个未提交文件"
    return "正常", f"HEAD={head} 与远端完整提交号一致，工作区干净"

def classify_executor(stop_kind, runner_count, unknown_runners=0, evidence_complete=True):
    """单台判断：一台停令不解释另一台。归属不明/查询不完整判未知，不得按零个处理。"""
    if stop_kind == "user" and runner_count > 0:
        return "异常", f"用户停令期间有{runner_count}个已识别执行器进程在跑"
    if not evidence_complete:
        return "未知", "进程查询不完整（带错误/仅查询自身/命令行不可读），不能判没跑"
    if unknown_runners > 0:
        return "未知", f"有{unknown_runners}个runner.py归属不明（路径无法确定设备），不能判没跑"
    if stop_kind == "user":
        return "计划内", "用户停令在位，执行器没跑属计划内"
    if stop_kind is None:
        if runner_count > 0: return "未知", "无停令文件且执行器在跑，无预期清单不能判正常"
        return "未知", "无停令文件且执行器没跑，无预期清单不能判正常"
    if stop_kind == "unknown": return "未知", "停令文件读不清"
    return "异常", f"停令kind={stop_kind} 不是用户停令，需核查"

def classify_status(stop_kind, age_seconds, code_ver, disk_ver, runner_count, unknown_runners=0, evidence_complete=True):
    """状态过期与实际加载版本。停抽时旧状态属计划内但必须标明未加载。"""
    if code_ver is None or disk_ver is None: return "未知", "code_ver或磁盘版本读不到"
    if runner_count is None: return "未知", "进程查询失败，执行器跑没跑未知，旧状态不判计划内"
    if age_seconds is None: return "未知", "状态时间读不清（无法解析），不判正常/计划内"
    if age_seconds < -5: return "未知", f"状态时间比现在快{int(-age_seconds)}秒，时间不可信（同机时钟容差5秒）"
    if unknown_runners > 0: return "未知", f"有{unknown_runners}个runner.py归属不明，旧状态不判计划内"
    if not evidence_complete: return "未知", "进程查询不完整，旧状态不判计划内"
    mismatch = code_ver != disk_ver
    stale = age_seconds > 600
    if stop_kind == "user" and runner_count == 0:
        extra = "；状态为停抽前最后一次，未加载磁盘新版" if mismatch else ""
        return "计划内", f"停抽中状态停在{code_ver}，磁盘{disk_ver}{extra}（整套加载未证明）"
    if mismatch: return "异常", f"状态code_ver={code_ver} 与磁盘{disk_ver} 不一致（磁盘新进程旧或反之）"
    if stale: return "异常", f"状态已过期{int(age_seconds)}秒未更新"
    return "未知", f"code_ver={code_ver} 与磁盘一致且状态新鲜，但无PID/启动时间/全模块版本，整套实际加载未证明"

def _proc_name(line):
    parts = line.split("|", 3)
    return parts[1].strip().lower() if len(parts) >= 4 else ""

def _proc_cmd(line):
    parts = line.split("|", 3)
    return parts[3] if len(parts) >= 4 else line

QUERY_MARKER = "fudai-reconcile-proc-query"
def parse_procs(lines):
    """只排除查询自身：命令行带本次查询标记的那条。不按关键词宽过滤，
    带watchdog.py/Get-CimInstance/reconcile.py字样的别的进程一律保留。"""
    return [l for l in lines if QUERY_MARKER not in l]

def proc_evidence(rc, err, procs):
    """进程证据是否完整。返回(完整?, 原因)。带错误/仅查询自身/命令行不可读都不完整。"""
    if rc != 0: return False, f"列进程失败 rc={rc}"
    if err and err.strip(): return False, f"进程查询带错误输出: {err.strip()[:200]}"
    if not procs: return False, "只查到查询自身，无相关进程证据"
    unreadable = [l for l in procs if "python" in _proc_name(l) and not _proc_cmd(l).strip()]
    if unreadable: return False, f"有{len(unreadable)}个python进程命令行不可读，身份未知"
    return True, f"共{len(procs)}个相关进程（已排除查询自身）"

def parse_ts_age(ts_raw, now):
    """按时区算状态年龄秒数；无时区按北京时间。读不清/非法时区返回None，不截断重试。"""
    if ts_raw is None: return None
    text = str(ts_raw).strip()
    m = re.search(r"([+-])(\d{2}):(\d{2})$", text)
    if m and (int(m.group(2)) > 14 or int(m.group(3)) >= 60): return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except Exception:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}", text): return None
        try: dt = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
        except Exception:
            try: dt = datetime.strptime(text, "%Y-%m-%dT%H:%M:%S")
            except Exception: return None
    if dt.tzinfo is None: dt = dt.replace(tzinfo=CST)
    return (now - dt).total_seconds()

def _norm(path_text):
    return path_text.lower().replace("/", "\\").replace("\\\\", "\\")

def _tokens(cmd):
    """Windows命令行分词：双引号内不拆，保留反斜杠。"""
    out, cur, quoted = [], [], False
    for ch in cmd:
        if ch == '"': quoted = not quoted; continue
        if ch in " \t" and not quoted:
            if cur: out.append("".join(cur)); cur = []
        else: cur.append(ch)
    if cur: out.append("".join(cur))
    return out

def proc_script(line):
    """该进程实际运行的脚本：进程名须为python，取命令行首个非选项参数。
    参数里再带别的.py路径（如launch_runner.py的runner.py参数）不算该进程在跑它。
    非python进程（如powershell读文件）返回None。"""
    if "python" not in _proc_name(line): return None
    toks = _tokens(_proc_cmd(line))
    i = 1  # 跳过程序名
    while i < len(toks):
        t = toks[i]
        if t in ("-c", "-m"): return None
        if t in ("-X", "-W"): i += 2; continue
        if t.startswith("-"): i += 1; continue
        return _norm(t)
    return None

def _script_base(script):
    return script.rsplit("\\", 1)[-1] if script else None

def _is_runner(p):
    return _script_base(proc_script(p)) == "runner.py"

def device_runner_count(procs, runner_dir):
    d = _norm(runner_dir)
    n = 0
    for p in procs:
        script = proc_script(p)
        if _script_base(script) != "runner.py": continue
        sdir = script.rsplit("\\", 1)[0] if "\\" in script else ""
        if sdir == d or sdir.startswith(d + "\\"): n += 1
    return n

def unknown_runner_count(procs, runner_dirs):
    dirs = [_norm(d) for d in runner_dirs]
    n = 0
    for p in procs:
        script = proc_script(p)
        if _script_base(script) != "runner.py": continue
        sdir = script.rsplit("\\", 1)[0] if "\\" in script else ""
        if not any(sdir == d or sdir.startswith(d + "\\") for d in dirs): n += 1
    return n

RELEVANT_SCRIPTS = {"runner.py", "launch_runner.py", "watchdog.py", "bridge.py", "board_server.py", "board_preprocess.py"}
def relevant_procs(procs):
    """相关进程逐条认：python且首个脚本在相关名单内，或命令行不可读的python（身份未知保留）。"""
    return [l for l in procs if _script_base(proc_script(l)) in RELEVANT_SCRIPTS
            or ("python" in _proc_name(l) and not _proc_cmd(l).strip())]

def sanitize_line(line):
    """证据留原始进程行前脱敏：口令类参数值与长十六进制串打码，路径保留。"""
    line = re.sub(r"(?i)(token|password|passwd|secret|key)(\s*[:=]\s*|\s+)(\S+)", r"\1\2***", line)
    return re.sub(r"\b[0-9a-fA-F]{32,}\b", "***", line)

def exit_code(summary):
    if summary.get("异常"): return 2
    if summary.get("未知"): return 3
    return 0

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--out", default="reconcile-result.json")
    args = ap.parse_args(); now = datetime.now(CST)
    # 1. 各目录：查自身远端完整提交号
    for name, path, branch in GIT_DIRS:
        if not os.path.isdir(path): add("未知", name, f"目录不存在 {path}"); continue
        rc, head, err = run(["git", "-C", path, "rev-parse", "HEAD"])
        rc2, status, _ = run(["git", "-C", path, "status", "--porcelain"])
        dirty = [l for l in status.splitlines() if l.strip()] if rc2 == 0 else []
        rc3, remote_out, rerr = run(["git", "-C", path, "ls-remote", "origin", f"refs/heads/{branch}"])
        remote_sha = remote_out.split()[0] if rc3 == 0 and remote_out.split() else None
        cat, detail = classify_git(rc, head, rc2, len(dirty), remote_sha)
        if dirty: detail += " 例:" + ";".join(dirty[:5])
        if remote_sha is None and rc3 != 0: detail += f"（ls-remote失败:{rerr[:120]}）"
        add(cat, name, detail + f" 分支={branch}")
    # 2. 双台核心文件完整哈希
    for fn in CORE_FILES:
        try:
            hh, xh = sha(os.path.join(DEVICES[0][1], fn)), sha(os.path.join(DEVICES[1][1], fn))
            add("正常" if hh == xh else "异常", f"双台核心文件 {fn}", f"华为{hh[:12]} 小米{xh[:12]}" + (" 一致" if hh == xh else " 不一致"))
        except Exception as e: add("未知", f"双台核心文件 {fn}", f"读不到: {e}")
    # 3. 停令（逐台）
    stop_kind = {}
    for dev, rdir, stop_path, status_path in DEVICES:
        try:
            content = open(stop_path, encoding="utf-8", errors="replace").read().strip()
            try: kind = json.loads(content).get("kind", "unknown")
            except Exception: kind = "unknown"
        except FileNotFoundError: kind = None
        except Exception: kind = "unknown"
        stop_kind[dev] = kind
        add("计划内" if kind == "user" else ("未知" if kind in (None, "unknown") else "异常"),
            f"{dev}停令", f"kind={kind}")
    # 4. 进程（排除查询自身，逐台认执行器）
    rc, out, err = run(["powershell", "-NoProfile", "-Command",
        "Get-CimInstance Win32_Process | Where-Object { $_.Name -match 'python|powershell' } "
        "| ForEach-Object { '{0}|{1}|{2}|{3}' -f $_.ProcessId, $_.Name, $_.CreationDate, $_.CommandLine } # " + QUERY_MARKER])
    procs_all = parse_procs([l for l in out.splitlines() if l.strip()])  # rc非零也保留已返回记录，已识别冲突不得丢弃
    # 只留相关进程计数，但命令行不可读的python进程保留作证据不完整依据
    procs = relevant_procs(procs_all)
    evidence_complete, evidence_detail = proc_evidence(rc, err, procs)
    add("正常" if evidence_complete else "未知", "在跑进程", evidence_detail)
    unknown_runners = unknown_runner_count(procs, [d[1] for d in DEVICES])
    runner_counts = {}
    for dev, rdir, stop_path, status_path in DEVICES:
        n = device_runner_count(procs, rdir)
        runner_counts[dev] = n
        cat, detail = classify_executor(stop_kind[dev], n, unknown_runners, evidence_complete)
        add(cat, f"{dev}执行器进程", detail)
    # 5. 状态过期与加载版本（逐台）
    for dev, rdir, stop_path, status_path in DEVICES:
        try:
            d = json.load(open(status_path, encoding="utf-8", errors="replace"))
            ts_raw = d.get("ts"); age = parse_ts_age(ts_raw, now)
            disk_ver = sha(os.path.join(rdir, "runner.py"), 8)
            cat, detail = classify_status(stop_kind[dev], age, d.get("code_ver"), disk_ver, runner_counts[dev], unknown_runners, evidence_complete)
            add(cat, f"{dev}状态", f"ts={ts_raw} " + detail)
        except Exception as e: add("未知", f"{dev}状态", f"读不到: {e}")
    summary = {c: sum(1 for i in items if i["category"] == c) for c in ["正常", "异常", "未知", "计划内"]}
    result = {"generated_at": now.isoformat(timespec="seconds"), "summary": summary, "items": items,
              "process_evidence": {"query_rc": rc, "query_stderr": sanitize_line(err)[:500],
                                   "raw_lines_sanitized": [sanitize_line(l) for l in procs_all],
                                   "relevant_lines_sanitized": [sanitize_line(l) for l in procs]},
              "note": "只读对账，只发现不自动修；未知不等于正常；计划内不当故障；异常退出码2/未知退出码3；整套加载版本未证明"}
    with open(args.out, "w", encoding="utf-8") as f: json.dump(result, f, ensure_ascii=False, indent=2)
    md = [f"# 对账结果 {result['generated_at']}", "", f"正常{summary['正常']} 异常{summary['异常']} 未知{summary['未知']} 计划内{summary['计划内']}", ""]
    for cat in ["异常", "未知", "计划内", "正常"]:
        md.append(f"## {cat}")
        for i in items:
            if i["category"] == cat: md.append(f"- {i['item']}：{i['detail']}")
        md.append("")
    with open(os.path.splitext(args.out)[0] + ".md", "w", encoding="utf-8") as f: f.write("\n".join(md))
    print(json.dumps(summary, ensure_ascii=False))
    return exit_code(summary)
if __name__ == "__main__": sys.exit(main())
