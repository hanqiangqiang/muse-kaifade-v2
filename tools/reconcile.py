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
        env = dict(os.environ, GIT_OPTIONAL_LOCKS="0") if cmd and cmd[0] == "git" else None
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=not ("status" in cmd and "--porcelain=v1" in cmd), timeout=timeout, env=env)
        return r.returncode, r.stdout if r.stdout is not None else "", bool(r.stderr and r.stderr.strip())
    except subprocess.TimeoutExpired as e:
        out = e.output or ""
        if isinstance(out, bytes) and not ("status" in cmd and "--porcelain=v1" in cmd): out = out.decode("utf-8", "replace")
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
    head_ok = isinstance(head, str) and bool(SHA_RE.fullmatch(head))
    if not head_ok or head_rc != 0 or head_stderr: out.append(("未知", "HEAD查询失败/带错误流或提交号格式不合法"))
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
    if not evidence_complete or unknown_runners > 0:
        reasons = []
        if not evidence_complete:
            reasons.append("进程查询不完整（带错误/字段缺失/命令行不可读/空结果未证明）")
        if unknown_runners > 0:
            reasons.append(f"有{unknown_runners}个候选执行器归属/入口不明")
        out.append(("未知", "；".join(reasons) + "，不能判没跑"))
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
    """UTC 100ns ticks, with integer arithmetic even across datetime boundaries."""
    if not _valid_creation(v): return None
    try:
        dt = datetime.fromisoformat(v[:19])
        suffix = v[19:]
        fraction = ""
        if suffix.startswith("."):
            fraction, suffix = re.match(r"\.(\d{1,7})(.*)", suffix).groups()
        fraction_ticks = int(fraction.ljust(7, "0")) if fraction else 0
        offset_minutes = 0 if suffix == "Z" else (1 if suffix[0] == "+" else -1) * (int(suffix[1:3]) * 60 + int(suffix[4:6]))
        seconds = (dt.toordinal() - 1) * 86400 + dt.hour * 3600 + dt.minute * 60 + dt.second
        return (seconds - offset_minutes * 60) * 10_000_000 + fraction_ticks
    except (ValueError, AttributeError, IndexError):
        return None
def safe_creation(v):
    return v if _valid_creation(v) else "INVALID_CREATION_TIME"

def validate_record(rec):
    """Report independent field failures using only fixed reason codes."""
    if not isinstance(rec, dict): return ["RECORD_NOT_OBJECT"]
    reasons = []
    for field, low, reason in (("ProcessId", 1, "INVALID_PID"),
                                ("ParentProcessId", 0, "INVALID_PARENT_PID")):
        value = rec.get(field)
        if type(value) is not int or not low <= value <= 0xFFFFFFFF:
            reasons.append(reason)
    def nonblank(value):
        return isinstance(value, str) and bool(value.strip()) and value == value.strip()
    name = rec.get("Name")
    exe = rec.get("ExecutablePath")
    if not nonblank(name): reasons.append("INVALID_NAME")
    if _creation_instant(rec.get("CreationDate")) is None: reasons.append("INVALID_CREATION_TIME")
    if not nonblank(exe): reasons.append("INVALID_EXECUTABLE_PATH")
    if nonblank(name) and nonblank(exe):
        base = exe.replace("/", "\\").rsplit("\\", 1)[-1].lower()
        expected = name.lower()
        if not expected.endswith(".exe"):
            expected += ".exe"
        if base != expected:
            reasons.append("NAME_EXE_MISMATCH")
    command = rec.get("CommandLine")
    if not isinstance(command, str) or not command.strip(): reasons.append("INVALID_COMMAND_LINE")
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
        records, reasons = _recover_array_prefix(stripped)
        if not records and not reasons:
            reasons.append("PROCESS_QUERY_EMPTY_UNPROVEN")
        return records, sorted(set(reasons))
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

class _JSONObject(dict):
    def __init__(self, pairs):
        super().__init__(pairs)
        self.duplicate = len({k for k, _ in pairs}) != len(pairs)

def _has_duplicate(value):
    """Iterative duplicate-key walk; deep but bounded JSON must not recurse in Python."""
    pending = [value]
    while pending:
        current = pending.pop()
        if isinstance(current, _JSONObject):
            if current.duplicate: return True
            pending.extend(current.values())
        elif isinstance(current, list):
            pending.extend(current)
    return False

def _recover_array_prefix(text):
    """Recover complete array elements independently; do not infer partial elements."""
    records, reasons, i, need_value = [], [], 1, True
    dec = json.JSONDecoder(object_pairs_hook=_JSONObject)
    while True:
        while i < len(text) and text[i] in " \t\r\n": i += 1
        if i >= len(text):
            reasons.append("PROCESS_QUERY_TRUNCATED"); break
        if text[i] == "]":
            if need_value and records: reasons.append("INVALID_PROCESS_ENVELOPE")
            i += 1
            if text[i:].strip(): reasons.append("INVALID_PROCESS_ENVELOPE")
            break
        if not need_value:
            if text[i] != ",":
                reasons.append("INVALID_PROCESS_ENVELOPE"); break
            i += 1; need_value = True; continue
        try: obj, j = dec.raw_decode(text, i)
        except (ValueError, RecursionError):
            reasons.append("PROCESS_QUERY_TRUNCATED"); break
        if _has_duplicate(obj) or _is_envelope_bad(obj):
            records.append({"_malformed": "INVALID_PROCESS_ENVELOPE"})
            reasons.append("INVALID_PROCESS_ENVELOPE")
        else:
            records.append(obj)
        i = j; need_value = False
    return records, reasons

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
    except subprocess.TimeoutExpired as exc:
        # communicate() may raise with the already-read prefix in .output. A
        # second communicate() normally returns the complete stream, but some
        # cleanup races/mocks return it empty. Prefer the second complete result
        # when present; otherwise retain the TimeoutExpired prefix. A timeout is
        # always incomplete, regardless of how many rows were already collected.
        try: p.kill()
        except Exception: pass
        try:
            final_out, final_err = p.communicate(timeout=10)
        except Exception as cleanup_exc:
            final_out = getattr(cleanup_exc, "output", None)
            final_err = getattr(cleanup_exc, "stderr", None)
        out = final_out if final_out else (exc.output or "")
        err = final_err if final_err else (exc.stderr or "")
        if isinstance(out, bytes): out = out.decode("utf-8", "replace")
        if isinstance(err, bytes): err = err.decode("utf-8", "replace")
        records, reasons = parse_proc_output(out)
        return -1, True, records, sorted(set(reasons + ["PROCESS_QUERY_TIMEOUT"])), p.pid
    except Exception:
        try: p.kill()
        except Exception: pass
        try: out, err = p.communicate(timeout=10)
        except Exception: out, err = "", "timeout"
        if isinstance(out, bytes): out = out.decode("utf-8", "replace")
        records, reasons = parse_proc_output(out)
        return -1, True, records, sorted(set(reasons + ["PROCESS_QUERY_FAILED"])), p.pid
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
        normalized = comp.rstrip(".")
        if ("~" in comp or comp.endswith(" ") or comp.endswith("..") or
                not normalized or normalized.endswith(" ")):
            return None
        parts.append(normalized.lower())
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
    name = str(rec.get("Name", "")).lower()
    executable = rec.get("ExecutablePath")
    if not isinstance(executable, str) or not executable.strip():
        return {"role": "candidate_unknown", "device": None, "entry_role": "unknown", "entry_comps": None}
    executable_base = executable.replace("/", "\\").rsplit("\\", 1)[-1].lower()
    expected_executable = name if name.endswith(".exe") else name + ".exe"
    if executable_base != expected_executable:
        return {"role": "candidate_unknown", "device": None, "entry_role": "unknown", "entry_comps": None}
    cmdline = rec.get("CommandLine") if isinstance(rec.get("CommandLine"), str) else ""
    kind, entry, exe = parse_entry(cmdline)
    observed_name = str(rec.get("Name", "")).lower().removesuffix(".exe")
    command_name = (exe or "").removesuffix(".exe")
    if command_name and observed_name != command_name:
        return {"role": "candidate_unknown", "device": None, "entry_role": "unknown", "entry_comps": None}
    if kind in ("dynamic", "unknown"):
        return {"role": "candidate_unknown", "device": None, "entry_role": "unknown", "entry_comps": None}
    if kind == "none":
        return {"role": "other", "device": None, "entry_role": "other", "entry_comps": None}
    comps = _components(entry)
    raw_base = entry.replace("/", "\\").rsplit("\\", 1)[-1]
    # For absolute paths use the normalized final component. This resolves
    # Windows dot segments such as runner.py\. and runner.py\sub\.. while
    # _components still rejects relative, UNC, short-name and trailing-space
    # paths whose file identity cannot be established.
    base = comps[-1] if comps else raw_base.rstrip(".").lower()
    stripped_base = raw_base.rstrip(". ").lower()
    if not comps and raw_base.lower() not in ROLE_BY_BASE and not (
            raw_base.endswith(".") and raw_base[:-1].lower() in ROLE_BY_BASE):
        if stripped_base in ROLE_BY_BASE or "runner" in stripped_base:
            return {"role": "candidate_unknown", "device": None, "entry_role": "unknown", "entry_comps": None}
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
                    target_arg = toks[i + 1]
                    # A terminal separator turns a file target into a
                    # directory-style path; do not normalize it into runner.py.
                    if not target_arg.endswith(("\\", "/")):
                        target = _components(target_arg)
                    break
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
class ProcessInstance:
    """Field evidence is merged as sets, never by choosing a representative row."""
    def __init__(self, key):
        self.key = key
        self.pid = None
        self.creation_ticks = None
        self.indices = []
        self.field = {k: set() for k in ("parent", "name", "exe", "role", "device", "entry", "target")}
        self.errors = set()

    def one(self, name):
        vals = self.field[name]
        return next(iter(vals)) if len(vals) == 1 else None

class ProcessGraph:
    def __init__(self, instances):
        self.instances = instances
        self.by_pid = {}
        self.children = {}
        self.edges = {}
        for inst in instances:
            if inst.pid is not None:
                self.by_pid.setdefault(inst.pid, []).append(inst)
            for parent in inst.field["parent"]:
                self.children.setdefault(parent, []).append(inst)
        for child in instances:
            parent_pid = child.one("parent")
            candidates = self.by_pid.get(parent_pid, [])
            if len(candidates) != 1: continue
            parent = candidates[0]
            # key[1] may be an array index for an invalid timestamp. Only a
            # validated CreationDate stored on the instance can establish order.
            if parent.creation_ticks is None or child.creation_ticks is None: continue
            if child.creation_ticks < parent.creation_ticks: continue
            if not parent.field["exe"] or not child.field["exe"]: continue
            if not parent.one("device") or parent.one("device") != child.one("device"): continue
            target = parent.one("target") if parent.one("role") == "launcher" else parent.one("entry")
            if target is None or target != child.one("entry"): continue
            if child.one("role") != "runner": continue
            self.edges.setdefault(parent, []).append(child)

def analyze_procs(records, device_dirs, query_pid=None, parent_pid=None):
    counts = {dev: 0 for dev, _ in device_dirs}
    summaries = []
    groups = {}
    extra = set()
    unknown = 0
    for idx, rec in enumerate(records):
        summ = {"index": idx, "pid": None, "parent_pid": None, "name_cat": "other",
                "creation": "INVALID_CREATION_TIME", "role": "candidate_unknown",
                "device": None, "entry_role": "unknown", "reasons": []}
        summaries.append(summ)
        if not isinstance(rec, dict) or "_malformed" in rec:
            reason = _safe_reason(rec.get("_malformed")) if isinstance(rec, dict) else "RECORD_NOT_OBJECT"
            summ["reasons"] = [reason]; extra.add(reason)
            continue
        reasons = validate_record(rec)
        pid, ppid = rec.get("ProcessId"), rec.get("ParentProcessId")
        instant = _creation_instant(rec.get("CreationDate"))
        valid_pid = type(pid) is int and 1 <= pid <= 0xFFFFFFFF
        valid_ppid = type(ppid) is int and 0 <= ppid <= 0xFFFFFFFF
        summ.update({"pid": pid if valid_pid else None, "parent_pid": ppid if valid_ppid else None,
                     "name_cat": _name_cat(rec), "creation": safe_creation(rec.get("CreationDate")),
                     "reasons": sorted(set(reasons))})
        extra.update(reasons)
        key = (pid, instant) if valid_pid and instant is not None else ("unknown", idx)
        inst = groups.setdefault(key, ProcessInstance(key))
        inst.indices.append(idx); inst.errors.update(reasons)
        if valid_pid: inst.pid = pid
        if instant is not None: inst.creation_ticks = instant
        if valid_ppid: inst.field["parent"].add(ppid)
        if "INVALID_NAME" not in reasons:
            name = rec["Name"].lower()
            inst.field["name"].add(name[:-4] if name.endswith(".exe") else name)
        if "INVALID_EXECUTABLE_PATH" not in reasons and "NAME_EXE_MISMATCH" not in reasons:
            comps = _components(rec["ExecutablePath"])
            if comps is not None: inst.field["exe"].add(tuple(comps))
            else: inst.errors.add("INVALID_EXECUTABLE_PATH"); extra.add("INVALID_EXECUTABLE_PATH")
        # Preserve the Name/CommandLine pairing from each observation. A
        # Cartesian product of independently merged names and commands creates
        # impossible python/pythonw combinations and can erase proven evidence.
        if "INVALID_NAME" not in reasons and "INVALID_COMMAND_LINE" not in reasons:
            if _is_query_self(rec, query_pid, parent_pid):
                c = {"role": "query_self", "device": None, "entry_comps": None}
            else:
                c = classify_proc(rec, device_dirs)
            for field, value in (("role", c["role"]), ("device", c["device"]),
                                 ("entry", c.get("entry_comps")), ("target", c.get("target_comps"))):
                if isinstance(value, list): value = tuple(value)
                inst.field[field].add(value)
    instances = list(groups.values())
    graph = ProcessGraph(instances)
    self_count = 0
    other_instances = 0
    proven = {dev: set() for dev, _ in device_dirs}
    for inst in instances:
        idx = min(inst.indices)
        for other in inst.indices:
            if other != idx:
                summaries[other].update({"role": "duplicate", "entry_role": "other", "duplicate_of": idx})
        role, dev = inst.one("role"), inst.one("device")
        conflicts = [name for name, vals in inst.field.items() if len(vals) > 1]
        if conflicts:
            extra.add("PROCESS_IDENTITY_CONFLICT"); unknown += 1
            summaries[idx]["reasons"] = sorted(set(summaries[idx]["reasons"] + ["PROCESS_IDENTITY_CONFLICT"]))
        if not inst.field["role"]:
            other_instances += 1
            continue
        if inst.key[0] == "unknown":
            if role in ("runner", "py_launcher", "launcher", "candidate_unknown"):
                unknown += 1
            other_instances += 1
            continue
        if role == "query_self" and not conflicts and not inst.errors:
            summaries[idx].update({"role": "query_self", "entry_role": "other"})
            self_count += 1; continue
        other_instances += 1
        if role is None or (len(inst.field["device"]) > 1) or len(inst.field["entry"]) > 1:
            if not conflicts: unknown += 1
            continue
        entry = inst.one("entry")
        entry_role = ROLE_BY_BASE.get(entry[-1], "other") if entry else "unknown"
        summaries[idx].update({"role": role, "device": dev, "entry_role": entry_role})
        if role == "candidate_unknown":
            unknown += 1; continue
        kids = graph.edges.get(inst, [])
        all_children = graph.children.get(inst.key[0], [])
        unique_parent = len(graph.by_pid.get(inst.key[0], [])) == 1
        exes = inst.field["exe"]
        venv_trusted = len(exes) == 1 and bool(next(iter(exes))) and len(next(iter(exes))) >= 4 and next(iter(exes))[-3:-1] in (("venv", "scripts"), (".venv", "scripts")) and next(iter(exes))[-1] in ("python.exe", "pythonw.exe")
        venv_candidate = any("venv" in "\\\\".join(x) or "\\\\scripts\\\\python" in "\\\\".join(x) for x in exes)
        if role == "runner" and venv_candidate:
            summaries[idx]["role"] = "venv_launcher"
            possible_unlinked = any(other is not inst and not other.field["parent"]
                                    and other.one("device") == dev and other.one("entry") == entry
                                    and other.one("role") in ("runner", "candidate_unknown")
                                    for other in instances)
            valid = unique_parent and not possible_unlinked and len(kids) == 1 and len(all_children) == 1 and not any("venv" in "\\\\".join(x) or "\\\\scripts\\\\python" in "\\\\".join(x) for x in kids[0].field["exe"])
            if not (venv_trusted and valid):
                unknown += 1; extra.add("VENV_CHAIN_UNPROVEN")
                summaries[idx]["reasons"].append("VENV_CHAIN_UNPROVEN")
            continue
        if role == "runner" and not exes:
            unknown += 1
            continue
        if role == "runner" and dev in proven:
            proven[dev].add(inst.key)
        if role in ("py_launcher", "launcher") and not kids:
            reason = "PY_LAUNCHER_CHILD_UNPROVEN" if role == "py_launcher" else "LAUNCHER_CHILD_UNPROVEN"
            unknown += 1; extra.add(reason); summaries[idx]["reasons"].append(reason)
    for dev in counts: counts[dev] = len(proven[dev])
    return counts, unknown, summaries, sorted(extra), self_count, other_instances + sum(1 for r in records if not isinstance(r, dict) or "_malformed" in r)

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
# Git porcelain v1 XY table (git-status documentation, tracked + unmerged).
_GIT_XY = ({" " + y for y in "AMTDRC"} |
           {x + y for x in "MTARC" for y in " MTD"} |
           {"D ", "DD", "AU", "UD", "UA", "DU", "AA", "UU", "??", "!!"})

def parse_git_status(out, rc, stderr_present):
    """Return proven dirty count and completeness; retain complete prefix."""
    if not isinstance(out, (str, bytes)): return None, False
    if isinstance(out, str): out = out.encode("utf-8", "surrogatepass")
    if not out: return (0, True) if rc == 0 and not stderr_present else (None, False)
    complete = out.endswith(b"\0") and rc == 0 and not stderr_present
    records = out.split(b"\0")[:-1]
    dirty, i = 0, 0
    while i < len(records):
        r = records[i]
        try: xy = r[:2].decode("ascii")
        except UnicodeDecodeError: xy = ""
        if len(r) < 4 or r[2:3] != b" " or xy not in _GIT_XY or not r[3:]:
            complete = False; i += 1; continue
        if "R" in xy or "C" in xy:
            if i + 1 >= len(records) or not records[i + 1]:
                complete = False; break
            i += 1
        if xy != "!!": dirty += 1
        i += 1
    return (dirty if dirty or complete else None), complete

def _write_atomic(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f: f.write(text)
    os.replace(tmp, path)

def main(argv=None, deps=None):
    deps = deps or {}
    ap = argparse.ArgumentParser(); ap.add_argument("--out", default="reconcile-result.json")
    args = ap.parse_args(argv); clock = deps.get("clock") or (lambda: deps["now"] if "now" in deps else datetime.now(CST)); items = []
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
            rc2, status_out, status_err = run_fn(["git", "-c", "core.fsmonitor=false", "-C", path, "status", "--porcelain=v1", "-z"])
            dirty, status_complete = parse_git_status(status_out, rc2, status_err)
        except Exception:
            rc2, dirty, status_complete = -1, None, False
        try:
            rc3, remote_out, remote_err = run_fn(["git", "-C", path, "ls-remote", "origin", f"refs/heads/{branch}"])
            remote_line = _proto_line(remote_out) if isinstance(remote_out, str) else ""
            parts = remote_line.split("\t")
            remote_sha = parts[0] if len(parts) == 2 and parts[1] == f"refs/heads/{branch}" else None
            remote_err = remote_err or rc3 != 0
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
    device_dirs = deps.get("device_dirs", [(d[0], d[1]) for d in devices])
    try:
        runner_counts, unknown_runners, summaries, extra_reasons, self_count, other_instances = \
            analyze_procs(records, device_dirs, query_pid, os.getpid())
    except Exception:
        # Fall back to independently grouped identities. Each group preserves only
        # its own proven lower bound; the graph as a whole is explicitly incomplete.
        grouped = {}
        for index, rec in enumerate(records):
            if isinstance(rec, dict):
                pid = rec.get("ProcessId"); instant = _creation_instant(rec.get("CreationDate"))
                key = (pid, instant) if type(pid) is int and 1 <= pid <= 0xFFFFFFFF and instant is not None else ("unknown", index)
            else: key = ("unknown", index)
            grouped.setdefault(key, []).append((index, rec))
        runner_counts = {d[0]: 0 for d in devices}
        unknown_runners, summaries, extra_reasons, self_count, other_instances = 0, [], ["PROCESS_ANALYSIS_PARTIAL"], 0, 0
        for group in grouped.values():
            try:
                c, u, ss, er, sc, oc = analyze_procs([row for _, row in group], device_dirs, query_pid, os.getpid())
                for dev in runner_counts: runner_counts[dev] += c[dev]
                unknown_runners += u; self_count += sc; other_instances += oc; extra_reasons.extend(er)
                for summary in ss:
                    summary["index"] = group[summary["index"]][0]
                    if "duplicate_of" in summary: summary["duplicate_of"] = group[summary["duplicate_of"]][0]
                    summaries.append(summary)
            except Exception:
                unknown_runners += 1; other_instances += 1
                for index, _ in group:
                    summaries.append({"index": index, "pid": None, "parent_pid": None, "name_cat": "other",
                                      "creation": "INVALID_CREATION_TIME", "role": "candidate_unknown",
                                      "device": None, "entry_role": "unknown", "reasons": ["INVALID_PROCESS_ENVELOPE"]})
        summaries.sort(key=lambda item: item["index"])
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
    status_captures = []
    for dev, rdir, stop_path, status_path in devices:
        read_started = None
        try:
            read_started = clock()
            with open(status_path, encoding="utf-8", errors="replace") as status_file:
                d = json.load(status_file)
            read_finished = clock()
            status_captures.append({"device": dev, "started": read_started.isoformat(timespec="microseconds"), "finished": read_finished.isoformat(timespec="microseconds")})
            if not isinstance(d, dict): raise ValueError
            ts_raw = d.get("ts"); age = parse_ts_age(ts_raw, read_finished)
            try: disk_ver = sha(os.path.join(rdir, "runner.py"), 8)
            except Exception: disk_ver = None
            for cat, detail in classify_status(stop_kind[dev], age, d.get("code_ver"), disk_ver,
                                               runner_counts[dev], unknown_runners, evidence_complete):
                add(cat, f"{dev}状态", f"ts={safe_ts(ts_raw)} " + detail)
        except Exception:
            if read_started is not None and not any(c["device"] == dev for c in status_captures):
                status_captures.append({"device": dev, "started": read_started.isoformat(timespec="microseconds"), "finished": clock().isoformat(timespec="microseconds")})
            add("未知", f"{dev}状态", "读不到")
    summary = {c: sum(1 for i in items if i["category"] == c) for c in ["正常", "异常", "未知", "计划内"]}
    result = {"generated_at": clock().isoformat(timespec="microseconds"), "summary": summary,
              "overall": overall(summary), "items": items, "status_captures": status_captures,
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
