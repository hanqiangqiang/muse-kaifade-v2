#!/usr/bin/env python3
"""只读对账：证据 -> 校验 -> 独立发现项 -> 汇总 -> 安全输出。
先证明检查范围完整、证据可信，再判正常；证据不足判未知。已确认异常与未知同时保留，
不互相遮蔽。不自动修、不操作手机、不动停令、不重启进程。家里 Windows 上跑:
  python tools\\reconcile.py --out C:\\fudai\\reconcile-result.json
四状态硬定义（CHG-20261222-02 当前验收）:
  正常=所需数据全取得、格式合法、新鲜、与明确预期一致；
  异常=可靠证据直接证明不符合预期；未知=必需数据缺失/查询不完整/归属不明/时间无效/过期；
  计划内=有明确设备级预期且实时证据完整合法新鲜并与计划相符（不是找不到进程）。
汇总: 异常>未知>计划内>正常（明细同时保留）。有异常退出码2、无异常有未知退出码3。
进程逐条JSON行+起止标记采集；查询自身只按真实启动记录(PID+父PID+进程名)排除，
固定标记不作排除条件。输出走唯一安全出口: 只输出受控枚举/合法格式字段/固定原因，
不抄原始命令行与未经校验的原值。code_ver仅runner.py哈希前8位，整套加载未证明。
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
SHA_RE = re.compile(r"[0-9a-f]{40}")
CODE_VER_RE = re.compile(r"[0-9a-f]{8}")

def run(cmd, cwd=None, timeout=60):
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout or "", bool(r.stderr and r.stderr.strip())
    except subprocess.TimeoutExpired as e:
        out = e.output or ""
        if isinstance(out, bytes): out = out.decode("utf-8", "replace")
        return -1, out, True
    except Exception:
        return -1, "", True
def _proto_line(out):
    """命令协议一行输出: 只移除规定的行结束符, 其余原样严格校验。"""
    return out[:-2] if out.endswith("\r\n") else (out[:-1] if out.endswith("\n") else out)
def sha(path, n=64):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for c in iter(lambda: f.read(65536), b""): h.update(c)
    return h.hexdigest()[:n]
def _fmt_secs(x):
    s = f"{abs(x):.6f}".rstrip("0").rstrip(".")
    return s if s else "0"

# --- 独立发现项: 每项可同时有异常与未知, 不提前return遮蔽 ---
def classify_git(head_rc, head, status_rc, dirty_count, remote_sha, status_complete=True,
                 head_stderr=False, remote_stderr=False):
    """返回发现项列表[(类别,说明)]。dirty_count=None表示status没查到。
    三条命令独立容错: 一条失败/带错误流只让该项未知, 不丢其他已证发现。"""
    out = []
    head_ok = head_rc == 0 and not head_stderr and isinstance(head, str) and bool(SHA_RE.fullmatch(head))
    if not head_ok: out.append(("未知", "HEAD查询失败/带错误流或提交号格式不合法"))
    if dirty_count:
        out.append(("异常", f"有{dirty_count}个未提交文件（已确认部分）"))
    if status_rc != 0 or dirty_count is None or not status_complete:
        out.append(("未知", "git status查询不完整，工作区是否还有其他改动未知"))
    if remote_stderr:
        out.append(("未知", "远端查询带错误流，远端一致性未知"))
    if remote_sha is None or not (isinstance(remote_sha, str) and SHA_RE.fullmatch(remote_sha)):
        out.append(("未知", "远端未核对或远端提交号格式不合法，不能判一致"))
    elif head_ok and head != remote_sha:
        out.append(("异常", f"HEAD={head} 远端={remote_sha} 对不上"))
    if not out:
        out.append(("正常", f"HEAD={head} 与远端完整提交号一致，工作区干净"))
    return out

def classify_executor(stop_kind, runner_count, unknown_runners=0, evidence_complete=True):
    out = []
    if stop_kind == "user" and runner_count > 0:
        out.append(("异常", f"用户停令期间有{runner_count}个已识别执行器进程在跑"))
    if runner_count > 1:
        out.append(("异常", f"同一台有{runner_count}个已识别执行器进程，重复控制"))
    if not evidence_complete:
        out.append(("未知", "进程查询不完整（带错误/字段缺失/命令行不可读/空结果未证明），不能判没跑"))
    if unknown_runners > 0:
        out.append(("未知", f"有{unknown_runners}个候选执行器归属/入口不明，不能判没跑"))
    if out: return out
    if stop_kind == "user":
        return [("计划内", "用户停令在位，完整查询确认执行器没跑")]
    if stop_kind is None:
        return [("未知", "无停令文件，无预期清单不能判正常")]
    if stop_kind == "unknown": return [("未知", "停令文件读不清")]
    return [("异常", "停令类型不是用户停令，需核查")]

def classify_status(stop_kind, age_seconds, code_ver, disk_ver, runner_count, unknown_runners=0, evidence_complete=True):
    """停抽计划与状态实时性分开出发现项; 过期统一未知。"""
    out = []
    ver_ok = isinstance(code_ver, str) and bool(CODE_VER_RE.fullmatch(code_ver))
    disk_ok = isinstance(disk_ver, str) and bool(CODE_VER_RE.fullmatch(disk_ver))
    if not ver_ok: out.append(("未知", "INVALID_CODE_VER 状态版本缺失/为空/格式不合法"))
    if not disk_ok: out.append(("未知", "磁盘版本读不到或格式不合法"))
    if runner_count is None:
        out.append(("未知", "进程查询失败，执行器跑没跑未知，旧状态不判计划内"))
    if age_seconds is None:
        out.append(("未知", "INVALID_TIMESTAMP 状态时间不合严格格式（本机+08:00），不判正常/计划内"))
    elif age_seconds < -5:
        out.append(("未知", f"状态时间比现在快{_fmt_secs(age_seconds)}秒，时间不可信（同机时钟容差5秒）"))
    if unknown_runners > 0:
        out.append(("未知", f"有{unknown_runners}个候选执行器不明，旧状态不判计划内"))
    if not evidence_complete:
        out.append(("未知", "进程查询不完整，旧状态不判计划内"))
    mismatch = ver_ok and disk_ok and code_ver != disk_ver
    stale = age_seconds is not None and age_seconds > 600
    if mismatch and runner_count:
        out.append(("异常", f"状态code_ver={safe_code_ver(code_ver)} 与磁盘{safe_code_ver(disk_ver)} 不一致（磁盘新进程旧或反之）"))
    if stale:
        out.append(("未知", f"状态已过期{_fmt_secs(age_seconds)}秒未更新（停抽前最后记录不算实时）"))
    if stop_kind == "user" and runner_count == 0 and evidence_complete and not unknown_runners \
       and ver_ok and disk_ok and age_seconds is not None and age_seconds >= -5:
        extra = "；状态为停抽前最后一次，未加载磁盘新版" if mismatch else ""
        out.append(("计划内", f"停抽中状态停在{safe_code_ver(code_ver)}，磁盘{safe_code_ver(disk_ver)}{extra}（整套加载未证明）"))
    elif not out:
        out.append(("未知", "无PID/启动时间/全模块版本，整套实际加载未证明"))
    return out

_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?\+08:00$")
def parse_ts_age(ts_raw, now):
    """严格格式全匹配原始值，不strip、不强制转换。其余一律None。"""
    if not isinstance(ts_raw, str) or not _TS_RE.fullmatch(ts_raw): return None
    try: dt = datetime.fromisoformat(ts_raw)
    except Exception: return None
    return (now - dt).total_seconds()
def safe_ts(ts_raw):
    return ts_raw if isinstance(ts_raw, str) and _TS_RE.fullmatch(ts_raw) else "INVALID_TIMESTAMP"
def safe_code_ver(v):
    return v if isinstance(v, str) and CODE_VER_RE.fullmatch(v) else "INVALID_CODE_VER"
def safe_kind(kind):
    return kind if kind in ("user", "maintenance", "unknown") else ("none" if kind is None else "unknown")

# --- 进程采集: 逐条JSON行 + 起止标记, 完整记录独立保留 ---
PROC_FIELDS = ("ProcessId", "ParentProcessId", "Name", "CreationDate", "ExecutablePath", "CommandLine")
_CREATION_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,7})?([+-]\d{2}:\d{2}|Z)$")
def _valid_creation(v):
    if not isinstance(v, str) or not _CREATION_RE.fullmatch(v): return False
    off = v[-6:] if v[-1] != "Z" else "+00:00"
    sign, hh, mm = off[0], int(off[1:3]), int(off[4:6])
    if mm > 59 or (sign == "+" and (hh > 14 or (hh == 14 and mm))) or (sign == "-" and (hh > 12 or (hh == 12 and mm))):
        return False
    try: datetime.fromisoformat(v[:19])
    except Exception: return False
    return True
def _creation_instant(v):
    """同一时刻统一表示(UTC 100ns ticks, 保留7位小数精度), 等价写法同key; 无效None。"""
    if not _valid_creation(v): return None
    body = v[:-1] + "+00:00" if v.endswith("Z") else v
    extra = 0
    if "." in body:
        head, rest = body.split(".", 1)
        frac, off = rest[:-6], rest[-6:]
        if len(frac) == 7: extra = int(frac[6])
        body = head + "." + (frac + "000000")[:6] + off
    try:
        dt = datetime.fromisoformat(body).astimezone(timezone.utc)
        return int(dt.timestamp()) * 10_000_000 + dt.microsecond * 10 + extra
    except Exception: return None
def safe_creation(v):
    return v if _valid_creation(v) else "INVALID_CREATION_TIME"

def validate_record(rec):
    """返回固定原因码列表; 空=字段合法。看值/类型/范围, 不宽松修复。"""
    if not isinstance(rec, dict): return ["RECORD_NOT_OBJECT"]
    reasons = []
    pid, ppid = rec.get("ProcessId"), rec.get("ParentProcessId")
    if type(pid) is not int or not (1 <= pid <= 0xFFFFFFFF): reasons.append("INVALID_PID")
    if type(ppid) is not int or not (0 <= ppid <= 0xFFFFFFFF): reasons.append("INVALID_PARENT_PID")
    name = rec.get("Name")
    if not isinstance(name, str) or not name.strip() or name != name.strip(): reasons.append("INVALID_NAME")
    if not _valid_creation(rec.get("CreationDate")): reasons.append("INVALID_CREATION_TIME")
    exe = rec.get("ExecutablePath")
    if not isinstance(exe, str) or not exe.strip() or exe != exe.strip(): reasons.append("INVALID_EXECUTABLE_PATH")
    elif isinstance(name, str) and name.strip():
        base = exe.replace("/", "\\").rsplit("\\", 1)[-1].lower()
        nm = name.lower()
        if base not in (nm, nm + ".exe"): reasons.append("NAME_EXE_MISMATCH")
    if not isinstance(rec.get("CommandLine"), str) or not rec.get("CommandLine").strip(): reasons.append("INVALID_COMMAND_LINE")
    return reasons

_CONTROL_KEYS = ("_begin", "_end", "_malformed")
class _DupKey(Exception): pass
def _loads_strict(text):
    def hook(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj: raise _DupKey(k)
            obj[k] = v
        return obj
    return json.loads(text, object_pairs_hook=hook)
def parse_proc_output(out):
    """严格状态机: begin -> 记录* -> end(count) -> EOF。外部控制键/坏标记只生成
    固定原因码INVALID_PROCESS_ENVELOPE, 原值永不进入输出。完整记录独立保留。"""
    text = out or ""
    if not text.strip(): return [], ["PROCESS_QUERY_EMPTY_UNPROVEN"]
    stripped = text.strip()
    if stripped.startswith("["):
        try: data = _loads_strict(stripped)
        except _DupKey:
            return [], ["INVALID_PROCESS_ENVELOPE"]
        except Exception:
            records, rest = _recover_array_prefix(stripped)
            return records, ["PROCESS_QUERY_TRUNCATED"]
        if not isinstance(data, list) or not data:
            return [], ["PROCESS_QUERY_EMPTY_UNPROVEN"]
        return [_envelope(r) for r in data], (["INVALID_PROCESS_ENVELOPE"] if any(_is_envelope_bad(r) for r in data) else [])
    records, reasons, state, declared = [], [], "before_begin", None
    for raw in text.splitlines():
        line = raw.strip()
        if not line: continue
        try: obj = _loads_strict(line)
        except _DupKey:
            records.append({"_malformed": "INVALID_PROCESS_ENVELOPE"}); reasons.append("INVALID_PROCESS_ENVELOPE")
            if state == "after_end": reasons.append("INVALID_PROCESS_ENVELOPE")
            continue
        except Exception:
            records.append({"_malformed": "RECORD_JSON_INVALID"}); reasons.append("RECORD_JSON_INVALID")
            if state == "after_end": reasons.append("INVALID_PROCESS_ENVELOPE")
            continue
        if isinstance(obj, dict) and set(obj) == {"_begin"} and obj["_begin"] is True:
            if state != "before_begin": reasons.append("INVALID_PROCESS_ENVELOPE")
            else: state = "in_records"
            continue
        if isinstance(obj, dict) and set(obj) == {"_end", "count"} and obj["_end"] is True:
            if state != "in_records": reasons.append("INVALID_PROCESS_ENVELOPE")
            state = "after_end"; declared = obj["count"]
            if type(declared) is not int or declared < 0: reasons.append("INVALID_PROCESS_ENVELOPE")
            continue
        if state != "in_records": reasons.append("INVALID_PROCESS_ENVELOPE")
        if _is_envelope_bad(obj): reasons.append("INVALID_PROCESS_ENVELOPE")
        records.append(_envelope(obj))
    if state == "before_begin": reasons.append("PROCESS_QUERY_NO_BEGIN")
    if state != "after_end": reasons.append("PROCESS_QUERY_NO_END")
    if type(declared) is int and declared != len(records): reasons.append("PROCESS_QUERY_COUNT_MISMATCH")
    if not records: reasons.append("PROCESS_QUERY_EMPTY_UNPROVEN")
    return records, sorted(set(reasons))
def _is_envelope_bad(obj):
    # 记录键必须恰好六字段: 混入count/_begin等控制键或缺字段整条不作证据
    return not isinstance(obj, dict) or set(obj) != set(PROC_FIELDS)
def _envelope(obj):
    return {"_malformed": "INVALID_PROCESS_ENVELOPE"} if _is_envelope_bad(obj) else obj

def _recover_array_prefix(text):
    records, i = [], 1
    dec = json.JSONDecoder(object_pairs_hook=lambda pairs: (_ for _ in ()).throw(_DupKey()) if len({k for k, _ in pairs}) != len(pairs) else dict(pairs))
    while i < len(text):
        while i < len(text) and text[i] in " \t\r\n,": i += 1
        if i >= len(text) or text[i] == "]": break
        try: obj, j = dec.raw_decode(text, i)
        except Exception: break
        records.append(_envelope(obj)); i = j
    return records, None

def collect_procs():
    """PowerShell逐条JSON行输出。返回(rc, stderr_present, records, reasons, query_pid)。
    超时也保留已取得的可解析输出。"""
    ps = ("$procs = @(Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^(python|pythonw|py|powershell)(\\.exe)?$' }); "
          "[Console]::Out.WriteLine('{\"_begin\":true}'); "
          "foreach ($p in $procs) { $o = [ordered]@{ProcessId=$p.ProcessId;ParentProcessId=$p.ParentProcessId;Name=$p.Name;"
          "CreationDate=$p.CreationDate.ToString('o');ExecutablePath=$p.ExecutablePath;CommandLine=$p.CommandLine}; "
          "[Console]::Out.WriteLine(($o | ConvertTo-Json -Compress)) }; "
          "[Console]::Out.WriteLine(('{\"_end\":true,\"count\":' + $procs.Count + '}'))")
    try:
        p = subprocess.Popen(["powershell", "-NoProfile", "-Command", ps],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except Exception:
        return -1, True, [], ["PROCESS_QUERY_START_FAILED"], None
    try:
        out, err = p.communicate(timeout=60)
    except Exception:
        p.kill()
        try: out, err = p.communicate(timeout=10)
        except Exception: out, err = "", "timeout"
        records, reasons = parse_proc_output(out)
        return -1, True, records, reasons + ["PROCESS_QUERY_TIMEOUT"], p.pid
    records, reasons = parse_proc_output(out)
    return p.returncode, bool(err and err.strip()), records, reasons, p.pid

def _is_query_self(rec, query_pid, parent_pid):
    return (rec.get("ProcessId") == query_pid and rec.get("ParentProcessId") == parent_pid
            and str(rec.get("Name", "")).lower() in ("powershell.exe", "powershell"))

def proc_evidence(rc, stderr_present, records, reasons, self_count=0, other_instances=None):
    """证据完整性: 空/只查自己(含重复自身)/坏字段/带错误都不完整。
    按去重后非自身实例集合判断, 不做原始行数减法。"""
    rs = list(reasons)
    if rc != 0: rs.append("PROCESS_QUERY_RC_NONZERO")
    if stderr_present: rs.append("PROCESS_QUERY_STDERR")
    if other_instances is None: other_instances = max(0, len(records) - self_count)
    if other_instances <= 0: rs.append("PROCESS_QUERY_EMPTY_UNPROVEN")
    rs = sorted(set(r for r in rs if isinstance(r, str) and re.fullmatch(r"[A-Z0-9_]+", r)))
    if rs: return False, "进程查询不完整（" + ",".join(rs) + "），已返回完整记录保留、完整性未知"
    return True, f"进程查询完整，共{other_instances}个python/powershell进程（查询自身按启动记录排除）"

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
                if (j - i) % 2 == 0: i = j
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

_NOARG_OPTS = set("bBdEiqsSuvOPx")
_VALUE_OPTS = set("WX")
def parse_entry(cmdline):
    """返回 (kind, entry, exe): kind=script|dynamic|unknown|none。
    选项完整匹配; --check-hash-based-pycs只认空格带值形式(本机Python3.12.10实测
    =never不支持), =形式与近似选项名一律unknown。"""
    toks = win_tokens(cmdline or "")
    if not toks: return "unknown", None, None
    exe = toks[0].replace("/", "\\").rsplit("\\", 1)[-1].lower()
    if exe not in ("python.exe", "pythonw.exe", "py.exe", "python", "pythonw", "py"):
        return "unknown", None, exe
    i = 1
    if exe in ("py.exe", "py"):
        while i < len(toks) and re.fullmatch(r"-\d+(\.\d+)?(-(32|64))?|-(32|64)", toks[i]): i += 1
    while i < len(toks):
        t = toks[i]
        if t == "--":
            return ("script", toks[i + 1], exe) if i + 1 < len(toks) else ("unknown", None, exe)
        if t in ("-c", "-m", "-"): return "dynamic", None, exe
        if t == "--check-hash-based-pycs":
            if i + 1 >= len(toks) or toks[i + 1] not in ("always", "default", "never"):
                return "unknown", None, exe
            i += 2; continue
        if t in ("--help", "--version", "-h", "-V"): return "none", None, exe
        if t.startswith("--"): return "unknown", None, exe
        if t.startswith("-") and len(t) > 1:
            cluster, j, consumed_next = t[1:], 0, False
            while j < len(cluster):
                c = cluster[j]
                if c in _NOARG_OPTS: j += 1; continue
                if c in _VALUE_OPTS:
                    if j + 1 >= len(cluster): consumed_next = True
                    j = len(cluster); break
                return "unknown", None, exe
            i += 2 if consumed_next else 1
            if consumed_next and i > len(toks): return "unknown", None, exe
            continue
        return "script", t, exe
    return "dynamic", None, exe

def _components(path_text):
    """绝对路径规范化组件; Windows末尾点按文件身份归一; 相对/UNC/短名返回None。"""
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
        parts.append(comp.rstrip(".").lower())
    return [m.group(1).lower() + ":"] + parts

def _is_python(rec):
    return str(rec.get("Name", "")).lower() in ("python.exe", "pythonw.exe", "py.exe", "python", "pythonw", "py")
def _name_cat(rec):
    n = str(rec.get("Name", "")).lower()
    if n.startswith("powershell"): return "powershell"
    if n in ("py.exe", "py"): return "py"
    if n.startswith("python"): return "python"
    return "other"

ROLE_BY_BASE = {"runner.py": "runner", "launch_runner.py": "launcher", "watchdog.py": "watchdog",
                "bridge.py": "bridge", "board_server.py": "board", "board_preprocess.py": "board"}
def classify_proc(rec, device_dirs):
    """逐进程分类: role=runner|py_launcher|launcher|watchdog|bridge|board|relevant|other|candidate_unknown。
    runner/launcher只认登记目录下精确入口文件; 子目录同名/相对/UNC入口候选不明。
    entry_role为受控枚举, 不输出任意文件名; entry_comps仅内部链条比对。"""
    if not _is_python(rec):
        return {"role": "other", "device": None, "entry_role": "other", "entry_comps": None}
    cmdline = rec.get("CommandLine") if isinstance(rec.get("CommandLine"), str) else ""
    kind, entry, exe = parse_entry(cmdline)
    if kind in ("dynamic", "unknown"):
        return {"role": "candidate_unknown", "device": None, "entry_role": "unknown", "entry_comps": None}
    if kind == "none":
        return {"role": "other", "device": None, "entry_role": "other", "entry_comps": None}
    raw_base = entry.replace("/", "\\").rsplit("\\", 1)[-1]
    stripped_base = raw_base.rstrip(". ").lower()
    if raw_base.lower() not in ROLE_BY_BASE and not (raw_base.endswith(".") and raw_base[:-1].lower() in ROLE_BY_BASE):
        if stripped_base in ROLE_BY_BASE or "runner" in stripped_base:
            return {"role": "candidate_unknown", "device": None, "entry_role": "unknown", "entry_comps": None}
    base = raw_base.rstrip(".").lower()
    comps = _components(entry)
    device, exact = None, False
    if comps:
        for dev, ddir in device_dirs:
            dcomps = _components(ddir)
            if dcomps and comps[:len(dcomps)] == dcomps:
                device = dev
                exact = comps == dcomps + [base]
                break
    entry_role = ROLE_BY_BASE.get(base, "other")
    out = {"role": "other", "device": device, "entry_role": entry_role, "entry_comps": comps}
    if base in ("runner.py", "launch_runner.py"):
        if not (device and exact):
            out.update({"role": "candidate_unknown", "device": None, "entry_role": entry_role})
            return out
        if base == "launch_runner.py":
            # launcher目标: 入口后第一个参数须为同台精确runner路径, 供链条比对
            toks = win_tokens(cmdline)
            target = None
            for i, t in enumerate(toks):
                if _components(t) == comps and i + 1 < len(toks):
                    target = _components(toks[i + 1]); break
            out.update({"role": "launcher", "target_comps": target})
            return out
        out["role"] = "py_launcher" if exe in ("py.exe", "py") else "runner"
        return out
    if entry_role != "other":
        out["role"] = entry_role; return out
    if device: out.update({"role": "relevant", "entry_role": "other"}); return out
    out.update({"device": None, "entry_role": "other"}); return out

_REASON_WHITELIST = {"RECORD_NOT_OBJECT","RECORD_JSON_INVALID","INVALID_PROCESS_ENVELOPE",
  "INVALID_PID","INVALID_PARENT_PID","INVALID_NAME","INVALID_CREATION_TIME","INVALID_EXECUTABLE_PATH",
  "NAME_EXE_MISMATCH","INVALID_COMMAND_LINE","PROCESS_IDENTITY_CONFLICT","PY_LAUNCHER_CHILD_UNPROVEN",
  "VENV_CHAIN_UNPROVEN","LAUNCHER_CHILD_UNPROVEN"}
def _safe_reason(r):
    return r if isinstance(r, str) and r in _REASON_WHITELIST else "INVALID_PROCESS_ENVELOPE"
def _venv_candidate(rec):
    """路径子串只作候选线索, 不证明venv转发。"""
    exe = str(rec.get("ExecutablePath","")).replace("/","\\").lower()
    return "venv" in exe or "\\scripts\\python" in exe
def _venv_trusted(rec):
    """可信venv外层: ...\\(venv|.venv)\\Scripts\\python(w).exe 精确结构。"""
    comps = _components(rec.get("ExecutablePath") or "")
    return bool(comps and len(comps) >= 4 and comps[-1] in ("python.exe", "pythonw.exe")
                and comps[-2] == "scripts" and comps[-3] in ("venv", ".venv"))
def analyze_procs(records, device_dirs, query_pid=None, parent_pid=None):
    """发现项代数单调: 逐条校验(不hash未校验值) -> 同身份共同可证事实合并
    (合法+坏保留事实+未知; 合法互相矛盾该实例未知冲突) -> 启动链图可信边才合并。
    坏记录/排列/重复不降级已证异常。每条记录一条安全摘要。
    返回(counts, unknown, summaries, extra_reasons, self_count, other_instances)。"""
    counts = {dev: 0 for dev, _ in device_dirs}
    unknown = 0; summaries = [None]*len(records); extra_reasons = []; self_count = 0
    other_instances = 0
    entries = []
    for idx, rec in enumerate(records):
        summ = {"index": idx, "pid": None, "parent_pid": None, "name_cat": "other",
                "creation": "INVALID_CREATION_TIME", "role": "candidate_unknown",
                "device": None, "entry_role": "unknown", "reasons": []}
        summaries[idx] = summ
        if not isinstance(rec, dict) or "_malformed" in rec:
            summ["reasons"] = [_safe_reason(rec.get("_malformed")) if isinstance(rec, dict) else "RECORD_NOT_OBJECT"]
            extra_reasons += summ["reasons"]; other_instances += 1; continue
        reasons = validate_record(rec)
        pid, ppid = rec.get("ProcessId"), rec.get("ParentProcessId")
        summ.update({"pid": pid if type(pid) is int and 1 <= pid <= 0xFFFFFFFF else None,
                     "parent_pid": ppid if type(ppid) is int and 0 <= ppid <= 0xFFFFFFFF else None,
                     "name_cat": _name_cat(rec), "creation": safe_creation(rec.get("CreationDate"))})
        entries.append((idx, rec, reasons))
    groups = {}
    for idx, rec, reasons in entries:
        instant = _creation_instant(rec.get("CreationDate"))
        pid = rec.get("ProcessId")
        key = (pid, instant) if instant is not None and type(pid) is int and 1 <= pid <= 0xFFFFFFFF else ("row", idx)
        groups.setdefault(key, []).append((idx, rec, reasons))
    classified = []  # (idx, rec, classification) 每实例至多一条
    for key in sorted(groups, key=lambda k: min(i for i, _, _ in groups[k])):
        group = sorted(groups[key], key=lambda t: t[0])
        valid = [(i, r) for i, r, rs in group if not rs]
        bad = [(i, r, rs) for i, r, rs in group if rs]
        # 合法记录的共同可证事实: 分类集合(只用已校验字段推导, 不hash原值)
        facts = {}
        for i, r in valid:
            if query_pid is not None and _is_query_self(r, query_pid, parent_pid):
                facts.setdefault(("query_self", None, "other"), []).append((i, r))
            else:
                c = classify_proc(r, device_dirs)
                facts.setdefault((c["role"], c["device"], c["entry_role"]), []).append((i, r))
        if len(facts) > 1:
            # 合法证据互相矛盾: 该实例未知冲突, 不选第一条; 独立异常不受影响
            for i, r, rs in group:
                summaries[i]["reasons"] = sorted(set(rs + ["PROCESS_IDENTITY_CONFLICT"]))
                extra_reasons += summaries[i]["reasons"]
            unknown += 1; other_instances += 1
            continue
        if not facts:
            for i, r, rs in group:
                summaries[i]["reasons"] = rs; extra_reasons += rs
            other_instances += 1
            continue
        (role, device, entry_role), members = next(iter(facts.items()))
        idx0, rec0 = members[0]
        for i, r in members[1:]:
            summaries[i].update({"role": "duplicate", "entry_role": "other", "duplicate_of": idx0})
        for i, r, rs in bad:
            # 坏记录只新增未知, 不抹掉合法事实
            summaries[i].update({"role": "duplicate", "entry_role": "other", "duplicate_of": idx0,
                                 "reasons": rs})
            extra_reasons += rs
        if role == "query_self":
            summaries[idx0].update({"role": "query_self", "entry_role": "other"})
            self_count += 1
            continue
        other_instances += 1
        c = classify_proc(rec0, device_dirs)
        summaries[idx0].update({"role": c["role"], "device": c["device"], "entry_role": c["entry_role"]})
        classified.append((idx0, rec0, c))
    # 启动链图: 父身份唯一且入口/设备/时间全对上才建可信边
    by_pid = {}
    for idx, rec, c in classified: by_pid.setdefault(rec["ProcessId"], []).append((idx, rec, c))
    children = {}
    for idx, rec, c in classified:
        if c["role"] == "runner":
            children.setdefault(rec["ParentProcessId"], []).append((idx, rec, c))
    merged_parents = set()   # 不计数的启动器父进程
    chain_unknown_parents = set()
    for idx, rec, c in classified:
        kids = [(i2, r2, c2) for i2, r2, c2 in children.get(rec["ProcessId"], [])
                if c2["device"] == c["device"] and c2["entry_comps"] == c["entry_comps"]
                and _creation_instant(r2["CreationDate"]) >= _creation_instant(rec["CreationDate"])]
        if c["role"] == "runner" and kids and len(by_pid.get(rec["ProcessId"], [])) != 1:
            chain_unknown_parents.add(idx)  # 父PID多实例歧义: 不建边, 计数下界+未知
        elif c["role"] == "runner" and kids:
            if _venv_trusted(rec) and len(kids) == 1 and not _venv_candidate(kids[0][1]):
                merged_parents.add(idx); summaries[idx]["role"] = "venv_launcher"
            elif _venv_candidate(rec):
                # 子串仅候选/多孩子: 孩子各自已证执行计数, 父可能另算一份 -> 未知
                merged_parents.add(idx); summaries[idx]["role"] = "venv_launcher"
                chain_unknown_parents.add(idx)
            # 非venv父子runner: 两份都已证执行, 不合并
        elif c["role"] == "runner" and _venv_candidate(rec) and not children.get(rec["ProcessId"]):
            # 只看到venv外层: 可能转发子进程未查到, 不直接计一份
            merged_parents.add(idx); summaries[idx]["role"] = "venv_launcher"
            chain_unknown_parents.add(idx)
    for idx in sorted(chain_unknown_parents):
        unknown += 1; summaries[idx]["reasons"] += ["VENV_CHAIN_UNPROVEN"]
        extra_reasons.append("VENV_CHAIN_UNPROVEN")
    for idx, rec, c in classified:
        if c["role"] == "runner" and idx not in merged_parents:
            counts[c["device"]] += 1
        elif c["role"] == "candidate_unknown":
            unknown += 1
    def _child_proven(rec, c):
        # 子runner: 父号对应唯一父实例、设备与入口全对上、创建时间不早于父
        if len(by_pid.get(rec["ProcessId"], [])) != 1: return False
        want = c.get("target_comps") if c["role"] == "launcher" else c["entry_comps"]
        if not want: return False
        for idx2, rec2, c2 in classified:
            if (c2["role"] == "runner" and rec2["ParentProcessId"] == rec["ProcessId"]
                    and c2["device"] == c["device"] and c2["entry_comps"] == want
                    and _creation_instant(rec2["CreationDate"]) >= _creation_instant(rec["CreationDate"])):
                return True
        return False
    for idx, rec, c in classified:
        if c["role"] == "py_launcher" and not _child_proven(rec, c):
            unknown += 1; summaries[idx]["reasons"] += ["PY_LAUNCHER_CHILD_UNPROVEN"]
            extra_reasons.append("PY_LAUNCHER_CHILD_UNPROVEN")
        if c["role"] == "launcher" and not _child_proven(rec, c):
            unknown += 1; summaries[idx]["reasons"] += ["LAUNCHER_CHILD_UNPROVEN"]
            extra_reasons.append("LAUNCHER_CHILD_UNPROVEN")
    return counts, unknown, summaries, sorted(set(extra_reasons)), self_count, other_instances

def exit_code(summary):
    if summary.get("异常"): return 2
    if summary.get("未知"): return 3
    return 0
def overall(summary):
    if summary.get("异常"): return "异常"
    if summary.get("未知"): return "未知"
    if summary.get("计划内"): return "计划内"
    return "正常"

def render_md(result):
    s = result["summary"]
    md = [f"# 对账结果 {result['generated_at']}", "",
          f"正常{s['正常']} 异常{s['异常']} 未知{s['未知']} 计划内{s['计划内']} 总体{result['overall']}", ""]
    for cat in ["异常", "未知", "计划内", "正常"]:
        md.append(f"## {cat}")
        for i in result["items"]:
            if i["category"] == cat: md.append(f"- {i['item']}：{i['detail']}")
        md.append("")
    return "\n".join(md)

_GIT_STATUS_CHARS = set(" MADRCU?!")
def parse_git_status(out, rc, stderr_present):
    """porcelain v1 -z: 返回(已知脏数或None, 完整bool)。完整记录保留, 残片不猜;
    状态码严格校验; 重命名/复制须两条路径齐全才算已确认改动。"""
    if not isinstance(out, str): return None, False
    if out == "":
        return (0, True) if rc == 0 and not stderr_present else (None, False)
    complete = out.endswith("\0") and rc == 0 and not stderr_present
    records = out.split("\0")[:-1]
    dirty, i = 0, 0
    while i < len(records):
        r = records[i]
        if len(r) < 4 or r[2] != " " or r[:2] == "  " or r[0] not in _GIT_STATUS_CHARS \
           or r[1] not in _GIT_STATUS_CHARS or not r[3:]:
            complete = False; i += 1; continue
        if r[0] in "RC" or r[1] in "RC":
            if i + 1 >= len(records) or not records[i + 1]:
                complete = False; i += 1; continue
            dirty += 1; i += 2; continue
        dirty += 1; i += 1
    if rc != 0 or stderr_present: complete = False
    return (dirty if dirty or complete else None), complete

def _write_atomic(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f: f.write(text)
    os.replace(tmp, path)

def main(argv=None, deps=None):
    deps = deps or {}
    ap = argparse.ArgumentParser(); ap.add_argument("--out", default="reconcile-result.json")
    args = ap.parse_args(argv); now = deps.get("now") or datetime.now(CST); items = []
    git_dirs = deps.get("git_dirs", GIT_DIRS); devices = deps.get("devices", DEVICES)
    run_fn = deps.get("run", run); collect_fn = deps.get("collect_procs", collect_procs)
    def add(cat, name, detail): items.append({"category": cat, "item": name, "detail": detail})
    for name, path, branch in git_dirs:
        if not os.path.isdir(path): add("未知", name, "目录不存在"); continue
        # 三条命令逐条独立容错: 一条抛错/带错不丢其他已证发现
        try:
            rc, head_out, head_err = run_fn(["git", "-C", path, "rev-parse", "HEAD"])
            head = _proto_line(head_out) if isinstance(head_out, str) else ""
        except Exception:
            rc, head, head_err = -1, "", True
        try:
            rc2, status_out, status_err = run_fn(["git", "-C", path, "status", "--porcelain=v1", "-z"])
            dirty, status_complete = parse_git_status(status_out, rc2, status_err)
        except Exception:
            rc2, dirty, status_complete = -1, None, False
        try:
            rc3, remote_out, remote_err = run_fn(["git", "-C", path, "ls-remote", "origin", f"refs/heads/{branch}"])
            remote_line = _proto_line(remote_out) if isinstance(remote_out, str) else ""
            parts = remote_line.split("\t")
            remote_sha = parts[0] if rc3 == 0 and len(parts) == 2 and parts[1] == f"refs/heads/{branch}" else None
        except Exception:
            remote_sha, remote_err = None, True
        for cat, detail in classify_git(rc, head, rc2, dirty, remote_sha, status_complete,
                                        head_stderr=head_err, remote_stderr=remote_err):
            add(cat, name, detail + f" 分支={branch}")
    for fn in CORE_FILES:
        try:
            hh, xh = sha(os.path.join(devices[0][1], fn)), sha(os.path.join(devices[1][1], fn))
            add("正常" if hh == xh else "异常", f"双台核心文件 {fn}", f"华为{hh[:12]} 小米{xh[:12]}" + (" 一致" if hh == xh else " 不一致"))
        except Exception: add("未知", f"双台核心文件 {fn}", "读不到")
    stop_kind = {}
    for dev, rdir, stop_path, status_path in devices:
        try:
            content = open(stop_path, encoding="utf-8", errors="replace").read().strip()
            try: kind = json.loads(content).get("kind", "unknown")
            except Exception: kind = "unknown"
        except FileNotFoundError: kind = None
        except Exception: kind = "unknown"
        stop_kind[dev] = kind if kind in ("user", "maintenance", "unknown") or kind is None else "unknown"
        k = stop_kind[dev]
        add("计划内" if k == "user" else ("未知" if k in (None, "unknown") else "异常"),
            f"{dev}停令", f"kind={safe_kind(k)}")
    try:
        rc, stderr_present, records, reasons, query_pid = collect_fn()
    except Exception:
        rc, stderr_present, records, reasons, query_pid = -1, True, [], ["PROCESS_QUERY_START_FAILED"], None
    device_dirs = [(d[0], d[1]) for d in devices]
    try:
        runner_counts, unknown_runners, summaries, extra_reasons, self_count, other_instances = \
            analyze_procs(records, device_dirs, query_pid, os.getpid())
    except Exception:
        runner_counts = {d[0]: 0 for d in devices}; unknown_runners = 1
        summaries, extra_reasons, self_count, other_instances = [], ["INVALID_PROCESS_ENVELOPE"], 0, 0
    incomplete = sorted(set([r for r in (reasons + extra_reasons) if isinstance(r, str) and re.fullmatch(r"[A-Z0-9_]+", r)]
                            + (["PROCESS_QUERY_RC_NONZERO"] if rc != 0 else [])
                            + (["PROCESS_QUERY_STDERR"] if stderr_present else [])))
    evidence_complete, evidence_detail = proc_evidence(rc, stderr_present, records, incomplete, self_count, other_instances)
    if not evidence_complete and not incomplete: incomplete = ["PROCESS_QUERY_EMPTY_UNPROVEN"]
    add("正常" if evidence_complete else "未知", "在跑进程", evidence_detail)
    for dev, rdir, stop_path, status_path in devices:
        try:
            for cat, detail in classify_executor(stop_kind[dev], runner_counts[dev], unknown_runners, evidence_complete):
                add(cat, f"{dev}执行器进程", detail)
        except Exception: add("未知", f"{dev}执行器进程", "CHECK_FAILED")
    for dev, rdir, stop_path, status_path in devices:
        try:
            d = json.load(open(status_path, encoding="utf-8", errors="replace"))
            if not isinstance(d, dict): raise ValueError
            ts_raw = d.get("ts"); age = parse_ts_age(ts_raw, now)
            try: disk_ver = sha(os.path.join(rdir, "runner.py"), 8)
            except Exception: disk_ver = None
            for cat, detail in classify_status(stop_kind[dev], age, d.get("code_ver"), disk_ver,
                                               runner_counts[dev], unknown_runners, evidence_complete):
                add(cat, f"{dev}状态", f"ts={safe_ts(ts_raw)} " + detail)
        except Exception: add("未知", f"{dev}状态", "读不到")
    summary = {c: sum(1 for i in items if i["category"] == c) for c in ["正常", "异常", "未知", "计划内"]}
    result = {"generated_at": now.isoformat(timespec="microseconds"), "summary": summary,
              "overall": overall(summary), "items": items,
              "process_evidence": {"query_rc": rc if type(rc) is int else -1, "query_stderr_present": bool(stderr_present),
                                   "incomplete_reasons": incomplete,
                                   "records_total": len(records), "summaries_total": len(summaries),
                                   "process_summaries": summaries},
              "note": "只读对账，只发现不自动修；未知不等于正常；安全输出不含原始命令行/未经校验原值；整套加载版本未证明；结论边界: 约定启动方式/采集范围/测试环境内"}
    write_failed = False
    for path, text in [(args.out, json.dumps(result, ensure_ascii=False, indent=2)),
                       (os.path.splitext(args.out)[0] + ".md", render_md(result))]:
        try: _write_atomic(path, text)
        except Exception: write_failed = True
    print(json.dumps(summary, ensure_ascii=False))
    if write_failed:
        print("RECONCILE_WRITE_FAILED", file=sys.stderr); return 3
    return exit_code(summary)
if __name__ == "__main__":
    try: sys.exit(main())
    except Exception:
        print("RECONCILE_INTERNAL_ERROR", file=sys.stderr); sys.exit(3)
