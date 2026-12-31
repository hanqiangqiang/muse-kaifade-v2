# -*- coding: utf-8 -*-
"""FudaiWatchdog: graded anomaly auto-handling (user 2026-12-13 19:53).
Not just alerting: detect -> handle -> verify recovery -> resume task.
Levels:
 L1 payment page   -> tap 放弃支付/Back loop -> verify feed/live -> resume task
 L2 page stuck     -> Back -> verify change -> force-stop+relaunch Douyin -> target page
 L3 log stale      -> OCR classify -> handle by page type -> restart owning program
 L4 channel/OCR    -> layered self-heal (adb reconnect -> adb server restart;
                      bridge task restart) -> probe verify
 L5 guarding       -> record only, never interrupt; handle after draw
Auto-handle fails 2x consecutively -> escalation file + alert for user report.
Every incident: alerts-YYYYMMDD.jsonl {found_ts, kind, level, actions, verify, escalate}
Never tap pay/confirm-payment. Never interrupt guarding （守房等开奖）.
"""
if __name__ == "__main__":
    from config_check import preflight
    preflight(__file__)

import json, time, os, subprocess, urllib.request, re, datetime, hashlib
import uuid
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); LOG_DIR = os.path.join(ROOT, "logs"); RUNNER_DIR = os.path.join(ROOT, "runner")
STATE_DIR = os.path.join(ROOT, "state")
os.makedirs(LOG_DIR, exist_ok=True); os.makedirs(STATE_DIR, exist_ok=True)
PAY_KEYS = ["立即支付", "放弃支付", "继续支付", "实付", "收银台", "确认付款",
            "找亲友帮忙付", "立即抢购", "确定放弃最佳优惠"]
ABANDON_KEYS = ["放弃支付", "确定放弃", "放弃优惠"]
PKG = "com.ss.android.ugc.aweme"
VERSION = "shared-v2-20261221-userstop-taskstate-xiaomi2-auto5"
import sys as _sys; _sys.path.insert(0, RUNNER_DIR)
try:
    from device_lock import DeviceLock, read_lock, guard_block, pid_alive, LockLost
except Exception:
    DeviceLock = None
    class LockLost(BaseException): pass
try:
    import display_profile
except Exception:
    display_profile = None
# --- 2026-12-19用户: 03:00-08:00整理阶段watchdog不拉起抽奖/不读屏/不修通道, 守房收尾除外 ---
def _hhmm_min(s, default):
    try:
        h, m = str(s).split(":"); return int(h) * 60 + int(m)
    except Exception:
        return default
def in_organize_window(now=None):
    c = cfg()
    start = _hhmm_min(c.get("organize_start", "03:00"), 180)
    end = _hhmm_min(c.get("organize_end", "08:00"), 480)
    if start == end:
        return False
    now = now or datetime.datetime.now(); cur = now.hour * 60 + now.minute
    return start <= cur < end if start < end else (cur >= start or cur < end)
def in_gap_window(now=None):
    # 2026-12-19用户15:32: 两个黄金时段中间15:00-20:00不抽, 心跳关闭
    c = cfg()
    start = _hhmm_min(c.get("gap_start", "15:00"), 900)
    end = _hhmm_min(c.get("gap_end", "20:00"), 1200)
    if start == end:
        return False
    now = now or datetime.datetime.now(); cur = now.hour * 60 + now.minute
    if str(c.get("afternoon_value_date") or "") == now.strftime("%Y-%m-%d"):
        return False  # 指定日期下午只抽超过2000例外: watchdog按活跃时段处理
    if str(c.get("afternoon_draw_date") or "") == now.strftime("%Y-%m-%d") and cur < _hhmm_min(c.get("afternoon_draw_end", "17:00"), 1020):
        return False  # 指定日期下午临时抽奖窗: 按活跃时段处理
    return start <= cur < end if start < end else (cur >= start or cur < end)
def in_night_gap_window(now=None):
    # 2026-12-19用户16:24: 01:30-03:00不抽待命到03:00整理, watchdog待命正常不告警不拉起抽奖
    c = cfg()
    start = _hhmm_min(c.get("night_gap_start", "01:30"), 90)
    end = _hhmm_min(c.get("night_gap_end", "03:00"), 180)
    if start == end:
        return False
    now = now or datetime.datetime.now(); cur = now.hour * 60 + now.minute
    return start <= cur < end if start < end else (cur >= start or cur < end)
def _pj_future():
    try:
        with open(os.path.join(STATE_DIR, "possibly_joined.json"), encoding="utf-8") as fh:
            pj = json.load(fh)
        return pj.get("state") == "unknown" or float(pj.get("draw_epoch") or 0) > time.time()
    except Exception:
        return False
def organize_blocks_resume(now=None):
    return (in_organize_window(now) or ((in_gap_window(now) or in_night_gap_window(now)) and not cfg().get("gap_browse"))) and not guarding() and not _pj_future()
def in_active_window(now=None, browse_age_s=None, guard=False):
    """Active = golden drawing window (08:00-15:00, 20:00-01:30),
    browse session (browse log advanced within 10 min), or guarding a
    joined round (may cross window end). Outside: no log_stale alerts,
    no touching the phone (2026-12-14 fix: overnight false alarms +
    03:04 forced Douyin relaunch during result check)."""
    if guard: return True
    now = now or datetime.datetime.now()
    if in_organize_window(now) and not _pj_future():
        return False  # 2026-12-19整理阶段: 不读屏/不拉起/不修通道, 已参加守房收尾除外
    if in_gap_window(now) and not _pj_future():
        return False  # 2026-12-19中间时段15:00-20:00不抽: 不读屏/不告警/不修通道, 已参加守房收尾除外
    if in_night_gap_window(now) and not _pj_future():
        return False  # 2026-12-19用户16:24 01:30-03:00不抽待命: 不读屏/不告警/不修通道, 已参加守房收尾除外
    return True  # 黄金时段08:00-15:00/20:00-01:30活跃
def iso(): return datetime.datetime.now().astimezone().isoformat(timespec="seconds")
def clog(event, detail):
    with open(os.path.join(LOG_DIR, f"channel-{datetime.datetime.now():%Y%m%d}.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": iso(), "event": event, "detail": str(detail)[:500], "src": "watchdog"}, ensure_ascii=False) + "\n")
_last_alert = {}
_disconnect_alert_active = [False]
def alert(kind, level, found_ts, actions, verify, escalate=False):
    # 断连提醒(用户2026-12-21 17:42定, 覆盖10分钟只报一次): 每次断都报;
    # 同一次一直断着不重复刷屏; 真恢复过又断算新一次必须再报。
    # 按事件状态去重, 不按时间窗: channel恢复(adb与bridge都通)清状态。
    if kind == "channel":
        _recovered = "adb=True" in str(verify) and "bridge=True" in str(verify)
        if _recovered:
            _disconnect_alert_active[0] = False
        elif _disconnect_alert_active[0]:
            clog("alert_dedup", f"{kind} {verify} 同一次断连未恢复, 不重复告警")
            return None
        else:
            _disconnect_alert_active[0] = True
    else:
        # 其他告警仍10分钟同因去重(2026-12-21: 升级告警也进, 防连发刷屏)
        _k = (kind, "escalate") if escalate else (kind, str(verify)[:80])
        if time.time() - _last_alert.get(_k, 0) < 600:
            clog("alert_dedup", f"{kind} {verify} 10分钟内同因去重不重复告警")
            return None
        _last_alert[_k] = time.time()
    row = {"ts": iso(), "found_ts": found_ts, "kind": kind, "level": level,
           "actions": actions, "verify": verify, "escalate": escalate, "src": "watchdog"}
    with open(os.path.join(LOG_DIR, f"alerts-{datetime.datetime.now():%Y%m%d}.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    clog("alert_" + kind, f"L{level} actions={actions} verify={verify} escalate={escalate}")
    if escalate:
        with open(os.path.join(STATE_DIR, "escalation.json"), "w", encoding="utf-8") as f:
            json.dump(row, f, ensure_ascii=False)
    return row
from config_check import validate
_profile = None
_current = None


_last_fault = None

def refresh_profile():
    global _profile, _last_fault
    try:
        with open(os.path.join(RUNNER_DIR, "config.json"), encoding="utf-8-sig") as f:
            _profile = validate(json.load(f), ROOT, _profile)
    except Exception as exc:
        kind = type(exc).__name__
        if _last_fault != kind:
            alert("CONFIG_LOAD_FAILED", 4, iso(), [], kind)
            _last_fault = kind
    else:
        _last_fault = None
    return _profile is not None


def cfg():
    if _profile is None and not refresh_profile():
        raise ValueError("CONFIG_LOAD_FAILED")
    return _profile

# --- batch2 (2.1停令双文件/2.2强停两条路径): 开关与runner同名同读法 ---
# runner load_config: 默认batch2_enabled=False, runner/config.json覆盖, CFG.get现读。
# watchdog每次调用现读同一config.json, 热切换即回滚; 读失败=关=旧单文件行为。
_B2_MOD = None
def _raw_config():
    try:
        with open(os.path.join(RUNNER_DIR, "config.json"), encoding="utf-8-sig") as f:
            cfg = json.load(f)
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}

def _batch_enabled(n):
    return _raw_config().get("batch%d_enabled" % n, False) is True

def _stopguard():
    """batch2开: stopguard; 开而缺件/开关非布尔=记录并阻断(返回哨兵
    _B2_BLOCKED, 调用方按不拉起/不关处理), 绝不静默旧逻辑。关=None。"""
    global _B2_MOD
    raw = _raw_config()
    if not _batch_enabled(2):
        if "batch2_enabled" in raw and type(raw.get("batch2_enabled")) is not bool:
            clog("switch_invalid_no_launch",
                 "batch2_enabled非布尔=%r, 按阻断处理" % (raw.get("batch2_enabled"),))
            return _B2_BLOCKED
        if any(os.path.exists(os.path.join(STATE_DIR, f))
               for f in ("stop_user.json", "stop_maintenance.json")):
            return _B2_BLOCKED  # rollback not prepared
        return None
    if _B2_MOD is None:
        try:
            if RUNNER_DIR not in _sys.path:
                _sys.path.insert(0, RUNNER_DIR)
            import stopguard as _m
            _B2_MOD = _m
        except Exception as exc:
            clog("batch2_module_missing_no_launch", str(exc))
            return _B2_BLOCKED
    return _B2_MOD

class _BlockedStopguard:
    """Sentinel: batch2 on but module/switch invalid -> everything
    blocks (can_launch False, guard protected, never close)."""
    @staticmethod
    def evaluate_stop_state(**kw):
        return {"can_launch": False, "blocking_kind": "user",
                "user_active": True, "maintenance_active": False,
                "corrupt": True, "record": True,
                "reason": "batch2_enabled_module_missing_or_switch_invalid"}
    @staticmethod
    def read_stop_files(state_dir):
        return {"user": None, "maint": None, "legacy": None}
    @staticmethod
    def guard_protection(*a, **kw):
        return {"protected": True, "reason": "batch2_module_missing",
                "record": True, "screenshot": True}
    @staticmethod
    def decide_force_stop(**kw):
        return {"action": "record_only_no_close", "close_douyin": False,
                "path": None, "category": kw.get("category"),
                "unreadable_streak": kw.get("unreadable_streak_before", 0),
                "reason": "batch2_module_missing_no_close"}
_B2_BLOCKED = _BlockedStopguard()

def process_status():
    if RUNNER_DIR not in _sys.path:
        _sys.path.insert(0, RUNNER_DIR)
    from config_check import write_process_status
    return write_process_status(
        STATE_DIR, "watchdog",
        [os.path.abspath(__file__), "stopguard.py", "config_check.py",
         "batch012.py"], raw_config=_raw_config())

def stop_state(now=None):
    """batch2开: stopguard.evaluate_stop_state统一判断(用户停令优先, 损坏默认不拉起);
    关: None, 调用方走旧单文件判断。read_stop_files键user/maint/legacy在此映射*_raw。"""
    mod = _stopguard()
    if mod is None:
        return None
    raw = mod.read_stop_files(STATE_DIR)
    return mod.evaluate_stop_state(user_raw=raw.get("user"),
                                   maint_raw=raw.get("maint"),
                                   legacy_raw=raw.get("legacy"), now=now)

def _guard_snapshot():
    """守房快照(guards, load_error): possibly_joined + status-now的guard。
    文件不存在=无守房; 存在但损坏(.bak也坏)=load_error, guard_protection默认保护不关。"""
    guards = []; load_error = False
    pj = None; pj_seen = False
    for name in ("possibly_joined.json", "possibly_joined.json.bak"):
        path = os.path.join(STATE_DIR, name)
        if not os.path.exists(path):
            continue
        pj_seen = True
        try:
            with open(path, encoding="utf-8") as fh:
                pj = json.load(fh)
            break
        except Exception:
            pj = None
            load_error = True
    if pj_seen and (not isinstance(pj, dict) or not pj):
        load_error = True
    elif isinstance(pj, dict) and pj:
        guards.append(pj)
    try:
        with open(os.path.join(STATE_DIR, "status-now.json"), encoding="utf-8") as fh:
            status = json.load(fh)
        g = status.get("guard") if isinstance(status, dict) else None
        if not isinstance(status,dict) or (g is not None and not isinstance(g,dict)):
            load_error = True
        if isinstance(g, dict) and g:
            guards.append(g)
    except FileNotFoundError:
        pass
    except Exception:
        load_error = True
    return guards, load_error

def _stop_present_for_log(now=None):
    """日志口径选browse/actions: 有生效停令时runner待命刷视频。batch2开认双文件。"""
    ev = stop_state(now)
    if ev is not None:
        return not ev["can_launch"]
    return os.path.exists(os.path.join(STATE_DIR, "stop")) and not stop_is_stale(now)


def lock_fault():
    lock = read_lock() if DeviceLock else {"_invalid":"device_lock unavailable"}
    if lock and lock.get("_invalid"):
        alert("LOCK_UNREADABLE", 4, iso(), [], lock["_invalid"])
        return True
    return False


def _write(fn, *args, **kwargs):
    if _current is None or _current.heartbeat() is False:
        raise LockLost("maintenance ownership lost")
    return _current.perform(fn, *args, **kwargs)


def _display_run(*args, **kwargs):
    return _write(display_profile._default_run, *args, **kwargs)


def token():
    try:
        s = open(cfg().get("bridge_token_script") or os.path.join(ROOT, "bridge", "start-bridge.ps1"), encoding="utf-8", errors="ignore").read()
        m = re.search(r"BRIDGE_TOKEN\s*=\s*'([^']+)'", s)
        return m.group(1) if m else ""
    except Exception: return ""
def req(path, data=None, timeout=40):
    if data is not None:
        return _write(_request, path, data, timeout)
    return _request(path, data, timeout)


def _request(path, data, timeout):
    r = urllib.request.Request(cfg()["bridge"] + path,
        data=json.dumps(data).encode() if data else None,
        headers={"X-Token": token(), "Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=timeout) as f:
        b = f.read(); return json.loads(b) if b[:1] == b"{" else b
def req_safe(path, data=None, timeout=40):
    try:
        return req(path, data, timeout=timeout)
    except Exception as e:
        clog("action_fail", f"{path} {e}")
        return {"ok": False, "err": str(e)}
def adb(*args, timeout=15):
    try:
        r = _write(subprocess.run, ["adb", "-s", cfg()["device"]] + list(args), capture_output=True, timeout=timeout)
        return (r.stdout + r.stderr).decode(errors="ignore").strip()
    except Exception as e: return f"err:{e}"
def probe():
    ok_adb = ok_bridge = False; detail = {}
    try:
        r = subprocess.run(["adb", "-s", cfg()["device"], "shell", "echo", "ok"], capture_output=True, timeout=10)
        ok_adb = r.stdout.strip() == b"ok"; detail["adb"] = r.stdout.decode(errors="ignore").strip()
        detail["adb_err"] = r.stderr.decode(errors="replace").strip()
    except Exception as e: detail["adb_err"] = str(e)
    try:
        # health.ok是手机echo结果不是bridge存活: 2026-12-15 22:17-22:40 bridge在8765监听却被报bridge=False, 每分钟白跑FudaiBridge任务。bridge有响应即存活, 手机通不通由ok_adb/health.ok表示
        h = req("/health", timeout=10); ok_bridge = isinstance(h, dict) and "ok" in h; detail["health"] = h
    except Exception as e: detail["bridge_err"] = str(e)
    return ok_adb, ok_bridge, detail
_fails = {}
def note_result(kind, ok):
    """True if should escalate (2 consecutive auto-handle failures)."""
    _fails[kind] = 0 if ok else _fails.get(kind, 0) + 1
    return _fails[kind] >= 2
def heal_attempt_for(consecutive_heals):
    """连续通道修复第几次用第2层(adb kill/start-server): 第2次必用, 之后每10次再用一次。
    旧写法attempt=min(fails//2,2)而fails每次修复后清零, attempt恒为1, 第2层从未执行
    (2026-12-15 22:17-22:40 channel告警全是reconnect+bridge task, 无kill/start-server)。"""
    return 2 if consecutive_heals == 2 or (consecutive_heals > 0 and consecutive_heals % 10 == 0) else 1
def heal_channel(ok_adb, ok_bridge, attempt):
    """L4 layered: attempt1 reconnect/task-run; attempt2 adb server restart."""
    if hands_off() or not auto_attempt("channel"):
        return False
    found = iso(); actions = []
    if not ok_adb:
        if attempt >= 2:
            # 双台共用adb server: 另一台在线时kill-server会打断对方
            # (华为看门狗2026-12-18已修, 小米漏同步; 2026-12-19凌晨小米
            # 每约12分钟kill一次, 华为紧跟识图502)。只disconnect/connect
            # 本机; 无其他在线设备才允许kill/start
            _others = []
            try:
                _r = _write(subprocess.run, ["adb", "devices"], capture_output=True, timeout=10)
                for _ln in _r.stdout.decode(errors="ignore").splitlines()[1:]:
                    _parts = _ln.split()
                    if len(_parts) >= 2 and _parts[1] == "device" and _parts[0] != cfg()["device"]:
                        _others.append(_parts[0])
            except Exception:
                _others = ["unknown"]
            if _others:
                actions.append(f"skip kill-server other_device_online={_others}")
            else:
                _write(subprocess.run, ["adb", "kill-server"], capture_output=True, timeout=15)
                _write(subprocess.run, ["adb", "start-server"], capture_output=True, timeout=15)
                actions.append("adb kill/start-server")
        try:
            _write(subprocess.run, ["adb", "disconnect", cfg()["device"]], capture_output=True, timeout=15)
            r = _write(subprocess.run, ["adb", "connect", cfg()["device"]], capture_output=True, timeout=15)
            actions.append("adb reconnect: " + (r.stdout + r.stderr).decode(errors="ignore").strip()[:120])
        except Exception as e:
            actions.append(f"adb reconnect err:{e}")
    if not ok_bridge:
        r = _write(subprocess.run, ["schtasks", "/run", "/tn", cfg().get("bridge_task", "FudaiBridge")], capture_output=True, timeout=20)
        actions.append("FudaiBridge task run")
        time.sleep(5)
    a, b, _ = probe()
    ok = a and b
    if ok: auto_success("channel")
    if not a and _outage_active():
        if _refused(str(actions)):
            _note_refusal()
        clog("channel_repair", f"断档处理中 actions={actions}")
        return False
    alert("channel", 4, found, actions, f"probe adb={a} bridge={b}", escalate=note_result("channel", ok) if not ok else False)
    return ok
_last_quiet = [0]
def quiet_reconnect(ok_adb, ok_bridge):
    # 2026-12-21用户: 小米少一条安静不管, 低频探活(5分钟一次)不重复写日志
    if time.time() - _last_quiet[0] < 300:
        return []
    _last_quiet[0] = time.time()
    """小米没在抽(日志停更且不守房: 已归还停抽, 或还没插电/连WiFi)时
    通道探活失败不是故障: 只安静重连本机adb/拉bridge等两条标准满足,
    不报L4升级告警, 绝不kill-server(共用adb会打断华为)。
    2026-12-19凌晨实锤: 旧写法整夜每约70秒一条escalate告警
    (00:00-05:41共291条), 每约12分钟kill-server一次共29次,
    华为每次紧跟识图502要重连。真在抽时断线仍走heal_channel告警。"""
    actions = []
    if not ok_adb:
        try:
            _write(subprocess.run, ["adb", "disconnect", cfg()["device"]], capture_output=True, timeout=15)
            r = _write(subprocess.run, ["adb", "connect", cfg()["device"]], capture_output=True, timeout=15)
            actions.append("adb reconnect: " + (r.stdout + r.stderr).decode(errors="ignore").strip()[:120])
        except Exception as e:
            actions.append(f"adb reconnect err:{e}")
    if not ok_bridge:
        try:
            _write(subprocess.run, ["schtasks", "/run", "/tn", cfg().get("bridge_task", "FudaiBridge")], capture_output=True, timeout=20)
            actions.append("bridge task run")
        except Exception as e:
            actions.append(f"bridge task err:{e}")
    clog("channel_quiet_reconnect", f"not drawing, quiet probe only actions={actions}")
    return actions
def log_age(name):
    try: return time.time() - os.path.getmtime(os.path.join(LOG_DIR, name))
    except Exception: return 0 if name.startswith("browse-") else 1e9
def guarding(now=None):
    mod = _stopguard()
    if mod is not None:
        # 2.2统一最保守: 内存/status/possibly_joined合并后guard_protection
        # 为准; 开奖已过未满10秒或收尾无证据/损坏缺字段都保护, 旧
        # "开奖已过不挡"口径在batch2开时删除。
        guards, load_error = _guard_snapshot()
        if mod.guard_protection(guards=guards, load_error=load_error,
                                now=now)["protected"]:
            return True
        if guards or load_error:
            return False
    if _pj_future(): return True
    try:
        s = json.load(open(os.path.join(STATE_DIR, "status-now.json"), encoding="utf-8"))
        g = s.get("guard")
        if g and g.get("state") == "unknown": return True
        if g and g.get("draw_epoch", 0) > time.time() - 60: return True
        if g: return False  # 开奖已过, 旧守房状态不挡拉起
        if "守房" in str(s.get("doing", "")):
            ts = datetime.datetime.fromisoformat(s["ts"]).timestamp()
            # 2026-12-15 08:59: 未参加等180秒也写守房, runner硬死后旧状态挡了25分钟没拉起
            if time.time() - ts < 240: return True
    except Exception: pass
    return False
# --- 2026-12-21用户四件: 用户停令最高/任务状态先认/小米两条/自动处理上限5次 ---
def _parse_ts(v):
    try: return float(v)
    except Exception:
        try: return datetime.datetime.fromisoformat(str(v)).timestamp()
        except Exception: return 0
def stop_info(now=None):
    """stop分两类: kind=user用户停令(永不删永不拉回); kind=maintenance或带deadline=维护暂停(到期恢复)。
    空文件/无法解析=按用户停令处理(安全侧), 不再因刷视频任务禁用判过期删掉。
    batch2开: 共用stopguard.evaluate_stop_state读双文件+旧单文件迁移兼容,
    返回形状不变{kind,meta,deadline}并附state/can_launch/corrupt; 无生效停令且
    无过期维护文件时返回None, 过期维护文件返回kind=maintenance供stop_is_stale清理。"""
    ev = stop_state(now)
    if ev is not None:
        if ev["corrupt"]:
            return {"kind": "user", "meta": {}, "deadline": 0,
                    "state": ev, "can_launch": False, "corrupt": True}
        if ev["user_active"]:
            u = ev["user"]
            return {"kind": "user", "meta": u.get("meta") or {},
                    "deadline": u.get("deadline") or 0,
                    "state": ev, "can_launch": False, "corrupt": False}
        maint = ev["maintenance"]
        if maint.get("present"):
            return {"kind": "maintenance", "meta": maint.get("meta") or {},
                    "deadline": maint.get("deadline") or 0,
                    "state": ev, "can_launch": ev["can_launch"],
                    "corrupt": False}
        return None
    path = os.path.join(STATE_DIR, "stop")
    if not os.path.exists(path): return None
    meta = {}
    try:
        raw = open(path, encoding="utf-8").read().strip()
        if raw: meta = json.loads(raw)
    except Exception:
        meta = {}
    if not isinstance(meta, dict): meta = {}
    kind = meta.get("kind")
    if kind not in ("user", "maintenance"):
        # whitelist only: no kind + task_id + deadline = old maintenance;
        # unknown kind (even with deadline) = user-side block.
        kind = "maintenance" if (kind is None and meta.get("deadline")
                                 and meta.get("task_id")) else "user"
    return {"kind": kind, "meta": meta, "deadline": _parse_ts(meta.get("deadline"))}
def user_stop_active(now=None):
    ev = stop_state(now)
    if ev is not None:
        return bool(ev["user_active"] or ev["corrupt"])
    info = stop_info(now); return bool(info and info["kind"] == "user")
def maintenance_stop_active(now=None):
    ev = stop_state(now)
    if ev is not None:
        return bool(ev["maintenance_active"])
    info = stop_info(now)
    return bool(info and info["kind"] == "maintenance" and info["deadline"] > (now or time.time()))
def task_state_active(now=None):
    """查结果/收尾核对等任务状态(state/task_state.json, maint.py task-start写):
    有期限+心跳, 过期或心跳停更超180秒不挡恢复。"""
    try:
        t = json.load(open(os.path.join(STATE_DIR, "task_state.json"), encoding="utf-8"))
    except Exception:
        return None
    now = now or time.time()
    deadline = _parse_ts(t.get("deadline")); hb = _parse_ts(t.get("heartbeat_at") or t.get("started_at"))
    if deadline > now and hb and now - hb <= 180:
        return t
    return None
def hands_off(now=None):
    """用户停令或任务状态在: watchdog不碰手机、不拉起、不修通道。
    batch2开: evaluate_stop_state can_launch=False(含损坏)即停手。"""
    ev = stop_state(now)
    if ev is not None:
        return not ev["can_launch"] or task_state_active(now) is not None
    return user_stop_active(now) or maintenance_stop_active(now) or task_state_active(now) is not None
AUTO_HANDLE_LIMIT = 5
def _auto_state():
    try: return json.load(open(os.path.join(STATE_DIR, "auto_handle.json"), encoding="utf-8"))
    except Exception: return {}
def auto_attempt(kind):
    """同一故障自动处理上限5次(落盘, 重启不清零): 满5次停手只报一次升级告警,
    之后只记录不动作, 直到成功/状态变化(auto_success清零)。返回True=可处理。"""
    st = _auto_state(); rec = st.get(kind) or {"count": 0, "alerted": False}
    if rec.get("count", 0) >= AUTO_HANDLE_LIMIT:
        if not rec.get("alerted"):
            rec["alerted"] = True; st[kind] = rec
            try: _store("auto_handle.json", st)
            except Exception: pass
            alert(kind + "_auto_limit", 4, iso(), [f"auto_handle_limit={AUTO_HANDLE_LIMIT}"],
                  "同一故障自动处理已满5次停手, 等用户处理或状态变化", escalate=True)
        else:
            clog("auto_handle_limit", f"{kind} 已满{AUTO_HANDLE_LIMIT}次停手只记录")
        return False
    rec["count"] = rec.get("count", 0) + 1; rec["last_at"] = time.time(); st[kind] = rec
    try: _store("auto_handle.json", st)
    except Exception: pass
    return True
def auto_success(kind):
    st = _auto_state()
    if kind in st:
        del st[kind]
        try: _store("auto_handle.json", st)
        except Exception: pass
    _fails[kind] = 0
def _fault_ledger():
    if RUNNER_DIR not in _sys.path:
        _sys.path.insert(0, RUNNER_DIR)
    import batch012
    return batch012

def fault_id_for(kind, category=None):
    mod = _fault_ledger()
    device = ""
    try:
        device = str(cfg().get("device_id") or "")
    except Exception:
        pass
    return mod.make_fault_id(kind, device=device, category=category)

def fault_record(kind, phase, entry_point, category=None, detail=""):
    """Discovered/decided/result/recovered only -- never counts."""
    if _stopguard() is None:
        return None
    try:
        led = _fault_ledger().FaultLedger(
            os.path.join(STATE_DIR, "fault-ledger.json"))
        return led.record(fault_id_for(kind, category), phase,
                          entry_point=entry_point, detail=detail)
    except Exception as exc:
        clog("fault_ledger_record_failed", str(exc))
        return None

def fault_try_execute(kind, entry_point, category=None, detail=""):
    """Count one ACTUAL execution under the shared fault id; 6th
    consecutive execution across entries is prohibited. Batch2 off:
    old auto_attempt bucket behaviour is kept by callers."""
    if _stopguard() is None:
        return True
    try:
        led = _fault_ledger().FaultLedger(
            os.path.join(STATE_DIR, "fault-ledger.json"))
        allowed, count = led.try_execute(
            fault_id_for(kind, category), entry_point=entry_point,
            detail=detail)
        if not allowed:
            clog("fault_limit_blocked",
                 "%s count=%s entry=%s" % (kind, count, entry_point))
            alert(kind + "_fault_limit", 4, iso(), [entry_point],
                  "同一故障实际执行已满5次, 第6次禁止, 等恢复/人工",
                  escalate=True)
        return allowed
    except Exception as exc:
        clog("fault_ledger_execute_failed_no_action", str(exc))
        return False

def ocr_page():
    d = req("/ocr"); lines = d.get("lines", [])
    return d, lines, " ".join(l["text"] for l in lines)
def classify(text):
    if any(k in text for k in PAY_KEYS): return "payment"
    if "首页" in text and "推荐" in text: return "feed"
    if "正在直播" in text or "福袋" in text or "直播中" in text: return "live"
    if "编辑主页" in text or "获赞" in text: return "profile"
    return "unknown"
def page_sig(text):
    return hashlib.md5(re.sub(r"[0-9:：.￥%]+", "", text).encode("utf-8", "ignore")).hexdigest()
def browse_task_disabled():
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "(Get-ScheduledTask -TaskName FudaiBrowse).State"],
                           capture_output=True, timeout=20)
        return r.stdout.decode("utf-8", "ignore").strip() == "Disabled"
    except Exception:
        return False
def stop_is_stale(now=None):
    """只有维护类stop到期才算过期可清。用户停令永不过期、永不删(2026-12-21用户)。
    旧判定(刷视频任务禁用=stop过期删stop拉回)已删: 2026-12-21 11:54/14:18两次删掉停令实证。
    batch2开: 维护文件存在但已不生效(到期)且无用户停令/损坏才算过期可清双文件维护侧。"""
    ev = stop_state(now)
    if ev is not None:
        if ev["corrupt"] or ev["user_active"] or ev["maintenance_active"]:
            return False
        if not ev["maintenance"].get("present"):
            return False
        try:
            if DeviceLock is not None and maintenance_lock_active(read_lock()):
                return False
        except Exception:
            pass
        return True
    info = stop_info(now)
    if not info or info["kind"] != "maintenance":
        return False
    try:
        if DeviceLock is not None and maintenance_lock_active(read_lock()):
            return False
    except Exception:
        pass
    return info["deadline"] <= (now or time.time())
def adb_device_ok():
    """拉起前查小米两条标准(连家里WiFi+插电, four_conditions为旧配置键名), 与runner共用判定。"""
    if not cfg().get("four_conditions"):
        return True
    if display_profile is None:
        clog("xiaomi_gate", "display_profile模块缺失不启动"); return False
    try:
        _with_maintenance_lock(_write, subprocess.run, [r"C:\platform-tools\adb.exe","connect",cfg()["device"]],capture_output=True,timeout=10)
    except Exception:
        pass
    ok, reason, _adb_ok = display_profile.gate_check(cfg()["device"])
    if not ok:
        clog("xiaomi_gate", f"两条标准不满足不启动: {reason}")
    return ok

def maybe_restore_original():
    """停抽/拔电/归还恢复原版设置的兜底(2026-12-16用户)。

    runner正常退出路径自己恢复; 这里覆盖runner硬死、手机当时连不上、
    开奖后才失效等runner没来得及恢复的情况。每30秒巡检:
    - 正在等开奖: 不碰, 开奖后再说
    - 有活着的程序持设备锁(runner/维护): 不抢, 对方退出路径处理
    - 四条件仍满足且无stop: 手机还在抽奖状态, 不恢复, 等拉起续抽
    - 条件失效或stop停抽: 恢复原版1080x2400/密度440/120Hz/动画1.0并读回核对;
      手机连不上时把待恢复落盘, 连上后下一轮巡检补恢复, 不假装已恢复
    """
    if not cfg().get("display_profile") or display_profile is None or guarding():
        return
    try:
        lk = read_lock() if DeviceLock is not None else None
    except Exception:
        lk = None
    if lk and pid_alive and pid_alive(lk.get("pid"), lk.get("started_at")):
        return
    stop_present = _stop_present_for_log()
    ok, reason, adb_ok = display_profile.gate_check(cfg()["device"])
    if ok and not stop_present:
        return
    state = display_profile.load_profile_state(STATE_DIR)
    if state.get("profile") == "original" and not state.get("pending"):
        return
    why = "stop文件停抽" if stop_present else f"四条件失效: {reason}"
    if not adb_ok:
        if state.get("desired_profile") != "original" or not state.get("pending"):
            display_profile.mark_pending(STATE_DIR, "original", why, error=reason)
            clog("display_profile", f"待恢复原版已落盘(手机连不上, 连上后补恢复) reason={why}")
        return
    def _restore():
        done, data = display_profile.apply_display_profile(
            cfg()["device"], "original", f"watchdog兜底 {why}", STATE_DIR,
            log=clog, attempts=1, run=_display_run)
        clog("display_profile",
             f"watchdog恢复原版{'已读回核对' if done else '未成待重试'} reason={why} "
             f"readback={data.get('readback')} error={data.get('error')}")
        return done
    _with_maintenance_lock(_restore)

def resume_task(actions, now=None):
    """返回True=已拉起程序; False=用户停令/维护暂停/任务状态/两条标准不满足/整理阶段(不是故障)。
    batch2开: evaluate_stop_state统一判断, 损坏不拉起+记录, 过期只清维护双文件/旧维护单文件,
    永不删stop_user.json。"""
    ev = stop_state(now)
    if ev is not None:
        if ev["corrupt"]:
            clog("stop_file_corrupt_no_resume", ev["reason"])
            actions.append("corrupt_stop_no_resume"); return False
        if ev["user_active"]:
            actions.append("user_stop_no_resume"); return False
        if ev["maintenance_active"]:
            actions.append("maintenance_stop_no_resume"); return False
    else:
        info = stop_info(now)
        if info and info["kind"] == "user":
            actions.append("user_stop_no_resume"); return False
        if info and info["kind"] == "maintenance" and not stop_is_stale(now):
            actions.append("maintenance_stop_no_resume"); return False
    if task_state_active(now) is not None:
        actions.append("task_state_no_resume"); return False
    if organize_blocks_resume():
        actions.append("organize_window_no_resume"); return False
    if not adb_device_ok():
        actions.append("xiaomi_gate_not_met_no_start")
        return False
    if stop_is_stale(now):
        if ev is not None:
            # 过期清理共锁+按任务号复核: 判定后新写的维护停令(新任务号)
            # 或用户停令不会被删; stop_user.json永不清理。
            mod = _stopguard()
            task_id = (ev["maintenance"].get("task_id")
                       if ev.get("maintenance") else None)
            try:
                res = mod.locked_stop_update(
                    STATE_DIR, "maintenance", "clear_expired",
                    task_id=task_id, now=now)
            except Exception as exc:
                clog("expired_stop_clear_failed_no_launch", str(exc))
                actions.append("expired_stop_clear_failed_no_resume")
                return False
            if not res["ok"]:
                # Not deleted (e.g. missing task_id): launch only if the
                # re-read evaluation still allows it; file is kept.
                clog("expired_stop_clear_refused_kept", res["reason"])
                actions.append("expired_stop_kept_not_cleared")
            if not res["evaluation"]["can_launch"]:
                actions.append("stop_still_active_no_resume")
                return False
        else:
            for name in ("stop", "browse-stop"):
                try: os.remove(os.path.join(STATE_DIR, name))
                except OSError: pass
        actions.append("maintenance_stop_expired_cleared")
    r = subprocess.run(["schtasks", "/run", "/tn", cfg().get("runner_task", "FudaiRunner")], capture_output=True, timeout=20)
    actions.append("resume FudaiRunner")
    return True
def goto_target(actions):
    """Back/tap 首页 until feed or live page. Returns page type."""
    for i in range(4):
        try: _, lines, text = ocr_page()
        except Exception as e: actions.append(f"goto ocr fail {e}"); return "unknown"
        p = classify(text)
        if p in ("feed", "live"): return p
        tapped = False
        for l in lines:
            if l["text"].strip() == "首页" and l["y"] > 1300:
                req_safe("/tap", {"x": int(l["x"]), "y": int(l["y"])}); actions.append("tap 首页"); tapped = True; break
        if not tapped:
            req_safe("/key", {"code": 4}); actions.append("back key")
        time.sleep(2)
    try: return classify(ocr_page()[2])
    except Exception: return "unknown"
def handle_payment(found, lines, text):
    if not auto_attempt("payment_page"): return False
    actions = []
    for i in range(3):
        tapped = False
        for l in lines:
            if any(k in l["text"] for k in ABANDON_KEYS):
                req_safe("/tap", {"x": int(l["x"]), "y": int(l["y"])})
                actions.append(f"tap {l['text']} @{l['x']},{l['y']}"); tapped = True; break
        if not tapped:
            req_safe("/key", {"code": 4}); actions.append("back key (no abandon btn)")
        time.sleep(2)
        try: _, lines, text = ocr_page()
        except Exception as e: actions.append(f"verify ocr fail {e}"); break
        if classify(text) != "payment": break
    page = goto_target(actions) if classify(text) != "payment" else "payment"
    ok = page in ("feed", "live")
    if ok: auto_success("payment_page"); resume_task(actions)
    alert("payment_page", 1, found, actions, f"page_after={page} recovered={ok}",
          escalate=note_result("payment_page", ok))
    return ok
def _stuck_category(text):
    """watchdog读屏文本 -> stopguard页面类别。认不出类别返回None(默认不关只记录),
    空帧才是真读不清; 明确列表/直播间/支付/个人页都读得清不关。"""
    t = str(text or "")
    if "关闭应用" in t and ("无响应" in t or "等待" in t):
        return "popup_unresponsive"
    if "无响应" in t and "是否将其关闭" in t:
        return "popup_unresponsive"
    if "优惠券" in t or "券福利" in t or "领取直播间优惠券" in t:
        return "popup_coupon"
    if any(k in t for k in PAY_KEYS):
        return "payment_page"
    if "网络异常" in t or "点击重试" in t:
        return "network_error"
    if not t.strip():
        return "empty_frame"
    if any(k in t for k in ("编辑主页", "编辑资料", "我的关注", "通知消息",
                            "设置", "隐私设置")):
        return "wrong_page"
    page = classify(t)
    if page == "feed":
        return "still_on_list"
    if page == "live":
        return "entered_live_room"
    if page == "profile":
        return "wrong_page"
    # Non-empty OCR with no recognisable page = picture exists but page
    # cannot be told apart: true unreadable (path2 candidate).
    return "unreadable"

def _record_force_stop_decision(dec, executed=False):
    """结构化强停事件落盘(供failure_rate_check计数, 不再搜日志文字)。"""
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        path = os.path.join(LOG_DIR, f"force-stop-events-{datetime.datetime.now():%Y%m%d}.jsonl")
        row = {"ts": iso(), "ts_epoch": time.time(), "src": "watchdog",
               "entry_point": dec.get("entry_point"), "action": dec.get("action"),
               "close_douyin": bool(dec.get("close_douyin")),
               "executed": bool(executed),
               "execution_method": dec.get("execution_method"),
               "path": dec.get("path"), "category": dec.get("category"),
               "reason": dec.get("reason")}
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception as e:
        clog("force_stop_event_write_fail", str(e))

def _unreadable_streak_path():
    return os.path.join(STATE_DIR, "watchdog_unreadable.json")

def _load_unreadable_streak():
    try:
        with open(_unreadable_streak_path(), encoding="utf-8") as fh:
            return int(json.load(fh).get("streak") or 0)
    except Exception:
        return 0

def _save_unreadable_streak(streak):
    try:
        _store("watchdog_unreadable.json",
               {"streak": int(streak), "updated_at": time.time()})
    except Exception:
        pass

def _navigate_following_live(actions):
    """我→关注→直播中 navigation proof after reopen. Feed/live alone
    is not proof. Returns True only on the following-live list."""
    steps = [("我", lambda l: l["text"].strip() == "我" and l["y"] > 1300),
             ("关注", lambda l: l["text"].strip() == "关注" and l["y"] < 700),
             ("直播中", lambda l: l["text"].startswith("直播")
              and 250 < l["y"] < 560)]
    for name, match in steps:
        try:
            _d, lines, text = ocr_page()
        except Exception:
            return False
        if "正在直播" in text and name != "我":
            actions.append("navigate following_live proven")
            return True
        hit = [l for l in lines if match(l)]
        if not hit:
            actions.append("navigate %s not found" % name)
            return False
        req_safe("/tap", {"x": int(hit[0]["x"]), "y": int(hit[0]["y"])})
        actions.append("navigate tap %s" % name)
        time.sleep(2)
    try:
        _d, _lines, text = ocr_page()
    except Exception:
        return False
    ok = "正在直播" in text
    actions.append("navigate following_live %s" % ("proven" if ok else "unproven"))
    return ok

def handle_stuck(found, text, now=None):
    mod = _stopguard()
    if mod is None:
        if not auto_attempt("page_stuck"): return False
        actions = ["back key"]; req_safe("/key", {"code": 4}); time.sleep(2)
        try: page = classify(ocr_page()[2])
        except Exception: page = "unknown"
        if page not in ("feed", "live"):
            actions.append("force-stop+relaunch douyin")
            adb("shell", "am", "force-stop", PKG); time.sleep(2)
            adb("shell", "monkey", "-p", PKG, "-c", "android.intent.category.LAUNCHER", "1", timeout=20)
            time.sleep(5)
            page = goto_target(actions)
        ok = page in ("feed", "live")
        if ok: auto_success("page_stuck"); resume_task(actions)
        alert("page_stuck", 2, found, actions, f"page_after={page} recovered={ok}",
              escalate=note_result("page_stuck", ok))
        return ok
    # batch2开: 前景优先分类, 不先Back消证据, 不预记决定计数。
    # 发现/决定只记录; 实际执行时才过共用故障账本计数(第6次禁止)。
    now = time.time() if now is None else now
    fault_record("close_douyin", "discovered", "watchdog_stuck",
                 category=_stuck_category(text), detail=str(text)[:120])
    guards, load_error = _guard_snapshot()
    ev = stop_state(now)
    guard_dec = mod.guard_protection(guards=guards, load_error=load_error, now=now)
    if guard_dec["protected"] or (ev is not None and not ev["can_launch"]):
        dec = mod.decide_force_stop(
            category=_stuck_category(text), entry_point="watchdog_stuck",
            unreadable_streak_before=_load_unreadable_streak(),
            guards=guards, guard_load_error=load_error, stop_state=ev, now=now)
        _record_force_stop_decision(dec, executed=False)
        fault_record("close_douyin", "decided", "watchdog_stuck",
                     category=dec.get("path") or dec.get("category"),
                     detail=dec.get("reason", ""))
        actions = [f"record_only guard={guard_dec['reason']} "
                   f"stop_blocking={(ev or {}).get('blocking_kind')} "
                   f"decision={dec['action']}:{dec['reason']}"]
        alert("page_stuck", 2, found, actions,
              "guarding_or_stop_record_only_no_close",
              escalate=note_result("page_stuck", False))
        return False
    # Fresh read WITHOUT Back: foreground popup evidence stays intact.
    lines2, text2, ocr_failed = [], "", False
    try:
        _d2, lines2, text2 = ocr_page()
    except Exception:
        ocr_failed = True
    eff_text = text2 if str(text2).strip() else text
    category = _stuck_category(eff_text)
    if ocr_failed and category == "unreadable":
        category = "network_error"
    button_xy = None
    if category == "popup_unresponsive":
        hit = [l for l in lines2 if str(l.get("text","")).strip()=="关闭应用"]
        button_xy = False
        if len(hit)==1 and all(type(hit[0].get(k)) in (int,float) and hit[0][k]>0 for k in ("x","y")):
            button_xy = (int(hit[0]["x"]), int(hit[0]["y"]))
    dec = mod.decide_force_stop(
        category=category, entry_point="watchdog_stuck",
        unreadable_streak_before=_load_unreadable_streak(),
        independent_failure=True, guards=guards,
        guard_load_error=load_error, stop_state=ev, now=now,
        button_xy=button_xy)
    _save_unreadable_streak(dec["unreadable_streak"])
    _record_force_stop_decision(dec, executed=False)
    fault_record("close_douyin", "decided", "watchdog_stuck",
                 category=dec.get("path") or dec.get("category"),
                 detail=dec.get("reason", ""))
    actions = [f"force_stop_decision action={dec['action']} path={dec['path']} "
               f"category={dec['category']} reason={dec['reason']}"]
    if not dec["close_douyin"]:
        fault_record("close_douyin", "result", "watchdog_stuck",
                     category=dec.get("category"),
                     detail="no_close:" + str(dec.get("reason")))
        ok = dec["action"] in ("go_next_room", "continue",
                               "continue_waiting")
        if ok:
            fault_record("close_douyin", "recovered", "watchdog_stuck",
                         category=dec.get("category"))
            resume_task(actions)
        alert("page_stuck", 2, found, actions,
              f"no_close category={dec['category']} recovered={ok}",
              escalate=note_result("page_stuck", ok))
        return ok
    # 执行前复核守房+停令; 复核中止不计数(未实际执行)。
    guards2, load_error2 = _guard_snapshot()
    ev2 = stop_state(now)
    if mod.guard_protection(guards=guards2, load_error=load_error2,
                            now=now)["protected"] or \
            (ev2 is not None and not ev2["can_launch"]):
        actions.append("close_aborted_guard_or_stop_recheck_no_count")
        fault_record("close_douyin", "result", "watchdog_stuck",
                     category=dec.get("path"), detail="aborted_recheck")
        alert("page_stuck", 2, found, actions,
              "close_aborted_on_recheck_no_execution_count",
              escalate=note_result("page_stuck", False))
        return False
    def recheck():
        rows,err=_guard_snapshot()
        return (not mod.guard_protection(guards=rows,load_error=err)["protected"]
                and bool((stop_state(time.time()) or {}).get("can_launch")))
    def close_action():
        if dec.get("execution_method")=="tap_close_app":
            return req_safe("/tap", {"x": int(button_xy[0]), "y": int(button_xy[1])})
        adb("shell","am","force-stop",PKG)
        return {"ok":True,"dispatched":True}
    led=_fault_ledger().FaultLedger(os.path.join(STATE_DIR,"fault-ledger.json"))
    if not led.run_close(fault_id_for("close_douyin",dec.get("path")),"watchdog_stuck",close_action,recheck):
        actions.append("fault_limit_6th_execution_prohibited_or_unconfirmed")
        alert("page_stuck",2,found,actions,"close_blocked_or_unknown",escalate=True)
        return False
    actions.append(dec.get("execution_method"))
    time.sleep(3 if dec.get("execution_method")=="tap_close_app" else 2)
    guards3, error3 = _guard_snapshot()
    stops3 = stop_state(time.time())
    if mod.guard_protection(guards=guards3, load_error=error3)["protected"] or not (stops3 or {}).get("can_launch"):
        return False
    adb("shell", "monkey", "-p", PKG, "-c", "android.intent.category.LAUNCHER", "1", timeout=20)
    time.sleep(5)
    _record_force_stop_decision(dec, executed=True)
    ok = _navigate_following_live(actions)
    fault_record("close_douyin", "result", "watchdog_stuck",
                 category=dec.get("path"),
                 detail="reopen_navigate_following_live=%s" % ok)
    if ok:
        fault_record("close_douyin", "recovered", "watchdog_stuck",
                     category=dec.get("path"))
        resume_task(actions)
    alert("page_stuck", 2, found, actions,
          f"reopen_following_live={ok} recovered={ok}",
          escalate=note_result("page_stuck", ok))
    return ok

def handle_log_stale(found, act_age, brw_age):
    if hands_off() or not auto_attempt("log_stale"): return False
    actions = [f"actions_age={int(act_age)}s browse_age={int(brw_age)}s"]
    try: _, lines, text = ocr_page()
    except Exception as e:
        alert("log_stale", 3, found, actions, f"ocr fail {e}", escalate=note_result("log_stale", False)); return False
    page = classify(text); actions.append(f"page={page}")
    if page == "payment":
        ok = handle_payment(found, lines, text)
        alert("log_stale", 3, found, actions, f"via payment handler ok={ok}"); return ok
    if page == "unknown":
        ok = handle_stuck(found, text)
        alert("log_stale", 3, found, actions, f"via stuck handler ok={ok}"); return ok
    # normal page but program dead: restart owner, verify log advances
    today = f"{datetime.datetime.now():%Y%m%d}"
    before = log_age(f"browse-{today}.jsonl") if _stop_present_for_log() else log_age(f"actions-{today}.jsonl")
    resume_task(actions)
    ok = False
    for _ in range(9):
        time.sleep(5)
        age = log_age(f"browse-{today}.jsonl") if _stop_present_for_log() else log_age(f"actions-{today}.jsonl")
        if age < before: ok = True; break
    if _outage_active():
        clog("runner_resume_attempt", f"等待业务证据 log_advancing={ok}")
        return ok
    if ok: auto_success("log_stale")
    alert("log_stale", 3, found, actions, f"log_advancing={ok}", escalate=note_result("log_stale", ok))
    return ok
_last_sig = None; _sig_since = 0; _pending_after_guard = None
def _with_maintenance_lock(fn, *args, **kwargs):
    global _current
    if DeviceLock is None:
        return False
    if _current is not None:
        return fn(*args, **kwargs)
    lk = DeviceLock("watchdog", maintenance=True)
    ok, reason = lk.acquire(wait_s=0)
    if not ok:
        clog("maintenance_lock_denied", reason)
        return False
    _current = lk
    try:
        try:
            return fn(*args, **kwargs)
        finally:
            _current = None
            lk.release()
    except LockLost:
        alert("DEVICE_LOCK_LOST", 4, iso(), [], "maintenance stopped")
        return False


def maintenance_lock_active(lk, now=None):
    if lk and lk.get("_invalid"): return True
    """维护/查通知等他人持锁且心跳新鲜(或未过维护期限): runner拉起也拿不到锁。
    2026-12-15 14:54-15:01 qier-stderr维护持锁期间看门狗反复resume
    FudaiRunner空转失败并误报no_maintenance_lock; 应等锁释放后下一轮巡检再拉起。
    持锁进程已死或心跳过期且过维护期限 -> False, 走正常拉起+告警路径。"""
    if not lk or lk.get("owner") in (None, "runner", "watchdog"):
        return False
    now = now or time.time()
    # 2026-12-17 04:48: cloud maintenance owner holds lock with pid=0 (no Windows pid);
    # pid_alive(0)=False made watchdog clear its stop and resume runner mid-maintenance.
    # pid<=0 = cloud holder: judge by heartbeat/lease. Dead local pid still resumes at once.
    try:
        _cloud = int(lk.get("pid") or 0) <= 0
    except Exception:
        _cloud = True
    if not _cloud and not pid_alive(lk.get("pid"), lk.get("started_at")):
        return False
    try:
        hb_age = now - float(lk.get("heartbeat_at") or 0)
    except Exception:
        hb_age = 1e9
    if hb_age <= 20:
        return True
    try:
        deadline = float(lk.get("maintenance_deadline") or 0)
    except Exception:
        deadline = 0
    if _cloud:
        try:
            lease = float(lk.get("lease_expiry") or 0)
        except Exception:
            lease = 0
        return bool((lease and now <= lease) or (not lease and deadline and now <= deadline and hb_age <= 90))
    return bool(deadline and now <= deadline)
def resume_dead_runner(found, act_age, brw_age, wait_cap_s=200):
    """runner进程已死时直接拉起: 不拿维护锁、不碰手机。
    2026-12-15 10:35实测: 队列临近开奖时维护锁被拒, 死掉的runner没人拉起,
    队列轮次过期。拉起runner正是救队列, 不能被守房/临近开奖保护挡住;
    守房中(page_review已提前返回)不走这里。返回True=已处理。"""
    if hands_off():
        clog("hands_off_no_resume", "用户停令/维护暂停/任务状态在, 不拉起")
        return True
    if organize_blocks_resume():
        clog("organize_window_no_resume", "整理阶段runner停抽待命/未运行属正常, 不拉起抽奖, 恢复时间后自动恢复")
        return True
    try:
        lk = read_lock() if DeviceLock is not None else None
    except Exception:
        lk = None
    if lk and lk.get("owner") == "runner" and pid_alive(lk.get("pid"), lk.get("started_at")):
        return False  # runner还活着只是日志停更, 走原维护锁路径读屏处理
    if maintenance_lock_active(lk):
        # 维护持锁期间不拉起(拉起也拿不到设备锁只会空转误报), 等锁释放后立刻拉起,
        # 不等下一轮30秒巡检; 最多等200秒防维护锁死不放把看门狗拖死。
        clog("maintenance_lock_active_skip_resume",
             f"owner={lk.get('owner')} pid={lk.get('pid')} actions_age={int(act_age)}s; wait lock release then resume immediately")
        waited = 0
        while waited < wait_cap_s:
            time.sleep(5); waited += 5
            try:
                lk = read_lock() if DeviceLock is not None else None
            except Exception:
                lk = None
            if not maintenance_lock_active(lk):
                break
        if maintenance_lock_active(lk):
            clog("maintenance_lock_still_active_skip_resume",
                 f"owner={lk.get('owner')} pid={lk.get('pid')} waited={waited}s; resume next review")
            return True
        clog("maintenance_lock_released_resume_now", f"waited={waited}s; resume runner now")
        if lk and lk.get("owner") == "runner" and pid_alive(lk.get("pid"), lk.get("started_at")):
            return False  # 等待期间runner已被人拉起, 不重复拉
    actions = [f"actions_age={int(act_age)}s browse_age={int(brw_age)}s",
               "runner_dead_resume_no_maintenance_lock"]
    today = f"{datetime.datetime.now():%Y%m%d}"
    stop = _stop_present_for_log()
    before = log_age(f"browse-{today}.jsonl") if stop else log_age(f"actions-{today}.jsonl")
    if not auto_attempt("log_stale"):
        return True
    if not resume_task(actions):
        auto_success("log_stale")  # 没真拉起(门禁/时段)不算处理次数
        # 两条标准不满足=小米安静不管, 日志停更是预期, 不报log_stale告警
        clog("xiaomi_gate", "两条标准不满足, 安静不管, 不报日志停更告警")
        return True
    ok = False
    for _ in range(9):
        time.sleep(5)
        age = log_age(f"browse-{today}.jsonl") if _stop_present_for_log() else log_age(f"actions-{today}.jsonl")
        if age < before: ok = True; break
    if _outage_active():
        clog("runner_resume_attempt", f"等待业务证据 log_advancing={ok}")
        return True
    if ok: auto_success("log_stale")
    alert("log_stale", 3, found, actions, f"log_advancing={ok}", escalate=note_result("log_stale", ok))
    return True
_last_rate_check = [0]
def failure_rate_check(now=None):
    """失败率阈值告警(2026-12-18): 近1小时确认失败率>50%且样本>=6, 或退房强停>=3次,
    记录+告警报人; 降级=核验失败不重复点/状态不明守房(现行), 不自动改参数。
    日志停>3分钟自动重启验证由page_review act_age>120既有路径负责。
    batch2开: 强停计数改读结构化事件force-stop-events-*.jsonl的close_douyin字段,
    不再搜结果文字(没有强停/延后强停曾误数); 关走旧文字计数。"""
    now = now or time.time()
    if now - _last_rate_check[0] < 600:
        return None
    _last_rate_check[0] = now
    today = f"{datetime.datetime.now():%Y%m%d}"
    path = os.path.join(LOG_DIR, f"actions-{today}.jsonl")
    ok = bad = forcestop = 0
    batch2 = _stopguard() is not None
    try:
        for line in open(path, encoding="utf-8"):
            try:
                r = json.loads(line)
                ts = datetime.datetime.fromisoformat(r.get("ts_end", "")).timestamp()
            except Exception:
                continue
            if now - ts > 3600:
                continue
            res = str(r.get("result", ""))
            if r.get("action") == "确认" and "参加成功" in res: ok += 1
            if r.get("action") == "确认" and "未确认" in res: bad += 1
            if not batch2 and "强停" in res and r.get("action") in ("退房", "通道断恢复"): forcestop += 1
    except Exception:
        if not batch2:
            return None
    if batch2:
        for day_offset in (0, 86400):
            name = datetime.datetime.fromtimestamp(now - day_offset).strftime(
                "force-stop-events-%Y%m%d.jsonl")
            try:
                for line in open(os.path.join(LOG_DIR, name), encoding="utf-8"):
                    try:
                        r = json.loads(line)
                        ts = float(r.get("ts_epoch") or
                                   datetime.datetime.fromisoformat(r.get("ts", "")).timestamp())
                    except Exception:
                        continue
                    if now - ts <= 3600 and r.get("close_douyin") is True \
                            and r.get("executed") is True:
                        forcestop += 1
            except Exception:
                continue
    total = ok + bad
    if (total >= 6 and bad / total > 0.5) or forcestop >= 3:
        alert("failure_rate", 3, iso(), [f"confirm_ok={ok} confirm_bad={bad} forcestop_1h={forcestop}"],
              "记录+降级核验不重复点, 报人确认", escalate=True)
        return {"ok": ok, "bad": bad, "forcestop": forcestop}
    return {"ok": ok, "bad": bad, "forcestop": forcestop}

def page_review():
    global _last_sig, _sig_since, _pending_after_guard
    if hands_off():
        return  # 用户停令/维护暂停/查结果等任务状态: 先认状态, 不读屏不打断
    today = f"{datetime.datetime.now():%Y%m%d}"
    act_age = log_age(f"actions-{today}.jsonl"); brw_age = log_age(f"browse-{today}.jsonl")
    if (in_gap_window() or in_night_gap_window()) and not guarding() and not _pj_future():
        # 中间/待命时段runner待命(+刷视频设备), 日志间隔长正常不读屏不告警; 真死了才拉起待命
        try:
            lk = read_lock() if DeviceLock is not None else None
        except Exception:
            lk = None
        if not (lk and lk.get("owner") == "runner" and pid_alive(lk.get("pid"), lk.get("started_at"))):
            resume_dead_runner(iso(), act_age, brw_age)
        return
    if not in_active_window(browse_age_s=brw_age, guard=guarding()):
        return  # off-hours: no alerts, do not touch phone
    guard = guarding(); runner_active = act_age < 90
    try: failure_rate_check()
    except Exception: pass
    if guard and _pj_future() and DeviceLock is not None:
        # 仅重启已死的守房进程，活锁或维护锁由原函数判断，不走页面操作。
        if not _stop_present_for_log():
            resume_dead_runner(iso(), act_age, brw_age, wait_cap_s=0)
        return
    _lk = None
    try: _lk = read_lock() if DeviceLock is not None else None
    except Exception: pass
    _runner_dead = not (_lk and _lk.get("owner") == "runner" and pid_alive(_lk.get("pid"), _lk.get("started_at")))
    if _runner_dead and not guard and not hands_off():
        resume_dead_runner(iso(), act_age, brw_age, wait_cap_s=0); return
    if act_age > 120 and not guard:
        # 程序已停: 先拉起, 不让读屏失败/维护锁挡住拉起(08:59停8分43秒;
        # 2026-12-15 10:35队列临近开奖维护锁被拒, 死runner无人拉起)
        if not resume_dead_runner(iso(), act_age, brw_age):
            _with_maintenance_lock(handle_log_stale, iso(), act_age, brw_age)
        _last_sig = None; _sig_since = time.time(); return
    try: _, lines, text = ocr_page()
    except Exception as e: clog("page_review_ocr_fail", str(e)); return
    page = classify(text); sig = page_sig(text); now = time.time()
    if sig != _last_sig: _last_sig = sig; _sig_since = now
    same_s = now - _sig_since; found = iso()
    if guard:
        if page == "payment" or same_s > 180:
            _pending_after_guard = (page, text[:150])
            clog("guard_anomaly_record_only", f"page={page} same={int(same_s)}s; handle after draw")
        return
    if _pending_after_guard:
        clog("guard_anomaly_now_handling", str(_pending_after_guard)); _pending_after_guard = None
    if page == "payment" and not runner_active:
        _with_maintenance_lock(handle_payment, found, lines, text); _last_sig = None; _sig_since = now; return
    if page == "payment" and runner_active:
        clog("payment_page_runner_active", "runner owns screen; recheck next review"); return
    # 停更判定120秒(2026-12-14 12:25: 旧180秒+60秒巡检, 发现时已停238秒两轮过期;
    # 守房由guarding()提前返回保护, 非守房正常动作间隔<60秒)
    if act_age > 120 and brw_age > 120:
        if not resume_dead_runner(found, act_age, brw_age):
            _with_maintenance_lock(handle_log_stale, found, act_age, brw_age)
        _last_sig = None; _sig_since = now; return
    if same_s > 180 and page not in ("feed",) and not runner_active:
        _with_maintenance_lock(handle_stuck, found, text); _last_sig = None; _sig_since = now; return
def _read_outage():
    try:
        with open(os.path.join(STATE_DIR, "adb_outage.json"), encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return {}

def _outage_active():
    return _read_outage().get("phase") in ("pending", "alerted", "awaiting_business")

def _store(name, obj):
    path = os.path.join(STATE_DIR, name)
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(path + ".tmp", path)

def _refused(detail):
    return bool(re.search(r"10061|refused|拒绝", detail, re.I))

def _note_refusal():
    s = _read_outage()
    if s and not s.get("refused"):
        s.update(refused=True, last_retry=time.time())
        _store("adb_outage.json", s)

def business_after(since, now):
    # ts_start 和 ts_end 必须都属于新健康区间，拒绝旧动作补写、列表和启动心跳。
    for t in (now, now - 86400):
        name = datetime.datetime.fromtimestamp(t).strftime("actions-%Y%m%d.jsonl")
        try:
            with open(os.path.join(LOG_DIR, name), "rb") as fh:
                fh.seek(0, 2)
                fh.seek(max(0, fh.tell() - 1048576))
                lines = fh.read().decode("utf-8", "replace").splitlines()
        except OSError:
            continue
        for raw in reversed(lines):
            try:
                r = json.loads(raw)
                start = datetime.datetime.fromisoformat(r["ts_start"]).timestamp()
                end = datetime.datetime.fromisoformat(r["ts_end"]).timestamp()
                if not since < start <= end <= now or r.get("mode") != "live": continue
                room, action, result = r["room"], r["action"], r["result"]
                if not room or room in ("列表页", "通道", "主页推荐", "查房", "汇总"): continue
                secs = r.get("countdown_s")
                panel = (action == "读奖品倒计时" and type(secs) is int and 0 < secs <= 3600
                         and abs(datetime.datetime.fromisoformat(r["draw_at"]).timestamp() - start - secs) <= 5)
                joined = action == "确认" and result.startswith(("参加成功 ", "面板已全部达成, 参加成功 ")) and r.get("draw_at")
                if joined:
                    joined = end < datetime.datetime.fromisoformat(r["draw_at"]).timestamp() <= end + 3600
                guard = action == "守房/开奖" and result.startswith(("未中奖（弹窗读到）", "弹窗含中奖字样需核实"))
                patrol = action == "等图标" and result.startswith("发现[") and r.get("icon_first_seen_s") is not None
                if panel or joined or guard or patrol:
                    return {"ts": end, "room": room, "action": action, "code_ver": r.get("code_ver")}
            except (ValueError, TypeError, AttributeError, KeyError, OverflowError):
                continue

def outage_tick(ok_adb, ok_bridge, detail, expected, now=None):
    """先持久化断档事件，再写告警日志和升级文件。桥在线仅开始新的业务观察区间。"""
    now = time.time() if now is None else now
    s = _read_outage()
    old = dict(s)
    event = None
    if not ok_adb:
        if s.get("phase") not in ("pending", "alerted", "awaiting_business"):
            if not expected: return {}
            s = dict(incident_id=cfg().get("device_id","device")+"-"+uuid.uuid4().hex,
                     phase="pending", first_seen=now, events=[])
        if _refused(str(detail.get("adb_err","")) + str(detail.get("adb",""))):
            s["refused"] = True
        if s["phase"] == "awaiting_business":
            s.update(phase="alerted", healthy_since=None)
        if s["phase"] == "pending" and not expected:
            s = {}
        elif s["phase"] == "pending" and now - s["first_seen"] >= 60:
            s.update(phase="alerted", opened_at=now)
            event = "adb_outage"
    elif s.get("phase") == "pending":
        s = {}
    elif s.get("phase") in ("alerted", "awaiting_business"):
        if not ok_bridge:
            s.update(phase="alerted", healthy_since=None)
        elif s["phase"] == "alerted":
            s.update(phase="awaiting_business", healthy_since=now)
        else:
            evidence = business_after(s["healthy_since"], now)
            if evidence:
                s.update(phase="recovered", recovered_at=now, evidence=evidence)
                event = "adb_outage_recovered"
    if event:
        row = dict(ts=iso(), incident_id=s["incident_id"], kind=event, src="watchdog",
                   first_seen=s["first_seen"], escalate=event == "adb_outage", delivery="pending_muse")
        if row["escalate"]:
            row["failure"] = "port_refused" if s.get("refused") else "adb_down"
            row["operator_action"] = "请检查手机连接，若 5555 不监听，请插数据线重新开启无线 ADB。"
        else:
            row["evidence"] = s["evidence"]
        s["events"].append(row)
    if s != old: _store("adb_outage.json", s)
    if event:
        name = datetime.datetime.fromtimestamp(now).strftime("alerts-%Y%m%d.jsonl")
        with open(os.path.join(LOG_DIR, name), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        if row["escalate"]: _store("escalation.json", row)
    return s

def monitor_outage(ok_adb, ok_bridge, detail):
    try:
        today = f"{datetime.datetime.now():%Y%m%d}"
        guard = guarding()
        drawing = guard or log_age(f"actions-{today}.jsonl") <= 180
        expected = (in_active_window(guard=guard) and (drawing or not cfg().get("four_conditions"))
                    and not hands_off()
                    and not (DeviceLock and maintenance_lock_active(read_lock())))
        return outage_tick(ok_adb, ok_bridge, detail, expected)
    except Exception as exc:
        clog("outage_error", str(exc))
        return {}

def retry_due(s):
    if time.time() - s.get("last_retry", 0) < 300: return False
    s["last_retry"] = time.time()
    _store("adb_outage.json", s)
    return True

if __name__ == "__main__":
    last = None; fails = 0; heals = 0; last_review = 0
    try: process_status()
    except Exception: pass
    clog("watchdog_start", f"pid={os.getpid()} {VERSION} graded L1payment L2stuck L3logstale L4channel L5guard-record review=60s")
    while True:
        if not refresh_profile() or lock_fault():
            time.sleep(30)
            continue
        try:
            maybe_restore_original()
        except Exception as e:
            clog("display_profile_err", str(e))
        ok_adb, ok_bridge, detail = probe(); state = (ok_adb, ok_bridge)
        incident = monitor_outage(ok_adb, ok_bridge, detail)
        if state != last:
            clog("probe_state", f"adb={ok_adb} bridge={ok_bridge} {detail}"); last = state
        if ok_adb and ok_bridge:
            fails = 0; heals = 0
            if time.time() - last_review >= 30:
                last_review = time.time()
                try: page_review()
                except Exception as e: clog("page_review_err", str(e))
        else:
            # 通道探活失败时page_review不跑, 停更拉起不能被通道故障挡住
            _t = f"{datetime.datetime.now():%Y%m%d}"
            _act_age = log_age(f"actions-{_t}.jsonl")
            _drawing = _act_age <= 180 or guarding()
            if hands_off():
                fails = 0; time.sleep(30); continue
            _lk2 = None
            try: _lk2 = read_lock() if DeviceLock is not None else None
            except Exception: pass
            _dead2 = not (_lk2 and _lk2.get("owner") == "runner" and pid_alive(_lk2.get("pid"), _lk2.get("started_at")))
            if ((_act_age > 180 or _dead2) and not guarding() and (ok_adb or not incident or (not incident.get("refused") and "last_resume" not in incident))):
                # 走resume_dead_runner统一入口: 维护持锁时等释放再拉, 不许探活失败分支绕锁反复拉起
                if incident and not ok_adb:
                    incident["last_resume"] = time.time()
                    try: _store("adb_outage.json", incident)
                    except OSError as e: clog("outage_write_error", str(e))
                resume_dead_runner(iso(), _act_age, log_age(f"browse-{_t}.jsonl"))
                clog("stale_resume_probe_fail", "probe fail + log stale>180, via resume_dead_runner")
            fails += 1
            _today = f"{datetime.datetime.now():%Y%m%d}"
            if fails >= 2 and not in_active_window(browse_age_s=log_age(f"browse-{_today}.jsonl"), guard=guarding()):
                clog("channel_offhours_no_heal", f"adb={ok_adb} bridge={ok_bridge}; off-hours, heal deferred to active window")
                fails = 0
            elif fails >= 2 and DeviceLock is not None and maintenance_lock_active(read_lock()):
                clog("maintenance_lock_active_skip_heal", f"adb={ok_adb} bridge={ok_bridge}; maintenance owner operating, heal deferred")
                fails = 0
            elif fails >= 2 and guarding():
                clog("heal_deferred_guarding", f"adb={ok_adb} bridge={ok_bridge}; 守房中不重启通道, 开奖后再修")
                fails = 0
            elif fails >= 2 and not _drawing and cfg().get("four_conditions"):
                # 没在抽=两条标准不满足安静不管, 低频探活等插电, 不告警不kill-server
                try: _with_maintenance_lock(quiet_reconnect, ok_adb, ok_bridge)
                except Exception as e: clog("quiet_reconnect_err", str(e))
                fails = 0; last = None
            elif fails >= 2 and not ok_adb and incident.get("refused"):
                # 已确认端口拒绝，避免重启公共服务；仍定期重连以发现插线恢复。
                try:
                    if retry_due(incident): _with_maintenance_lock(quiet_reconnect, False, ok_bridge)
                except Exception as e: clog("outage_retry_err", str(e))
                fails = 0
            elif fails >= 2:
                heals += 1
                try: _with_maintenance_lock(heal_channel, ok_adb, ok_bridge, attempt=heal_attempt_for(heals))
                except Exception as e: clog("heal_err", str(e))
                fails = 0; last = None
        time.sleep(30)
