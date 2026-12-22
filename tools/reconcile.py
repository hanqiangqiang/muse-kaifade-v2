#!/usr/bin/env python3
"""只读对账：先证明检查范围完整、证据可信，再判正常；证据不足判未知。
不自动修、不操作手机、不动停令、不重启进程。家里 Windows 上跑:
  python tools\\reconcile.py --out C:\\fudai\\reconcile-result.json
四状态硬定义（CHG-20261222-02 验收）:
  正常=所需数据全取得、格式合法、新鲜、与明确预期一致；
  异常=可靠证据直接证明不符合预期；未知=必需数据缺失/查询不完整/归属不明/时间无效/过期；
  计划内=有明确设备级预期且实时证据完整合法新鲜并与计划相符（不是找不到进程）。
汇总: 异常>未知>计划内>正常。有异常退出码2、有未知退出码3。
进程采集/分类/归属/计数分开；查询自身只按真实启动记录(PID+父PID+进程名)排除，
固定标记不作排除条件。证据白名单输出，不写原始命令行。
code_ver仅runner.py哈希前8位，整套加载未证明（补证据属01单，本脚本不假装证明）。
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
        return -1, "", type(e).__name__
def sha(path, n=64):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for c in iter(lambda: f.read(65536), b""): h.update(c)
    return h.hexdigest()[:n]

# --- 纯判断函数 ---
def classify_git(head_rc, head, status_rc, dirty_count, remote_sha):
    if head_rc != 0 or not head: return "未知", "HEAD查询失败"
    if status_rc != 0: return "未知", "git status查询失败，工作区干净与否未知"
    if remote_sha is None: return "未知", "远端未核对，不能判一致"
    if head != remote_sha: return "异常", f"HEAD={head} 远端={remote_sha} 对不上"
    if dirty_count: return "异常", f"与远端一致但有{dirty_count}个未提交文件"
    return "正常", f"HEAD={head} 与远端完整提交号一致，工作区干净"

def classify_executor(stop_kind, runner_count, unknown_runners=0, evidence_complete=True):
    """逐台判断。已证异常不被查询不完整遮蔽；只看到一个且查询不完整不能判正常。"""
    if stop_kind == "user" and runner_count > 0:
        return "异常", f"用户停令期间有{runner_count}个已识别执行器进程在跑"
    if runner_count > 1:
        return "异常", f"同一台有{runner_count}个已识别执行器进程，重复控制"
    if not evidence_complete:
        return "未知", "进程查询不完整（带错误/字段缺失/命令行不可读），不能判没跑"
    if unknown_runners > 0:
        return "未知", f"有{unknown_runners}个候选执行器归属/入口不明，不能判没跑"
    if stop_kind == "user":
        return "计划内", "用户停令在位，完整查询确认执行器没跑"
    if stop_kind is None:
        return "未知", "无停令文件，无预期清单不能判正常"
    if stop_kind == "unknown": return "未知", "停令文件读不清"
    return "异常", f"停令kind={stop_kind} 不是用户停令，需核查"

def classify_status(stop_kind, age_seconds, code_ver, disk_ver, runner_count, unknown_runners=0, evidence_complete=True):
    if code_ver is None or disk_ver is None: return "未知", "code_ver或磁盘版本读不到"
    if runner_count is None: return "未知", "进程查询失败，执行器跑没跑未知，旧状态不判计划内"
    if age_seconds is None: return "未知", "状态时间不合严格格式（本机+08:00），不判正常/计划内"
    if age_seconds < -5: return "未知", f"状态时间比现在快{int(-age_seconds)}秒，时间不可信（同机时钟容差5秒）"
    if unknown_runners > 0: return "未知", f"有{unknown_runners}个候选执行器不明，旧状态不判计划内"
    if not evidence_complete: return "未知", "进程查询不完整，旧状态不判计划内"
    mismatch = code_ver != disk_ver
    stale = age_seconds > 600
    if stop_kind == "user" and runner_count == 0:
        extra = "；状态为停抽前最后一次，未加载磁盘新版" if mismatch else ""
        return "计划内", f"停抽中状态停在{code_ver}，磁盘{disk_ver}{extra}（整套加载未证明）"
    if mismatch: return "异常", f"状态code_ver={code_ver} 与磁盘{disk_ver} 不一致（磁盘新进程旧或反之）"
    if stale: return "异常", f"状态已过期{int(age_seconds)}秒未更新"
    return "未知", f"code_ver={code_ver} 与磁盘一致且状态新鲜，但无PID/启动时间/全模块版本，整套实际加载未证明"

_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?\+08:00$")
def parse_ts_age(ts_raw, now):
    """严格格式: YYYY-MM-DDTHH:MM:SS[.ffffff]+08:00。其余一律None（未知），不宽松修复。"""
    if ts_raw is None: return None
    text = str(ts_raw).strip()
    if not _TS_RE.match(text): return None
    try: dt = datetime.fromisoformat(text)
    except Exception: return None
    return (now - dt).total_seconds()

# --- 进程采集: 结构化字段 ---
PROC_FIELDS = ("ProcessId", "ParentProcessId", "Name", "CreationDate", "ExecutablePath", "CommandLine")
def collect_procs():
    """启动PowerShell查询子进程，记录真实启动PID；只排除PID+父PID+进程名都对上的自身。
    返回 (rc, stderr_present, records, malformed_count)。rc非零也保留已返回的合法记录。"""
    ps = ("Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^(python|pythonw|py|powershell)(\\.exe)?$' } "
          "| Select-Object ProcessId,ParentProcessId,Name,@{n='CreationDate';e={$_.CreationDate.ToString('o')}},ExecutablePath,CommandLine "
          "| ConvertTo-Json -Compress")
    try:
        p = subprocess.Popen(["powershell", "-NoProfile", "-Command", ps],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except Exception:
        return -1, True, [], 1
    try:
        out, err = p.communicate(timeout=60)
    except Exception:
        p.kill(); return -1, True, [], 1
    records, malformed = parse_proc_json(out)
    records = [r for r in records if not _is_query_self(r, p.pid, os.getpid())]
    return p.returncode, bool(err and err.strip()), records, malformed

def _is_query_self(rec, query_pid, parent_pid):
    return (rec.get("ProcessId") == query_pid and rec.get("ParentProcessId") == parent_pid
            and str(rec.get("Name", "")).lower().startswith("powershell"))

def parse_proc_json(out):
    """解析结构化进程JSON。字段缺失/类型不对计malformed，不悄悄丢。"""
    text = (out or "").strip()
    if not text: return [], 0
    try: data = json.loads(text)
    except Exception: return [], 1
    if isinstance(data, dict): data = [data]
    if not isinstance(data, list): return [], 1
    records, malformed = [], 0
    for r in data:
        if not isinstance(r, dict) or any(f not in r for f in PROC_FIELDS) \
           or not isinstance(r["ProcessId"], int) or not isinstance(r["ParentProcessId"], int) \
           or not isinstance(r["Name"], str) or not r["Name"]:
            malformed += 1; continue
        records.append(r)
    return records, malformed

def proc_evidence(rc, stderr_present, records, malformed=0):
    """证据完整性。带错误/字段缺失/python命令行不可读都不完整；空结果须查询成功才算完整。"""
    if rc != 0: return False, f"列进程失败 rc={rc}，已返回记录保留、完整性未知"
    if stderr_present: return False, "进程查询带错误输出，完整性未知"
    if malformed: return False, f"有{malformed}条进程记录字段缺失/格式不对"
    unreadable = [r for r in records if _is_python(r) and not str(r.get("CommandLine") or "").strip()]
    if unreadable: return False, f"有{len(unreadable)}个python进程命令行不可读，身份未知"
    return True, f"进程查询完整，共{len(records)}个python/powershell进程（查询自身按启动记录排除）"

# --- 命令行入口解析 ---
def win_tokens(cmd):
    """Windows CommandLineToArgvW 分词规则。"""
    out, cur, i, n = [], [], 0, len(cmd)
    while i < n:
        ch = cmd[i]
        if ch in " \t":
            if cur: out.append("".join(cur)); cur = []
            i += 1; continue
        if ch == "\\":
            j = i
            while j < n and cmd[j] == "\\": j += 1
            if j < n and cmd[j] == '"':
                cur.append("\\" * ((j - i) // 2))
                if (j - i) % 2 == 0: i = j  # 引号开启/关闭，下轮处理
                else: cur.append('"'); i = j + 1
            else:
                cur.append("\\" * (j - i)); i = j
            continue
        if ch == '"':
            i += 1
            while i < n and cmd[i] != '"':
                if cmd[i] == "\\":
                    j = i
                    while j < n and cmd[j] == "\\": j += 1
                    if j < n and cmd[j] == '"':
                        cur.append("\\" * ((j - i) // 2))
                        if (j - i) % 2 == 1: cur.append('"'); i = j + 1
                        else: i = j; break
                    else:
                        cur.append("\\" * (j - i)); i = j
                else:
                    cur.append(cmd[i]); i += 1
            if i < n and cmd[i] == '"': i += 1
            if i >= n or cmd[i] in " \t":
                out.append("".join(cur)); cur = []
            continue
        cur.append(ch); i += 1
    if cur: out.append("".join(cur))
    return out

_NOARG_OPTS = set("bBdEiqsSuvOPx")  # 受支持无值短选项
_VALUE_OPTS = set("WX")             # 受支持带值短选项
def parse_entry(cmdline):
    """返回 (kind, entry): kind=script|dynamic|unknown|none。
    入口取解释器选项后的实际脚本；不认识选项/-c/-m/动态一律unknown/dynamic，不猜。"""
    toks = win_tokens(cmdline or "")
    if not toks: return "unknown", None
    exe = toks[0].replace("/", "\\").rsplit("\\", 1)[-1].lower()
    if exe not in ("python.exe", "pythonw.exe", "py.exe", "python", "pythonw", "py"):
        return "unknown", None
    i = 1
    if exe.startswith("py.") or exe == "py":
        while i < len(toks) and re.fullmatch(r"-\d+(\.\d+)?(-(32|64))?|-(32|64)", toks[i]): i += 1
    while i < len(toks):
        t = toks[i]
        if t == "--":
            return ("script", toks[i + 1]) if i + 1 < len(toks) else ("unknown", None)
        if t in ("-c", "-m", "-"): return "dynamic", None
        if t.startswith("--check-hash-based-pycs"):
            if "=" in t:
                if t.split("=", 1)[1] not in ("always", "default", "never"): return "unknown", None
                i += 1
            else:
                if i + 1 >= len(toks) or toks[i + 1] not in ("always", "default", "never"): return "unknown", None
                i += 2
            continue
        if t in ("--help", "--version", "-h", "-V"): return "none", None
        if t.startswith("--"): return "unknown", None
        if t.startswith("-") and len(t) > 1:
            cluster, j, consumed_next = t[1:], 0, False
            while j < len(cluster):
                c = cluster[j]
                if c in _NOARG_OPTS: j += 1; continue
                if c in _VALUE_OPTS:
                    if j + 1 >= len(cluster): consumed_next = True
                    j = len(cluster); break
                return "unknown", None
            i += 2 if consumed_next else 1
            if consumed_next and i > len(toks): return "unknown", None
            continue
        return "script", t
    return "dynamic", None  # 只有选项、无入口: 交互/等待输入，身份不明

def _components(path_text):
    """绝对路径规范化为组件列表；相对/UNC/短名(~)返回None（归属不明）。"""
    p = str(path_text).replace("/", "\\")
    m = re.match(r"^([A-Za-z]):\\(.*)$", p)
    if not m: return None
    parts = []
    for comp in m.group(2).split("\\"):
        if comp in ("", "."): continue
        if comp == "..":
            if parts: parts.pop()
            continue
        if "~" in comp: return None
        parts.append(comp.lower())
    return [m.group(1).lower() + ":"] + parts

def _is_python(rec):
    return str(rec.get("Name", "")).lower() in ("python.exe", "pythonw.exe", "py.exe", "python", "pythonw", "py")

RELEVANT_SCRIPTS = {"runner.py", "launch_runner.py", "watchdog.py", "bridge.py", "board_server.py", "board_preprocess.py"}
def classify_proc(rec, device_dirs):
    """逐进程分类: 返回 dict(role, device, entry_base)。
    role=runner|launcher|watchdog|relevant|other|candidate_unknown。参数里带什么字样不改变入口身份。"""
    if not _is_python(rec):
        return {"role": "other", "device": None, "entry_base": None}
    kind, entry = parse_entry(str(rec.get("CommandLine") or ""))
    if kind in ("dynamic", "unknown"):
        return {"role": "candidate_unknown", "device": None, "entry_base": None}
    if kind == "none":
        return {"role": "other", "device": None, "entry_base": None}
    base = entry.replace("/", "\\").rsplit("\\", 1)[-1].lower()
    comps = _components(entry)
    device = None
    if comps:
        for dev, ddir in device_dirs:
            dcomps = _components(ddir)
            if dcomps and comps[:len(dcomps)] == dcomps: device = dev; break
    if base == "runner.py":
        if device: return {"role": "runner", "device": device, "entry_base": base}
        return {"role": "candidate_unknown", "device": None, "entry_base": base}
    if base == "launch_runner.py": return {"role": "launcher", "device": device, "entry_base": base}
    if base == "watchdog.py": return {"role": "watchdog", "device": device, "entry_base": base}
    if base in RELEVANT_SCRIPTS or device: return {"role": "relevant", "device": device, "entry_base": base}
    return {"role": "other", "device": None, "entry_base": base}

def analyze_procs(records, device_dirs):
    """计数: runner按设备、候选不明数、相关进程白名单证据。launcher不计执行器。"""
    counts = {dev: 0 for dev, _ in device_dirs}
    unknown = 0; evidence = []
    for rec in records:
        c = classify_proc(rec, device_dirs)
        if c["role"] == "runner": counts[c["device"]] += 1
        elif c["role"] == "candidate_unknown": unknown += 1
        if c["role"] != "other":
            evidence.append({"pid": rec.get("ProcessId"), "parent_pid": rec.get("ParentProcessId"),
                             "name": rec.get("Name"), "creation": rec.get("CreationDate"),
                             "entry_base": c["entry_base"], "role": c["role"], "device": c["device"]})
    return counts, unknown, evidence

def exit_code(summary):
    if summary.get("异常"): return 2
    if summary.get("未知"): return 3
    return 0

def overall(summary):
    if summary.get("异常"): return "异常"
    if summary.get("未知"): return "未知"
    if summary.get("计划内"): return "计划内"
    return "正常"

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--out", default="reconcile-result.json")
    args = ap.parse_args(); now = datetime.now(CST)
    for name, path, branch in GIT_DIRS:
        if not os.path.isdir(path): add("未知", name, f"目录不存在 {path}"); continue
        rc, head, _ = run(["git", "-C", path, "rev-parse", "HEAD"])
        rc2, status, _ = run(["git", "-C", path, "status", "--porcelain"])
        dirty = [l for l in status.splitlines() if l.strip()] if rc2 == 0 else []
        rc3, remote_out, _ = run(["git", "-C", path, "ls-remote", "origin", f"refs/heads/{branch}"])
        remote_sha = remote_out.split()[0] if rc3 == 0 and remote_out.split() else None
        cat, detail = classify_git(rc, head, rc2, len(dirty), remote_sha)
        if dirty: detail += f" 未提交{len(dirty)}个"
        add(cat, name, detail + f" 分支={branch}")
    for fn in CORE_FILES:
        try:
            hh, xh = sha(os.path.join(DEVICES[0][1], fn)), sha(os.path.join(DEVICES[1][1], fn))
            add("正常" if hh == xh else "异常", f"双台核心文件 {fn}", f"华为{hh[:12]} 小米{xh[:12]}" + (" 一致" if hh == xh else " 不一致"))
        except Exception: add("未知", f"双台核心文件 {fn}", "读不到")
    stop_kind = {}
    for dev, rdir, stop_path, status_path in DEVICES:
        try:
            content = open(stop_path, encoding="utf-8", errors="replace").read().strip()
            try: kind = json.loads(content).get("kind", "unknown")
            except Exception: kind = "unknown"
        except FileNotFoundError: kind = None
        except Exception: kind = "unknown"
        stop_kind[dev] = kind
        add("计划内" if kind == "user" else ("未知" if kind in (None, "unknown") else "异常"), f"{dev}停令", f"kind={kind}")
    rc, stderr_present, records, malformed = collect_procs()
    evidence_complete, evidence_detail = proc_evidence(rc, stderr_present, records, malformed)
    device_dirs = [(d[0], d[1]) for d in DEVICES]
    runner_counts, unknown_runners, proc_list = analyze_procs(records, device_dirs)
    add("正常" if evidence_complete else "未知", "在跑进程", evidence_detail)
    for dev, rdir, stop_path, status_path in DEVICES:
        cat, detail = classify_executor(stop_kind[dev], runner_counts[dev], unknown_runners, evidence_complete)
        add(cat, f"{dev}执行器进程", detail)
    for dev, rdir, stop_path, status_path in DEVICES:
        try:
            d = json.load(open(status_path, encoding="utf-8", errors="replace"))
            ts_raw = d.get("ts"); age = parse_ts_age(ts_raw, now)
            disk_ver = sha(os.path.join(rdir, "runner.py"), 8)
            cat, detail = classify_status(stop_kind[dev], age, d.get("code_ver"), disk_ver, runner_counts[dev], unknown_runners, evidence_complete)
            add(cat, f"{dev}状态", f"ts={ts_raw} " + detail)
        except Exception: add("未知", f"{dev}状态", "读不到")
    summary = {c: sum(1 for i in items if i["category"] == c) for c in ["正常", "异常", "未知", "计划内"]}
    result = {"generated_at": now.isoformat(timespec="seconds"), "summary": summary, "overall": overall(summary), "items": items,
              "process_evidence": {"query_rc": rc, "query_stderr_present": stderr_present, "malformed_records": malformed,
                                   "records_total": len(records), "relevant_whitelist": proc_list},
              "note": "只读对账，只发现不自动修；未知不等于正常；证据白名单输出不含原始命令行；整套加载版本未证明"}
    with open(args.out, "w", encoding="utf-8") as f: json.dump(result, f, ensure_ascii=False, indent=2)
    md = [f"# 对账结果 {result['generated_at']}", "", f"正常{summary['正常']} 异常{summary['异常']} 未知{summary['未知']} 计划内{summary['计划内']} 总体{result['overall']}", ""]
    for cat in ["异常", "未知", "计划内", "正常"]:
        md.append(f"## {cat}")
        for i in items:
            if i["category"] == cat: md.append(f"- {i['item']}：{i['detail']}")
        md.append("")
    with open(os.path.splitext(args.out)[0] + ".md", "w", encoding="utf-8") as f: f.write("\n".join(md))
    print(json.dumps(summary, ensure_ascii=False))
    return exit_code(summary)
if __name__ == "__main__": sys.exit(main())
