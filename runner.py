# -*- coding: utf-8 -*-
"""FudaiRunner v1 (2026-12-13): Windows-local execution loop.
Windows=server/executor, Muse=brain. All actions JSONL-logged on disk.
Modes: readonly (check rooms, never join) / live (join+stay). Config re-read each loop.
"""
if __name__ == "__main__":
    from config_check import preflight
    preflight(__file__)

import json, time, re, random, datetime, os, sys, hashlib, subprocess, urllib.request, traceback
import uuid
import math
import threading
import collections
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from functools import wraps

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # shared code: root = parent of runner/
RUNNER_DIR = os.path.join(ROOT, "runner")
LOG_DIR = os.path.join(ROOT, "logs")
STATE_DIR = os.path.join(ROOT, "state")
SHOT_DIR = os.path.join(ROOT, "shots")
for d in (RUNNER_DIR, LOG_DIR, STATE_DIR, SHOT_DIR):
    os.makedirs(d, exist_ok=True)

# --- 68/69 停令统一判定(maint/watchdog/runner 三处同语义, 改一处须同步三处) ---
# 文件: stop-user.json=用户停令, stop-maint.json=维护暂停, stop=旧格式(按kind归类,
# 无kind时有deadline/task_id算维护, 否则算用户, 空/读不懂算用户=宁停不误恢复)。
# 用户 mode: timed=到deadline自动结束; next_period=到下一黄金时段开始(08:00/20:00)
#   自动结束(deadline缺失时按started_at推算); condition/缺失/未知=条件停, 永不自动
#   过期, 只能resume --user解除。timed/next_period但deadline读不懂=仍生效(不误恢复)。
# 维护: deadline>now生效; deadline缺失/读不懂=仍生效; 过期才可清。
def _parse_ts(v):
    try: return float(v)
    except Exception:
        try: return datetime.datetime.fromisoformat(str(v)).timestamp()
        except Exception: return 0
def _norm_stop_mode(m):
    m = str(m or "").strip().lower()
    if m in ("timed", "deadline", "duration"): return "timed"
    if m in ("next_period", "next_golden", "next"): return "next_period"
    return "condition"
def _next_golden_start(from_epoch):
    c = (globals().get('CFG') or {})
    starts = []
    for key, dflt in (("organize_end", "08:00"), ("gap_end", "20:00")):
        try:
            h, mi = str(c.get(key, dflt)).split(":"); starts.append((int(h), int(mi)))
        except Exception:
            starts.append((8, 0) if key == "organize_end" else (20, 0))
    base = datetime.datetime.fromtimestamp(from_epoch).astimezone()
    cands = []
    for add in (0, 1):
        for h, mi in starts:
            cands.append((base + datetime.timedelta(days=add)).replace(
                hour=h, minute=mi, second=0, microsecond=0).timestamp())
    return min(x for x in cands if x > from_epoch)
def _stop_entries():
    out = []
    for name, forced in (("stop-user.json", "user"), ("stop-maint.json", "maintenance"),
                         ("stop", None)):
        path = os.path.join(STATE_DIR, name)
        if not os.path.exists(path): continue
        try:
            raw = open(path, encoding="utf-8").read().strip()
            meta = json.loads(raw) if raw else {}
        except Exception:
            meta = {}
        if not isinstance(meta, dict): meta = {}
        kind = forced or meta.get("kind")
        if kind not in ("user", "maintenance"):
            kind = "maintenance" if (meta.get("deadline") or meta.get("task_id")) else "user"
        deadline = _parse_ts(meta.get("deadline"))
        mode = _norm_stop_mode(meta.get("mode")) if kind == "user" else None
        if kind == "user" and mode == "next_period" and not deadline:
            started = _parse_ts(meta.get("started_at"))
            deadline = _next_golden_start(started) if started else 0
        out.append({"file": name, "kind": kind, "meta": meta, "mode": mode,
                    "deadline": deadline, "task_id": meta.get("task_id")})
    return out
def _entry_active(e, now=None):
    now = time.time() if now is None else now
    if e["kind"] == "user" and e["mode"] == "condition": return True
    return not e["deadline"] or e["deadline"] > now
def _entry_expired(e, now=None):
    now = time.time() if now is None else now
    if e["kind"] == "user" and e["mode"] == "condition": return False
    return bool(e["deadline"]) and e["deadline"] <= now
def _active_stops(now=None):
    return [e for e in _stop_entries() if _entry_active(e, now)]
def stop_active(now=None):
    """任一生效停令(用户优先但合并判定): runner/watchdog都认三处文件。"""
    return bool(_active_stops(now))

def code_ver():
    try:
        return hashlib.sha256(open(os.path.abspath(__file__), "rb").read()).hexdigest()[:8]
    except Exception:
        return "unknown"
CODE_VER = code_ver()

def now_dt():
    return datetime.datetime.now().astimezone()
def iso(t=None):
    return datetime.datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds") if t else now_dt().isoformat(timespec="seconds")
def day():
    return now_dt().strftime("%Y%m%d")

def _journal(stream, event, **fields):
    # Also usable at import before CFG, before device lock and without write_status.
    try:
        item = dict(ts=now_dt().isoformat(timespec="milliseconds"), event=event,
                    code_ver=CODE_VER, **fields)
        with open(os.path.join(LOG_DIR, f"{stream}-{day()}.jsonl"), "a", encoding="utf8") as f:
            f.write(json.dumps(item, ensure_ascii=False, default=str) + "\n")
    except Exception as exc:
        try: print("LOG_WRITE_FAILED", stream, event, type(exc).__name__, flush=True)
        except Exception: pass


def _alert(kind, **fields):
    _journal("alerts", kind, kind=kind, escalate=True, src="runner", **fields)


from config_check import validate as validate_profile
_config_notice = None
_last_config = None


def load_config():
    global _config_notice, _last_config
    cfg = {"mode": "readonly", "run_minutes": 10, "max_joins": 3,
           "device": "", "bridge": "", "device_id": "", "bridge_token_script": "",
           "low_value_gate": True,  # 2026-12-19用户: iPhone大于红米双台一致, 除非红米马上抽且iPhone还有5分钟 "four_conditions": False, "display_profile": False,
           "gap_browse": False, "geometry": {},
           "return_lead_s": 300, "join_at_s": 180, "icon_wait_s": 30, "all_prizes": False,
           "icon_wait_extend_s": 0,
           "organize_start": "03:00", "organize_end": "08:00",
           "gap_start": "15:00", "gap_end": "20:00", "night_gap_start": "01:30", "night_gap_end": "03:00",
           "a_rooms": ["刘媛媛", "遥发服装", "国岳", "潮爸老刘", "马帅归来", "野区灌注上", "Gik",
                       "陈伯", "旭旭宝宝", "陈泽", "四火姐姐", "孙坚", "富牛牛", "董先生",
                       "小小101", "贾乃亮", "巴图", "彩虹夫妇", "郭小胖", "陈三废", "朱瓜瓜",
                       "琦儿", "王一楠", "广东夫妇", "骆王宇", "罗拉", "秦磊", "张白鸽", "绽家囤货", "高芋芋"],
           "skip_rooms": ["森觅美学"]}
    path = os.path.join(RUNNER_DIR, "config.json")
    error = None
    try:
        with open(path, encoding="utf-8-sig") as f:
            raw = json.load(f)
        validate_profile(raw, ROOT, _last_config)
        cfg.update(raw)
        _last_config = cfg
    except Exception as exc:
        error = type(exc).__name__
        if _last_config is not None:
            cfg = _last_config
    effective = {k: cfg.get(k) for k in (
        "device_id", "mode", "return_lead_s", "join_at_s", "icon_wait_s",
        "icon_wait_extend_s",
        "run_minutes", "max_joins", "all_prizes", "four_conditions", "display_profile")}
    for gate in ("four_conditions", "display_profile"):
        effective[gate] = bool(cfg.get(gate))
    if _last_config is None:
        effective = {"operation": "disabled"}
    signature = (path, error, effective)
    if signature != _config_notice:
        if error:
            _alert("CONFIG_LOAD_FAILED", path=path, error=error, effective=effective)
        _journal("channel", "CONFIG_EFFECTIVE", path=path, error=error, effective=effective)
        _config_notice = signature
    return cfg
CFG = load_config()

# --- device geometry (per-device config "geometry"; defaults = huawei measured) ---
GEO_DEFAULT = {"live_title_y": 150, "live_tab2_y": (300, 460),
               "room_min_y": 500, "exit_xy": (675, 100), "icon_y": (240, 320),
               "icon_fallback_xy": (45, 265), "popup_unresponsive_xy": (247, 1288),
               "popup_coupon_xy": (360, 1159), "popup_result_xy": (360, 1149)}
def geo(key):
    g = dict(GEO_DEFAULT); g.update(CFG.get("geometry") or {})
    return g[key]

# --- 2026-12-19用户: 凌晨03:00后全部手机停抽进整理阶段, 暂按08:00恢复抽奖 ---
def _hhmm_min(s, default):
    try:
        h, m = str(s).split(":"); return int(h) * 60 + int(m)
    except Exception:
        return default
def in_organize_window(dt=None, cfg=None):
    cfg = CFG if cfg is None else cfg
    start = _hhmm_min(cfg.get("organize_start", "03:00"), 180)
    end = _hhmm_min(cfg.get("organize_end", "08:00"), 480)
    if start == end:
        return False
    dt = dt or now_dt(); cur = dt.hour * 60 + dt.minute
    return start <= cur < end if start < end else (cur >= start or cur < end)
def organize_gate(dt=None, cfg=None, guard=None, pj=None, now_epoch=None):
    """allow=可巡房/参加新轮; guard_finish=整理阶段只守03:00前已参加/可能已参加到开奖不退;
    organize_wait=整理阶段不巡房/不参加新轮/不返房/不刷视频, 待命到organize_end自动恢复。"""
    if not in_organize_window(dt, cfg):
        return "allow"
    now_epoch = time.time() if now_epoch is None else now_epoch
    for st in (guard, pj):
        try:
            if st and (st.get("state") == "unknown" or float(st.get("draw_epoch") or 0) > now_epoch):
                return "guard_finish"
        except Exception:
            pass
    return "organize_wait"

# --- 2026-12-19用户15:32: 两个黄金时段中间15:00-20:00不抽, 心跳关闭, 华为每半小时刷3个短视频看评论 ---
def _in_window(cur, start, end):
    if start == end:
        return False
    return start <= cur < end if start < end else (cur >= start or cur < end)
def in_gap_window(dt=None, cfg=None):
    # 停抽待命窗: 中间15:00-20:00 + 2026-12-19用户定01:30-03:00不抽待命到03:00整理
    cfg = CFG if cfg is None else cfg
    dt = dt or now_dt(); cur = dt.hour * 60 + dt.minute
    return (_in_window(cur, _hhmm_min(cfg.get("gap_start", "15:00"), 900), _hhmm_min(cfg.get("gap_end", "20:00"), 1200))
            or _in_window(cur, _hhmm_min(cfg.get("night_gap_start", "01:30"), 90), _hhmm_min(cfg.get("night_gap_end", "03:00"), 180)))
def gap_label(dt=None, cfg=None):
    cfg = CFG if cfg is None else cfg
    dt = dt or now_dt(); cur = dt.hour * 60 + dt.minute
    if _in_window(cur, _hhmm_min(cfg.get("night_gap_start", "01:30"), 90), _hhmm_min(cfg.get("night_gap_end", "03:00"), 180)):
        return f"{cfg.get('night_gap_start', '01:30')}-{cfg.get('night_gap_end', '03:00')}"
    return f"{cfg.get('gap_start', '15:00')}-{cfg.get('gap_end', '20:00')}"
def gap_gate(dt=None, cfg=None, guard=None, pj=None, now_epoch=None):
    """allow=可抽; guard_finish=中间时段只守15:00前已参加/可能已参加到开奖不退, 不参加新轮;
    gap_wait=中间时段不巡房/不参加/不返房, 华为每半小时刷3个短视频, 20:00自动恢复。"""
    if not in_gap_window(dt, cfg):
        return "allow"
    now_epoch = time.time() if now_epoch is None else now_epoch
    for st in (guard, pj):
        try:
            if st and (st.get("state") == "unknown" or float(st.get("draw_epoch") or 0) > now_epoch):
                return "guard_finish"
        except Exception:
            pass
    return "gap_wait"
def gap_browse_slot(dt=None, cfg=None):
    """中间时段每30分钟一个刷视频槽(15:00/15:30/.../19:30), 不在时段返回None。纯函数。"""
    dt = dt or now_dt()
    if not in_gap_window(dt, cfg):
        return None
    return dt.strftime("%Y-%m-%d ") + f"{dt.hour:02d}:{(dt.minute // 30) * 30:02d}"
def gap_browse_due(state, dt=None, cfg=None, now_epoch=None):
    """本槽没刷完且不在失败重试等待内才到期; 错过的旧槽不堆积补刷。纯函数。"""
    slot = gap_browse_slot(dt, cfg)
    if not slot:
        return False
    state = state or {}
    if state.get("last_slot") == slot:
        return False
    now_epoch = time.time() if now_epoch is None else now_epoch
    return now_epoch >= float(state.get("retry_at") or 0)
GAP_BROWSE_STATE_PATH = os.path.join(STATE_DIR, "gap_browse_state.json")
def load_gap_browse_state():
    try:
        return json.load(open(GAP_BROWSE_STATE_PATH, encoding="utf-8"))
    except Exception:
        return {}
def save_gap_browse_state(state):
    try: _atomic_json(GAP_BROWSE_STATE_PATH, state)
    except Exception: pass


def load_token():
    t = os.environ.get("BRIDGE_TOKEN")
    if t: return t
    p = os.path.join(RUNNER_DIR, "token.txt")
    if os.path.exists(p):
        return open(p, encoding="utf-8").read().strip()
    # parse from bridge start script (never logged)
    try:
        s = open(CFG.get("bridge_token_script") or os.path.join(ROOT, "bridge", "start-bridge.ps1"), encoding="utf-8", errors="ignore").read()
        m = re.search(r"BRIDGE_TOKEN\s*=\s*'([^']+)'", s) or re.search(r'BRIDGE_TOKEN\s*=\s*"([^"]+)"', s)
        if m: return m.group(1)
    except Exception:
        pass
    return ""
TOKEN = load_token() if _last_config else ""
BASE = CFG["bridge"]

_ocr_seq = [0]
def _append(name, obj):
    # 写日志绝不许崩掉抽奖: 2026-12-15 15:13 actions文件被占用PermissionError,
    # 异常处理里再写日志又失败, 整进程退出停2分半。重试后仍写不进就落备用文件。
    line = json.dumps(obj, ensure_ascii=False, default=str) + "\n"
    path = os.path.join(LOG_DIR, f"{name}-{day()}.jsonl")
    for delay in (0, 0.1, 0.2, 0.4, 0.8, 1.6):
        if delay:
            time.sleep(delay)
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line)
            return True
        except OSError:
            continue
    try:
        with open(os.path.join(LOG_DIR, f"{name}-fallback-{day()}.jsonl"), "a", encoding="utf-8") as f:
            f.write(line)
    except OSError:
        try:
            print("LOG_WRITE_FAILED", name, line.strip(), flush=True)
        except Exception:
            pass
    return False

try:
    from log_throttle import LogThrottle, NEVER_THROTTLE as _NEVER_THROTTLE
    _THROTTLE = LogThrottle(window_s=60, error_window_s=10)
except Exception:
    _THROTTLE = None
    _NEVER_THROTTLE = set()

def alog(room, action, result, t0=None, **kw):
    # Gemini 2026-12-20: repeat-log throttle, key actions never throttled,
    # heartbeat (write_status) still updated when throttled.
    t1 = time.time()
    if t0 is None: t0 = t1
    emit, summaries = (True, [])
    if _THROTTLE is not None:
        try:
            emit, summaries = _THROTTLE.check(room, action, result, now=t1)
            if action in _NEVER_THROTTLE:
                summaries = summaries + _THROTTLE.flush(now=t1)
        except Exception:
            emit, summaries = True, []
    for s in summaries:
        _append("actions", {"ts_start": iso(t1), "ts_end": iso(t1), "dur_ms": 0,
                            "code_ver": CODE_VER, "mode": CFG.get("mode"), **s})
    obj = {"ts_start": iso(t0), "ts_end": iso(t1), "dur_ms": int((t1 - t0) * 1000),
           "room": room, "action": action, "result": result, "code_ver": CODE_VER,
           "mode": CFG.get("mode")}
    obj.update(kw)
    if emit:
        _append("actions", obj)
        print(obj["ts_start"], room, action, result, flush=True)
    else:
        obj["throttled"] = True
    write_status(room, action, result)
    return obj

def clog(event, detail):
    _append("channel", {"ts": iso(), "event": event, "detail": detail, "code_ver": CODE_VER})

def elog():
    env = {"ts": iso(), "code_ver": CODE_VER, "python": sys.version.split()[0],
           "device": CFG.get("device"), "mode": CFG.get("mode")}
    try:
        r = subprocess.run(["adb", "-s", CFG["device"], "shell", "getprop", "ro.product.model"],
                           capture_output=True, timeout=10)
        env["phone_model"] = r.stdout.decode(errors="ignore").strip()
        r = subprocess.run(["adb", "-s", CFG["device"], "shell", "dumpsys", "battery"],
                           capture_output=True, timeout=10)
        m = re.search(rb"level:\s*(\d+)", r.stdout)
        env["battery"] = int(m.group(1)) if m else None
        r = subprocess.run(["adb", "-s", CFG["device"], "shell", "date", "+%Y-%m-%d_%H:%M:%S"],
                           capture_output=True, timeout=10)
        env["phone_time"] = r.stdout.decode(errors="ignore").strip()
    except Exception as e:
        env["err"] = str(e)
    _append("env", env)
    return env

queue = []
GUARD = None  # {room, draw_epoch, prize, state}
LAST_PANEL_SLOT = None  # 最近打开福袋面板的图标槽位(x,y), 核验关/重开点同一槽位
COUPON_SLOTS = set()  # 误开优惠券的槽位x, 核验重开避开(D批)
stats = {"discovered": 0, "joined": 0, "join_remaining": [], "stay_secs": [], "missed": [], "rounds": []}
visited_at = {}
panelfail_streak = [0]
ui_unresolved_streak = [0]  # 2026-12-24用户定: 连续3次读不到就关闭抖音进程重开
# 2026-12-26用户定: 5分钟探活。华为抖音无响应弹窗挡54分钟, 列表标题
# 还在程序以为在列表页空转, 进房失败(ui_unresolved_list)又清零计数。
_last_business_progress = [time.time()]  # 最近一次真进房读清/参加
_entry_fail_streak = [0]  # 连续点4次仍在列表没进房
_last_probe_restart = [0.0]  # 探活重开10分钟内不重复
_last_probe_check = [0.0]
_panel_tap_budget = [6]  # 同轮首次打开+核验合算<=6, 首次预留核验
_panel_budgets = {}  # (room_key,draw_epoch)->剩余次数, 同轮返房不重置
_panel_budget_unknown = {}  # room_key->[剩余,开始时刻], 面板读到开奖再绑定
_panel_budget_current = [None]  # ("draw",room_key,draw)或("unknown",room_key)
_unconfirmed_streak = [0]
_verify_counted_rounds = []  # 已收尾计数的轮号, 同轮只计一次(83)
_fault_counts = {}  # fault->自动处理次数, 只在实际业务恢复时清(21)
_fault_alerted = set()  # 同一故障达5次只告警一次
nobag_count = {}
nobag_until = {}
# --- 2026-12-15四家审查汇总落地 ---
# 设备唯一操作权: 同一时间只许一个程序操作手机(device_lock.py协议)
sys.path.insert(0, RUNNER_DIR)
try:
    from device_lock import DeviceLock, read_lock, pid_alive, LockLost, GateBusy
except Exception:
    class LockLost(BaseException): pass
    DeviceLock = None
    read_lock = None
    pid_alive = None
try:
    import display_profile
except Exception:
    display_profile = None

if display_profile is not None:
    GateRevoked = display_profile.GateRevoked
    GateUnknownTimeout = display_profile.GateUnknownTimeout
else:
    class GateRevoked(BaseException):
        pass
    class GateUnknownTimeout(BaseException):
        pass
DEVICE_LOCK = DeviceLock("runner") if DeviceLock else None
# 双台协同(2026-12-16用户: 小米华为数据利用起来分工, 不各抽各的)
try:
    import coord as COORD
except Exception:
    COORD = None
COORD_ID = CFG.get("device_id") or os.path.basename(ROOT).replace("fudai-", "").replace("fudai", "huawei")
COORD_PEER = [None]
COORD_SEEN = set()  # peer batches already imported/handled this process; never re-import
COORD_RECENT = {}
COORD_SHADOW = []  # 对方队列只读影子, 不进可执行queue
COORD_BROWSE_DUE = [0]
DOUBLE_ROOMS = {"贾乃亮"}  # 用户2026-12-18: 剩余100秒内双账号同轮都参加, 普通轮排他不变
YIELD_SUPPRESS = {}  # (room_key,draw)->until 让位后抑制重选同轮
YIELD_EVENTS = []  # {ts,room,draw,target} 60秒无接管自愈检查
_BIZ_ALERTED = {}
_PATROL_LOG_AT = {}
_PATROL_PEER_REFRESH_AT = [0.0]
_USER_QUEUE_IMPORT_LOCK = threading.Lock()
_coord_pub_at = [0]
_state_alerts = set()


def _state_fault(path, event, **fields):
    if (path, event) not in _state_alerts:
        _state_alerts.add((path, event))
        _alert(event, path=path, **fields)


def _commit(path, data):
    # Same-directory write and verified atomic replacement. Never truncate a live file.
    dest = Path(path)
    tmp = dest.with_name(dest.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with tmp.open("x", encoding="utf8") as out:
            json.dump(data, out, ensure_ascii=False, allow_nan=False)
            out.flush()
            os.fsync(out.fileno())
        with tmp.open(encoding="utf8") as check:
            if json.load(check) != data:
                raise ValueError("readback")
        os.replace(tmp, dest)
        return True
    except Exception as exc:
        _state_fault(path, "STATE_COMMIT_FAILED", error=type(exc).__name__)
        return False
    finally:
        try: tmp.unlink(missing_ok=True)
        except OSError: pass


def _check_ownership():
    if DEVICE_LOCK is None or DEVICE_LOCK.heartbeat(guard_state=GUARD) is False:
        if DEVICE_LOCK:
            DEVICE_LOCK.lost = True
            DEVICE_LOCK.held = False
        raise LockLost("runner heartbeat")


_GATE_GUARD = None

def _gate_start(confirmed=False):
    global _GATE_GUARD
    if not CFG.get("four_conditions"):
        return
    if display_profile is None:
        raise RuntimeError("display_profile模块缺失")
    if not confirmed:
        raise GateUnknownTimeout("启动前未完成完整门禁确认")
    if _GATE_GUARD is not None:
        return
    guard = display_profile.GateGuard(
        battery_probe=lambda: display_profile.gate_check_battery(CFG["device"]),
        wifi_probe=lambda: display_profile.gate_check_wifi(CFG["device"]),
        initial_ok=True,
        battery_interval_s=1.0,
        wifi_interval_s=5.0,
        unknown_timeout_s=30.0,
    )
    _GATE_GUARD = guard
    try:
        guard.start()
    except BaseException:
        _GATE_GUARD = None
        guard.stop()
        raise

def _gate_stop():
    global _GATE_GUARD
    guard = _GATE_GUARD
    _GATE_GUARD = None
    if guard is not None:
        guard.stop()

def _gate_checkpoint():
    if not CFG.get("four_conditions"):
        return
    if _GATE_GUARD is None:
        raise GateUnknownTimeout("看守器未启动，禁止设备操作")
    _GATE_GUARD.checkpoint()

def _device_action(func, *args, **kwargs):
    # 停令临发前复核: 门禁等待/锁等待期间收到停令, 放行后也不发。
    # adb connect/disconnect传输层由_device_run绕过此处; 显示恢复走_display_run。
    _dl = kwargs.pop("_deadline", None)
    _stop_fn = globals().get("stop_active")
    if not CFG.get("four_conditions"):
        if _stop_fn and _stop_fn():
            raise RuntimeError("stop_active_before_dispatch")
        return DEVICE_LOCK.perform(func, *args, **kwargs)
    if _GATE_GUARD is None:
        raise GateUnknownTimeout("看守器未启动，禁止设备操作")
    with _GATE_GUARD.action(deadline=_dl):
        if _stop_fn and _stop_fn():
            raise RuntimeError("stop_active_before_dispatch")
        return DEVICE_LOCK.perform(func, *args, **kwargs)

def _is_adb_transport_command(args, kwargs):
    import shlex
    cmd = args[0] if args else kwargs.get("args", ())
    if isinstance(cmd, str):
        tokens = shlex.split(cmd)
    elif isinstance(cmd, (list, tuple)):
        tokens = [str(x) for x in cmd]
    else:
        return False
    if len(tokens) >= 2 and tokens[1].lower() in ("connect", "disconnect"):
        return True
    if len(tokens) >= 4 and tokens[1].lower() == "-s" and tokens[3].lower() in ("connect", "disconnect"):
        return True
    return False

def _device_run(*args, **kwargs):
    if CFG.get("four_conditions") and _is_adb_transport_command(args, kwargs):
        return DEVICE_LOCK.perform(subprocess.run, *args, **kwargs)
    return _device_action(subprocess.run, *args, **kwargs)


def _display_run(*args, **kwargs):
    return DEVICE_LOCK.perform(display_profile._default_run, *args, **kwargs)


def coord_publish(doing="", force=False):
    if DEVICE_LOCK is None or not DEVICE_LOCK.held:
        return
    if COORD is None or (not force and time.time() - _coord_pub_at[0] < 10):
        return
    _coord_pub_at[0] = time.time()
    try:
        COORD.publish(COORD_ID, queue, GUARD, COORD_RECENT, COORD_BROWSE_DUE[0], doing, nobag=dict(nobag_until), prize_skips=dict(prize_skip_until))
    except Exception:
        pass
def coord_sync():
    """共享发现只读影子+离线接管(2026-12-17四家P0-1): 对方在线队列不进
    本机可执行queue; 对方离线>180秒接管; 影子轮到返房时间且对方未认领/
    未守时生成本机条目, return_to原子认领决定谁执行。"""
    if COORD is None:
        return
    try:
        _pid, peer = COORD.peer_of(COORD.read_state(), COORD_ID)
        COORD_PEER[0] = peer
        if not peer:
            COORD_SHADOW[:] = []; return
        now = time.time()
        COORD_SHADOW[:] = COORD.shadow_peer_queue(peer, now) if hasattr(COORD, "shadow_peer_queue") else []
        takeover = not COORD.peer_alive(peer, now)
        # 不把本机队列塞进COORD_SEEN(Codex二轮: 条目被删后影子轮永不重生成,
        # 对方释放认领也无法合法接管); 去重靠下面queue同批次检查
        COORD_SEEN.difference_update({b for b in COORD_SEEN if b[1] < now - 3600})
        imp = COORD.import_peer_queue(room_key, queue, peer, now, takeover=takeover, seen=COORD_SEEN, followed_rooms=CFG.get("followed_rooms"), device_id=COORD_ID)
        for q in imp:
            queue.append(q)
            alog(q["room"], "协同", f"对方离线接管 {q.get('prize')} {iso(q['draw'])}开奖记队列 本账号关注={'是' if q.get('followed_known') else '否, 不返房找交对方' if q.get('followed_known') is False else '未知'}")
        # 影子到期未认领生成执行条目(认领在return_to原子判定, 双台生成也只一台返)
        if not takeover:
            for q in COORD_SHADOW:
                # 影子未认领生成本机条目=接手, 按本机门槛(小米40/华为75, 用户2026-12-21)
                if q["draw"] - now > CFG.get("return_lead_s", 180) or q["draw"] - now < COORD.takeover_min_s(COORD_ID):
                    continue
                batch = (room_key(q.get("room", "")), int(q["draw"]))
                if batch in COORD_SEEN or any(b[0] == batch[0] and abs(b[1] - q["draw"]) < 90 for b in COORD_SEEN):
                    continue  # 同批次房名变体/开奖秒差不重复生成(陈三废12:04:49释放后立即又返)
                if COORD.peer_claimed(room_key, q.get("room"), q["draw"], peer, now):
                    continue
                if any(room_key(m.get("room", "")) == batch[0] and abs(m.get("draw", 0) - q["draw"]) < 90 for m in queue):
                    continue
                COORD_SEEN.add(batch)
                queue.append({"room": q.get("room"), "prize": q.get("prize"), "draw": q["draw"],
                              "found_at": q.get("found_at"), "shared_from": "shadow_unclaimed",
                              "followed_known": COORD.followed_known(room_key, q.get("room"), CFG.get("followed_rooms"))})
                alog(q.get("room"), "协同", f"影子轮到期对方未认领, 生成本机条目待原子认领 {q.get('prize')} {iso(q['draw'])}开奖")
        if imp or queue:
            queue.sort(key=lambda x: x["draw"]); save_queue()
    except Exception as e:
        if "state_corrupt" in str(e) and time.time() - _coord_pub_at[0] > 60:
            _coord_pub_at[0] = time.time()
            alog("协同", "共享状态损坏", f"{e}, 不当空状态认领, 保留原文件待修复")
# 无图标冷却/非目标冷却状态跨重启持久化(原子写+备份恢复)
ROOM_STATE_PATH = os.path.join(STATE_DIR, "room_state.json")
QIER_HOURLY_ROOMS = {"琦儿"}  # 具名规矩: 每小时最多查1次(2026-12-21统一分档时保留)
NON_TARGET_COOLDOWN = [900, 1800, 2700]              # 非目标统一: 15/30/45分钟
room_state = {}

# --- 福袋情况+本时段跳过(2026-12-19用户13:53: 奖品明确换成不抽的产品,
# 如电瓶车, 同一黄金时段内双台不再巡这间; 看板标注旧奖品->新奖品) ---
# 时段边界: 08:00-15:00 / 15:00-20:00 / 20:00-次日01:30 / 01:30-03:00;
# 03:00-08:00整理阶段跳过到08:00, 下个时段重新巡一次再判断。
PRIZE_PERIODS = [(8 * 60, 15 * 60, "08:00–15:00"), (15 * 60, 20 * 60, "15:00–20:00"),
                 (20 * 60, 24 * 60 + 90, "20:00–次日01:30"), (90, 180, "01:30–03:00"),
                 (180, 480, "03:00–08:00整理")]
def prize_period(now_epoch=None):
    """返回(时段开始epoch, 时段结束epoch, 时段名)纯函数可单测。"""
    dt = datetime.datetime.fromtimestamp(now_epoch or time.time(), datetime.timezone(datetime.timedelta(hours=8)))
    mins = dt.hour * 60 + dt.minute
    base = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    if mins < 90:  # 00:00-01:30 属于昨晚20:00开始的时段
        start = base - datetime.timedelta(hours=4)
        return start.timestamp(), (base + datetime.timedelta(minutes=90)).timestamp(), "20:00–次日01:30"
    for lo, hi, label in PRIZE_PERIODS:
        if lo <= mins < hi:
            return (base + datetime.timedelta(minutes=lo)).timestamp(), \
                   (base + datetime.timedelta(minutes=hi)).timestamp(), label
    return base.timestamp(), (base + datetime.timedelta(days=1)).timestamp(), "全天"
def prize_period_end(now_epoch=None):
    return prize_period(now_epoch)[1]
# 明确不抽的产品词表: 必须能明确识别出是什么产品才整时段跳过;
# 没读清/截断乱码不在此列, 维持非目标冷却15/30/45, 防识图误读误跳整时段。
EXPLICIT_NON_TARGET_PRODUCTS = (
    "电动自行车", "电瓶车", "电动车", "自行车", "摩托车", "Osmo", "大疆", "拍立得", "一次成像", "洗衣凝珠", "洗衣液",
    "凝珠", "手机壳", "保护壳", "保护套", "儿童手表", "扫地机器人", "大疆相机",
    "相机", "耳机", "FreeBuds", "面霜", "手环", "充电器", "数据线", "钢化膜", "表带", "支架",
    "空调", "冰箱", "洗衣机", "电视机", "音箱", "音响", "键盘", "鼠标")
def explicit_non_target_product(seg):
    """奖品段明确读到不抽的产品名才返回该产品, 否则None(纯函数可单测)。"""
    t = normalize_prize_text(seg or "") if "normalize_prize_text" in globals() else (seg or "")
    for p in EXPLICIT_NON_TARGET_PRODUCTS:
        if p.lower() in t.lower():
            if p in ("FreeBuds", "面霜"):
                if is_target_prize(t):
                    continue  # 混奖保留原目标名称，避免清洗后丢失手机门禁依据。
                # seg 可能还带任务、评论或赠品，新增词只认主奖正文。
                main = re.split(r"0元带走|共\s*\d+\s*份|参考价值|福袋任务|参与任务|参与条件|评论|广告|口播|赠|另送",
                                t.split("后开奖", 1)[-1], 1)[0]
                if p.lower() not in main.lower() or re.search(r"…|\.{2,}|[?？\ufffd]|不明|未知|读不清|待定", main):
                    continue
            return p
    return None
def clean_prize_name(prize, product=None):
    """奖品显示名清洗: 明确产品写产品名; 目标奖品提取型号; 读不清返回None不编。"""
    if product:
        return product
    t = normalize_prize_text(prize or "") if "normalize_prize_text" in globals() else (prize or "")
    if re.search(r"osmo\s*pocket\s*3", t, re.I):
        return "Osmo Pocket 3"
    _tab = re.search(r"(\d+(?:\.\d+)?)\s*英寸[^，。]{0,16}?平", t)
    if _tab and "平板" not in t:
        return _tab.group(1) + "英寸平板"
    p = explicit_non_target_product(t)
    m = re.search(r"(iPhone\s*\d*\s*(?:Pro\s*Max|Pro|Plus)?|iPad[^\s，。]*|MacBook[^\s，。]*|"
                  r"苹果\s*(?:Duo|Air|1[678])[^\s，。]*|(?:红米|Redmi)[\s/]*(?:Redmi\s*)?\d{1,2}[A-Za-z]?|"
                  r"(?:小米|华为|荣耀|OPPO|vivo|三星|一加|真我|realme)\s*[A-Za-z0-9][A-Za-z0-9]{0,10}|平板)", t, re.I)
    if m and not re.search(r"手机壳|保护壳|保护套", t[m.end():m.end() + 8]):
        return re.sub(r"\s+", " ", m.group(1)).strip()
    if p:
        return p
    if "会员红包" in t:
        return "会员红包"
    return None
def prize_category(name):
    """变化判定按类别: iPhone17->iPhone18不算换产品, iPhone->红米/电瓶车才算。"""
    t = str(name or "")
    if re.search(r"iPhone|苹果", t, re.I): return "iPhone"
    if re.search(r"MacBook", t, re.I): return "MacBook"
    if re.search(r"iPad|平板", t, re.I): return "iPad/平板"
    if re.search(r"红米|Redmi|小米|华为|荣耀|OPPO|vivo|三星|一加|真我|realme", t, re.I): return "其他手机"
    return t or None
prize_skip_until = {}  # room_key -> 本时段跳过到期epoch, 共享给对方台
def _is_trio_room(room):
    return any(x in str(room or "") for x in ("陈泽", "陈伯", "旭旭宝宝"))
def _record_prize_seen(room, st, new_name, skip_until=None):
    """记录本次明确读到的奖品; 类别变了记prize_change(旧->新/时间/发现手机)。
    旧奖品未知时: 明确不抽产品才记一条(只写当前奖品), 目标奖品首次见到不冒充变化。"""
    if not new_name:
        return None
    now = time.time()
    old_name = clean_prize_name(st.get("last_prize_type"))
    changed = bool(old_name and prize_category(old_name) != prize_category(new_name))
    ev = None
    if changed or (not old_name and skip_until):
        _ps, _pe, _pl = prize_period(now)
        ev = {"room": room, "old_prize": old_name if changed else None,
              "new_prize": new_name, "ts": iso(now), "device": COORD_ID,
              "period_label": _pl, "period_start": iso(_ps), "period_end": iso(_pe),
              "skip_until": iso(skip_until) if skip_until else None}
        st["prize_change"] = ev
    st["last_prize_type"] = new_name
    st["prize_seen_at"] = now
    return ev
def period_skip_active(room, now=None):
    now = now or time.time()
    st = room_state.get(room_key(room), {})
    return max(st.get("period_skip_until") or 0, prize_skip_until.get(room_key(room), 0)) > now
def _atomic_json(path, obj):
    # 写状态文件绝不许崩掉抽奖: 2026-12-15 15:29 save_queue的os.replace被占用
    # PermissionError整进程退出, 队列轮次险丢(同日15:13日志写占用已修, 此处漏修)。
    # replace重试仍失败就直写目标文件兜底, 最后失败只返回False不抛异常。
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1); f.flush(); os.fsync(f.fileno())
    except OSError:
        tmp = None
    if tmp:
        if os.path.exists(path):
            try: os.replace(path, path + ".bak")
            except Exception: pass
        for delay in (0, 0.1, 0.2, 0.4, 0.8, 1.6):
            if delay: time.sleep(delay)
            try:
                os.replace(tmp, path); return True
            except OSError:
                continue
    for delay in (0, 0.1, 0.2, 0.4, 0.8):
        if delay: time.sleep(delay)
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(obj, f, ensure_ascii=False, indent=1); f.flush(); os.fsync(f.fileno())
            return True
        except OSError:
            continue
    print("STATE_WRITE_FAILED", path, flush=True)
    return False
def save_room_state():
    try: _atomic_json(ROOM_STATE_PATH, room_state)
    except Exception: pass
def _merge_room_state(raw):
    """旧状态按规范化房名重新归键合并: 同房OCR变体(1215潮爸老刘/潮爸老刘、
    遥发服装降温来2万/遥发服装等, 2026-12-15实测拆成多个冷却键)合并后
    共用一份冷却, 取最晚next_scan_at/最大连败数, 不因改键丢冷却。
    伪房名(12月15日/直插时间等标题碎片)的状态直接丢弃不再污染冷却表。"""
    merged = {}
    if not isinstance(raw, dict):
        return merged
    for key, st in raw.items():
        if not isinstance(st, dict):
            continue
        name = st.get("name") or key
        if is_pseudo_room(str(name)):
            continue
        rk = room_key(name)
        cur = merged.get(rk)
        if cur is None:
            merged[rk] = dict(st)
            continue
        for f in ("next_scan_at", "consecutive_no_icon", "non_target_streak",
                  "last_visit", "last_target_at", "period_skip_until", "prize_seen_at"):
            try:
                cur[f] = max(cur.get(f) or 0, st.get(f) or 0)
            except Exception:
                pass
        if st.get("zero_output"):
            cur["zero_output"] = True
        _pc, _cc = st.get("prize_change") or {}, cur.get("prize_change") or {}
        if _pc.get("ts", "") > _cc.get("ts", ""):
            cur["prize_change"] = _pc
        if (st.get("prize_seen_at") or 0) >= (cur.get("prize_seen_at") or 0) and st.get("last_prize_type"):
            cur["last_prize_type"] = st["last_prize_type"]
        if (st.get("period_skip_until") or 0) >= (cur.get("period_skip_until") or 0):
            cur["period_skip_product"] = st.get("period_skip_product")
    return merged
def load_room_state():
    global room_state
    for path in (ROOM_STATE_PATH, ROOM_STATE_PATH + ".bak"):
        try:
            room_state = _merge_room_state(json.load(open(path, encoding="utf-8"))); break
        except Exception:
            room_state = {}
    # 琦儿直接60分钟隔离不重新计数: 无历史状态时首次检查也排在1小时后
    for name in QIER_HOURLY_ROOMS:
        rk = room_key(name)
        if rk not in room_state:
            room_state[rk] = {"name": name, "consecutive_no_icon": 3,
                              "next_scan_at": time.time() + 3600, "zero_output": True,
                              "seeded": "qier-78entries-0joined-direct-60min"}
    save_room_state()
    _sync_nobag_until()
def _sync_nobag_until():
    for rk, st in room_state.items():
        if st.get("next_scan_at"):
            nobag_until[rk] = max(nobag_until.get(rk, 0), st["next_scan_at"])
        if (st.get("period_skip_until") or 0) > time.time():
            prize_skip_until[rk] = st["period_skip_until"]
def _rstate(room):
    rk = room_key(room)
    st = room_state.setdefault(rk, {"name": room, "consecutive_no_icon": 0,
                                    "non_target_streak": 0, "next_scan_at": 0})
    st["name"] = room
    return rk, st
def no_icon_cooldown_s(room, consecutive):
    """无图标冷却统一口径(2026-12-21用户取消名单分档): 首次8分钟, 连续>=2次15分钟;
    琦儿具名规矩每小时最多查1次, 冷却60分钟。"""
    if any(a in str(room or "") for a in QIER_HOURLY_ROOMS):
        return 3600
    return 900 if consecutive >= 2 else 480
def non_target_cooldown_s(streak):
    return NON_TARGET_COOLDOWN[min(max(streak, 1), len(NON_TARGET_COOLDOWN)) - 1]
def room_next_scan(room):
    return room_state.get(room_key(room), {}).get("next_scan_at", 0)
def record_no_icon(room, complete=True, reason=None):
    """完整观察无图标才计数退避; 页面未加载完整(ui_unresolved)不计数, 只2分钟后复查。"""
    rk, st = _rstate(room); now = time.time()
    st["last_visit"] = now
    if not complete:
        # list_page=点头像未进房(2026-12-18陈泽/旭旭返房等满42秒漏轮): 不设2分钟复查,
        # 只30秒防打转, 返房路径立刻换坐标重进; 其他ui_unresolved仍2分钟, 不缩短已有冷却
        _wait = 30 if reason == "list_page" else 120
        st["next_scan_at"] = max(st.get("next_scan_at", 0) or 0, now + _wait)
        nobag_until[rk] = st["next_scan_at"]; save_room_state()
        return int(st["next_scan_at"] - now), st.get("consecutive_no_icon", 0)
    st["consecutive_no_icon"] = st.get("consecutive_no_icon", 0) + 1
    nobag_count[rk] = st["consecutive_no_icon"]
    wait_s = no_icon_cooldown_s(room, st["consecutive_no_icon"])
    st["next_scan_at"] = max(now + wait_s, st.get("period_skip_until") or 0)
    nobag_until[rk] = st["next_scan_at"]; save_room_state()
    return int(st["next_scan_at"] - now), st["consecutive_no_icon"]
def record_icon_found(room):
    rk, st = _rstate(room)
    st["consecutive_no_icon"] = 0; nobag_count[rk] = 0
    st["last_visit"] = time.time(); save_room_state()
def record_target_prize(room, prize):
    """读到目标奖品: 清无图标/非目标计数, 记有产出+奖品变化(看板福袋情况)。"""
    rk, st = _rstate(room)
    st["consecutive_no_icon"] = 0; st["non_target_streak"] = 0
    st["last_target_at"] = time.time()
    _record_prize_seen(room, st, clean_prize_name(prize))
    if st.get("next_scan_at", 0) <= time.time():
        st["next_scan_at"] = 0; nobag_until.pop(rk, None)
    save_room_state()
def record_non_target(room, prize, product=None):
    """非目标奖品: 明确识别出不抽的产品(电瓶车/拍立得等)只取消1小时
    (2026-12-21用户改定, 取代本时段跳过), 双台共享, 1小时后再去看;
    三人房会员红包是iPhone单独入口不取消防误伤。没读清维持15/30/45
    分钟冷却, 不算明确变不抽。"""
    rk, st = _rstate(room); now = time.time()
    st["non_target_streak"] = st.get("non_target_streak", 0) + 1
    wait_s = non_target_cooldown_s(st["non_target_streak"])
    skip_until = None
    if product and not _is_trio_room(room):
        skip_until = now + 3600  # 2026-12-21用户改定: 只取消1小时, 不是整个时段
        st["period_skip_until"] = skip_until
        st["period_skip_product"] = product
        st["period_skip_at"] = now
        prize_skip_until[rk] = skip_until
        _before = len(queue)
        queue[:] = [q for q in queue if room_key(q.get("room", "")) != rk
                    or q.get("shared_from") == "user" or q.get("_recover_guard")]
        if len(queue) != _before:
            save_queue()
    _record_prize_seen(room, st, clean_prize_name(prize, product), skip_until=skip_until)
    st["next_scan_at"] = max(now + wait_s, skip_until or 0,
                             st.get("period_skip_until") or 0 if (st.get("period_skip_until") or 0) > now else 0)
    nobag_until[rk] = st["next_scan_at"]; save_room_state()
    if skip_until:
        coord_publish("奖品变不抽产品取消1小时", force=True)
    return int(st["next_scan_at"] - now), st["non_target_streak"]
def record_uncertain_cooldown(room, secs):
    """奖品判不确定(审计2026-12-19深夜9次重进占382秒): 同一轮只读一次,
    冷却到本轮开奖后30秒再巡; 倒计时未读到给10分钟。不启动非目标计数,
    不整时段跳过(没读清不能误跳), 下一轮重新判断。"""
    rk, st = _rstate(room); now = time.time()
    until = now + secs + 30 if secs else now + 600
    st["uncertain_until"] = until
    st["next_scan_at"] = max(st.get("next_scan_at", 0) or 0, until,
                             st.get("period_skip_until") or 0)
    nobag_until[rk] = st["next_scan_at"]; save_room_state()
    return int(st["next_scan_at"] - now)
# 可能已参加状态持久化: 点击参加前先落盘, 崩溃重启不丢, 绝不因状态不明自动退房
POSSIBLY_JOINED_PATH = os.path.join(STATE_DIR, "possibly_joined.json")
_ROUND = ContextVar("join_round", default=None)

def _capture(ok, detail):
    if not ok: return False
    if not all(detail.get(k) for k in ("claim_key", "claim_draw", "claim_token", "owner", "account")):
        return False
    ctx = _ROUND.get()
    ctx.update(claim=dict(detail), round_id=detail["claim_token"])
    return True

def _release_claim(room, ctx, reason):
    if DEVICE_LOCK is None or DEVICE_LOCK.lost or not DEVICE_LOCK.held:
        return False
    c = ctx.get("claim")
    if not c or ctx.get("released") or COORD is None: return False
    if ctx.get("protected") and reason not in ("draw_cleanup", "result_popup"): return False
    for g in (GUARD, load_possibly_joined()):
        if g and canon_room(g.get("room")) == canon_room(room):
            if not g.get("claim") or not g.get("round_id") or g["round_id"] == ctx["round_id"]: return False
    if not DEVICE_LOCK.perform(COORD.release_join_claim, COORD_ID, room_key, room, c, reason=reason):
        return False
    ctx["released"] = True
    alog(room, "协同", f"claim_release reason={reason} key={c['claim_key']} draw={c['claim_draw']}")
    return True

def _round_scope(fn):
    """返房、首次面板和参加共享一次认领。换轮必须新建上下文。"""
    @wraps(fn)
    def run(*args, **kwargs):
        first = args[0] if args else kwargs.get("room", kwargs.get("q"))
        outer = _ROUND.get()
        if outer is not None and not outer.get("finished") and not kwargs.get("_retry"):
            return fn(*args, **kwargs)
        room = first["room"] if isinstance(first, dict) else first
        ctx = {"round_id": uuid.uuid4().hex}
        token = _ROUND.set(ctx)
        reason = "exception"
        try:
            result = fn(*args, **kwargs)
            reason = "attempt_end"
            return result
        finally:
            try: _release_claim(room, ctx, reason)
            finally: _ROUND.reset(token)
    return run

def _guard_alert(room, kind, ctx):
    _append("alerts", {"ts": iso(), "kind": kind, "room": room, "src": "runner",
                       "incident_id": COORD_ID + "-" + ctx["round_id"], "escalate": True})

def save_possibly_joined(room, prize, draw_epoch, state="possibly_joined", paid_total=None, coin_paid_total=None):
    """单台同时只守一轮，拒绝覆盖别轮。守房时间和认领时间分开。"""
    ctx = _ROUND.get()
    if not ctx: return False
    old = load_possibly_joined() or {}
    if old and (old.get("round_id") != ctx["round_id"] or canon_room(old["room"]) != canon_room(room)):
        return False
    if state == "unknown": draw_epoch = 0
    record = dict(room=room, prize=prize, draw_epoch=draw_epoch, state=state,
                  round_id=ctx["round_id"], claim=ctx.get("claim"), saved_at=time.time(),
                  paid_total=max(old.get("paid_total", 0), paid_total or 0),
                  coin_paid_total=max(old.get("coin_paid_total", 0), coin_paid_total or 0))
    try:
        if not _atomic_json(POSSIBLY_JOINED_PATH, record) or load_possibly_joined() != record:
            return False
        ctx["protected"] = True
        if ctx.get("claim") and ctx.get("guard_draw") != draw_epoch:
            if not COORD.protect_join_claim(COORD_ID, room_key, room, ctx["claim"], draw_epoch):
                _guard_alert(room, "claim_protect_failed", ctx)
                return False
            ctx["guard_draw"] = draw_epoch
        return True
    except Exception:
        return False

def load_possibly_joined():
    corrupt = False
    for path in (POSSIBLY_JOINED_PATH, POSSIBLY_JOINED_PATH + ".bak"):
        try:
            with open(path, encoding="utf-8") as fh: row = json.load(fh)
            if not row: return None
            if not row.get("round_id"):
                row["round_id"] = "legacy-" + hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()
            return row
        except FileNotFoundError: continue
        except Exception: corrupt = True
    if corrupt: raise ValueError("possibly_joined unreadable")
    return None

def clear_possibly_joined(round_id):
    pj = load_possibly_joined()
    if not pj or not round_id or pj.get("round_id") != round_id: return False
    if pj.get("state") == "unknown" and not (_ROUND.get() or {}).get("result_seen"): return False
    # 只移除本轮备份。若备份实际属于另一轮，保留给恢复逻辑。
    backup = POSSIBLY_JOINED_PATH + ".bak"
    try:
        with open(backup, encoding="utf-8") as fh: previous = json.load(fh)
        if not previous.get("round_id"):
            previous["round_id"] = "legacy-" + hashlib.sha256(json.dumps(previous, sort_keys=True).encode()).hexdigest()
        if previous["round_id"] == round_id:
            os.remove(backup)
    except FileNotFoundError: pass
    try: os.remove(POSSIBLY_JOINED_PATH)
    except FileNotFoundError: pass
    return True

def _finish_guard(room, reason):
    _check_ownership()
    global GUARD
    ctx = _ROUND.get()
    if not ctx or not GUARD or GUARD.get("round_id") != ctx["round_id"]:
        raise RuntimeError("guard identity mismatch")
    if reason != "result_popup" and (GUARD.get("state") == "unknown" or GUARD["draw_epoch"] > time.time()):
        raise RuntimeError("missing end evidence")
    if reason == "result_popup": ctx["result_seen"] = True
    if load_possibly_joined() and not DEVICE_LOCK.perform(clear_possibly_joined, ctx["round_id"]):
        raise RuntimeError("guard changed, keep state")
    ctx["finished"] = True
    GUARD = None
    coord_publish("守房结束", force=True)
    if reason == "result_popup" and ctx.get("claim"):
        ctx["claim"]["result_round"] = ctx["round_id"]
    if ctx.get("claim") and not _release_claim(room, ctx, reason):
        _guard_alert(room, "claim_cleanup_pending", ctx)

# 刷视频计时落盘(2026-12-15补): 重启不清零, 逾期安全空档补刷, 刷成功才更新
BROWSE_STATE_PATH = os.path.join(STATE_DIR, "browse_state.json")
def load_last_browse_at():
    for path in (BROWSE_STATE_PATH, BROWSE_STATE_PATH + ".bak"):
        try:
            v=float(json.load(open(path, encoding="utf-8")).get("last_browse_at") or 0) or None
            if v: return v
        except Exception: continue
    # 状态文件缺失(首次部署落盘版)时从动作记录找回上次刷视频, 防重启把逾期推后1小时(2026-12-15心跳实测: 上次07:06, 09:51部署后无状态文件)
    latest=None
    for back in (0,1):
        day=(datetime.datetime.now()-datetime.timedelta(days=back)).strftime("%Y%m%d")
        try: lines=open(os.path.join(LOG_DIR,f"actions-{day}.jsonl"),encoding="utf-8")
        except Exception: continue
        for line in lines:
            try: r=json.loads(line)
            except Exception: continue
            if r.get("action")=="刷视频" and str(r.get("result","")).startswith("刷1个推荐"):
                try: ts=datetime.datetime.fromisoformat(r["ts_end"]).timestamp()
                except Exception: continue
                if latest is None or ts>latest: latest=ts
    return latest
def save_last_browse_at(ts=None):
    try: _atomic_json(BROWSE_STATE_PATH, {"last_browse_at": ts or time.time()})
    except Exception: pass
def browse_queue_threshold(next_browse_at, now):
    """逾期>10分钟队列门槛降到360秒, 否则300秒(E批)。"""
    return 360 if now - next_browse_at > 600 else 300
def browse_due(last_browse_at, now, interval_s=3600):
    """纯函数: 无记录不算逾期(首次启动1小时后刷); 有记录且满间隔才逾期补刷。"""
    if not last_browse_at: return False
    return now - last_browse_at >= interval_s
def next_browse_time(last_browse_at, now, interval_s=3600):
    if not last_browse_at: return now + interval_s
    return last_browse_at + interval_s
skip_set = set(CFG.get("skip_rooms", []))
def ocr_fix(txt):
    # 识图纠错(2026-12-15用户批准, 16:30部署): 只纠正判定关键词的常见误读, 不改原始记录文本。
    # 实测样本: 苹果18Pr0(o读成0, 12-15出现7次)、全角数字/字母混排。
    t = str(txt)
    t = t.translate(str.maketrans("０１２３４５６７８９ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ",
                                  "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"))
    t = re.sub(r"Pr[0O](?![0-9A-Za-z])", "Pro", t)
    t = re.sub(r"iPh[0O]ne", "iPhone", t, flags=re.I)
    t = re.sub(r"(?<![0-9A-Za-z])1Phone", "iPhone", t)
    t = re.sub(r"(?<![0-9A-Za-z])1Pad", "iPad", t)
    t = re.sub(r"MacB[0O][0O]k", "MacBook", t, flags=re.I)
    t = re.sub(r"Redm1(?![0-9])", "Redmi", t, flags=re.I)
    return t
# 同房误读/截断变体(2026-12-15实测room_state拆键样本), 归一后共用冷却/去重。
# 键为规范化中间形态(小写拉丁、去标点/日期/人数尾巴之后)。
ROOM_ALIAS = {"澳门cocc": "澳门coco", "王都来": "王都归来",
              "elixi": "elixir", "elixil": "elixir",
              "百澳朗德儿童": "佰澳朗德儿童",
              "白鸽搬新家了": "张白鸽", "陈三废": "陈三废姐弟", "陈伯全能王": "陈伯"}
# 标题后缀截断变体: 前缀命中即归到同一房(遥发服装降温来.../怡丽丝尔面霜居..等)
ROOM_PREFIX_ALIAS = (("高眭眭", "高芋芋"), ("遥发服装", "遥发服装"), ("怡丽丝尔", "怡丽丝尔"),
                     ("佰澳朗德", "佰澳朗德儿童"), ("百澳朗德", "佰澳朗德儿童"),
                     ("植然方适", "植然方适"), ("宜婴红山茶花", "孙铱"), ("孙铱", "孙铱"), ("国岳", "国岳"), ("刘媛媛", "刘媛媛"), ("琦儿", "琦儿"), ("孙坚", "孙坚"), ("巴图", "巴图"), ("贾乃亮", "贾乃亮"), ("潮爸老刘", "潮爸老刘"), ("彩虹夫妇", "彩虹夫妇"))
def room_key(name):
    # OCR房名变体归一做冷却/去重键: 同房不同读法必须同键, 否则别名绕冷却重复进房。
    # 2026-12-15实测拆键: 1215潮爸老刘/潮爸老刘、遥发服装降温来2万/4万/遥发服装、
    # ELIXI/ELIXIL/ELIXIR、佰澳朗德儿童D/百澳朗德儿童DH、植然方适霸气回归1万。
    k = ocr_fix(str(name)).strip()
    k = re.sub(r"^\d{1,2}月\d{1,2}日?", "", k)          # 日期前缀 12月15日潮爸老刘
    k = re.sub(r"\d{1,2}月\d{1,2}.*$", "", k)           # 日期后缀 琦儿12月15.
    k = re.sub(r"月\d{1,2}日.*$", "", k)                  # 深夜徐老师月19日 -> 深夜徐老师(审计:双条目重复进房)
    k = re.sub(r"\d{1,2}日.*$", "", k)                    # 郭小胖19日4块多 -> 郭小胖
    k = re.sub(r"^(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])(?=[\u4e00-\u9fff])", "", k)  # 1215潮爸老刘
    k = re.sub(r"^(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])[^0-9A-Za-z\u4e00-\u9fff]+(?=[\u4e00-\u9fff])", "", k)  # 1218·潮爸老刘
    k = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", k)     # 去标点/省略号/括号
    k = k.lower()                                          # 拉丁大小写变体同键
    # 尾巴规则迭代到稳定(2026-12-25朱瓜瓜同轮双条目: 朱瓜瓜25号
    # 与朱瓜瓜25号8...旧顺序先剥号再剥数字, 后者剥完8露出25号
    # 不再回头, 两键不同同轮进队列两次)。
    for _ in range(4):
        _prev = k
        k = re.sub(r"\d+(?:\.\d+)?万$", "", k)          # 观看人数尾巴 ..2万/4万/1万
        k = re.sub(r"\d{1,2}号$", "", k)                  # 孙铱15号 -> 孙铱
        k = re.sub(r"(?<=[\u4e00-\u9fff])\d+$", "", k)  # 宜婴红山茶花1512/高矮胖瘦1 数字尾巴
        k = re.sub(r"(?<=[\u4e00-\u9fff])[a-z]{1,2}$", "", k)  # 佰澳朗德儿童D/DH 截断拉丁尾巴
        if k == _prev:
            break
    if k in ROOM_ALIAS:
        return ROOM_ALIAS[k]
    for prefix, canon in ROOM_PREFIX_ALIAS:
        if k.startswith(prefix):
            return canon
    return k or str(name)
def is_followed(name):
    """只抽用户已关注主播(2026-12-17 08:28用户: 没给你关注别去抽)。
    followed_rooms未配置时不限制(旧行为); 配置后名单外房不进不参加。"""
    followed = CFG.get("followed_rooms")
    if not followed:
        return False  # 空名单fail-closed(Codex四轮: 曾当不限制放行未关注房)
    if COORD is not None and hasattr(COORD, "followed_known"):
        return COORD.followed_known(room_key, name, followed) is True  # 严格键, room_key前缀归一不做资格判定(Codex二轮)
    return False  # 严格匹配模块缺失fail-closed, 不回落room_key前缀归一放行(Codex四轮)
def canon_room(name):
    """单一身份解析入口: 严格键(含受限日期+早变体/实测别名)优先, 否则room_key。"""
    if COORD is not None and hasattr(COORD, "strict_room_key"):
        return COORD.strict_room_key(name)
    return room_key(name)
def is_double_room(name):
    return any(COORD.core_match(name, d) if COORD is not None and hasattr(COORD, "core_match")
               else canon_room(name) == d for d in DOUBLE_ROOMS)
def qualification_table():
    """已关注直播间资格表(只出表不改关注): 双台各自关注/变体解析。"""
    rooms = list(dict.fromkeys(CFG.get("followed_rooms", [])))
    rows = [{"room": r, "followed": is_followed(r), "canon": canon_room(r)} for r in rooms]
    try:
        _atomic_json(os.path.join(STATE_DIR, "qualification.json"),
                     {"ts": iso(), "device": COORD_ID, "rows": rows})
    except Exception:
        pass
    alog("资格表", "已关注直播间检查", f"{COORD_ID} " + " ".join(
        f"{r['room']}:关注={'是' if r['followed'] else '否'}" for r in rows))
    return rows
def is_pseudo_room(name):
    # 观看人数/标题碎片被误读成房名, 点进去其实是旁边真房间且绕过真房冷却重复进房。
    # 2026-12-15实测伪房名: 4万/4048/12月15日/12月151/直插时间：/直损时间：/早8点/阔蓄；双12.年终
    n = str(name).strip()
    return bool(re.fullmatch(r"\d+(\.\d+)?万?", n) or re.fullmatch(r"[xX][cC]\.*", n)
                or re.fullmatch(r"\d{1,2}月\d{1,2}日?\d*", n)
                or re.fullmatch(r"直[播插损]时间[:：]?", n)
                or re.fullmatch(r"(?:早|晚|明早|今晚)?\d{1,2}点(?:开播)?", n)
                or re.search(r"双1[12]|年终大促|年终收官", n))

def dedupe_queue_entries(entries):
    """同房同轮去重(纯函数): 房名变体归一同键且开奖差<90秒是同一轮
    (用户2026-12-23定: 同主播同奖品只差几十秒不可能是两轮)。
    保留用户提醒条目优先, 其次先发现的; 不同房/差>=90秒不合并。"""
    out = []
    for q in entries or []:
        dup = None
        for kept in out:
            if room_key(kept.get("room", "")) == room_key(q.get("room", "")) and \
                    abs((kept.get("draw") or 0) - (q.get("draw") or 0)) < 90:
                dup = kept
                break
        if dup is None:
            out.append(q)
        elif q.get("shared_from") == "user" and dup.get("shared_from") != "user":
            out[out.index(dup)] = q
    return out

def save_queue():
    # 与room_state/browse_state共用_atomic_json(重试+直写兜底+不抛异常),
    # 不再自带一份无保护replace(2026-12-15 15:29崩溃根因)
    # 落盘前同轮去重, 清掉房名变体双条目(2026-12-25朱瓜瓜)。
    queue[:] = dedupe_queue_entries(queue)
    return _atomic_json(os.path.join(STATE_DIR, "queue.json"), queue)

def import_user_queue():
    """原子接管用户提醒快照并合并进本机队列。
    外部格式保持 [{room,prize,draw,found_at}]。先把user_queue.json原子改名为
    独立processing文件，再读取/合并/落盘；接管后外部新写入会留在原路径，绝不整体
    清空新文件。任何解析或队列落盘失败都保留processing文件供下次重试。
    返回新增条目数，不承担急轮判断；急轮/巡房截止统一由patrol_deadline判断。"""
    path = os.path.join(STATE_DIR, "user_queue.json")
    imported = 0
    if not _USER_QUEUE_IMPORT_LOCK.acquire(blocking=False):
        return 0
    try:
        pending = sorted(str(p) for p in Path(STATE_DIR).glob("user_queue.json.processing-*"))
        if os.path.exists(path):
            claimed = path + ".processing-" + uuid.uuid4().hex
            try:
                os.replace(path, claimed)
                pending.append(claimed)
            except FileNotFoundError:
                pass  # 外部写入/另一轮接管已先移动, 下次再读
            except OSError as exc:
                _k = ("user_queue_claim", type(exc).__name__)
                if time.time() - _BIZ_ALERTED.get(_k, 0) > 60:
                    _BIZ_ALERTED[_k] = time.time()
                    alog("用户提醒", "导入失败", f"原子接管失败 {type(exc).__name__}, 保留原文件")
        for claimed in pending:
            if not os.path.exists(claimed):
                continue
            try:
                with open(claimed, encoding="utf-8") as fh:
                    items = json.load(fh)
            except Exception as exc:
                _k = ("user_queue_parse", os.path.basename(claimed))
                if time.time() - _BIZ_ALERTED.get(_k, 0) > 60:
                    _BIZ_ALERTED[_k] = time.time()
                    alog("用户提醒", "导入失败", f"接管文件暂不可解析({type(exc).__name__}), 保留待重试")
                continue
            if not isinstance(items, list):
                _k = ("user_queue_shape", os.path.basename(claimed))
                if time.time() - _BIZ_ALERTED.get(_k, 0) > 60:
                    _BIZ_ALERTED[_k] = time.time()
                    alog("用户提醒", "导入失败", "接管文件不是列表, 保留待修复")
                continue
            now = time.time()
            all_valid = True
            for it in items:
                if not isinstance(it, dict):
                    all_valid = False
                    continue
                try:
                    room = str(it["room"])
                    draw = float(it["draw"])
                except (KeyError, TypeError, ValueError):
                    all_valid = False
                    continue
                if draw <= now + 20:
                    alog(room, "用户提醒", f"提醒轮次已过期({iso(draw)}开奖), 不导入")
                    continue
                hit = None
                for q in queue:
                    if canon_room(q.get("room", "")) == canon_room(room) and q.get("draw") == draw:
                        hit = q
                        break
                if hit is not None:
                    if hit.get("shared_from") != "user":
                        hit["shared_from"] = "user"
                        hit["source"] = "user"
                        alog(room, "用户提醒", f"已有队列条目补来源标用户提醒 {iso(draw)}开奖")
                    continue
                followed = is_followed(room)
                queue.append({"room": room, "prize": it.get("prize") or "iPhone", "draw": draw,
                              "found_at": it.get("found_at"), "shared_from": "user", "source": "user",
                              "page_kind": "target", "followed_known": bool(followed)})
                imported += 1
                alog(room, "用户提醒", f"用户提醒轮次导入队列 {it.get('prize') or 'iPhone'} {iso(draw)}开奖 本账号已关注={followed}" + ("" if followed else " 未关注不返房待关注办完"))
            queue.sort(key=lambda x: x["draw"])
            # 每个processing快照先确保队列持久化成功, 再删除快照。
            # 即使这次已并入内存、落盘失败, 下次重读也会按房间+开奖值去重。
            saved = save_queue()
            if all_valid and saved:
                try:
                    os.remove(claimed)
                except FileNotFoundError:
                    pass
                except OSError:
                    # 已落盘但删除失败, 下次重复读会去重, 不影响新写入文件。
                    pass
            elif not all_valid:
                _k = ("user_queue_invalid_items", os.path.basename(claimed))
                if time.time() - _BIZ_ALERTED.get(_k, 0) > 60:
                    _BIZ_ALERTED[_k] = time.time()
                    alog("用户提醒", "导入失败", "接管文件含无效条目, 保留原快照待修复")
        return imported
    finally:
        _USER_QUEUE_IMPORT_LOCK.release()
def load_queue():
    global queue
    try:
        q = json.load(open(os.path.join(STATE_DIR, "queue.json"), encoding="utf-8"))
        queue = [x for x in q if x.get("draw", 0) > time.time() + 20]
    except Exception:
        try:
            q = json.load(open(os.path.join(STATE_DIR, "queue.json.bak"), encoding="utf-8"))
            queue = [x for x in q if x.get("draw", 0) > time.time() + 20]
        except Exception:
            queue = []
    save_queue()
def prize_priority(prize, room=None):
    # 撞时间优先顺序(2026-12-21用户定): iPhone(0) > MacBook(1) > 其他手机(2),
    # 只在两轮开奖差<180秒只能选一轮时分高下; 差在窗口外按开奖先后两轮都抽。
    # 2026-12-16 23:36实测: 陈伯会员红包队列prize被截断成"总10钻石..."无iPhone字样,
    # 只看奖品文字与琦儿红米同级, 按最早选了琦儿丢陈伯iPhone轮; 红包房按房名判iPhone级。
    if room and any(r in str(room) for r in ("陈伯", "陈泽", "旭旭宝宝")): return 0
    _p = _ACCESSORY_RE.sub("", ocr_fix(prize)) if "_ACCESSORY_RE" in globals() else ocr_fix(prize)
    if re.search(r"iPhone|苹果\s*(?:1[678]|Duo)", _p, re.I): return 0
    if re.search(r"MacBook", _p, re.I): return 1
    return 2
def is_low_value_phone(prize):
    """低价值手机(2026-12-19用户双台规则): 非iPhone/MacBook的手机奖品;
    iPad/平板不在此列(供给<5时iPad口径不变)。"""
    if prize_priority(prize) <= 1: return False  # iPhone/MacBook都不是低价值
    _p = _ACCESSORY_RE.sub("", normalize_prize_text(prize or ""))
    if re.search(r"iPad|平板", _p, re.I): return False
    return bool(re.search(r"红米|Redmi|(?:小米|华为|荣耀|OPPO|vivo|三星|Samsung|一加|OnePlus|真我|realme)\s*[A-Za-z0-9]|手机(?!壳)", _p, re.I))
def xiaomi_low_value_gate(prize, secs, known_rounds, now, room=None):
    """低价值门禁(iPhone优先)纯函数(2026-12-19用户: 有iPhone优先iPhone, 红米除非
    2分钟内开奖且同时iPhone在5分钟之后才参加)。返回(放行, 原因, 最近顶级轮)。
    known_rounds=本机队列+对方影子队列; 同批次/未关注轮不算。"""
    if not is_low_value_phone(prize):
        return True, "非低价值手机", None
    if secs is None or secs > 120:
        return False, f"低价值轮剩余{secs}秒>120, 只记队列不守房巡房找iPhone", None
    tops = [q for q in (known_rounds or [])
            if prize_priority(q.get("prize"), q.get("room")) <= 1 and q.get("draw", 0) > now
            and q.get("followed_known") is not False
            and not (room and room_key(q.get("room", "")) == room_key(room)
                     and abs(q["draw"] - (now + secs)) < 90)]
    nearest = min(tops, key=lambda q: q["draw"]) if tops else None
    if nearest and nearest["draw"] - now <= 300:
        return False, (f"低价值轮剩余{secs}秒, 但最近iPhone/MacBook轮"
                       f"{nearest.get('room')} {nearest.get('prize')}剩余{int(nearest['draw']-now)}秒<=300, "
                       f"优先iPhone不参加本轮"), nearest
    return True, "低价值轮<=120秒且最近iPhone/MacBook轮>300秒或无已知, 放行参加", nearest
def xiaomi_low_gate_block(room, prize, secs):
    """参加前低价值门禁: 返回拦截原因或None。用户点名轮/续守轮不拦。"""
    if not CFG.get("low_value_gate") or not is_low_value_phone(prize):
        return None
    _draw = time.time() + (secs or 0)
    if any(q.get("shared_from") == "user" and room_key(q.get("room", "")) == room_key(room)
           and abs(q.get("draw", 0) - _draw) < 90 for q in queue):
        return None
    try: coord_sync()
    except Exception: pass
    _known = list(queue) + list(COORD_SHADOW)
    # 对方已认领/已守的顶级轮不挡小米(华为已覆盖, 小米抽低价值不撞它)
    if COORD is not None and hasattr(COORD, "peer_claimed"):
        _known = [q for q in _known if not (prize_priority(q.get("prize"), q.get("room")) <= 1
                  and COORD.peer_claimed(room_key, q.get("room"), q["draw"], COORD_PEER[0], time.time()))]
    _ok, _reason, _near = xiaomi_low_value_gate(prize, secs, _known, time.time(), room)
    return None if _ok else _reason
def first_action_prize_gate(room, prize, draw_epoch):
    """首次任务点击前现读共享快照复核(dot移植): 等候/进房期间对方刚发现的
    iPhone/MacBook轮能挡住低价值点击; 共享读失败不当空队列(拦下不点);
    对方已认领/已守的顶级轮不挡; 用户点名轮豁免走本轮上下文标记
    (expected精确身份, 不用<90秒近似匹配队列条目)。阈值120/300不变。
    返回拦截原因或None。"""
    if not CFG.get("low_value_gate") or not is_low_value_phone(prize):
        return None
    ctx = _ROUND.get() or {}
    if ctx.get("user_round"):
        return None
    now = time.time()
    remaining = int(draw_epoch - now)
    if remaining <= 0:
        return "实际倒计时已用尽"
    known = list(queue)
    if COORD is not None:
        try:
            _, peer = COORD.peer_of(COORD.read_state(), COORD_ID)
            if peer:
                known.extend(COORD.shadow_peer_queue(peer, now))
                known = [q for q in known if not (
                    prize_priority(q.get("prize"), q.get("room")) <= 1
                    and COORD.peer_claimed(room_key, q.get("room"), q["draw"], peer, now))]
        except Exception as e:
            return f"共享队列读失败，不能当空队列（{type(e).__name__}）"
    ok, why, _ = xiaomi_low_value_gate(prize, remaining, known, now, room)
    return None if ok else why

def effective_return_lead(q, configured_lead):
    """每轮实际返房提前量: 低价值手机最多120秒; 点名/续守保留原设备提前量。"""
    try:
        lead = max(0.0, float(configured_lead))
    except (TypeError, ValueError):
        lead = 120.0
    if q.get("shared_from") == "user" or q.get("_recover_guard"):
        return lead
    if is_low_value_phone(q.get("prize")):
        return min(lead, 120.0)
    return lead

def refresh_patrol_peer(now=None, force=False):
    """巡房路径刷新对方认领快照; 失败保留最近成功值, 不把读故障当作对方未认领。"""
    if COORD is None:
        return COORD_PEER[0] if "COORD_PEER" in globals() else None
    now = time.time() if now is None else now
    if not force and now - _PATROL_PEER_REFRESH_AT[0] < 1.0:
        return COORD_PEER[0]
    _PATROL_PEER_REFRESH_AT[0] = now
    try:
        _peer_id, peer = COORD.peer_of(COORD.read_state(), COORD_ID)
        COORD_PEER[0] = peer
    except Exception:
        # 状态读取失败不能清空最近已知认领, 避免双台同时执行同一轮。
        pass
    return COORD_PEER[0]


def _peer_has_claimed_round(q, now, peer=None, peer_claimed_fn=None):
    if peer is None:
        peer = COORD_PEER[0] if "COORD_PEER" in globals() else None
    if peer_claimed_fn is None and COORD is not None:
        peer_claimed_fn = getattr(COORD, "peer_claimed", None)
    if peer is None or not callable(peer_claimed_fn):
        return False
    try:
        return bool(peer_claimed_fn(room_key, q.get("room"), q.get("draw"), peer, now))
    except Exception:
        return False

def queue_patrol_eligibility(q, now, return_lead_s, queue_items=None, current_room=None,
                             peer=None, peer_claimed_fn=None):
    """巡房/等待/返房截止统一使用的队列资格。
    返回(eligible, reason, 本轮有效提前量)。对方认领只让本机暂不接管, 不删除条目。
    点名/续守/双守房不被对方认领拦; 点名/续守的低价值门禁豁免保持原样。"""
    try:
        draw = float(q.get("draw", 0))
    except (TypeError, ValueError):
        return False, "invalid_draw", 0
    if draw <= now + 20:
        return False, "expired", 0
    if q.get("followed_known") is False:
        return False, "not_followed", 0
    if current_room and room_key(q.get("room", "")) == room_key(current_room):
        return False, "current_room", 0
    if float(q.get("_claim_retry_at", 0) or 0) > now:
        return False, "claim_retry", 0

    named = q.get("shared_from") == "user"
    recovery = bool(q.get("_recover_guard"))
    double_round = is_double_room(q.get("room", "")) and draw - now <= 100
    if not (named or recovery or double_round) and _peer_has_claimed_round(q, now, peer, peer_claimed_fn):
        return False, "peer_claimed", 0

    if CFG.get("low_value_gate") and is_low_value_phone(q.get("prize")) and not (named or recovery):
        known = list(queue_items or [])
        known.extend(list(COORD_SHADOW) if "COORD_SHADOW" in globals() else [])
        # 已由對方認领的顶级轮不能继续挡本机低价值轮(与参加前门禁口径一致)。
        known = [item for item in known if not (
            prize_priority(item.get("prize"), item.get("room")) <= 1
            and _peer_has_claimed_round(item, now, peer, peer_claimed_fn))]
        ok, _reason, _nearest = xiaomi_low_value_gate(
            q.get("prize"), int(draw - now), known, now, q.get("room"))
        if not ok:
            # 仍保留该轮的有效返房时刻供等待循环计算下一次唤醒；但它不构成巡房中断。
            return False, "low_value_gate", effective_return_lead(q, return_lead_s)

    return True, "eligible", effective_return_lead(q, return_lead_s)

def queue_return_done(q, now, ok):
    """返房条目何时可删(纯函数可单测): 正常结束(参加/错过已记录)删;
    异常中断且开奖还远(>120秒)且没重试过则保留, 下一轮/重启重返一次,
    不许异常把队列轮次吃掉; 重试过或临开奖异常才删(防死循环拖死队列)。"""
    if ok:
        return True
    if q.get("_return_retries", 0) >= 1:
        return True
    return q["draw"] - now <= 120
def queued_target_after(qs, room, now, secs, lead=300):
    """当前面板是更早的非目标批次时, 同房队列里是否还有稍后开奖的目标轮
    (2026-12-15 16:32实测: 彩虹夫妇队列红米16:36:00返房, 面板先读到HW
    16:32:49非目标批次, 旧代码跳过+15分钟冷却+删队列, 目标轮被吃掉)。
    仅当当前批次<=120秒内开奖、目标轮在返房窗口内且比本批晚>90秒才等。"""
    if secs is None or secs > 120: return None
    cands = [q for q in qs if room_key(q.get("room", "")) == room_key(room)
             and 0 < q["draw"] - now <= lead and q["draw"] - (now + secs) > 90]
    return min(cands, key=lambda q: q["draw"]) if cands else None
_ACCESSORY_RE = re.compile(r"(?:iPhone|iPad|MacBook|华为|小米|苹果|红米|Redmi|OPPO|vivo|三星|Samsung|荣耀|一加|OnePlus|真我|realme)[^，。；]{0,24}?(?:手机壳|保护壳|保护套|耳机|手环|充电器|数据线|钢化膜|支架|表带)", re.I)  # 先判物品类别(Codex五轮: iPhone17ProMax手机壳/iPad保护壳/小米手环曾进参加)
def normalize_prize_text(txt):
    """型号被倒计时拆开拼回: 苹果 05:41 18pro -> 苹果18pro (2026-12-17陈泽两轮漏因)。"""
    t = ocr_fix(txt or "")
    t = re.sub(r"苹果\s*\d{1,2}[:：]\d{2}\s*(1[678]|Duo|Pro)", r"苹果\1", t, flags=re.I)
    t = re.sub(r"(iPhone)\s*\d{1,2}[:：]\d{2}\s*(1[678])", r"\1\2", t, flags=re.I)
    return t
def classify_panel(txt, seg="", room=None):
    """页面类型分类(2026-12-18 B批): discount=折扣会员/满减页不参加不入队不冷却;
    target=真福袋目标; nontarget=明确非目标; uncertain=不确定有限重读不冷却。
    真会员特殊放行默认关(CFG member_special_allow), 无样本宁漏不错。"""
    t = normalize_prize_text(txt or ""); sg = normalize_prize_text(seg or "")
    if "福袋奖品" in t and "prize_segment" in globals():
        _full = normalize_prize_text(prize_segment(t))
        if len(_full) > len(sg):
            sg = _full
    has_bag = any(k in t for k in ("福袋奖品", "超级福袋", "人已参加", "参与条件", "一键发表评论", "去发表评论"))
    discount = bool(re.search(r"满\s*\d+\s*钻\s*减\s*\d+\s*钻", t)
                    or ("会员红包" in t and re.search(r"[Vv]?满\s*\d+|减\s*\d+\s*钻", t))
                    or ("共1份" in t and not has_bag))
    if discount and not has_bag:
        return "discount"
    if is_target_prize(sg, room, t):
        return "target"
    if "福袋奖品" in t and sg.strip():
        # 奖品段明确读到且无目标型号: 明确非目标(配件/洗衣液等)
        if explicit_non_target_product(sg) or re.search(r"洗衣|平板|iPad|MacBook|iPhone|苹果|红米|Redmi", sg, re.I):
            return "nontarget"
        return "uncertain"
    return "uncertain"
def is_target_prize(seg, room=None, txt=""):
    """奖品段是否手机/iPad/MacBook(Codex四轮): 配件段先剥掉再判
    (iPhone17手机壳/华为耳机曾进参加); 陈泽/旭旭宝宝会员红包=iPhone
    只认会员红包标记, 不整房放行(陈伯房洗衣液曾进参加)。"""
    clean = _ACCESSORY_RE.sub("", normalize_prize_text(seg or ""))
    if re.search(r"\d+(?:\.\d+)?\s*英寸[^，。]{0,16}?平|iPhone|iPad|平板|MacBook|苹果\s*(?:1[678]|Duo)|红米|Redmi|(?:小米|华为|荣耀|OPPO|vivo|三星|Samsung|一加|OnePlus|真我|realme)\s*\d|手机(?!壳)", clean, re.I):  # 品牌不能单独当手机(Codex五轮)
        return True
    if CFG.get("member_special_allow") and room and any(x in str(room) for x in ("陈泽", "旭旭宝宝")) \
       and "会员红包" in (txt or seg or "") \
       and not re.search(r"手机壳|保护壳|保护套|耳机|手环|洗衣液|洗衣凝珠|拍立得", seg or ""):
        return True
    return False
def pick_queue(qs, now, lead=300):
    """队列取舍纯函数: 到返房时间的轮次里, 与最早轮开奖差<180秒时按iPhone>MacBook>其他手机取舍"""
    due = [q for q in qs if q["draw"] - now <= effective_return_lead(q, lead)
           and q.get("_claim_retry_at", 0) <= now and q.get("followed_known") is not False]
    if not due: return None
    rec = [q for q in due if q.get("_recover_guard")]
    if rec: return min(rec, key=lambda q: q["draw"])  # 重启续守优先(Codex三轮)
    def _pr(q):
        try: return prize_priority(q.get("prize"), q.get("room"))
        except TypeError: return prize_priority(q.get("prize"), q.get("room"))
    due = [q for q in due if q.get("shared_from") == "user" or not any(o is not q and _pr(o) < _pr(q) and abs(o["draw"] - q["draw"]) < 180 and o.get("followed_known") is not False for o in qs)]  # 撞<180秒更高档轮挡低档出发(iPhone>MacBook>其他); 本机接不了的轮不挡(Codex四轮)
    if not due: return None  # 出发前决定撞时间, 不进房后才拦(Codex三轮)
    earliest = min(due, key=lambda q: q["draw"])
    # 只在已到期轮里撞时间取舍(Codex二轮: 未到期iPhone轮不抢175秒普通轮)
    cands = [q for q in due if abs(q["draw"] - earliest["draw"]) < 180]
    return min(cands, key=lambda q: (prize_priority(q.get("prize"), q.get("room")), q["draw"]))
def conflict_top(qs, draw_epoch, prize, room=None, peer=None):
    """本机自己队列有撞时间更高档轮才让位(Codex四轮): iPhone>MacBook>其他手机,
    MacBook撞iPhone让位、其他手机撞iPhone/MacBook让位; 对方已守/已认领或
    本机未关注接不了的队列轮不挡本机可参加轮。"""
    _rnd = globals().get("_ROUND")
    if _rnd is not None and (_rnd.get() or {}).get("user_round"): return None  # 用户提醒最高优先, 不让位
    _tier = prize_priority(prize, room)
    if _tier == 0: return None
    for q in qs:
        if q.get("followed_known") is False: continue
        if peer is not None and COORD is not None and hasattr(COORD, "peer_claimed") \
           and COORD.peer_claimed(room_key, q.get("room"), q["draw"], peer, time.time()): continue
        if prize_priority(q.get("prize"), q.get("room")) < _tier and abs(q["draw"] - draw_epoch) < 180:
            return q
    return None
def known_far_round(name, now):
    """已知同房未到该轮有效返房窗口时不重复进房; 各轮按自身提前量判断。"""
    configured = CFG.get("return_lead_s", 180)
    return any(room_key(q.get("room", "")) == room_key(name)
               and q.get("draw", 0) - now > effective_return_lead(q, configured)
               for q in list(queue) + list(COORD_SHADOW))
def patrol_plan(queue_draws, now, return_lead_s):
    """远期队列巡房计划纯函数(2026-12-18 16:42用户: 小米应巡房却久等):
    远期轮只排队不守房/不干等; 无候选时多翻屏找关注房, 干等封顶15秒就刷新重查;
    近轮(<=返房+60)只翻1屏, 等待精确到返房时刻不超。返回(可上滑屏数, 干等秒)。"""
    draws=[d for d in (queue_draws or []) if d and d>now]
    if not draws:
        return 3, 15
    remain=min(draws)-now
    if remain>return_lead_s+180:
        return 3, 15
    if remain>return_lead_s+60:
        return 2, 15
    return 1, max(0, min(60, remain-return_lead_s))
def patrol_deadline(queue_items, now, return_lead_s, current_room=None, peer=None, peer_claimed_fn=None):
    """统一资格后的巡房返房截止。
    各轮用自己的有效提前量(低价值手机最多120秒); 优先最早到达返房截止的轮。
    纯函数可测, peer/peer_claimed_fn可注入; 未传时兼容读取COORD_PEER/COORD.peer_claimed。
    返回(是否进入截止前90秒, 截止轮, 距其返房时刻秒)。"""
    cands = []
    pending = []
    for q in (queue_items or []):
        eligible, reason, lead = queue_patrol_eligibility(
            q, now, return_lead_s, queue_items, current_room, peer, peer_claimed_fn)
        if lead:
            to_return = float(q["draw"]) - lead - now
            if eligible:
                cands.append((to_return, q))
            elif reason == "low_value_gate":
                pending.append((to_return, q))
    # 已具备返房资格的轮次先决定是否中断巡房。若仅剩被低价值门禁挡住的轮次，
    # 返回其预计120秒门槛时刻供等待循环≤2秒复查，但不得因此中断/停止巡房。
    if cands:
        to_return, nxt = min(cands, key=lambda item: (item[0], item[1].get("draw", 0)))
        return to_return <= 90, nxt, to_return
    if pending:
        to_return, nxt = min(pending, key=lambda item: (item[0], item[1].get("draw", 0)))
        return False, nxt, to_return
    return False, None, None

def patrol_must_stop(current_room=None, peer=None, peer_claimed_fn=None):
    """巡房中是否已跨过统一资格判断后的队列返房时刻(立刻收尾返房)。"""
    if peer is None and peer_claimed_fn is None:
        peer = refresh_patrol_peer()
    blocked, nxt, to_return = patrol_deadline(
        queue, time.time(), CFG.get("return_lead_s", 180), current_room, peer, peer_claimed_fn)
    return (blocked and to_return is not None and to_return <= 0), nxt

def wait_for_patrol_queue(max_wait_s):
    """等待巡房返房窗口时，每≤2秒导入新提醒并复核同一资格判断。
    返回True表示应回主循环处理到期返房；无合格候选(如对方已认领)则提前返回巡房。"""
    start = time.time()
    while time.time() - start < max(0.0, max_wait_s):
        import_user_queue()
        peer = refresh_patrol_peer()
        blocked, nxt, to_return = patrol_deadline(
            queue, time.time(), CFG.get("return_lead_s", 180), peer=peer)
        if nxt is None or (blocked and to_return is not None and to_return <= 0):
            return True
        remaining = max_wait_s - (time.time() - start)
        if remaining <= 0:
            break
        time.sleep(min(2.0, remaining))
    return False

def queue_str():
    if not queue: return "队列无已知真实开奖"
    q = queue[0]
    return f"{q['room']} {datetime.datetime.fromtimestamp(q['draw']).strftime('%H:%M:%S')}开奖"
def write_status(room, doing, last):
    if DEVICE_LOCK is not None and DEVICE_LOCK.held:
        _check_ownership()
    coord_publish(doing)
    status = {"ts": iso(), "room": room, "doing": doing, "last": last, "guard": GUARD,
              "queue_next": queue_str(), "queue": queue, "shadow_queue": COORD_SHADOW, "stats": stats,
              "mode": CFG.get("mode"), "code_ver": CODE_VER}
    # _commit使用同目录唯一临时文件、读回校验、单次os.replace, 不走_atomic_json的
    # 最长数秒重试/备份移动/直写兜底, 避免心跳状态写入拖慢主循环或暴露半截JSON。
    try:
        _commit(os.path.join(STATE_DIR, "status-now.json"), status)
    except Exception:
        pass

class PatrolYield(BaseException):
    """巡房返房预算到期: 穿透通用Exception重试处理, 只在未点参加的
    普通巡房/找房阶段抛出; 首次任务点击前清截止, 已参加/可能参加绝不抛。"""

_PATROL_CUTOFF = [None]
_PATROL_NEEDS_LIST = [False]

def _patrol_remaining():
    at = _PATROL_CUTOFF[0]
    if at is None:
        return None
    left = at - time.time()
    if left <= 0:
        raise PatrolYield()
    return left

def _patrol_sleep(seconds, deadline=None):
    left = _patrol_remaining()
    delay = seconds if left is None else min(seconds, left)
    if deadline is not None:
        delay = min(delay, max(0.0, deadline - time.time()))
    if delay <= 0:
        if deadline is None:
            _patrol_remaining()
        return
    try:
        if CFG.get("four_conditions") and _GATE_GUARD is not None:
            # 门禁等待继承截止: 落稳等待不能被门禁拖过进房12秒
            _until = time.time() + delay
            if deadline is not None:
                _until = min(_until, deadline)
            try:
                _GATE_GUARD.wait(delay, deadline=_until)
            except TypeError:
                _GATE_GUARD.wait(delay)
        else:
            time.sleep(delay)
    except TimeoutError:
        return  # 门禁等待已耗满本次sleep/截止, 交调用方按截止处理
    if deadline is None:
        _patrol_remaining()

def _patrol_cutoff(queue_items, now, room=None):
    peer = refresh_patrol_peer(now)
    blocked, nxt, delta = patrol_deadline(
        queue_items, now, CFG["return_lead_s"], room, peer=peer)
    if nxt is None or delta is None:
        return None
    eligible, _reason, _lead = queue_patrol_eligibility(
        nxt, now, CFG["return_lead_s"], queue_items, room)
    return now + delta if eligible else None

def _return_list_proven(deadline):
    """巡房中断后下次点头像前先正向证实已回直播列表, 未证实不点旧坐标。"""
    previous = _PATROL_CUTOFF[0]
    _PATROL_CUTOFF[0] = deadline
    try:
        d = navigate_to_list()
        return bool(d is not None and is_live_list(d))
    except (PatrolYield, Exception):
        return False
    finally:
        _PATROL_CUTOFF[0] = previous

def _req_http(path, data=None, timeout=15):
    # 单步超时上限15秒(2026-12-14 12:25停更): 读屏正常3-8秒, 点按/滑动<2秒;
    # 旧40秒让单步卡住最长拖40秒、读屏重试拖124秒, 队列轮次直接过期
    r = urllib.request.Request(BASE + path,
        data=json.dumps(data).encode() if data else None,
        headers={"X-Token": TOKEN, "Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=timeout) as f:
        b = f.read()
        return json.loads(b) if b[:1] == b"{" else b

def _deadline_left(deadline):
    return None if deadline is None else float(deadline) - time.time()

def _req(path, data=None, timeout=15, deadline=None):
    left = _patrol_remaining()
    if left is not None:
        timeout = min(float(timeout), float(left))
    dleft = _deadline_left(deadline)
    if dleft is not None:
        if dleft <= 0:
            raise TimeoutError("deadline exceeded before request")
        timeout = min(float(timeout), dleft)
    base_path = str(path).split("?", 1)[0]
    readonly = base_path in ("/ocr", "/health", "/shot")
    if CFG.get("four_conditions") and readonly and _GATE_GUARD is not None:
        return _GATE_GUARD.call_readonly(_req_http, path, data, timeout, deadline=deadline)
    return _req_http(path, data, timeout)

def ocr(deadline=None):
    t0 = time.time(); last = None
    for i in range(2):  # 44: 同一次读屏总共2次请求
        if deadline is not None and time.time() >= deadline:
            last = TimeoutError("ocr deadline exceeded")
            break
        try:
            d = _req("/ocr", deadline=deadline)
            if deadline is not None and time.time() > deadline:
                raise TimeoutError("ocr result arrived after deadline, discarded")
            _ocr_seq[0] += 1
            _append("ocr-raw", {"seq": _ocr_seq[0], "ts": iso(), "dur_ms": int((time.time()-t0)*1000),
                                "lines": d.get("lines", []),
                                "shot_ms": d.get("shot_ms"), "ocr_ms": d.get("ocr_ms")})
            return d
        except Exception as e:
            last = e
            if i == 0:
                if deadline is not None and time.time() + 2 > deadline:
                    break  # 41: 重试也不能越过进房截止
                _patrol_sleep(2 if deadline is None else min(2, max(0, deadline - time.time())))
    clog("ocr_fail", str(last))
    raise last
def ocr_safe(deadline=None):
    try: return ocr(deadline=deadline)
    except Exception: return None
def ocr_region(region):
    """裁剪识图(2026-12-17提速): 只截左上角图标区轮询, 图标一弹出立刻点。"""
    return _req(f"/ocr?region={region[0]},{region[1]},{region[2]},{region[3]}")
def ocr_region_safe(region):
    try: return ocr_region(region)
    except Exception: return None
def _action_req(path, data, retries=0, deadline=None):
    # bridge 502/超时接住不崩溃(2026-12-18 23:27上滑502未接住崩溃2分26秒,
    # 00:38/01:1x同型): 502时动作是否已执行未知, tap/key绝不盲重试(防重复
    # 参加/付费), 返回ok=False交后续读屏核实真实状态; swipe只在列表/刷视频
    # 用, 有界重试1次。状态以读屏为准, 不以动作回执为准。
    last = None
    for i in range(retries + 1):
        if stop_active():  # 每次尝试前重查, 含滑动重试间隔期间新到的停令
            return {"ok": False, "err": "stop_active", "dispatched": False}
        if deadline is not None and time.time() >= deadline:
            return {"ok": False, "err": "deadline_exceeded", "dispatched": False}
        try:
            return _device_action(lambda: _req(path, data, deadline=deadline), _deadline=deadline)
        except GateBusy:
            return {"ok": False, "err": "gate_busy", "dispatched": False}
        except RuntimeError as e:
            if "stop_active_before_dispatch" in str(e):
                return {"ok": False, "err": "stop_active", "dispatched": False}
            last = e
            clog("action_fail", f"{path} 第{i+1}次失败 {e}")
            if i < retries:
                if deadline is not None and time.time() + 2 > deadline:
                    break
                _patrol_sleep(2, deadline=deadline)
        except Exception as e:
            last = e
            clog("action_fail", f"{path} 第{i+1}次失败 {e}")
            if i < retries:
                if deadline is not None and time.time() + 2 > deadline:
                    break
                _patrol_sleep(2)
    return {"ok": False, "err": str(last)}
def tap(x, y, deadline=None):
    # 普通点按input tap(2026-12-21 17:02-17:10实测: 同点滑动120ms点底栏
    # 「我」下午几十次全失败、17:02又失败, 改input tap同坐标一次进主页,
    # 随后关注/直播中/福袋图标均由input tap打开; 点按仍间歇被吞, 回列表
    # 重试走nav_tap换落点/换手法, 不靠单一手法硬点)
    return _action_req("/tap", {"x": int(x), "y": int(y)}, deadline=deadline)
def nav_tap_variant(attempt):
    # 回列表每步重试变体: (手法, dy)。同一步被吞时换落点(底栏图标在文字
    # 上方约30px, 17:08点首页y1400成/y1431败)并轮换一次120ms按压。
    return (("tap", 0), ("tap", -30), ("swipe120", -15), ("tap", 0),
            ("tap", -30), ("swipe120", 0), ("tap", -15), ("tap", 0))[attempt % 8]
def nav_tap(x, y, attempt):
    method, dy = nav_tap_variant(attempt)
    if method == "swipe120":
        return _action_req("/swipe", {"x1": int(x), "y1": int(y) + dy,
                                      "x2": int(x), "y2": int(y) + dy, "ms": 120})
    return tap(x, int(y) + dy)
def key(c): return _action_req("/key", {"code": c})
def swipe(x1, y1, x2, y2): return _action_req("/swipe", {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "ms": 400}, retries=1)
def texts(d): return [l["text"] for l in d.get("lines", [])]
def find(d, keys): return [l for l in d.get("lines", []) if any(k in l["text"] for k in keys)]
def panel(d):
    lines = [l for l in d.get("lines", []) if l["y"] > 350]
    return " ".join(l["text"] for l in lines), lines

# 弹窗清单(实测, 2026-12-14罗列): 一般按X取消, 绝不点领取/支付/开心收下/立即使用/抽/抢。
# 福袋面板、粉丝团任务、会员红包(三人组)是参加入口, 不在此关。更新/权限弹窗未实测, 不编造关键词。
POPUPS = [
    # 隐私指引(2026-12-15 11:39实测): 强停重开后弹"个人信息保护指引",
    # 不同意(361,1015)/同意(360,1104); 不处理则回列表全被挡、反复强停打转。
    # 必须精确匹配"同意"整行, 子串匹配会误点"不同意"。
    ("隐私指引", ("个人信息保护指引",), (360, 1104)),
    # 系统无响应(2026-12-14 13:49实测): "抖音无响应。是否将其关闭?" 关闭应用(247,1288)/等待(216,1383)
    # 不处理则回列表点按全被弹窗挡住, 原地打转16分钟; 必须点关闭应用重开, 绝不点等待
    ("应用无响应", ("无响应。是否将其关闭", "无响应，是否将其关闭", "无响应,是否将其关闭"), tuple(geo("popup_unresponsive_xy"))),
    ("支付/团购", ("放弃支付", "立即支付", "确认付款", "收银台"), None),
    ("优惠券", ("券福利", "立即使用", "开心收下", "0.01元得", "领取直播间优惠券", "抖音月付"), tuple(geo("popup_coupon_xy"))),
    ("转盘", ("新用户专享抽奖福利", "恭喜抽到特等奖"), (50, 650)),
    ("小窗提示", ("开启小窗", "继续等待福袋"), None),  # 点"暂时不用"
    ("会员页", ("专属会员", "充值并支付"), None),      # 点"我知道了", 绝不充值
    ("开奖结果", ("未中奖，好运在路上",), tuple(geo("popup_result_xy"))),  # 小米实测标题y400/我知道了y896与华为同几何, X在y1150; 旧1189低40px点空, 弹窗挡退房(2026-12-17国岳退房26秒),  # 点X, 不点"我知道了"(会开商品页)
    ("智慧助手位置", ("智慧助手", "访问位置信息"), None),
]
def popup_kind(txt):
    # 2026-12-26华为卡死54分钟: 弹窗OCR拆行只读到"关闭应用/等待",
    # 原精确句"无响应。是否将其关闭"没读全, 弹窗没被认出。放宽:
    # 关闭应用+(无响应或等待)同屏即系统无响应弹窗(聊天文字不会同屏
    # 出现关闭应用按钮)。绝不点等待, close_popup点关闭应用重开。
    if "关闭应用" in txt and ("无响应" in txt or "等待" in txt):
        return "应用无响应"
    if "智慧助手" in txt and "访问位置信息" in txt:
        return "智慧助手位置"
    for kind, keys, _ in POPUPS:
        if kind in ("智慧助手位置", "应用无响应"): continue
        if any(k in txt for k in keys): return kind
    return None

def close_popup(room, d, allow_back=False):
    """读屏有弹窗就按X关掉, 关完复读确认。返回新读屏; 无弹窗返回None。
    返回键在直播间会退房(09:43实测), 默认不用, 只有allow_back(列表/刷视频)才用。"""
    txt = " ".join(texts(d)); kind = popup_kind(txt)
    if not kind: return None
    if stop_active():
        alog(room, "关弹窗", f"{kind}弹窗但停令生效, 不点任何按钮")
        return d
    if allow_back and kind == "应用无响应":
        # 列表弹窗处理受近轮与五次上限保护, 不绕过探活计数直接强停重开
        if any(q.get("draw", 0) - time.time() < CFG.get("return_lead_s", 180) + 60
               for q in globals().get("queue", [])):
            alog(room, "关弹窗", "应用无响应弹窗但队列有近轮, 先返房不处理弹窗")
            return d
        _limit = globals().get("_fault_limit_hit")
        if _limit and _limit("unresponsive_popup", room):
            return d
        _handled = globals().get("_fault_handled")
        if _handled:
            _handled("unresponsive_popup")
    t0 = time.time()
    if kind == "应用无响应":
        if guarding_future(): return None
        btn = find(d, ["关闭应用"])
        if btn: tap(btn[0]["x"], btn[0]["y"])
        else: tap(*tuple(geo("popup_unresponsive_xy")))  # 13:49实测坐标兜底
        _patrol_sleep(3)
        # 关闭后重开抖音, 后续navigate_to_list走我→关注→直播中回列表
        try:
            r2 = _device_run(["adb", "-s", CFG["device"], "shell", "monkey", "-p", "com.ss.android.ugc.aweme",
                            "-c", "android.intent.category.LAUNCHER", "1"],
                           capture_output=True, timeout=20 if _patrol_remaining() is None else min(20, _patrol_remaining()))
        except Exception as e:
            alog(room, "关弹窗", f"应用无响应点关闭应用后重开抖音失败 {e}", t0)
            return ocr_safe()
        _patrol_sleep(8)
        d2 = ocr_safe()
        gone = d2 is not None and popup_kind(" ".join(texts(d2))) != kind
        alog(room, "关弹窗", f"应用无响应点关闭应用重开抖音{'成功' if gone else '未确认'}, 不点等待", t0)
        return d2
    if kind == "智慧助手位置":
        btn = [l for l in d.get("lines", []) if l["text"].strip() == "禁止"]
        if btn: tap(btn[0]["x"], btn[0]["y"])
        else:
            alog(room, "关弹窗", "智慧助手位置弹窗未读到整行禁止, 不盲点不点允许", t0); return d
    elif kind == "支付/团购":
        btn = find(d, ["放弃支付", "确定放弃"])
        if btn: tap(btn[0]["x"], btn[0]["y"])
        elif allow_back: key(4)
        else:
            alog(room, "关弹窗", "支付页无放弃支付且在房内不用返回键, 不点支付", t0); return d
    elif kind == "隐私指引":
        btn = [l for l in d.get("lines", []) if l["text"].strip() == "同意"]
        if btn: tap(btn[0]["x"], btn[0]["y"])
        else: tap(360, 1104)  # 11:47实测坐标兜底
    elif kind in ("小窗提示", "会员页"):
        btn = find(d, ["暂时不用"] if kind == "小窗提示" else ["我知道了"])
        if btn: tap(btn[0]["x"], btn[0]["y"])
        elif allow_back: key(4)
        else: return d
    else:
        xs = [l for l in d.get("lines", []) if l["text"].strip() in ("X", "x", "×") and l["y"] > 400]
        if xs:
            x = max(xs, key=lambda l: l["y"]); tap(x["x"], x["y"])
        else:
            fx, fy = dict((k, v) for k, _, v in POPUPS)[kind]; tap(fx, fy)
    _patrol_sleep(1.2); d2 = ocr_safe()
    gone = d2 is not None and popup_kind(" ".join(texts(d2))) != kind
    if not gone and allow_back:
        key(4); _patrol_sleep(2); d2 = ocr_safe()
        gone = d2 is not None and popup_kind(" ".join(texts(d2))) != kind
    _how = "点同意关闭" if kind == "隐私指引" else "按X关闭"
    alog(room, "关弹窗", f"{kind}弹窗{_how}{'成功' if gone else '未确认关掉'}, 不领取不支付", t0)
    return d2

def gate_check():
    """小米两条标准(2026-12-21用户): 连家里WiFi Younger的wifi_5G + 插电充电即可操作,
    插电有人用也接管; Windows局域网adb连通只是技术前提。返回(ok,reason)。
    实现在display_profile.gate_check, runner与watchdog共用同一份判定。"""
    if display_profile is None:
        return False, "display_profile模块缺失, 不启动"
    ok, reason, _adb_ok = display_profile.gate_check(CFG["device"])
    return ok, reason

def _display_log(event, detail):
    clog(event, detail)

def apply_display(profile, reason):
    """切显示配置并读回核对(2026-12-16用户: 拔电停抽归还恢复原版1080x2400/
    密度440/120Hz/动画1.0, 下次开抽前切回720x1600/293/60Hz/动画0)。
    返回(ok,detail); 失败时期望配置留在state/display_profile.json待watchdog重试。"""
    if display_profile is None:
        alog("通道", "显示配置", f"display_profile模块缺失, 无法切到{profile} reason={reason}")
        return False, {"error": "display_profile missing"}
    _check_ownership()
    DEVICE_LOCK.require_owner()
    ok, data = display_profile.apply_display_profile(
        CFG["device"], profile, reason, STATE_DIR, log=_display_log, run=_display_run)
    rb = data.get("readback") or {}
    alog("通道", "显示配置",
         f"{'已切到' if ok else '未切成'}{profile} reason={reason} "
         f"读回 size={rb.get('size')} density={rb.get('density')} "
         f"peak_refresh_rate={rb.get('peak_refresh_rate')} animations={rb.get('animation_scales')} "
         f"pending={data.get('pending')} error={data.get('error')}")
    return ok, data

_apply_display_unwrapped = apply_display

def apply_display(profile, reason):
    if profile == "draw" and CFG.get("four_conditions"):
        if _GATE_GUARD is None:
            raise GateUnknownTimeout("抽奖显示切换时看守器未启动")
        with _GATE_GUARD.action():
            return _apply_display_unwrapped(profile, reason)
    return _apply_display_unwrapped(profile, reason)

def guarding_future():
    if GUARD and (GUARD.get("state") == "unknown" or GUARD.get("draw_epoch", 0) > time.time()):
        return True
    try:
        pj = load_possibly_joined()
        return bool(pj and (pj.get("state") == "unknown" or pj.get("draw_epoch", 0) > time.time()))
    except Exception:
        return False

def _other_owner_alive():
    """Another live program owns the phone: do not touch display settings."""
    try:
        lk = read_lock() if read_lock else None
        if lk and lk.get("_invalid"):
            return True
        return bool(lk and lk.get("pid") not in (None, os.getpid())
                    and pid_alive and pid_alive(lk.get("pid")))
    except Exception:
        return False

def _cleanup_locks(lock):
    if DEVICE_LOCK is not None:
        try: DEVICE_LOCK.release()
        except Exception: pass
    try: os.remove(lock)
    except Exception: pass

def restore_original(reason):
    """停抽/拔电/归还恢复原版。正在等开奖绝不恢复打断; 开奖后由本进程退出
    路径或watchdog在条件失效时恢复。"""
    if not CFG.get("display_profile"):
        return True
    if guarding_future():
        alog("通道", "显示配置",
             f"正在等开奖不恢复原版打断, reason={reason}, 开奖后再恢复")
        return False
    ok, _data = apply_display("original", reason)
    return ok

def health():
    try:
        return _req("/health", timeout=10)
    except Exception as e:
        return {"ok": False, "err": str(e)}

def adb_reconnect():
    try:
        with open(os.path.join(STATE_DIR, "adb_outage.json"), encoding="utf-8") as fh:
            outage = json.load(fh)
        if outage.get("phase") == "alerted" and outage.get("refused"):
            return "5555 拒绝，等待 watchdog 限频重连"
    except (OSError, ValueError):
        pass
    dev = CFG["device"]
    try:
        _device_run(["adb", "disconnect", dev], capture_output=True, timeout=15)
        r = _device_run(["adb", "connect", dev], capture_output=True, timeout=15)
        out = (r.stdout + r.stderr).decode(errors="ignore").strip()
    except Exception as e:
        out = f"err:{e}"
    clog("adb_reconnect", out)
    return out

def recover_app(room, incident_id=None):
    _stop_fn = globals().get("stop_active")
    if _stop_fn and _stop_fn():
        alog(room, "通道断恢复", "停令生效, 不强停不启动抖音",
             event="app_restart_executed", incident_id=incident_id, restart_ok=False)
        return False
    left = _patrol_remaining()
    if left is not None and left < 45:
        raise PatrolYield()  # 预算不够强停重开, 先返房, 不拖过返房时刻
    t0 = time.time()
    try:
        r1 = _device_run(["adb", "-s", CFG["device"], "shell", "am", "force-stop", "com.ss.android.ugc.aweme"],
                       capture_output=True, timeout=15 if left is None else min(15, left))
        _patrol_sleep(2)
        if _stop_fn and _stop_fn():
            alog(room, "通道断恢复", "强停后收到停令, 不启动抖音",
                 event="app_restart_executed", incident_id=incident_id, restart_ok=False)
            return False
        left = _patrol_remaining()
        r2 = _device_run(["adb", "-s", CFG["device"], "shell", "monkey", "-p", "com.ss.android.ugc.aweme",
                        "-c", "android.intent.category.LAUNCHER", "1"],
                       capture_output=True, timeout=20 if left is None else min(20, left))
        if getattr(r1, "returncode", 1) != 0 or getattr(r2, "returncode", 1) != 0:
            alog(room, "通道断恢复", f"强制停止/重开命令失败 rc={getattr(r1,'returncode',None)}/{getattr(r2,'returncode',None)}, 不写成功",
                 t0, event="app_restart_executed", incident_id=incident_id, restart_ok=False)
            return False
    except PatrolYield:
        raise
    except Exception as e:
        alog(room, "通道断恢复", f"强制停止抖音重开异常 {e}, 交主循环读屏再判", t0,
             event="app_restart_executed", incident_id=incident_id, restart_ok=False)
        return False
    _patrol_sleep(8)
    # 83: 意图告警与执行日志共用incident_id, 同一次重启只计一次
    alog(room, "通道断恢复", "强制停止抖音重开", t0,
         event="app_restart_executed", incident_id=incident_id, restart_ok=True)
    return True

DOUYIN_PKG = "com.ss.android.ugc.aweme"
def foreground_pkg():
    try:
        r = subprocess.run(["adb", "-s", CFG["device"], "shell",
                            "dumpsys window displays | grep -E 'mCurrentFocus|mFocusedApp'"],
                           capture_output=True, timeout=12)
        out = (r.stdout or b"").decode(errors="ignore")
        m = re.search(r"mCurrentFocus=Window\{[^}]*\s([\w.]+)/", out)
        if m: return m.group(1)
        m = re.search(r"mFocusedApp=.*?([\w.]+)/", out)
        return m.group(1) if m else None
    except Exception:
        return None

def parse_wakefulness(out):
    """纯函数可单测: dumpsys power输出→awake/asleep/None。
    2026-12-16实测华为输出 mWakefulness=Awake + Display Power: state=ON;
    stay_on_while_plugged_in=7仍息屏(充电电流0), 不能只靠设置, 必须代码自愈。"""
    if not out: return None
    m = re.search(r"mWakefulness=(\w+)", out)
    if m:
        return "awake" if m.group(1) == "Awake" else "asleep"
    m = re.search(r"Display Power: state=(\w+)", out)
    if m:
        return "awake" if m.group(1) == "ON" else "asleep"
    return None

def screen_state():
    try:
        r = subprocess.run(["adb", "-s", CFG["device"], "shell",
                            "dumpsys power | grep -E 'mWakefulness=|Display Power'"],
                           capture_output=True, timeout=12)
        return parse_wakefulness((r.stdout or b"").decode(errors="ignore"))
    except Exception:
        return None

def is_lock_screen(d):
    """锁屏密码页: 只认明确密码/PIN/图案字样, 认到停手不输入不乱滑。"""
    if not d: return False
    tx = " ".join(texts(d))
    return any(k in tx for k in ("输入密码", "请输入密码", "输入PIN", "请输入PIN",
                                  "绘制解锁图案", "图案解锁", "密码错误"))

def ensure_screen_awake(room="列表页"):
    """息屏自愈(2026-12-16 09:07实测: 手机息屏后识图空画面、回列表全失败、
    反复强停重开抖音, 错过秦磊09:12:44与陈三废09:16:06两轮)。
    亮屏直接返回True不按键; 息屏keyevent 224唤醒后读屏确认;
    锁屏密码页停下汇报, 绝不输入密码/PIN。返回是否已亮屏可读。"""
    _patrol_remaining()
    st = screen_state()
    if st == "awake":
        return True
    if st is None:
        return False  # 读不到状态不乱按键, 交原回列表/通道恢复路径
    t0 = time.time()
    alog(room, "息屏唤醒", "发现息屏(mWakefulness非Awake), keyevent 224唤醒", t0)
    for _ in range(2):
        try:
            _device_run(["adb", "-s", CFG["device"], "shell", "input", "keyevent", "224"],
                           capture_output=True, timeout=15)
        except Exception as e:
            alog(room, "息屏唤醒", f"唤醒按键失败 {e}", t0)
            return False
        _patrol_sleep(2)
        if screen_state() == "awake":
            break
    d = ocr_safe()
    if is_lock_screen(d):
        alog(room, "息屏唤醒", "唤醒后是锁屏密码页, 停下不输入密码/PIN, 等用户解锁", t0)
        return False
    if screen_state() == "awake" and d and d.get("lines"):
        alog(room, "息屏唤醒", f"唤醒成功, 读屏{len(d['lines'])}行, 继续回列表/查房", t0)
        return True
    if screen_state() == "awake":
        # 亮屏但读屏空: 可能是滑动解锁页, 上滑一次再确认(密码页上方已停手)
        try:
            _device_run(["adb", "-s", CFG["device"], "shell", "input", "swipe",
                            "360", "1200", "360", "500", "400"],
                           capture_output=True, timeout=15)
        except Exception:
            pass
        _patrol_sleep(2)
        d = ocr_safe()
        if is_lock_screen(d):
            alog(room, "息屏唤醒", "上滑后是锁屏密码页, 停下不输入密码/PIN, 等用户解锁", t0)
            return False
        ok = bool(d and d.get("lines"))
        alog(room, "息屏唤醒", f"唤醒后读屏空, 上滑解锁{'成功读屏'+str(len(d['lines']))+'行' if ok else '仍读不到画面'}", t0)
        return ok
    alog(room, "息屏唤醒", "唤醒两次仍息屏, 交通道恢复路径处理", t0)
    return False

def ensure_douyin_foreground(room="列表页"):
    # 自愈兜底(2026-12-14 08:00): 抖音不在前台(通知页/桌面/别的App)时回列表点按全无效,
    # 先拉起抖音再走回列表; 只拉起不强停, 不打断已有页面状态
    _patrol_remaining()
    pkg = foreground_pkg()
    if pkg == DOUYIN_PKG:
        return False
    # 前台不是抖音或识别不出(None): 插电连家里WiFi时照常切回抖音抽(2026-12-23用户定, 不加前台门禁)
    t0 = time.time()
    try:
        _device_run(["adb", "-s", CFG["device"], "shell", "monkey", "-p", DOUYIN_PKG,
                        "-c", "android.intent.category.LAUNCHER", "1"],
                       capture_output=True, timeout=20)
    except Exception as e:
        alog(room, "通道断恢复", f"非抖音页面(前台={pkg})拉起抖音失败 {e}", t0)
        return False
    _patrol_sleep(6)
    alog(room, "通道断恢复", f"非抖音页面(前台={pkg})已拉起抖音, 前台复核={foreground_pkg()}", t0)
    return True

def is_live_list(d):
    tx = texts(d)
    return (any(l["text"] == "正在直播" and l["y"] < geo("live_title_y") for l in d.get("lines", []))
            and not any("我的关注" in t or "隐私设置" in t for t in tx)
            and not any("你关注的人暂未开播" in t for t in tx))

def is_drawer(d):
    # 首页左上角菜单抽屉(2026-12-21 17:01截图: 扫一扫/通知消息/常用功能
    # 盖住大半屏, 右侧只露推荐页一角和底栏「首页」; 刷视频误认底栏
    # 「首页」反复点、每5分钟重试困住一下午, 返回键一次可关)
    if not d: return False
    tx = texts(d)
    return (any("通知消息" in t for t in tx)
            and any(k in t for t in tx for k in ("常用功能", "扫一扫", "常用小程序")))

def is_login_page(d):
    # 账号退出登录(2026-12-15 11:56实测): 停在手机号登录页, 回列表点按/返回键全无效,
    # 反复强停重开只会打断用户手动登录; 认到就停手等待, 只读屏复查。
    if not d: return False
    tx = " ".join(texts(d))
    return "登录后，体验完整功能" in tx or ("请输入手机号" in tx and "验证并登录" in tx)

_nav_fail_streak = [0]
_nav_last_force = [0.0]
_panel_last_force = [0.0]
def _navigate_once_safe():
    # 2026-12-17 02:38实测: 空列表等60秒后navigate_to_list里ocr 502未捕获,
    # runner直接崩溃退出, 靠watchdog 121秒后拉起。回列表通道异常只记日志+重连,
    # 返回None交主循环继续, 绝不因一次识图502退出。
    try:
        return _navigate_once()
    except Exception as e:
        alog("列表页", "执行异常", f"回列表识图/通道异常,不退出主循环: {e}")
        try:
            h = health(); clog("health_after_ocr_fail", str(h))
            if not h.get("ok"):
                adb_reconnect()
        except Exception:
            pass
        time.sleep(5)
        return None

def navigate_to_list():
    while True:
        d = _navigate_once_safe()
        while d is not None and is_login_page(d):
            _nav_fail_streak[0] = 0
            alog("列表页", "等待登录", "抖音已退出登录,停在手机号登录页;不点按不按返回键不强停,等用户在华为手机上重新登录,45秒后只读屏复查")
            _patrol_sleep(45)
            d = ocr_safe()
            if d is not None and not is_login_page(d):
                alog("列表页", "等待登录", "已离开登录页,恢复回直播列表")
                d = _navigate_once_safe()
        while d is not None and is_lock_screen(d):
            _nav_fail_streak[0] = 0
            alog("列表页", "等待解锁", "锁屏密码页,停下不输入密码/PIN不乱滑,等用户在华为手机上解锁,45秒后只读屏复查")
            _patrol_sleep(45)
            d = ocr_safe()
            if d is not None and not is_lock_screen(d):
                alog("列表页", "等待解锁", "已离开锁屏页,恢复回直播列表")
                d = _navigate_once_safe()
        if d is not None:
            _nav_fail_streak[0] = 0
            return d
        _nav_fail_streak[0] += 1
        # 连续回列表失败3次强停一次; 10分钟内不重复强停(2026-12-21实测:
        # 重开落推荐页后仍回不了列表, 反复强停只打转加重风控,
        # 12:19-12:26多次强停仍回不了列表)。强停后仍失败就退避45秒只读屏
        # 复查, 页面恢复后自然继续, 不再连环强停。
        if _nav_fail_streak[0] >= 3:
            _nav_fail_streak[0] = 0
            if time.time() - _nav_last_force[0] < 600:
                alog("列表页", "通道断恢复", "回列表仍失败且10分钟内已强停过, 不再强停, 退避45秒读屏复查")
                _patrol_sleep(45)
                return None
            if _fault_limit_hit("navigate_fail", "列表页"):
                _patrol_sleep(45)
                return None
            _nav_last_force[0] = time.time()
            incident = uuid.uuid4().hex
            _fault_handled("navigate_fail")
            alog("列表页", "通道断恢复", "连续回列表失败3次, 强制停止抖音重开(10分钟内只此一次)",
                 event="navigate_restart", incident_id=incident)
            _alert("NAVIGATE_FAIL_RESTART", room="列表页", incident_id=incident)
            recover_app("列表页", incident_id=incident)
            continue
        return None

def _navigate_once():
    """回关注直播列表只走用户2026-12-09定的路线: 右下角「我」→主页「关注」→
    关注页「直播中」。禁止点首页顶部「直播」页签(2026-12-14自加兜底插到
    路线前面, 2026-12-21页签点按被吞时5轮全耗在顶部, 永远走不到「我」)。"""
    ensure_screen_awake()  # 息屏先唤醒再回列表, 否则点按/强停全无效(2026-12-16实测)
    ensure_douyin_foreground()
    # 14次: 前面步骤(关抽屉/返回/点我)会耗掉尝试, 点关注被吞时须留足重试
    # (2026-12-21 17:20陌生主页回列表8次耗尽停在自己主页)
    for attempt in range(14):
        d = ocr()
        if is_lock_screen(d): return d  # 交navigate_to_list停手等待解锁, 不输入密码
        if popup_kind(" ".join(texts(d))):
            d = close_popup("列表页", d, allow_back=True)
        tx = texts(d)
        if is_login_page(d): return d  # 交navigate_to_list停手等待登录, 不点按不按返回键
        if attempt == 2 and not is_live_list(d):
            # 两轮点按仍回不了列表: 可能抖音被切到后台/通知页, 再拉起一次
            if ensure_douyin_foreground():
                continue
        if any("通知消息" in t or "超级福袋助手" in t for t in tx):
            key(4); _patrol_sleep(1); continue
        if any("分享给" in t or "分享此刻" in t for t in tx):
            key(4); _patrol_sleep(1); continue
        if any(t.startswith("作品") for t in tx) and any("橱窗" in t for t in tx):
            key(4); _patrol_sleep(1); continue
        if is_live_list(d): return d
        if any("你关注的人暂未开播" in t for t in tx):
            return d
        if any("隐私设置" in t for t in tx):
            key(4); _patrol_sleep(1); continue
        if any("打开看看" in t or "复制的口令" in t for t in tx):
            key(4); _patrol_sleep(1); continue
        if any("直播已结束" in t for t in tx):
            key(4); _patrol_sleep(3); continue
        # 路线第3步(已在关注页): 点「直播(N)」卡片进「正在直播」网格。
        # 只认关注页中段(live_tab2_y, 华为300-460/小米300-520)且须有
        # 关注页标志, 首页顶部页签不在此列。
        if any(k in " ".join(tx) for k in ("我的关注", "综合排序", "搜索用户备注")):
            hit = [l for l in d["lines"] if l["text"].startswith("直播") and geo("live_tab2_y")[0] < l["y"] < geo("live_tab2_y")[1] and l["x"] < 420]
            if hit:
                alog("列表页", "回列表路线", f"我→关注→直播中: 点关注页直播中({hit[0]['x']},{hit[0]['y']})")
                nav_tap(hit[0]["x"], hit[0]["y"], attempt); _patrol_sleep(2); continue
        # 路线第2步(已在我的主页): 点「关注」计数进关注页。须有主页
        # 标志, 防把推荐页顶部关注页签当主页关注数。
        # 只认自己主页标志: 别人主页也有抖音号/获赞/关注计数, 误认会点进
        # 对方关注列表(2026-12-21 17:18刷视频误入剑灵主页实测)
        if any(k in " ".join(tx) for k in ("编辑主页", "编辑资料")):
            hit = [l for l in d["lines"] if l["text"] == "关注" and l["x"] < 420 and 450 < l["y"] < 650]
            if hit:
                alog("列表页", "回列表路线", f"我→关注→直播中: 点主页关注({hit[0]['x']},{hit[0]['y']})")
                nav_tap(hit[0]["x"], hit[0]["y"], attempt); _patrol_sleep(2); continue
        # 路线第1步: 点右下角「我」。
        hit = [l for l in d["lines"] if l["text"] == "我" and l["y"] > 1350 and l["x"] > 550]
        if hit:
            alog("列表页", "回列表路线", f"我→关注→直播中: 点右下角我({hit[0]['x']},{hit[0]['y']})")
            nav_tap(hit[0]["x"], hit[0]["y"], attempt); _patrol_sleep(2); continue
        key(4); _patrol_sleep(2)
    d = ocr()
    if is_login_page(d): return d
    return d if is_live_list(d) else None

def refresh_empty_list(d):
    """空列表强制下拉刷新(2026-12-21 08:00-09:01: 页面不重拉,
    暂未开播一直挂着白等1小时)。刷新后复读,仍空才算真空。"""
    if not any("你关注的人暂未开播" in t for t in texts(d)):
        return d
    alog("列表页", "查房", "关注列表显示暂未开播, 下拉强制刷新复读")
    swipe(360, 500, 360, 1300); _patrol_sleep(3)
    d2 = ocr_safe()
    return d2 if d2 is not None else d

def list_rooms():
    d = ocr()
    if popup_kind(" ".join(texts(d))):
        # 弹窗盖在列表上时标题"正在直播"仍可读, is_live_list会误判正常
        # 列表空转(2026-12-26卡死54分钟)。先关弹窗再读列表。
        d = close_popup("列表页", d, allow_back=True) or ocr()
        if not is_live_list(d):
            d = navigate_to_list()
            if d is None: return [], ocr()
    if any("你关注的人暂未开播" in t for t in texts(d)):
        d = refresh_empty_list(d)
        if any("你关注的人暂未开播" in t for t in texts(d)):
            return [], d
    if not is_live_list(d) or any("分享给" in t for t in texts(d)):
        d = navigate_to_list()
        if d is None: return [], ocr()
        if any("你关注的人暂未开播" in t for t in texts(d)):
            d = refresh_empty_list(d)
            if any("你关注的人暂未开播" in t for t in texts(d)): return [], d
    if not is_live_list(d): return [], d
    rooms = _rooms_from_list_frame(d)
    alog("列表页", "查房发现", f"列表房间{[r[0] for r in rooms]}")
    return rooms, d

def _rooms_from_list_frame(d):
    """从当下列表帧解析房间坐标; 旧帧坐标绝不复用(43重排后重新定位)。"""
    rooms = []
    for l in (d or {}).get("lines", []):
        if (l["y"] >= geo("room_min_y") and l["text"] not in ("红包", "卖货") and 2 <= len(l["text"]) <= 12
                and not re.search(r"卖货|直播间|万人|热销|消费券|大促|欢迎|商品|推荐|直播中|正在直播|10万|收官|决赛|来也|大舞台|正在|我的关注|综合排序|全部|已关注|群聊|作品未看|店铺|橱窗|隐私|暂时没有更多|没有更多了|暂无更多", l["text"])):
            ax = 65 if l["x"] < 360 else 405
            rooms.append((l["text"], ax, l["y"]))
    return [r for r in rooms if not is_pseudo_room(r[0])]

def _relocate_in_list(room, d):
    """在新列表帧里重新定位同一主播; 找不到返回None, 不传旧坐标。"""
    if not d or not is_live_list(d):
        return None
    for name, ax, ay in _rooms_from_list_frame(d):
        if COORD is not None and hasattr(COORD, "same_room_strict"):
            if COORD.same_room_strict(name, room) and is_followed(name):
                return ax, ay
        elif room_key(name) == room_key(room):
            return ax, ay
    return None

def exit_room(room):
    t0 = time.time()
    for i in range(2):
        tap(*geo("exit_xy")); _patrol_sleep(1.2); d = ocr_safe()  # 退房X识图实测(677,168)
        if d is not None and is_live_list(d):
            alog(room, "退房", f"点退房X(677,168)第{i+1}次回列表", t0, tap={"x": 677, "y": 168}); return d
        if d is not None and popup_kind(" ".join(texts(d))):
            _pk = popup_kind(" ".join(texts(d)))
            d = close_popup(room, d) or d  # 弹窗挡退房X先关弹窗
            if is_live_list(d):
                alog(room, "退房", "关弹窗后已回列表", t0); return d
            if popup_kind(" ".join(texts(d))) == _pk:
                _coupon_fails = globals().get("_exit_coupon_fails", 0) + 1
                globals()["_exit_coupon_fails"] = _coupon_fails
                if _coupon_fails >= 2:
                    globals()["_exit_coupon_fails"] = 0
                    alog(room, "退房", f"{_pk}弹窗关2次失败, 强停抖音升级回列表(D批, 不再耗200秒)", t0)
                    if not _fault_limit_hit("exit_room", room):
                        incident = uuid.uuid4().hex
                        _fault_handled("exit_room")
                        _alert("EXIT_ROOM_RESTART", room=room, incident_id=incident)
                        recover_app(room, incident_id=incident)
                    d = navigate_to_list()
                    if d is not None:
                        alog(room, "退房", "强停重开后回列表", t0); return d
            else:
                globals()["_exit_coupon_fails"] = 0
        if d is not None and any("我的关注" in t for t in texts(d)): break
    key(4); _patrol_sleep(2); d = ocr_safe()
    if d is not None and is_live_list(d):
        alog(room, "退房", "X两次无反应，按系统返回键回列表", t0); return d
    d = navigate_to_list()
    if d is not None:
        alog(room, "退房", "返回键后经我→关注→直播回列表", t0); return d
    alog(room, "退房", "返回键也无效，强制停止抖音重开", t0)
    if not _fault_limit_hit("exit_room", room):
        incident = uuid.uuid4().hex
        _fault_handled("exit_room")
        _alert("EXIT_ROOM_RESTART", room=room, incident_id=incident)
        recover_app(room, incident_id=incident)
    d = navigate_to_list()
    if d is not None:
        alog(room, "退房", "强停重开后回列表", t0); return d
    alog(room, "退房", "强停重开后仍未能回列表", t0); return ocr()

def page_stable(d):
    """页面是否已加载成直播间(区分真无图标与未加载完整): 有直播间标志文字才算稳定。"""
    if not d or len(d.get("lines", [])) < 5: return False
    txt = " ".join(texts(d))
    if any(k in txt for k in ("加载中", "正在加载", "网络异常", "点击重试")): return False
    if is_live_list(d): return False  # 仍停直播列表不算进房稳定(Codex三轮: 列表页含直播/关注曾被算完整观察无图标)
    # 2026-12-26晚间: 半加载房只有名片+本场点赞(彩虹夫妇6行),
    # 原关键词全无被判unknown退房; 本场点赞/加入了直播间只在房内出现
    return any(k in txt for k in ("关注", "粉丝", "直播", "评论", "说点什么", "购物", "福袋", "红包", "本场点赞", "加入了直播间"))
def maybe_wake_in_wait(room, empty_streak, wake_tries):
    """等图标途中息屏唤醒(2026-12-16四家审查唯一证据硬小改): 连续2次读屏空/超时
    才查息屏, 确认息屏才唤醒, 亮屏绝不按键; 每轮等图标最多唤醒2次防死循环。
    返回 (wake_tries, lock_stop): lock_stop=True表示唤醒后锁屏密码页, 停手退出等待。"""
    if empty_streak < 2 or wake_tries >= 2:
        return wake_tries, False
    if screen_state() != "asleep":
        return wake_tries, False
    wake_tries += 1
    alog(room, "等图标", f"途中连续{empty_streak}次读屏空且确认息屏, 立刻唤醒(第{wake_tries}次)", time.time())
    ensure_screen_awake(room)
    d = ocr_safe()
    if is_lock_screen(d):
        alog(room, "等图标", "唤醒后锁屏密码页, 停手不输入密码, 退出等图标", time.time())
        return wake_tries, True
    return wake_tries, False
class RoomLost(Exception):
    """本次进房作废。上层只可重新定位列表，不能使用旧坐标。"""

_ENTRY_FROM_FOLLOWED_LIST = [False]  # 本次进房是否从关注->直播中列表点入
def host_state(room, d):
    """same=名片确属本房; other=名片确属他人/仿冒(立刻拦);
    unknown=名片没读清。用户2026-12-21 17:46定: 从关注直播中列表
    点进去就信是本人, 名字看不清不拦(身份太严曾拦掉三人5轮);
    明确别人/同款旗舰店仿冒才拦; 非关注列表来源读不清仍unknown拦。"""
    if not d or is_live_list(d) or is_lock_screen(d) or is_login_page(d):
        return "other"
    offset = geo("exit_xy")[1] - GEO_DEFAULT["exit_xy"][1]
    names = [l for l in d.get("lines", []) if 100 <= l.get("x", 0) <= 320
             and 82 + offset <= l.get("y", 0) <= 102 + offset
             and re.search(r"[A-Za-z\u4e00-\u9fff]", l["text"])
             and not re.search(r"点赞|本场|人气第|^(已关注|关注|会员|小时榜)$", l["text"].strip())]
    if len(names) != 1 or names[0].get("score", 1) < .85:
        # 名片没读清/被挡: 关注列表点入且目标在关注名单 -> 信是本人放行
        if _ENTRY_FROM_FOLLOWED_LIST[0] and is_followed(room):
            return "same"
        return "unknown"
    name = names[0]["text"].strip()
    if not name:
        if _ENTRY_FROM_FOLLOWED_LIST[0] and is_followed(room):
            return "same"
        return "unknown"
    if name != room and re.search(r"同款|旗舰|店$", name):
        return "other"  # 仿冒明确拦, 不因关注列表来源放行
    if not is_followed(name) or not is_followed(room):
        return "other"
    if COORD is not None and hasattr(COORD, "core_match"):
        return "same" if COORD.core_match(name, room) else "other"
    return "same" if canon_room(name) == canon_room(room) else "other"

def same_host(room, d):
    return host_state(room, d) == "same"

def room_frame(room, d):
    # 名片没读清先复读2次(2026-12-21: 一帧OCR漏读就拦死进房/核验);
    # 名片确属他人/列表/锁屏/登录立刻拦,不复读不放宽跨房保护。
    for _i in range(3):
        st = host_state(room, d)
        if st == "same":
            return d
        if st == "other" or _i == 2:
            break
        _patrol_sleep(1.2)
        d2 = ocr_safe()
        if d2 is not None:
            d = d2
    raise RoomLost("无法确认原主播，停止本次房内操作")

def comment_composer_ok(room, d):
    """点去发表评论后评论框/键盘遮住顶部名片(2026-12-20 23:14陈泽原始帧:
    名片消失, 预设评论+发送钮在屏), same_host必误拦、评论发不出连丢四轮
    (旭旭宝宝22:41/陈伯22:51,23:01/陈泽23:14)。身份已在点按钮前同帧
    核验(room_frame at attempt start); 此帧只认评论框正向证据放行:
    发送钮(y>350)+预设评论/大家说文字。名片在屏且确属他人仍拦;
    列表/锁屏/登录页不放行。"""
    if not d or is_live_list(d) or is_lock_screen(d) or is_login_page(d):
        return False
    offset = geo("exit_xy")[1] - GEO_DEFAULT["exit_xy"][1]
    names = [l for l in d.get("lines", []) if 100 <= l.get("x", 0) <= 320
             and 82 + offset <= l.get("y", 0) <= 102 + offset
             and re.search(r"[A-Za-z\u4e00-\u9fff]", l["text"])
             and not re.search(r"点赞|本场|人气第|^(已关注|关注|会员|小时榜)$", l["text"].strip())]
    if len(names) == 1 and names[0].get("score", 1) >= .85:
        nm = names[0]["text"].strip()
        if is_followed(nm) and not (COORD is not None and hasattr(COORD, "core_match")
                                     and COORD.core_match(nm, room)):
            return False  # 名片确属他人: 真跨房, 拦
    lines = d.get("lines", [])
    has_send = any(l["text"].strip() == "发送" and l.get("y", 0) > 350 for l in lines)
    has_preset = any(("点点关注" in l["text"] or "大家说" in l["text"]) for l in lines)
    return bool(has_send and has_preset)

def room_frame_after_comment_tap(room, d):
    if d is not None and (same_host(room, d) or comment_composer_ok(room, d)):
        return d
    return room_frame(room, d)  # 抛RoomLost, 保持原保护


def wait_icon(room, wait=30, selected_return=False):
    """返回 (hits, d, meta): meta含icon_first_seen_s(首次可见秒数, 供50次样本校准)、
    complete(完整观察且页面稳定, 无图标才可计数)、ui_unresolved(页面未加载完整)。"""
    ensure_screen_awake(room)
    t0 = time.time(); last_d = None; stable_reads = 0; last_kind = "unknown"
    empty_streak = 0; wake_tries = 0; _unknown_streak = 0; _poll = 0; _poll_ms = []; _list_full = 0
    # 2026-12-17实测: 华为图标首次可见中位08时20.6秒->11时31.7秒, 12时26次等图标只发现1次;
    # 同房探针区域识图06:20命中、全屏命中, 裁剪没坏, 是图标渲染晚于30/32秒窗口。
    # 读到福袋卡片(福袋里有/福袋免费抢/左上角福袋)证明本房有福袋、倒计时未渲染时延长到65秒,
    # 真无福袋房不延长、不拖巡房。
    deadline = t0 + wait; _extended = False
    while time.time() < deadline:
        _stop, _nxt = (False, None) if selected_return else patrol_must_stop(room)
        if _stop and _nxt is not None:
            alog(room, "等图标", f"队列{_nxt.get('room')}已到返房时刻, 巡房立刻收尾返房不拖过", t0)
            return None, last_d, {"icon_first_seen_s": None, "complete": False,
                                  "ui_unresolved": True, "reason": "patrol_deadline"}
        _poll += 1; _pt = time.time(); _full = (_poll == 1 or _poll % 5 == 0)
        d = ocr_safe() if _full else ocr_region_safe((0, 170, 360, 260))
        _poll_ms.append(int((time.time() - _pt) * 1000))
        if d is None or (_full and not d.get("lines")):
            last_d = None
            empty_streak += 1
            if d is None:
                alog(room, "等图标", "读屏超时，不盲点，等待重试", t0)
            wake_tries, lock_stop = maybe_wake_in_wait(room, empty_streak, wake_tries)
            if lock_stop:
                return None, last_d, {"icon_first_seen_s": None, "complete": False,
                                      "ui_unresolved": True, "reason": "lock_screen"}
            if wake_tries and empty_streak >= 2:
                empty_streak = 0
            _patrol_sleep(3 if d is None else 0.5); continue
        empty_streak = 0
        if _full: last_d = d
        if _full:
            last_kind = "list_page" if is_live_list(d) else ("loading" if any(k in " ".join(texts(d)) for k in ("加载中", "正在加载", "网络异常", "点击重试")) else ("in_room" if page_stable(d) else "unknown"))
            if last_kind == "in_room" and not same_host(room, d):
                if host_state(room, d) == "other":
                    raise RoomLost("房内名片确属他人，停止等图标")
                _unknown_streak += 1
                if _unknown_streak >= 3:
                    raise RoomLost("房内名片连续3次没读清，停止等图标")
                alog(room, "身份保护", f"名片没读清第{_unknown_streak}次, 复读不拦死", t0)
            elif last_kind == "in_room":
                _unknown_streak = 0
            if page_stable(d): stable_reads += 1
            _list_full = _list_full + 1 if last_kind == "list_page" else 0
            if _list_full >= 2 and time.time() - t0 >= 12:
                # 点头像12秒后两次全屏仍是直播列表=未进房, 不等满30/32/42秒
                # (2026-12-18 list_page 8次, 陈泽22:08:23/旭旭同型漏已排队iPhone轮);
                # 等图标窗口本身不变, 进房后无图标仍等满窗口
                alog(room, "等图标", f"等{round(time.time()-t0)}秒仍在直播列表未进房, 提前结束等待, 不计无图标", t0,
                     icon_wait_s=round(time.time()-t0), icon_complete=False, icon_reason="list_page")
                return None, last_d, {"icon_first_seen_s": None, "complete": False,
                                      "ui_unresolved": True, "reason": "list_page"}
        if not _extended and any(re.search(r"福袋.{0,3}有|福袋免费抢|左上角福袋", l["text"]) for l in d.get("lines", [])):
            _ext = float(CFG.get("icon_wait_extend_s", 0) or 0)
            if t0 + _ext > deadline:
                deadline = t0 + _ext; _extended = True
                alog(room, "等图标", f"已读到福袋卡片但倒计时未渲染, 等图标延长到{int(_ext)}秒", t0)
        if _full:
            if popup_kind(" ".join(texts(d))):
                last_d = room_frame(room, close_popup(room, room_frame(room, d))); continue
        # y收窄240-320: 2026-12-15 17:01陈三废返房把时钟17:01(y225)误认倒计时点错丢iPhone轮;
        # 当天303次图标命中302次y264-276, 唯一y225即误认。时钟/时间叠字在y225一带, 不得当福袋图标。
        hits = [l for l in d["lines"] if geo("icon_y")[0] < l["y"] < geo("icon_y")[1] and l["x"] < 300 and
                ("待参与" in l["text"] or "红包" in l["text"] or re.fullmatch(r"[7]?\d{1,2}[:：]\d{2}", l["text"].strip()))]
        if hits:
            room_frame(room, last_d)
            first_seen_s = round(time.time() - t0, 1)
            if is_redpacket(room):
                # 三人房左上角有三个图标(会员红包/福袋/红包), 渲染时间不同;
                # 只读到一个就点常点到会员红包页(2026-12-14 22:54陈伯实测)。
                # 先收集最多15秒/凑齐3个位置再点, 逐个试, 误开会员页关掉换下一个。
                seen = {round(h["x"] / 40): h for h in hits}
                collect_until = min(t0 + wait, time.time() + 15)
                no_new = 0
                while len(seen) < 3 and time.time() < collect_until and no_new < 2:
                    _patrol_sleep(2); d2 = ocr_safe()
                    room_frame(room, d2)
                    d = d2; before = len(seen)
                    for h in icon_hits(d):
                        seen[round(h["x"] / 40)] = h
                    no_new = no_new + 1 if len(seen) == before else 0
                hits = list(seen.values())
            hits = sorted(hits, key=lambda h: 0 if h["x"] > 100 else 1)
            alog(room, "等图标", f"发现{[(h['text'], h['x'], h['y']) for h in hits]}，优先点右图标，图标首次可见{first_seen_s}秒(窗口{wait}秒)", t0,
                 ocr_ms=d.get("ocr_ms"), shot_ms=d.get("shot_ms"),
                 icon_first_seen_s=first_seen_s, icon_wait_s=wait, poll_n=_poll, poll_ms_median=sorted(_poll_ms)[len(_poll_ms)//2] if _poll_ms else None)
            return hits, d, {"icon_first_seen_s": first_seen_s, "complete": True, "ui_unresolved": False}
        _patrol_sleep(0.2)
    # 真实失败原因分开记(Codex三轮): 直播间内无图标才计完整观察; 仍在列表/加载/未知不计
    complete = stable_reads >= 1 and last_kind == "in_room"
    reason = "in_room_no_icon" if complete else last_kind
    _waited = round(deadline - t0)
    _msg = {"in_room_no_icon": f"等{_waited}秒直播间内无福袋图标(完整观察)",
            "list_page": f"等{_waited}秒仍在直播列表未进房, 不计无图标",
            "loading": f"等{_waited}秒页面加载未完成, 不计无图标"}.get(reason, f"等{_waited}秒页面状态未知未识别到图标, 不计无图标")
    alog(room, "等图标", _msg, t0, icon_wait_s=_waited, icon_complete=complete, icon_reason=reason)
    return None, last_d, {"icon_first_seen_s": None, "complete": complete, "ui_unresolved": not complete, "reason": reason}

def _panel_budget_begin(room, draw_epoch=None, force_new=False, now=None):
    """42: 按轮次键(主播+开奖时刻, 90秒内同一轮)隔离6次, 不同轮不互扣。
    开奖未知的巡房先记unknown; 只有未来近轮的已知账本可作未知轮的
    保守上限, 已开奖的旧轮不压未知轮。面板读到开奖后_bind绑定。"""
    now = time.time() if now is None else now
    rk = room_key(room)
    for key in [k for k in _panel_budgets if k[1] < now - 3600]:
        del _panel_budgets[key]
    if draw_epoch:
        draw_epoch = float(draw_epoch)
        if not force_new:
            cands = [(abs(kdraw - draw_epoch), kdraw, left)
                     for (krk, kdraw), left in list(_panel_budgets.items())
                     if krk == rk and abs(kdraw - draw_epoch) <= 90]
            if cands:
                _diff, kdraw, left = min(cands)
                _panel_budget_current[0] = ("draw", rk, kdraw)
                _panel_tap_budget[0] = left
                return left
            unk = _panel_budget_unknown.get(rk)
            if unk and 0 <= now - unk[1] < 1800:
                left = unk[0]; del _panel_budget_unknown[rk]
                _panel_budgets[(rk, draw_epoch)] = left
                _panel_budget_current[0] = ("draw", rk, draw_epoch)
                _panel_tap_budget[0] = left
                return left
        _panel_budgets[(rk, draw_epoch)] = 6
        _panel_budget_current[0] = ("draw", rk, draw_epoch)
        _panel_tap_budget[0] = 6
        return 6
    unk = _panel_budget_unknown.get(rk)
    if unk and not force_new and 0 <= now - unk[1] < 600:
        _panel_budget_current[0] = ("unknown", rk)
        _panel_tap_budget[0] = unk[0]
        return unk[0]
    if not force_new:
        # 未知轮可能就是最近的未来已知轮: 只借最近一轮的剩余作上限,
        # 不取所有轮最小值, 已开奖旧轮(draw<=now)不参与。
        future = [(kdraw, left) for (krk, kdraw), left in _panel_budgets.items()
                  if krk == rk and now < kdraw <= now + 600]
        if future:
            _kdraw, left = min(future)
            _panel_budget_unknown[rk] = [left, now]
            _panel_budget_current[0] = ("unknown", rk)
            _panel_tap_budget[0] = left
            return left
    _panel_budget_unknown[rk] = [6, now]
    _panel_budget_current[0] = ("unknown", rk)
    _panel_tap_budget[0] = 6
    return 6

def _panel_budget_bind(room, draw_epoch, now=None):
    """面板读到真实开奖后绑定: unknown的已用次数计入该轮; 已知别轮
    账本原样保留不互扣, 目标轮已有账本时用目标轮自己的剩余。"""
    if not draw_epoch:
        return _panel_tap_budget[0]
    now = time.time() if now is None else now
    rk = room_key(room); draw_epoch = float(draw_epoch)
    cur = _panel_budget_current[0]
    if cur and cur[0] == "draw" and cur[1] == rk and abs(cur[2] - draw_epoch) <= 90:
        return _panel_tap_budget[0]
    cands = [(abs(kdraw - draw_epoch), kdraw, left)
             for (krk, kdraw), left in list(_panel_budgets.items())
             if krk == rk and abs(kdraw - draw_epoch) <= 90]
    if cands:
        _diff, kdraw, left = min(cands)
        if cur and cur[0] == "unknown" and cur[1] == rk:
            left = min(left, _panel_tap_budget[0])
            _panel_budget_unknown.pop(rk, None)
            _panel_budgets[(rk, kdraw)] = left
        _panel_budget_current[0] = ("draw", rk, kdraw)
        _panel_tap_budget[0] = left
        return left
    if cur and cur[0] == "unknown" and cur[1] == rk:
        left = _panel_tap_budget[0]
        _panel_budget_unknown.pop(rk, None)
        _panel_budgets[(rk, draw_epoch)] = left
        _panel_budget_current[0] = ("draw", rk, draw_epoch)
        _panel_tap_budget[0] = left
        return left
    return _panel_budget_begin(room, draw_epoch, now=now)

def _panel_budget_spend(n=1):
    """点一次福袋图标只扣当前轮账本; 不同轮/未知账本不互扣。"""
    if _panel_tap_budget[0] <= 0:
        return False
    _panel_tap_budget[0] = max(0, _panel_tap_budget[0] - n)
    cur = _panel_budget_current[0]
    if cur:
        if cur[0] == "draw":
            _panel_budgets[(cur[1], cur[2])] = _panel_tap_budget[0]
        elif cur[1] in _panel_budget_unknown:
            _panel_budget_unknown[cur[1]][0] = _panel_tap_budget[0]
    return True


def icon_candidates(hits):
    """点图标候选(纯函数可单测): 右图标优先(hit倒计时文本上方38px), 左(60,255)兜底;
    同侧只留一个, 避免同侧换坐标重复误开券。2026-12-14实测: 左(60,255)误开券208/打开71,
    右(~142,235)打开率明显高; 误开券后同坐标重试131次仍误开券。"""
    cands = []
    for h in sorted(hits, key=lambda h: 0 if h["x"] > 100 else 1):
        c = (max(45, h["x"] - 12), h["y"] - 5)  # 2026-12-21实测: 图形中心(57,233)连点不开, 图标落定后点左下(45,265)/(57,255)打开; 12-08成功点法同为最左边约(45,265)普通点一次
        if all(abs(c[0] - u[0]) >= 40 for u in cands):
            cands.append(c)
    for c in (tuple(geo("icon_fallback_xy")),):  # 删(140,255)盲点: 只用OCR图标位置, 左坐标仅兜底
        if all(abs(c[0] - u[0]) >= 40 for u in cands):
            cands.append(c)
    return cands

def icon_hits(d):
    return [l for l in d.get("lines", []) if geo("icon_y")[0] < l["y"] < geo("icon_y")[1] and l["x"] < 300 and
            ("待参与" in l["text"] or "红包" in l["text"] or "参与" in l["text"] or
             re.fullmatch(r"[7]?\d{1,2}[:：]\d{2}", l["text"].strip()))]

def open_panel(room, hit, prefer_slot=None, tap_limit=None):
    # 点一次先读状态再决定下一次点哪边(2026-12-14 GPT损耗结论简单先做):
    # 打开->返回; 误开券->关券后复核图标位置并换边, 不重复同坐标/同侧;
    # 未打开->换边一次。最多3次, 两边都试过就停, 不原地循环误开券。
    hits = hit if isinstance(hit, list) else [hit]
    if is_redpacket(room):
        # 三人房福袋约10分钟一轮, 红包/会员图标倒计时不到1分钟;
        # 先点倒计时最长的图标(2026-12-14 23:05陈伯: 福袋09:52, 红包00:29/00:48)
        def _secs(h):
            m = re.fullmatch(r"(\d{1,2})[:：](\d{2})", str(h.get("text", "")).strip())
            return int(m.group(1)) * 60 + int(m.group(2)) if m else -1
        hits = sorted(hits, key=_secs, reverse=True)
        cands = []
        for h in hits:
            c = (max(45, h["x"] - 12), h["y"] - 5)  # 2026-12-21实测: 图形中心(57,233)连点不开, 图标落定后点左下(45,265)/(57,255)打开; 12-08成功点法同为最左边约(45,265)普通点一次
            if all(abs(c[0] - u[0]) >= 40 for u in cands):
                cands.append(c)
        # 三人房三图标槽位已多次OCR实测(x=59/144/229,y=235); 只读到一个倒计时时
        # 误开红包页后必须还能换其他槽位(2026-12-17 01:06/01:08陈伯只读到x=59,
        # 误开会员红包页后无候选panelfail, 又被120秒查房间隔挡住, 丢轮)。
        # 仅限已确认在三人房内、且排在OCR最长倒计时之后, 不是未知页面盲点。
        for c in ((132, 265), (217, 265), (45, 265)):
            if all(abs(c[0] - u[0]) >= 40 for u in cands):
                cands.append(c)
        if prefer_slot:  # 核验重开: 先点刚才打开面板的同一槽位, 不先试优惠券/人气红包槽位
            cands = [prefer_slot] + [c for c in cands if abs(c[0] - prefer_slot[0]) >= 40]
    else:
        cands = icon_candidates(hits)
        if prefer_slot:  # 普通房核验也优先本轮刚成功位置(Codex五轮: 陈三废成功(140,235)核验先点(60,255)耗14秒)
            cands = [prefer_slot] + [c for c in cands if abs(c[0] - prefer_slot[0]) >= 40]
    tried = []
    _orig_cands = list(cands)
    _taps = [0]; _pass = [1]; _last_d = [None]
    _limit = min(6, _panel_tap_budget[0]) if tap_limit is None else min(tap_limit, _panel_tap_budget[0])
    while _taps[0] < _limit:
        if not cands:
            # 第一轮各槽位都点过未打开、且最后读屏图标还在: 点按被吞/面板晚开
            # (2026-12-18 23点后打开4未打开16, 坐标与成功时一致非坐标错),
            # 允许第二轮换槽重试, 总点按仍<=6, 误开券槽位不重试, 不延长等图标。
            if _pass[0] >= 3 or _last_d[0] is None or is_live_list(_last_d[0]):
                break
            _pass[0] += 1
            # 第二轮点原始槽位倒计时文字处(图形处点按被吞时换落点),
            # 第三轮回图形处; 原始槽位优先, 最后读屏新图标随后, 券槽剔除
            _src = list(_orig_cands) if _pass[0] == 2 else [(c[0], c[1] - 32) for c in _orig_cands]  # 第2轮同落点重试(点按间歇被吞), 第3轮才换图形中心
            fresh = []
            for c in _src + icon_candidates(icon_hits(_last_d[0])):
                if any(abs(c[0] - _s * 40) < 40 for _s in COUPON_SLOTS):
                    continue
                if any(abs(c[0] - u[0]) < 40 for u in fresh):
                    continue
                fresh.append(c)
            if not fresh:
                break
            tried = []; cands = fresh
            alog(room, "点图标", f"槽位全未打开且图标还在, 第{_pass[0]}轮重试原始槽位{[c for c in fresh]}")
            continue
        cx, cy = cands.pop(0)
        if any(abs(cx - tx) < 40 for tx, _ in tried):
            continue  # 同侧/同坐标不重复点
        tried.append((cx, cy)); _taps[0] += 1; _panel_budget_spend()
        t0 = time.time()
        tap(cx, cy); method = "tap"  # 去长按(四家P0, 实测长按打开0次), 全部普通点按
        _patrol_sleep(1.2); d = room_frame(room, ocr_safe()); _last_d[0] = d; txt, _ = panel(d)
        alltxt = " ".join(texts(d))
        if is_live_list(d):
            alog(room, "点图标", f"{method}({cx},{cy})后已回直播列表，停止点图标防进错房", t0,
                 tap={"x": cx, "y": cy, "method": method})
            return None
        if popup_kind(alltxt):
            kind = popup_kind(alltxt)
            COUPON_SLOTS.add(round(cx / 40))
            alog(room, "点图标", f"{method}({cx},{cy})误开{kind}弹窗，按X关闭不领取，关后换边", t0,
                 tap={"x": cx, "y": cy, "method": method})
            d2 = room_frame(room, close_popup(room, d))  # 房内不用返回键, 会退房; 返回关后复读屏
            if d2 is None or popup_kind(" ".join(texts(d2))):
                alog(room, "点图标", "关弹窗后复读仍有弹窗/读不到, 停止点图标不盲点", t0)
                return None
            if not is_live_list(d2):
                # 关券后复核图标位置: 用复读屏的图标位置重排候选, 已试同侧剔除
                fresh = icon_candidates(icon_hits(d2))
                cands = [c for c in fresh if all(abs(c[0] - tx) >= 40 for tx, _ in tried)]
            continue
        ok = any(k in txt for k in ("超级福袋", "一键发表评论", "去发表评论", "人已参加", "参与条件",
                                    "任务已完成", "福袋奖品", "发送评论", "等待开奖", "会员红包",
                                    "抽奖任务", "参与抽奖", "参与任务抽奖"))
        if not ok:
            # 陈伯房实测(2026-12-14 22:52截图): 点(144,235)后1.5秒页面还没打开,
            # 稍后读屏页面已打开(福袋/去发表评论); 旧逻辑2秒判未打开就点下一个图标,
            # 把刚打开的页面点关, 三个图标轮流点永远打不开。判未打开前等3秒复读一次。
            _patrol_sleep(3); d = room_frame(room, ocr_safe()); _last_d[0] = d; txt, _ = panel(d)
            if popup_kind(" ".join(texts(d))):
                kind = popup_kind(" ".join(texts(d)))
                COUPON_SLOTS.add(round(cx / 40))
                alog(room, "点图标", f"{method}({cx},{cy})复读误开{kind}弹窗，按X关闭不领取，关后换边", t0,
                     tap={"x": cx, "y": cy, "method": method})
                d2 = room_frame(room, close_popup(room, d))
                if d2 is None or popup_kind(" ".join(texts(d2))):
                    return None
                fresh = icon_candidates(icon_hits(d2))
                cands = [c for c in fresh if all(abs(c[0] - tx) >= 40 for tx, _ in tried)]
                continue
            ok = any(k in txt for k in ("超级福袋", "一键发表评论", "去发表评论", "人已参加", "参与条件",
                                        "任务已完成", "福袋奖品", "发送评论", "等待开奖", "会员红包",
                                        "抽奖任务", "参与抽奖", "参与任务抽奖"))
        alog(room, "点图标", f"{method}图标中心({cx},{cy})，页面{'打开' if ok else '未打开'}", t0,
             tap={"x": cx, "y": cy, "method": method}, ocr_ms=d.get("ocr_ms"), shot_ms=d.get("shot_ms"))
        wrong_panel = is_redpacket(room) and \
            not any(k in txt for k in ("去发表评论", "人已参加", "超级福袋", "参与条件")) and \
            (any(k in txt for k in ("需1钻", "随机开奖", "可抢红包", "送人气票")) or
             classify_panel(txt) == "discount" or
             ("陈伯" in room and ("会员红包" in txt or "送你会员" in txt)))
        if wrong_panel:
            # 陈伯三个图标只有一个是福袋, 其余是会员满减券/人气红包页;
            # 误开就关掉换下一个, 不把红包页当福袋页, 也不让下一次点按被关页消耗
            # (2026-12-14 23:05: 先点红包页未认出, 点福袋图标那一下只关了红包页)。
            # 陈泽/旭旭会员红包含iPhone, 会员页不在此关; 人气红包页三人房都关。
            alog(room, "点图标", f"({cx},{cy})打开的是红包页不是福袋页，关掉换下一个图标", t0)
            # 实测点上方空白关不掉, 返回键关页不退房(2026-12-14 22:58)
            if guarding_future(): return None
            key(4); _patrol_sleep(3); d2 = ocr_safe()
            room_frame(room, d2)
            if d2 is None or is_live_list(d2):
                return None
            fresh = icon_candidates(icon_hits(d2))
            merged = []
            for c in fresh + cands:
                if all(abs(c[0] - tx) >= 40 for tx, _ in tried) and \
                        all(abs(c[0] - u[0]) >= 40 for u in merged):
                    merged.append(c)
            cands = merged
            continue
        if ok:
            globals()["LAST_PANEL_SLOT"] = (cx, cy)
            return d
        # 未打开: 用本次读屏复核图标位置, 下一次换边
        fresh = icon_candidates(icon_hits(d))
        merged = []
        for c in fresh + cands:
            if all(abs(c[0] - tx) >= 40 for tx, _ in tried) and \
                    all(abs(c[0] - u[0]) >= 40 for u in merged):
                merged.append(c)
        cands = merged
    return None

# 付款金额识别(2026-12-26 Codex复审02): 金额必须落在应付行上且精确整数1才付。
# 小数完整捕获(2.1钻/0.5抖币不得截成1); 赠币/余额/奖池/无关金额不是应付行;
# 密码/充值/余额不足/混币在首次点付费按钮前全页拦(payment_page_block)。
_PAY_FORBIDDEN_KEYS = ("充值", "购买抖币", "余额不足", "抖币不足", "钻石不足",
                       "密码", "指纹", "面容", "验证码")
_PAY_AMOUNT_RE = re.compile(
    r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)\s*(?P<unit>钻石|钻|抖币)")

def _pay_amounts(txt):
    """逐行(片段)找带币种单位的金额, 保留金额前后文供应付行判定。
    调用方须以换行拼接识图行, 不能空格拼接把赠币行和支付按钮拼成一行。"""
    out = []
    for frag in re.split(r"[\n；;。]", txt or ""):
        frag = frag.strip()
        if not frag:
            continue
        for m in _PAY_AMOUNT_RE.finditer(frag):
            num = m.group("num").replace(",", "")
            out.append({
                "currency": "diamond" if m.group("unit").startswith("钻") else "coin",
                # 整数写法记int, 小数写法记float: 1.0不是精确整数1, 决策层据此停
                "value": float(num) if "." in num else int(num),
                "before": frag[max(0, m.start() - 16):m.start()],
                "after": frag[m.end():m.end() + 12],
                "bare": re.sub(r"\s", "", frag).strip("()（）") == re.sub(r"\s", "", m.group(0)),
                "frag": frag,
            })
    return out

def _pay_amount_kind(a):
    """金额分类: payable=应付行; balance/gift/unrelated=不是应付; ignore=奖池/满减。
    赠与应付同行时按离金额最近的词判定(活动赠1抖币/优惠后应付1抖币)。"""
    before, after = a["before"], a["after"]
    frag = a.get("frag", "")
    _chat = re.match(r"^([^:：]{1,16})[:：]\s*(.+)$", frag)
    if _chat and not any(k in _chat.group(1) for k in (
            "任务", "评论", "粉丝团", "福袋", "参与", "应付", "支付", "付款",
            "金额", "费用", "点亮", "加入")):
        return "unrelated"  # 小王：应付1抖币 是聊天, 不是本单应付
    if any(k in before for k in ("说", "上一笔", "已支付", "已付款", "历史", "支付成功",
                                  "支付失败", "付款失败", "支付被拒绝", "扣款失败")):
        return "unrelated"
    if before.rstrip().endswith(("总", "满", "减")):  # 奖池"总10000钻石"/满减券
        return "ignore"
    if any(k in before for k in ("余额", "剩余", "可用", "拥有", "账户", "当前")) \
            or after.lstrip().startswith(("余额", "剩余")):
        return "balance"
    if "无需" in before or before.rstrip().endswith(("-", "−")):
        return "gift"
    # "发送评论"的送不算赠送(等长替换保位置)
    gift_before = before.replace("发送", "··").replace("发表", "··")
    gift_end = max([gift_before.rfind(k) + len(k) for k in
                    ("赠", "送", "奖励", "获得", "领取", "到账", "赚", "返现",
                     "优惠", "免费得") if k in gift_before] or [0])
    payable_keys = ("应付", "需支付", "支付", "付款", "扣款", "扣除", "花费",
                    "费用", "手续费", "加入粉丝团", "点亮粉丝团", "点亮粉丝灯牌",
                    "点亮灯牌", "点亮", "加入购物粉丝团", "参与抽奖",
                    "立即参与", "一键参与")
    payable_end = max([before.rfind(k) + len(k) for k in payable_keys
                       if k in before] or [0])
    if before.rstrip().endswith(("需", "需要")):
        payable_end = len(before)
    if gift_end and gift_end >= payable_end:
        return "gift"
    if payable_end or any(k in after for k in payable_keys):
        return "payable"
    if any(k in before for k in ("价值", "价格", "原价", "售价")):
        return "unrelated"
    if a["bare"]:  # 裸金额无法证明应付(拆行余额/赠币), 不付
        return "unrelated"
    return "unrelated"

def payment_page_block(txt):
    """首次点付费按钮前的全页禁止项检查: 返回拦截原因或None。
    密码/充值/余额不足任一出现即拦; 两种币种金额同屏(含余额/赠币行,
    不含奖池总钻/满减)即混币拦; 同币种多个不同应付金额无法确认实扣即拦。"""
    t = txt or ""
    if re.search(r"\d(?:[\s,，]+\d)+[^\n]{0,4}(?:钻石|钻|抖币)", t):  # 应付1  1抖币/应付2, 1抖币双空格逗号空格都含糊
        return "ambiguous_digits"
    if re.search(r"[0-9０-９]\s*[．.·]\s*[0-9０-９]\s*(?:钻石|钻|抖币)", t):
        return "suspicious_decimal"
    for k in _PAY_FORBIDDEN_KEYS:
        if k in t:
            return f"forbidden:{k}"
    amounts = _pay_amounts(t)
    currencies = {a["currency"] for a in amounts if _pay_amount_kind(a) != "ignore"}
    if len(currencies) > 1:
        return "mixed_currency"
    payable = {}
    for a in amounts:
        if _pay_amount_kind(a) == "payable":
            payable.setdefault(a["currency"], []).append(a["value"])
    if any(len(v) > 1 for v in payable.values()):
        return "ambiguous_amount"
    return None

def _payable_fee(txt, currency):
    if payment_page_block(txt):
        return None
    vals = [a["value"] for a in _pay_amounts(txt)
            if a["currency"] == currency and _pay_amount_kind(a) == "payable"]
    return vals[0] if vals else None

def diamond_fee(txt):
    """应付钻石数: 只认应付行(加入粉丝团（1钻石）/需支付1钻等)。
    奖池总钻/满减/余额/赠钻/无关金额返回None不付; 小数原样返回交决策停。"""
    return _payable_fee(txt, "diamond")

def coin_fee(txt):
    """应付抖币数: 只认应付行(应付1抖币等), 赠币/余额/无关金额不付。"""
    return _payable_fee(txt, "coin")

AUTO_PAY_PAUSED = True  # 2026-12-26 Codex三轮: 暂停自动付费, 等四轮+用户点头
def payment_decision(diamond, coin, paid_diamond=0, paid_coin=0, trio=False):
    """支付分界纯函数: 每轮只允许一次、且金额精确为整数1钻/1抖币才pay。
    0.5/2.1/1.0/0/2一律stop; trio仅兼容旧调用, 三人房不豁免。"""
    if AUTO_PAY_PAUSED:
        return "paused"
    if diamond is None and coin is None:
        return None
    # 两种币不能各付一次；已经预落盘/支付过任一种，本轮不再触发第二笔。
    if (paid_diamond or 0) > 0 or (paid_coin or 0) > 0:
        return "stop"
    # 同一屏同时识别出两种应付金额，无法确认实际扣款路径，按不明确处理。
    if diamond is not None and coin is not None:
        return "stop"
    amount = diamond if diamond is not None else coin
    if type(amount) is int and amount == 1:
        return "pay"
    return "stop"

def find_cd(d):
    """倒计时只认 MM:SS后开奖/倒计时；价格数字不当倒计时。
    HH:MM:SS后开奖(2026-12-17 00:45陈伯锦囊00:06:41后开奖)是活动倒计时,
    不得截取MM:SS当福袋倒计时, 故冒号前不许再有数字或冒号。"""
    txt, _ = panel(d)
    # 旭旭宝宝会员红包实测(2026-12-15 21:07): "2分31秒后开奖"形态, MM:SS正则读不到被跳过
    m = re.search(r"(\d{1,2})\s*分\s*(\d{1,2})\s*秒\s*后\s*开奖", txt)
    if m:
        v = int(m.group(1)) * 60 + int(m.group(2))
        if 0 < v <= 3600: return v  # 琦儿长倒计时24-27分钟(2026-12-19合批, 原1200丢轮)
    m = re.search(r"(?<![\d:：])(\d{1,2})\s*[:：]\s*(\d{2})[\s）)]{0,3}(?:后开奖|倒计时)", txt)  # OCR实测"02：20 ）后开奖"秒与后开奖间有空格括号(2026-12-17 08:41琦儿漏轮)
    if m:
        v = int(m.group(1)) * 60 + int(m.group(2))
        if 0 < v <= 3600: return v  # 琦儿长倒计时24-27分钟(2026-12-19合批, 原1200丢轮)
    # PP-OCRv6无冒号形态(2026-12-18复测华为面板冒号读丢01 13后开奖): 分<=60秒<60紧跟后开奖防误认, 上限3600同上
    m = re.search(r"(?<![\d:：])(\d{1,2})\s*[（(]?\s*(\d{2})\s*[）)]?\s*后开奖", txt)
    if m and int(m.group(1)) <= 60 and int(m.group(2)) < 60 and int(m.group(1))*60+int(m.group(2)) <= 3600:
        return int(m.group(1)) * 60 + int(m.group(2))
    # 陈伯福袋页实测(2026-12-14 22:53截图): "08:40 价值26499元的苹果Duo2TB 1个福袋 倒计时",
    # 奖品名夹在倒计时数字与"倒计时"之间, 相邻正则读不到。页面下半部(y>700)有"倒计时"
    # 且有MM:SS时认该MM:SS, 图标区/聊天区的时间不算。
    low = " ".join(l["text"] for l in d.get("lines", []) if l["y"] > 700)
    if "倒计时" in low:
        m = re.search(r"(?<![\d:：])(\d{1,2})\s*[:：]\s*(\d{2})(?!\d)", low)
        if m:
            v = int(m.group(1)) * 60 + int(m.group(2))
            if 0 < v <= 3600: return v  # 琦儿长倒计时24-27分钟(2026-12-19合批, 原1200丢轮)
    return None  # 只认“MM:SS后开奖/倒计时”，其余数字一律不当倒计时

def prize_of(txt):
    txt = normalize_prize_text(txt) if "normalize_prize_text" in globals() else ocr_fix(txt)
    m = re.search(r"(iPhone\s*\d*\s*(?:Pro|Max)?|iPad[^\s]*|MacBook[^\s]*|苹果\s*(?:Duo|1[678])[^\s]*|(?:红米|Redmi)[\s/]*(?:Redmi\s*)?\d{1,2}[A-Za-z]?|(?:小米|华为|荣耀|OPPO|vivo|三星|一加|真我|realme)\s*[A-Za-z0-9][A-Za-z0-9]{0,10})", txt, re.I)
    return m.group(1) if m else txt[:40]

REDPACKET = {"陈伯", "陈泽", "旭旭宝宝"}

def shot(room, confirmed=True):
    t0 = time.time()
    safe_room = re.sub(r'[<>:"/\\|?*]', "_", room)
    fn = os.path.join(SHOT_DIR, f"{safe_room}-{now_dt().strftime('%H%M%S')}.png")
    try:
        b = _req("/shot", timeout=15)
        if isinstance(b, bytes) and len(b) > 50000 and b[:4] == b"\x89PNG":
            open(fn, "wb").write(b)
            alog(room, "参加成功截图" if confirmed else "守房截图未确认", f"{fn} {len(b)}字节 有效PNG", t0)
            return fn
        alog(room, "参加成功截图" if confirmed else "守房截图未确认", f"截图无效 {len(b) if isinstance(b, bytes) else type(b)}", t0)
    except Exception as e:
        alog(room, "参加成功截图" if confirmed else "守房截图未确认", f"失败 {e}", t0)
    return None

_diag_shot_at = {}
def diag_shot(room, tag):
    """问题截图(进房/开袋/核验失败): 同房同类10分钟最多一张, 防刷屏;
    只作证据, 绝不作参加成功证据。"""
    k = (room_key(room), tag)
    if time.time() - _diag_shot_at.get(k, 0) < 600:
        return None
    _diag_shot_at[k] = time.time()
    t0 = time.time()
    safe_room = re.sub(r'[<>:"/\\|?*]', "_", room)
    fn = os.path.join(SHOT_DIR, f"diag-{tag}-{safe_room}-{now_dt().strftime('%H%M%S')}.png")
    try:
        b = _req("/shot", timeout=15)
        if isinstance(b, bytes) and len(b) > 50000 and b[:4] == b"\x89PNG":
            open(fn, "wb").write(b)
            alog(room, "问题截图", f"{tag} {fn} {len(b)}字节", t0)
            return fn
    except Exception as e:
        alog(room, "问题截图", f"{tag} 失败 {e}", t0)
    return None

def stay(room, draw_epoch, prize="", confirmed=False, passive=False):
    global GUARD
    _PATROL_CUTOFF[0] = None  # 已参加/可能参加守房不被巡房预算打断
    t0 = time.time()
    ctx = _ROUND.get()
    GUARD = dict(room=room, draw_epoch=draw_epoch, prize=prize, round_id=ctx["round_id"],
                 claim=ctx.get("claim"), state="joined" if confirmed else "unconfirmed")
    ctx["protected"] = True
    if not save_possibly_joined(room, prize, draw_epoch, state=GUARD["state"]):
        _guard_alert(room, "guard_write_failed", ctx)
    write_status(room, "守房等开奖", "参加成功" if confirmed else "已点参加未确认守房")
    if not passive: shot(room, confirmed)
    # 2026-12-21用户定: 点了参加记住当时倒计时, 确认不了也不提前退,
    # 守到开奖后10秒, 到点无论如何退房去下一间, 中没中事后查通知。
    end = draw_epoch + 10
    while time.time() < end:
        write_status(room, "守房等开奖", "参加成功" if confirmed else "已点参加未确认守房")
        if not passive: ensure_screen_awake(room)  # 守房中息屏只唤醒不退房, 亮屏不按键
        time.sleep(min(20, max(1, end - time.time())))
    d = ocr_safe(); txt = " ".join(texts(d)) if same_host(room, d) else ""
    if "未中奖" in txt:
        res = "未中奖（弹窗读到）"
        try:
                if not passive: close_popup(room, d)  # 结果弹窗点X, 不点我知道了(会开商品页)
        except Exception as e: alog(room, "守房/开奖", f"开奖后关结果弹窗异常{e}, 已开奖记未中奖不退房重进")
    elif "中奖" in txt:
        res = f"弹窗含中奖字样需核实：{txt[:160]}"
    else:
        res = "开奖弹窗未读到结果，记待查"
    stay_s = int(time.time() - t0)
    _finish_guard(room, "draw_cleanup")
    stats["stay_secs"].append(stay_s)
    alog(room, "守房/开奖", res, t0, prize=prize, draw_at=iso(draw_epoch))
    if not same_host(room, d): raise RoomLost("开奖后名片不明，停止本次房内操作")
    return res

stay = _round_scope(stay)

JOIN_KEYS = ["一键发表评论", "去发表评论",  # 新增关注按钮不点(Codex四轮: 只抽已关注, 不擅自关注)
             "一键参与", "参与抽奖", "立即参与", "加入粉丝团", "点亮粉丝灯牌",
             "点亮粉丝团", "加入粉丝团并点亮", "点亮灯牌", "点亮粉丝团灯牌"]
FAN_KEYS = ["加入粉丝团", "点亮粉丝团", "点亮粉丝灯牌", "点亮灯牌", "加入购物粉丝团"]

COMMENT_KEYS = ["一键发表评论", "去发表评论", "发送评论", "发表评论"]
def btn_kind(text):
    if any(k in text for k in FAN_KEYS): return "fan"
    if any(k in text for k in COMMENT_KEYS): return "comment"
    return "other"

def join_button_kind(btn):
    """区分常规粉丝团任务行与底部独立付费CTA；二者都属于fan任务。"""
    return btn.get("_join_kind") or btn_kind(btn.get("text", ""))

def _is_chat_line(text):
    """聊天行判定(确认只看任务区): 含"说"、或"人名：内容"冒号行是聊天,
    其中的任务已完成/等待开奖/已达成不算确认证据。任务行冒号
    (发送评论：点点关注/福袋任务：2/2)前缀含任务词, 不是聊天。"""
    t = (text or "").strip()
    if not t:
        return True
    if "说" in t:
        return True
    m = re.match(r"^([^:：]{1,16})[:：]\s*(.+)$", t)
    if m and not any(k in m.group(1) for k in (
            "任务", "评论", "粉丝团", "福袋", "参与", "等待", "开奖",
            "达成", "发送", "发表", "点亮", "加入")):
        return True
    # 聊天区(y>350)无冒号人名行: 小王 任务已完成/小张 等待开奖,
    # 确认短语前有非任务词前缀即聊天, 不算任务区证据。
    for phrase in ("任务已完成", "等待开奖", "已达成", "未达成"):
        i = t.find(phrase)
        if i > 0:
            prefix = t[:i]
            for k in ("发送评论", "发表评论", "加入粉丝团", "加入购物粉丝团",
                      "点亮粉丝团", "点亮粉丝灯牌", "点亮灯牌", "福袋任务",
                      "超级福袋", "福袋", "任务", "评论", "粉丝团", "参与抽奖",
                      "参与", "分享直播", "观看直播", "分享", "观看"):
                prefix = prefix.replace(k, "")
            if re.sub(r"[\s:：·\-—/()（）0-9]", "", prefix):
                return True
    return False

def _task_line_texts(line_texts):
    return [t for t in (line_texts or []) if t and not _is_chat_line(t)]

def panel_pending_tasks(panel_txt, line_texts):
    """核验面板待办(纯函数): 只看任务区(排除聊天行), 粉丝团/评论
    按钮还在且未见各自已达成才算待办; 一个已达成不能替两项清待办。
    2026-12-15样本"加入购物粉丝团 已达成/发送评论:.. 已达成"不是待办。"""
    line_texts = _task_line_texts(line_texts)
    txt = " ".join(line_texts) if line_texts else (panel_txt or "")
    tasks = []
    if any(any(k in t for k in FAN_KEYS) and "已达成" not in t for t in line_texts): tasks.append("fan")
    if any(any(k in t for k in COMMENT_KEYS) and "已达成" not in t for t in line_texts): tasks.append("comment")
    if "fan" in tasks and any(k in txt for k in ("已加入粉丝团", "已点亮", "粉丝团任务已完成")):
        tasks.remove("fan")
    # 三人面板"点亮粉丝团 已达成"常被OCR拆行, 上面逐行判定误报fan待办
    # (2026-12-18陈泽22:16核验待办[fan,comment], 粉丝团其实已达成)。
    # 评论正则只许冒号后跟预设评论再已达成, 不许跨过粉丝团标签借用其已达成。
    if "fan" in tasks and re.search(r"(?:点亮粉丝团|加入粉丝团|点亮粉丝灯牌|点亮灯牌|加入购物粉丝团)\s*已达成", txt):
        tasks.remove("fan")
    if "comment" in tasks and any(
            re.search(r"(?:发送评论|发表评论)(?:\s*[:：][^未]{0,16})?\s*已达成", t)
            and not any(k in t for k in ("分享", "观看"))
            for t in line_texts):
        tasks.remove("comment")
    if "comment" in tasks and any(
            t.strip() in ("发送评论", "发表评论")
            and i + 1 < len(line_texts) and line_texts[i + 1].strip() == "已达成"
            for i, t in enumerate(line_texts)):
        tasks.remove("comment")
    # 第三任务(观看/分享)拆行的已达成不清评论/粉丝团待办;
    # 合法拆行由上面标签+已达成正则按项清除, 不再数无主已达成。
    if any("参与抽奖" in t for t in line_texts):
        tasks.append("other")
    return tasks
def task_buttons(d):
    """按行匹配拆列 OCR。粉丝团未达成时，识别任务行下方独立的底部CTA。
    CTA金额不在此处放行；调用方必须再次确认它明确为1钻并先落盘额度。"""
    txt, rows = panel(d)
    states = {"fan": set(), "comment": set(), "other": set()}
    buttons = []
    fan_pending_y = []
    for row in rows:
        label = row["text"].strip()
        kind = btn_kind(label)
        if kind == "other" and not label.startswith(("参与抽奖", "立即参与", "一键参与")):
            continue
        marks = set(re.findall("已达成|未达成", label))
        marks.update(s["text"].strip() for s in rows
                     if s["text"].strip() in ("已达成", "未达成")
                     and s["x"] > row["x"] and abs(s["y"] - row["y"]) <= 15)
        states[kind].update(marks)
        if kind == "fan" and "未达成" in marks and "已达成" not in marks:
            fan_pending_y.append(row["y"])
        if label in JOIN_KEYS + ["发送评论", "发表评论", "加入购物粉丝团"]:
            buttons.append(row)
    if any(k in txt for k in ("已加入粉丝团", "已点亮", "粉丝团任务已完成")):
        states["fan"].add("已达成")
    if "任务已完成" in txt or "等待开奖" in txt:
        return []

    # 12-23实测：任务行“点亮粉丝团 未达成”与底部“加入粉丝团（1钻石）”
    # 是两个不同动作。底部CTA在任务行下方且没有同y状态标记；不能让前者的
    # clicked_kinds=fan 把后者一并去重。CTA金额无论可读与否都先纳入候选，
    # 由参加流程的严格金额门决定是否允许点按。
    fan_cta_rows = []
    shop_cta_rows = []
    if states["fan"] == {"未达成"} and fan_pending_y:
        min_cta_y = max(fan_pending_y) + 15
        for row in rows:
            label = row["text"].strip()
            if btn_kind(label) != "fan" or row["y"] <= min_cta_y:
                continue
            row_marks = set(re.findall("已达成|未达成", label))
            row_marks.update(s["text"].strip() for s in rows
                             if s["text"].strip() in ("已达成", "未达成")
                             and s["x"] > row["x"] and abs(s["y"] - row["y"]) <= 15)
            if row_marks:
                continue
            # 2026-12-25小米实测(高芋芋/遥发服装0/2): 底部大按钮
            # “加入购物粉丝团并关注主播”才是执行入口, 上面任务行
            # “加入购物粉丝团 未达成”只是说明文字, 点它两项都不达成。
            # 旧代码只认任务行、底部长标签不在精确名单里被丢弃。
            if "加入购物粉丝团" in label and ("并关注" in label or "并点亮" in label):
                _amt = [s["text"].strip() for s in rows
                        if s is not row and s["x"] > row["x"]
                        and abs(s["y"] - row["y"]) <= 15
                        and re.search(r"\d+\s*(?:钻|抖币)", s["text"])]
                shop_cta_rows.append(
                    dict(row, text=label + "".join(_amt)) if _amt else row)
            elif any(k in label for k in ("加入粉丝团", "点亮粉丝团", "点亮粉丝灯牌",
                                           "点亮灯牌", "加入购物粉丝团")):
                # 2026-12-26 00:26旭旭宝宝实测: 底部按钮被OCR拆成同排两段
                # “加入粉丝团”(x=295,y=1363)+“(1钻石)”(x=428,y=1363),
                # 只拿标签段判金额会误判金额不明、拦截不付。合并同排右侧
                # 金额碎片再交严格金额门; 无碎片仍不明, >1仍停, 门不变。
                _amt = [s["text"].strip() for s in rows
                        if s is not row and s["x"] > row["x"]
                        and abs(s["y"] - row["y"]) <= 15
                        and re.search(r"\d+\s*钻", s["text"])]
                fan_cta_rows.append(
                    dict(row, text=label + "".join(_amt)) if _amt else row)

    out = [b for b in buttons if states[btn_kind(b["text"])] == {"未达成"}
           or (btn_kind(b["text"]) == "other" and "待参与" in txt
               and not any(states.values()) and "达成" not in txt)]
    if shop_cta_rows:
        # 有底部购物粉丝团按钮时, 任务行不是按钮, 不许再点任务行
        # 冒充已点粉丝团(点完clicked_kinds=fan会把底部按钮一并去重)。
        _shop_y = min(r["y"] for r in shop_cta_rows)
        out = [b for b in out if not (btn_kind(b["text"]) == "fan" and b["y"] < _shop_y)]
    # 同排金额碎片并入按钮文字并标记带价: 参与抽奖右侧1抖币、任务行
    # 点亮粉丝团右侧(1钻石)都不是免费入口, 暂停时一律不点。
    _annotated = []
    for b in out:
        _amt = [s["text"].strip() for s in rows
                if s is not b and s["x"] > b["x"] and abs(s["y"] - b["y"]) <= 15
                and re.search(r"\d+\s*(?:钻|抖币)", s["text"])
                and s["text"].strip() not in b["text"]]
        _text = b["text"] + "".join(_amt) if _amt else b["text"]
        if re.search(r"\d+\s*(?:钻石|钻|抖币)", _text):
            _k = "fan_paid" if btn_kind(_text) == "fan" else "other_paid"
            _annotated.append(dict(b, text=_text, _join_kind=_k))
        else:
            _annotated.append(dict(b, text=_text) if _amt else b)
    out = _annotated
    for row, _kind in [(r, "fan_paid") for r in fan_cta_rows] + \
                      [(r, "fan_paid" if re.search(r"\d+\s*(?:钻石|钻|抖币)", r["text"]) else "fan_shop")
                       for r in shop_cta_rows]:
        # 避免同一行既以旧的精确JOIN_KEYS加入，又以CTA候选重复出现。
        # 金额拆行合并后text与原标签行不同, 须按同坐标认同一按钮:
        # 否则先按免费fan点一次(不预留额度)、下一轮再按fan_paid点第二次。
        replaced = False
        for i, existing in enumerate(out):
            if existing is row or (existing.get("x"), existing.get("y")) == \
                    (row.get("x"), row.get("y")):
                out[i] = dict(row, _join_kind=_kind)
                replaced = True
                break
        if not replaced:
            out.append(dict(row, _join_kind=_kind))
    return out


def choose_join_btn(btn, clicked_kinds, secs=None):
    """选参加按钮(纯函数): 首次粉丝团优先; 之后只点没点过的任务种类,
    只剩已点过的粉丝团/评论按钮时返回None, 禁止重复点充当参加
    (2026-12-16陈伯23:04/旭旭宝宝23:32只点粉丝团、评论未完成)。"""
    if not btn: return None
    groups = {k: [l for l in btn if join_button_kind(l) == k]
              for k in ("fan", "fan_paid", "fan_shop", "comment", "other", "other_paid")}
    # 底部购物粉丝团按钮是评论的前置动作(0/2时无一键评论入口),
    # 没点过就先点它, 不受剩余<70秒先评论影响; 点过后下轮选评论。
    if groups["fan_shop"] and "fan_shop" not in clicked_kinds:
        return max(groups["fan_shop"], key=lambda l: l["y"])
    # 已点任务行fan但未点底部独立付费CTA时，必须先补这个不同动作；
    # CTA一旦点过，同时标记fan，防止核验后再点同一笔1钻。
    if "fan" in clicked_kinds and "fan_paid" not in clicked_kinds:
        order = ("fan_paid", "other_paid", "comment", "other")
    # 剩余<70秒先发评论(实际参加入口), 粉丝团后补。核验补点时底部
    # "加入粉丝团"CTA优先于任务行(2026-12-24用户定: 让加入粉丝团就加入),
    # 任务行点过不等于已加入, 不多绕一轮。
    elif clicked_kinds or (secs and secs < 70):
        order = ("comment", "fan_paid", "other_paid", "fan", "other")
    else:
        order = ("fan", "fan_paid", "other_paid", "comment", "other")
    for k in order:
        if groups[k] and k not in clicked_kinds:
            return max(groups[k], key=lambda l: l["y"])
    return None

def fan_paid_cta_decision(btn, paid_diamond=0, paid_coin=0):
    """带价入口专用门: 粉丝团/购物粉丝团/参与抽奖同排带价都算,
    只有明确1钻或1抖币且本轮没有任何支付记录才可点; 暂停先拦。"""
    if join_button_kind(btn) not in ("fan_paid", "other_paid"):
        return "not_applicable", None
    if AUTO_PAY_PAUSED:
        return "paused", None
    amount = diamond_fee(btn.get("text", ""))
    if amount is None:
        amount = coin_fee(btn.get("text", ""))
    if amount is None:
        return "unknown", None
    if type(amount) is not int or amount != 1 or payment_decision(
            amount if diamond_fee(btn.get("text", "")) is not None else None,
            amount if diamond_fee(btn.get("text", "")) is None else None,
            paid_diamond=paid_diamond, paid_coin=paid_coin) != "pay":
        return "stop", amount
    return "pay", amount

def verify_icon_hits(hits, prefer_slot, coupon_slots):
    """核验重开图标候选(纯函数): 本轮成功槽位优先保留, 误开过券的槽位剔除。"""
    out = []
    for h in (hits or []):
        if prefer_slot and abs(h["x"] - prefer_slot[0]) < 40:
            out.append(h)
        elif round(h["x"] / 40) not in (coupon_slots or set()):
            out.append(h)
    return out

def verification_view(d, room):
    """核验页面正向分类(dot移植): target_panel=证实目标福袋/会员面板;
    room_visible=关面板后正向证实回到直播界面(评论框+福袋图标);
    other_popup/list/unknown/unreadable一律不算证实。"""
    if not d:
        return "unreadable"
    if is_live_list(d):
        return "list"
    txt, _ = panel(d)
    frame = " ".join(texts(d))
    bag = ("福袋奖品" in txt or "超级福袋" in txt) and any(
        k in txt for k in ("福袋奖品", "抽取奖品", "福袋任务", "参与抽奖", "等待开奖",
                           "参与条件", "去发表评论", "人已参加", "任务已完成"))
    member = ("参与条件" in txt
              and any(k in txt for k in ("发表评论", "发送评论", "粉丝团", "等待开奖"))
              and any(k in txt for k in ("会员红包", "人已参加", "已达成", "未达成")))
    if bag or member:
        return "target_panel"
    if popup_kind(frame) or any(k in txt for k in ("可抢红包", "送人气票", "随机开奖")):
        return "other_popup"
    if any(l.get("y", 0) >= 1200 and any(k in l.get("text", "") for k in
               ("说点什么", "说些什么")) for l in d.get("lines", [])) and icon_hits(d):
        return "room_visible"
    return "unknown"

def reopen_panel_verify(room, d):
    """参加后核验正向证明链(dot移植+Astra身份检查): 先证实当前是原主播
    目标面板, 关后正向证实回到直播界面, 只在原槽位重开, 重开倒计时与
    原轮差<45秒才算同一轮; 错页/读不清/缺原槽位不换槽碰运气、不拿旧
    读屏确认, 返回None交状态不明守房。中间帧OCR不明时只复读、不追加点击；
    最终仍必须正向证实目标面板且倒计时同轮。join_confirmed保留现行确认门。"""
    t0 = time.time()
    room_frame(room, d)
    slot = LAST_PANEL_SLOT
    expected = find_cd(d)
    if expected is None:
        claim = (_ROUND.get() or {}).get("claim") or {}
        if claim.get("claim_draw"):
            expected = claim["claim_draw"] - time.time()
    if expected is None:
        _pj = load_possibly_joined() or {}
        if _pj.get("draw_epoch"):
            expected = _pj["draw_epoch"] - time.time()
    _entry = verification_view(d, room)
    if not slot or _entry not in ("target_panel", "room_visible"):
        alog(room, "确认", f"核验未重开：入口未证实目标面板/直播界面 view={_entry}或缺原槽位，状态不明守房不记成功", t0)
        return None

    def _read_until_classified(current, delays=(1.2, 1.8)):
        """动画/OCR过渡帧只复读；绝不把unknown升级成room_visible/target_panel。"""
        view = verification_view(current, room)
        for delay in delays:
            if view not in ("unknown", "unreadable"):
                break
            time.sleep(delay)
            current = room_frame(room, ocr_safe())
            view = verification_view(current, room)
        return current, view

    if _entry == "room_visible":
        # 点参加已关面板回到直播界面: 不用关, 直接原槽位重开
        d2 = d; view = "room_visible"
    for _close_try in range(2 if _entry == "target_panel" else 0):
        xs = [l for l in d.get("lines", []) if l["text"].strip() in ("X", "x", "×")
              and l["x"] > 550 and l["y"] > 300]
        x = max(xs, key=lambda l: l["y"]) if xs else None
        if x:
            tap(x["x"], x["y"])
        else:
            # 42: 无关闭按钮点同一图标关面板, 同样扣同轮6次预算;
            # 预算不够关+重开就不点, 状态不明守房不超次。
            if _panel_tap_budget[0] < 2:
                alog(room, "确认", f"核验未重开：同轮点图标预算只剩{_panel_tap_budget[0]}次, 不够关面板加重开, 状态不明守房", t0)
                return None
            _panel_budget_spend()
            tap(*slot)
        time.sleep(1.2 if _close_try == 0 else 2)
        d2 = room_frame(room, ocr_safe())
        d2, view = _read_until_classified(d2)
        if view == "target_panel":
            d = d2
            continue
        break
    if view == "other_popup" and popup_kind(" ".join(texts(d2))):
        # 关面板后优惠券弹窗拦截(Astra保留): 关券后仍须正向证实回直播界面
        _kind = popup_kind(" ".join(texts(d2)))
        d2 = room_frame(room, close_popup(room, d2))
        d2, view = _read_until_classified(d2)
        alog(room, "确认", f"再点开核验: 关面板后{_kind}弹窗已处理, view={view}", t0)
    if view != "room_visible":
        alog(room, "确认", f"核验未重开：关闭未正向证实回直播界面 view={view}，状态不明守房", t0)
        return None

    def _relocate_icon(frame):
        """图标移位重新定位: 同主播已由room_frame证实, 按倒计时连续性
        选候选, 排除券/红包槽位; 无法唯一对应返回None不点旧坐标。"""
        hits = [h for h in icon_hits(frame)
                if round(h["x"] / 40) not in COUPON_SLOTS
                and "券" not in h["text"]]
        if not hits:
            return None
        remain = (expected - (time.time() - t0)) if expected else None
        scored = []
        for h in hits:
            m = re.fullmatch(r"(\d{1,2})[:：](\d{2})", str(h.get("text", "")).strip())
            if m:
                cd = int(m.group(1)) * 60 + int(m.group(2))
                scored.append((abs(cd - remain) if remain is not None else 0, h, cd))
        if scored:
            scored.sort(key=lambda z: z[0])
            if remain is not None and scored[0][0] > 25:
                return None
            if len(scored) > 1 and scored[1][0] <= scored[0][0] + 10:
                return None  # 两候选时间都连续, 无法唯一
            h = scored[0][1]
            return (max(45, h["x"] - 12), h["y"] - 5)
        pending = [h for h in hits if "待参与" in h["text"] and "红包" not in h["text"]]
        if len(pending) == 1:
            h = pending[0]
            return (max(45, h["x"] - 12), h["y"] - 5)
        near = [h for h in pending if abs(h["x"] - slot[0]) < 80]
        if len(near) == 1:
            h = near[0]
            return (max(45, h["x"] - 12), h["y"] - 5)
        return None

    _fresh_slot = _relocate_icon(d2)
    if _fresh_slot is None:
        alog(room, "确认", "核验重开图标无法唯一重新定位(移位/券/多候选), 不点旧坐标, 状态不明守房", t0)
        diag_shot(room, "verify-fail")
        return None
    if _fresh_slot != tuple(slot):
        alog(room, "确认", f"核验重开图标已移位, 按倒计时连续重新定位{slot}->{_fresh_slot}", t0)
        slot = _fresh_slot
    opened = None; view = None
    for _open_try in range(min(2, _panel_tap_budget[0])):
        _panel_budget_spend()
        tap(*slot)  # 只重开原槽位, 不巡其他卡片
        time.sleep(1.2)
        opened = room_frame(room, ocr_safe())
        view = verification_view(opened, room)
        # 先等待同一次点击的页面状态落稳。unknown/unreadable只复读，
        # 不能因瞬时OCR漏读而立刻判失败，也不能趁unknown换槽点按。
        if view in ("unknown", "unreadable", "room_visible"):
            opened, view = _read_until_classified(opened, delays=(1.5, 2.0, 2.5))
        if view == "target_panel" or view != "room_visible":
            break
        # 点按被吞: 重新定位(不限原位置±80, 图标可移位到左侧),
        # 无法唯一就不复点旧坐标, 保持未确认守房。
        _fresh_slot = _relocate_icon(opened)
        if _fresh_slot is None:
            alog(room, "确认", "核验重开点按被吞且图标无法唯一重新定位, 不点旧坐标, 状态不明守房", t0)
            break
        slot = _fresh_slot
        alog(room, "确认", f"核验重开点按被吞仍在直播界面, 按重新定位{slot}复点一次", t0)
    view = verification_view(opened, room)
    cd = find_cd(opened) if view == "target_panel" else None
    if expected is None or cd is None or abs(cd + (time.time() - t0) - expected) >= 45:
        alog(room, "确认", f"重开未证实同一目标轮 view={view} cd={cd} expected={expected}，状态不明守房", t0)
        diag_shot(room, "verify-fail")
        return None
    alog(room, "确认", f"再点开核验：已证实同一目标面板 cd={cd} {panel(opened)[0][:200]}", t0)
    return opened

def note_verify_result(confirmed, room, round_id=None, draw_epoch=None):
    """83: 以独立轮号收尾计数, 同轮重复收尾只计一次; 连续两轮未确认
    只报警检查, 不重启不打断守房, 同一连续段不重复报。返回是否新计。"""
    if round_id is None:
        ctx = _ROUND.get() if "_ROUND" in globals() else None
        round_id = (ctx or {}).get("round_id")
    # 同一ctx内同房下一轮draw不同, 键须含开奖时刻才算独立轮
    key = (str(round_id) if round_id else
           str(round_id) if round_id else
           f"{room_key(room)}:{int(draw_epoch)}" if draw_epoch else uuid.uuid4().hex)
    if key in _verify_counted_rounds:
        return False
    _verify_counted_rounds.append(key)
    del _verify_counted_rounds[:-200]
    if confirmed:
        _unconfirmed_streak[0] = 0
        alog(room, "确认", "参加成功 终局确认, 连续未确认清零",
             event="verify_confirmed", round_id=key)
        return True
    _unconfirmed_streak[0] += 1
    alog(room, "确认检查", f"连续未确认{_unconfirmed_streak[0]}轮, 只检查原因不重启",
         event="verify_unconfirmed", round_id=key)
    if _unconfirmed_streak[0] == 2:
        _alert("VERIFY_UNCONFIRMED_2", room=room, streak=2, round_id=key)
    return True


def join_confirmed(panel_txt, full_txt, line_texts, room=None):
    """12/13: 只看任务区确认(排除聊天行: 含说/冒号人名行不算, 任务区
    0/2或1/2未满时任何完成句不算); 普通房任务已完成+等待开奖完整同在;
    三人评论/粉丝团两行各自已达成, 同一个已达成不能用两次。
    未确认只是未确认, 不写明确失败, 守房不变。"""
    task_lines = _task_line_texts(line_texts)
    if not task_lines and not line_texts:
        task_lines = _task_line_texts((panel_txt or "").split())
    if not task_lines:
        return False
    task_txt = " ".join(task_lines)
    if re.search(r"(?<![\d/])[01]\s*/\s*2(?!\d)", task_txt):
        return False
    if any(k in task_txt for k in ("未参与成功", "未参与", "未参加", "参与失败",
                                    "任务未完成", "未完成", "未达成", "待参与", "未成功", "参与未成功")):
        return False
    trio = bool(room) and any(x in str(room) for x in ("陈泽", "陈伯", "旭旭宝宝"))
    if trio:
        assigned = {}
        for idx, line in enumerate(task_lines):
            _kinds = [k for k, keys in (("fan", FAN_KEYS), ("comment", COMMENT_KEYS)) if any(x in line for x in keys)]
            if not _kinds:
                continue
            if any(k in line for k in ("观看", "分享")) and "已达成" in line:
                continue  # 第三任务合并行状态不能填评论/粉丝团
            if len(_kinds) > 1:
                if line.count("已达成") >= 2:
                    for kind in _kinds:
                        assigned[kind] = True
                continue  # 合并行一个已达成不能借给两项
            kind = _kinds[0]
            if kind in assigned:
                continue
            if "已达成" in line or (idx + 1 < len(task_lines) and task_lines[idx+1].strip() == "已达成"):
                assigned[kind] = True
        return bool(assigned.get("fan") and assigned.get("comment"))
    if "任务已完成" in task_txt and "等待开奖" in task_txt \
            and not panel_pending_tasks(task_txt, task_lines):
        return True
    return False
def is_redpacket(room): return canon_room(room) in REDPACKET
def trio_all_present(room_names):
    """三人是否都在当前屏。只在三人齐了才不用翻屏: 2026-12-14晚陈伯在首屏时
    旧逻辑每轮重置翻屏计时, 陈泽/旭旭宝宝整晚没被往下翻找过(翻屏记录01:30才首次出现)。"""
    return all(any(canon_room(name) == t for name in room_names) for t in REDPACKET)

def trio_scan_due(hour, last_scan, now, queue_next_draw=None):
    """三人翻屏查找时机(纯函数可单测): 22:00-02:00每15分钟一次;
    队列下一轮10分钟内开奖不扫, 不拖返房。首屏没有三人不等于没开播,
    只看当前一屏会把下面几屏的三人落下(2026-12-14 22:25用户强调别落下)。"""
    if not (hour >= 22 or hour < 2):
        return False
    if now - last_scan < 900:
        return False
    if queue_next_draw is not None and queue_next_draw - now <= 600:
        return False
    return True

def join_decision(secs, join_at_s=180, return_lead_s=300):
    """参加决策纯函数(可单测): >300记队列绝不点, 181-300留在房内等, 25-180参加, <25太紧不点(2026-12-15四家汇总: 队列提前300秒返房)"""
    if secs is None: return "unknown"
    if secs > return_lead_s: return "queue"
    if secs > join_at_s: return "wait"
    if secs >= 25: return "join"
    return "too_late"

def anchored_secs(secs2, anchor_draw, now, tol=45):
    """重读倒计时只能微调参加时已锚定的开奖时间, 大幅偏离判定误读并按锚点算剩余。
    2026-12-15 14:02陈三废iPhone17实测: 参加时剩余176秒(开奖14:05:08), 确认重读
    误读成1秒无条件覆盖, 守房提前结束14:03:19退房, 开奖前约102秒离开资格失效。
    返回(剩余秒, 是否误读)。"""
    if not secs2:
        return (max(1, round(anchor_draw - now)) if anchor_draw else secs2), False
    if anchor_draw and abs((now + secs2) - anchor_draw) > tol:
        return max(1, round(anchor_draw - now)), True
    return secs2, False

def _join_panel_inner(room, d, secs, prize):
    clicked_draw = None
    clicked_kinds = set()
    fan_payment_reserved = 0
    # 本轮已发生付费点击且结果未发出/未知/已提交: 不再点任何付费按钮防重付
    payment_blocked = False
    _pj = load_possibly_joined() or {}
    if _pj and _pj.get("round_id") != _ROUND.get()["round_id"]:
        raise RuntimeError("已有其他轮守房记录，停止新轮")
    paid_total = _pj.get("paid_total", 0)
    paid_coin = _pj.get("coin_paid_total", 0)

    def _stop_payment(alert_kind, detail, message):
        diag_shot(room, "payment-amount-unknown" if alert_kind == "payment_amount_unknown"
                  else "payment-paused" if alert_kind == "payment_paused" else "payment-over-limit")
        _alert(alert_kind, room=room, prize=prize, **detail)
        alog(room, "参加", message)
        # 仅付费入口/付费被拦也守房不退房, 日志与动作一致; 未点过参加
        # 不计未确认, 已点过才计。守房时刻用本轮真实倒计时。
        _guard_draw = clicked_draw or (time.time() + secs if secs else None)
        if _guard_draw:
            if clicked_draw:
                note_verify_result(False, room, draw_epoch=clicked_draw)
            res = stay(room, _guard_draw, prize)
            stats["rounds"].append({"room": room, "prize": prize, "draw_at": iso(_guard_draw),
                                     "join_remaining": None, "result": res, "confirmed": False})
        return False

    def _pay_tap_status(res):
        """付费点击发送状态: dispatched=False明确未发出; ok=True已发出;
        其余(ok=False无dispatched/异常/无回执)发送未知, 绝不报已提交。"""
        if isinstance(res, dict) and res.get("dispatched") is False:
            return "not_sent"
        if isinstance(res, dict) and res.get("ok"):
            return "submitted"
        return "unknown"

    def _record_pay_tap(status, currency, amount, action, detail=""):
        """点击后立刻记发送状态(读屏之前先落记录), 再谈核实结果。"""
        fields = {currency: amount, "action": action}
        if status == "not_sent":
            _alert("payment_not_sent", room=room, prize=prize,
                   payment_status="not_sent", **fields)
            alog(room, "参加", f"付费点击明确未发出({action} {amount}), 不报已提交不重付{detail}")
        elif status == "unknown":
            _alert("payment_send_unknown", room=room, prize=prize,
                   payment_status="send_unknown", **fields)
            alog(room, "参加", f"付费点击发送未知({action} {amount}), 先记发送未知待核, 不重付{detail}")
        else:
            alog(room, "参加", f"付费点击已发出({action} {amount}), 待读屏核实再报已提交{detail}")

    def _tap_payment(x, y, currency, amount, action):
        """点付费按钮并读屏: 返回(发送状态, 新帧或None)。
        未发出不报submitted; 已发出但读屏错记发送未知; 任一情况调用方
        都置payment_blocked, 本轮不再点付费按钮。"""
        if AUTO_PAY_PAUSED:
            _alert("payment_paused", room=room, prize=prize, payment_status="paused_unpaid", **{currency: amount, "action": action})
            alog(room, "参加", f"自动付费已暂停, 未付不点付费按钮({action} {amount}), 守到开奖")
            return "paused", None
        try:
            res = tap(x, y)
        except Exception as e:
            res, detail = None, f" 点击异常{e}"
        else:
            detail = ""
        status = _pay_tap_status(res)
        _record_pay_tap(status, currency, amount, action, detail)
        time.sleep(3)
        try:
            frame = room_frame(room, ocr_safe())
        except Exception as e:
            if status == "submitted":
                _alert("payment_send_unknown", room=room, prize=prize,
                       payment_status="send_unknown", **{currency: amount, "action": action})
                alog(room, "参加", f"付费点击后读屏错({action} {amount}: {e}), 记发送未知待核, 不重付")
            else:
                alog(room, "参加", f"付费点击后读屏错({action} {amount}: {e}), 发送状态已记{status}, 不重付")
            return status, None
        if status == "submitted" and frame is not None and any(
                k in " ".join(texts(frame)) for k in
                ("支付失败", "付款失败", "余额不足", "抖币不足", "钻石不足", "支付被拒绝")):
            _alert("payment_rejected", room=room, prize=prize,
                   payment_status="rejected", **{currency: amount, "action": action})
            alog(room, "参加", f"支付明确拒付({action} {amount}), 报拒付不报已提交, 不重付")
            return "rejected", frame
        if status == "submitted":
            _alert("payment_submitted", room=room, prize=prize,
                   payment_status="submitted_unverified", **{currency: amount, "action": action})
            alog(room, "参加", f"支付{amount}{'钻石' if currency == 'diamond' else '抖币'}已提交待核(额度已先落盘), 房间={room}")
        return status, frame

    def _record_fan_unknown(detail):
        if fan_payment_reserved:
            _alert("payment_send_unknown", room=room, prize=prize,
                   payment_status="send_unknown",
                   diamond=fan_payment_reserved, action="fan_team_join")
            alog(room, "参加", f"底部粉丝团付费点击已发出但{detail}, 记发送未知待核, 不重付")

    for attempt in range(3):  # 点参加->再点开核验->有待办补点->再核验; 状态不明冻结不盲重
        room_frame(room, d)
        alog(room, "参加决策", f"第{attempt+1}次 剩余{secs}秒 决策={join_decision(secs, CFG['join_at_s'], CFG['return_lead_s'])} join_at={CFG['join_at_s']} return_lead={CFG['return_lead_s']}", countdown_s=secs, prize=prize)
        if attempt > 0 and secs and secs > CFG["join_at_s"]:
            # 面板已翻到下一轮(剩余>180): 绝不再点, 否则未确认会锁房9分钟(08:20实测550秒)
            alog(room, "参加", f"面板已翻下一轮剩余{secs}秒>{CFG['join_at_s']}，停止点击记队列，不锁房")
            draw = time.time() + secs
            if not any(room_key(q.get("room","")) == room_key(room) and q.get("prize") == prize and abs(q["draw"] - draw) < 90 for q in queue):
                queue.append({"room": room, "prize": prize, "draw": draw, "found_at": iso()})
                queue.sort(key=lambda q: q["draw"]); save_queue()
            if clicked_draw and clicked_draw > time.time():
                note_verify_result(False, room, draw_epoch=clicked_draw)
                res = stay(room, clicked_draw, prize)
                stats["rounds"].append({"room": room, "prize": prize, "draw_at": iso(clicked_draw),
                                         "join_remaining": None, "result": res, "confirmed": False})
            return False
        btn = task_buttons(d)
        # 若同屏已识别到底部独立粉丝团付费CTA，先于任何任务行点击检查金额。
        # 否则金额看不清时可能先点免费条件行，再落入不可判断的付费入口。
        # 明确1钻允许继续；>1或不明一律零点击并告警。
        fan_paid_candidates = [b for b in btn if join_button_kind(b) in ("fan_paid", "other_paid")]
        if fan_paid_candidates:
            # 底部按钮本身就是付费按钮: 密码/充值/余额不足/混币全页拦,
            # 必须在首次点它(及任何任务行)之前, 不能等点完到下一页才查。
            _block = payment_page_block("\n".join(texts(d)))
            if _block:
                return _stop_payment("payment_amount_unknown",
                                     {"action": "fan_team_join", "block": _block},
                                     f"同屏{_block}, 首次点底部粉丝团付费按钮前全页拦截, 不点不付已截图告警找用户")
        if AUTO_PAY_PAUSED:
            # 暂停覆盖所有带价入口: 购物粉丝团/点亮拆行/参与抽奖同排带价/
            # 粉丝团任务行一律不点; 只允许明确免费评论与无价普通参与入口。
            _paid_btn = [b for b in btn if join_button_kind(b) in
                         ("fan_paid", "other_paid", "fan_shop", "fan")
                         or re.search(r"\d+\s*(?:钻石|钻|抖币)", b.get("text", ""))]
            if _paid_btn:
                btn = [b for b in btn if b not in _paid_btn]
                fan_paid_candidates = []
                if not btn:
                    return _stop_payment(
                        "payment_paused",
                        {"payment_status": "paused_unpaid", "action": "paid_entry_only"},
                        "自动付费已暂停, 仅剩付费入口未付不点, 守到开奖不退房")
                _alert("payment_paused", room=room, prize=prize,
                       payment_status="paused_unpaid", action="paid_entry_skipped")
                alog(room, "参加", "自动付费已暂停, 带价/粉丝团入口未付不点, 只点明确免费评论/无价入口后守到开奖")
        for _cta in fan_paid_candidates:
            _cta_decision, _cta_amount = fan_paid_cta_decision(_cta, paid_total, paid_coin)
            if _cta_decision in ("unknown", "stop"):
                _alert_kind = "payment_amount_unknown" if _cta_decision == "unknown" else "payment_over_limit"
                return _stop_payment(_alert_kind,
                                     {"diamond": _cta_amount, "action": "fan_team_join"},
                                     f"底部粉丝团付费按钮金额{_cta_amount if _cta_amount is not None else '不明'}，点击任何任务行前已拦截，不点不付：{_cta['text'][:100]}")
        if attempt > 0 and clicked_draw and not btn:
            alog(room, "参加", "首次已点状态不明, 冻结不盲重, 留房守到开奖")
            note_verify_result(False, room, draw_epoch=clicked_draw)
            res = stay(room, clicked_draw, prize)
            stats["rounds"].append({"room": room, "prize": prize, "draw_at": iso(clicked_draw),
                                     "join_remaining": None, "result": res, "confirmed": False})
            return False
        _txt0, _ = panel(d)
        if attempt == 0 and not clicked_kinds and secs and join_confirmed(_txt0, _txt0, [l["text"] for l in panel(d)[1]], room):
            # 进房面板已全部达成(此前已参加): 不再点任何任务, 直接确认守房截图
            draw_epoch = time.time() + secs
            save_possibly_joined(room, prize, draw_epoch, state="joined", paid_total=paid_total)
            note_verify_result(True, room, draw_epoch=draw_epoch)
            stats["joined"] += 1; stats["join_remaining"].append(secs)
            alog(room, "确认", f"面板已全部达成, 参加成功 {prize}，真实开奖{iso(draw_epoch)}，守房到开奖",
                 countdown_s=secs, prize=prize, draw_at=iso(draw_epoch))
            res = stay(room, draw_epoch, prize, confirmed=True)
            stats["rounds"].append({"room": room, "prize": prize, "draw_at": iso(draw_epoch),
                                     "join_remaining": secs, "result": res, "confirmed": True})
            return True
        # 粉丝团任务优先(2026-12-13 22:09用户定), 但每种任务只点一次:
        # 核验后只剩已点过的按钮就不重复点, 状态不明守房(choose_join_btn)
        chosen = choose_join_btn(btn, clicked_kinds, secs)
        if btn and chosen is None:
            alog(room, "参加", f"核验后只剩已点过的{sorted(clicked_kinds)}按钮, 不重复点, 状态不明留房守到开奖")
            if clicked_draw:
                note_verify_result(False, room, draw_epoch=clicked_draw)
                res = stay(room, clicked_draw, prize)
                stats["rounds"].append({"room": room, "prize": prize, "draw_at": iso(clicked_draw),
                                         "join_remaining": None, "result": res, "confirmed": False})
            return False
        btn = [chosen] if chosen else []
        if not btn:
            if clicked_draw:
                alog(room, "参加", "已点参加未确认、面板无按钮，状态不明，留房守到开奖不退房")
                note_verify_result(False, room, draw_epoch=clicked_draw)
                res = stay(room, clicked_draw, prize)
                stats["rounds"].append({"room": room, "prize": prize, "draw_at": iso(clicked_draw),
                                         "join_remaining": None, "result": res, "confirmed": False})
                return False
            alog(room, "参加", "面板无参加按钮，状态不明"); return False
        # payment guard: 精确整数1钻/1抖币才付, 其余停下找用户(2026-12-21用户定)
        txt, _panel_lines = panel(d)
        _full_lines = "\n".join(texts(d))
        _coin = coin_fee(_full_lines)
        dm = diamond_fee("\n".join(l["text"] for l in _panel_lines))
        chosen_kind = join_button_kind(chosen)
        _block = payment_page_block(_full_lines)
        if _block and (chosen_kind == "fan_paid" or dm is not None or _coin is not None
                       or any(l["text"].strip() in ("立即支付", "确认支付", "继续支付")
                              for l in d.get("lines", []))):
            return _stop_payment("payment_amount_unknown",
                                 {"action": chosen_kind, "block": _block},
                                 f"同屏{_block}, 首次点付费按钮前全页拦截, 不点不付已截图告警找用户：{txt[:150]}")
        cta_decision, cta_dm = fan_paid_cta_decision(chosen, paid_total, paid_coin)
        if chosen_kind == "fan_paid" and cta_decision == "unknown":
            return _stop_payment("payment_amount_unknown", {"action": "fan_team_join"},
                                 f"底部粉丝团付费按钮金额看不清，不点不付，已截图告警找用户：{chosen['text'][:100]}")
        if "任务已完成" not in txt:
            _gate = payment_decision(dm, _coin, paid_diamond=paid_total, paid_coin=paid_coin)
            if _gate == "paused" and (dm is not None or _coin is not None) \
                    and chosen_kind != "comment":
                return _stop_payment("payment_paused",
                                     {"diamond": dm, "coin": _coin, "payment_status": "paused_unpaid"},
                                     "自动付费已暂停, 未付不点带价入口不占用额度, 守到开奖不退房")
            if _gate == "stop":
                _over = ((dm is not None and dm != 1) or (_coin is not None and _coin != 1)
                         or paid_total > 0 or paid_coin > 0)
                _kind = "payment_over_limit" if _over else "payment_amount_unknown"
                return _stop_payment(_kind, {"diamond": dm, "coin": _coin},
                                     f"支付金额不是精确整数1钻/1抖币或本轮已付过，停下不付已截图告警找用户：{txt[:150]}")
        if chosen_kind in ("fan_paid", "other_paid"):
            # 带价入口本身就是一次付费动作；只允许明确1钻/1抖币，
            # 并在任何点击前把本轮额度持久化，崩溃/重启也不能再次扣款。
            if cta_decision != "pay":
                _kind = ("payment_paused" if cta_decision == "paused" else
                         "payment_over_limit" if cta_decision == "stop" else "payment_amount_unknown")
                return _stop_payment(_kind, {"diamond": cta_dm, "action": "fan_team_join"},
                                     f"底部粉丝团按钮金额{cta_dm if cta_dm is not None else '不明'}，不满足单轮一次1钻门槛，不点不付：{chosen['text'][:100]}")
        t0 = time.time(); delay = random.uniform(2, 4); _patrol_sleep(delay)
        _sample_draw = clicked_draw or (_ROUND.get().get("claim") or {}).get("claim_draw") or (t0 + secs)
        if not clicked_kinds:
            _hold = first_action_prize_gate(room, prize, _sample_draw)
            if _hold:
                alog(room, "队列取舍", f"首次任务点击前复核拦截: {_hold}", countdown_s=secs, prize=prize)
                if _sample_draw > time.time() + 20 and not any(
                        room_key(q.get("room", "")) == room_key(room)
                        and abs(q.get("draw", 0) - _sample_draw) < 90 for q in queue):
                    queue.append({"room": room, "prize": prize, "draw": _sample_draw, "found_at": iso()})
                    queue.sort(key=lambda q: q["draw"]); save_queue()
                _ROUND.get()["deferred_prize"] = True
                return False
        _patrol_remaining()
        clicked_draw = clicked_draw or time.time() + secs
        if not clicked_kinds and not save_possibly_joined(room, prize, clicked_draw):
            alog(room, "参加", "可能已参加状态落盘失败, 不点参加防崩溃丢状态")
            if _ROUND.get().get("protected"):
                stay(room, clicked_draw, prize)
            return False
        if clicked_kinds:
            if not save_possibly_joined(room, prize, clicked_draw):
                stay(room, clicked_draw, prize)
                return False
        if chosen_kind in ("fan_paid", "other_paid"):
            _cta_is_coin = diamond_fee(chosen.get("text", "")) is None
            if not save_possibly_joined(
                    room, prize, clicked_draw,
                    paid_total=paid_total if _cta_is_coin else paid_total + cta_dm,
                    coin_paid_total=paid_coin + cta_dm if _cta_is_coin else paid_coin):
                alog(room, "参加", "粉丝团1钻额度预落盘失败，不点底部付费按钮；已点参加则继续守房")
                if clicked_draw:
                    stay(room, clicked_draw, prize)
                return False
            if _cta_is_coin:
                paid_coin += cta_dm
            else:
                paid_total += cta_dm
            fan_payment_reserved = cta_dm
        click_secs = secs
        if not clicked_kinds:
            _PATROL_CUTOFF[0] = None  # 首次点击前清巡房截止, 已可能参加不被预算打断
        _prev_d = d
        try:
            _tap_res = tap(btn[0]["x"], btn[0]["y"])
            _tap_detail = ""
        except Exception as e:
            if chosen_kind not in ("fan_paid", "other_paid"):
                raise
            _tap_res, _tap_detail = None, f" 点击异常{e}"
        _fan_tap_status = None
        if chosen_kind in ("fan_paid", "other_paid"):
            # 带价按钮就是付费点击: 先记发送状态, 未发出/未知不报已提交且不重付
            _fan_tap_status = _pay_tap_status(_tap_res)
            _record_pay_tap(_fan_tap_status, "diamond", fan_payment_reserved,
                            "fan_team_join", _tap_detail)
            if _fan_tap_status != "submitted":
                payment_blocked = True
                fan_payment_reserved = 0
        clicked_kinds.add(chosen_kind)
        if chosen_kind in ("fan_paid", "fan_shop", "other_paid"):
            clicked_kinds.add("fan")
        alog(room, "参加", f"第{attempt+1}次延迟{delay:.1f}秒点{btn[0]['text']}({btn[0]['x']},{btn[0]['y']})参加时剩余约{secs}秒",
             t0, tap={"x": btn[0]["x"], "y": btn[0]["y"]}, countdown_s=secs, prize=prize)
        time.sleep(1.5)
        try:
            d = room_frame_after_comment_tap(room, ocr_safe()) if btn_kind(btn[0]["text"]) == "comment" else room_frame(room, ocr_safe())
        except Exception as e:
            if chosen_kind not in ("fan_paid", "other_paid"):
                raise
            if _fan_tap_status == "submitted":
                _alert("payment_send_unknown", room=room, prize=prize,
                       payment_status="send_unknown",
                       diamond=fan_payment_reserved, action="fan_team_join")
                alog(room, "参加", f"底部粉丝团付费点击后读屏错({e}), 记发送未知待核, 不重付")
            else:
                alog(room, "参加", f"底部粉丝团点击后读屏错({e}), 发送状态已记{_fan_tap_status}, 不重付")
            payment_blocked = True
            fan_payment_reserved = 0
            d = _prev_d
        txt2, _ = panel(d)
        # 去发表评论形态(陈伯实测): 点按钮弹出评论框(预设"点点关注"), 还要点发送才算参加
        snd = [l for l in d.get("lines", []) if l["text"].strip() == "发送"]
        if snd and btn_kind(btn[0]["text"]) == "comment":
            tap(snd[0]["x"], snd[0]["y"]); time.sleep(3); d = room_frame_after_comment_tap(room, ocr_safe()); txt2, _ = panel(d)
            alog(room, "参加", f"去发表评论后点发送({snd[0]['x']},{snd[0]['y']})")
        # 支付页: 点付费按钮前全页拦(密码/充值/余额不足/混币), 金额精确
        # 整数1, 按钮唯一, 额度先落盘; 点击未发出/未知/已提交都不重付。
        _full2 = "\n".join(texts(d))
        _coin = coin_fee(_full2)
        dm = diamond_fee("\n".join(l["text"] for l in panel(d)[1]))
        _pbtn = [l for l in d.get("lines", [])
                 if l["text"].strip() in ("立即支付", "确认支付", "继续支付")]
        cbtn = [l for l in panel(d)[1]
                if join_button_kind(btn[0]) != "comment"
                and l["text"].strip() in ("确认", "支付", "确认支付", "确认点亮", "点亮")]
        if not payment_blocked and "任务已完成" not in txt2:
            _block = payment_page_block(_full2)
            if _block and (_coin is not None or dm is not None or _pbtn or cbtn
                           or fan_payment_reserved):
                _record_fan_unknown(f"确认页同屏{_block}被拦")
                return _stop_payment("payment_amount_unknown",
                                     {"action": "payment_page", "block": _block},
                                     f"同屏{_block}, 点付费按钮前全页拦截, 不点不付已截图告警：{txt2[:150]}")
            if _coin is not None:
                _coin_gate = payment_decision(None, _coin, paid_diamond=paid_total, paid_coin=paid_coin)
                if _coin_gate == "stop":
                    _kind = "payment_over_limit" if _coin != 1 or paid_total > 0 or paid_coin > 0 else "payment_amount_unknown"
                    return _stop_payment(_kind, {"coin": _coin},
                                         f"支付页{_coin}抖币不是精确整数1或本轮已付过，停下不付已截图告警；已点参加留房守到开奖")
                if fan_payment_reserved:
                    _record_fan_unknown("又出现抖币支付页")
                    return _stop_payment("payment_over_limit", {"coin": _coin, "diamond_reserved": fan_payment_reserved},
                                         f"粉丝团1钻已预留，本轮不再触发第二笔抖币支付：{txt2[:150]}")
                if len(_pbtn) > 1:
                    return _stop_payment("payment_amount_unknown", {"coin": _coin, "pay_buttons": len(_pbtn)},
                                         f"抖币金额可读但支付按钮不唯一，不点不付已截图告警：{txt2[:150]}")
                if len(_pbtn) == 1:
                    if AUTO_PAY_PAUSED:
                        return _stop_payment("payment_paused",
                                             {"coin": _coin, "payment_status": "paused_unpaid",
                                              "action": "coin_payment"},
                                             "自动付费已暂停, 未付不点确认支付不占用额度, 守到开奖不退房")
                    if not save_possibly_joined(room, prize, clicked_draw, paid_total=paid_total,
                                                coin_paid_total=paid_coin + _coin):
                        alog(room, "参加", "抖币额度落盘失败，不点支付；已点参加留房守到开奖")
                        stay(room, clicked_draw, prize)
                        return False
                    paid_coin += _coin
                    _status, _frame = _tap_payment(_pbtn[0]["x"], _pbtn[0]["y"],
                                                   "coin", _coin, "coin_payment")
                    payment_blocked = True
                    if _frame is not None:
                        d = _frame; txt2, _ = panel(d)
            elif _pbtn and dm is None:
                # 支付按钮明确存在但应付金额没读清(赠币/余额不算应付): 绝不点击。
                _record_fan_unknown("支付按钮金额看不清被拦")
                return _stop_payment("payment_amount_unknown", {"action": "coin_payment"},
                                     f"识别到支付按钮但无明确应付金额，不点不付已截图告警：{txt2[:150]}")
            # 钻石支付确认: 粉丝团底部CTA已预留的同一笔1钻, 可继续完成它
            # 弹出的唯一确认按钮; 其余无金额/非精确1/已付过/按钮不唯一均冻结。
            if not payment_blocked and cbtn:
                if AUTO_PAY_PAUSED:
                    return _stop_payment("payment_paused",
                                         {"diamond": dm, "payment_status": "paused_unpaid",
                                          "action": "diamond_payment"},
                                         "自动付费已暂停, 未付不点确认不占用额度, 守到开奖不退房")
                if dm is None:
                    _record_fan_unknown("钻石确认金额看不清被拦")
                    return _stop_payment("payment_amount_unknown", {"action": "diamond_payment"},
                                         f"钻石确认按钮存在但无明确应付金额，不点不付已截图告警：{txt2[:150]}")
                if len(cbtn) != 1:
                    _record_fan_unknown("钻石确认按钮不唯一被拦")
                    return _stop_payment("payment_amount_unknown", {"diamond": dm, "confirm_buttons": len(cbtn)},
                                         f"钻石金额可读但确认按钮不唯一，不点不付已截图告警：{txt2[:150]}")
                if fan_payment_reserved:
                    if type(dm) is not int or dm != fan_payment_reserved:
                        _record_fan_unknown(f"确认页金额{dm}与预留不符被拦")
                        return _stop_payment("payment_over_limit" if dm != 1 else "payment_amount_unknown",
                                             {"diamond": dm, "diamond_reserved": fan_payment_reserved},
                                             f"底部粉丝团按钮已预留{fan_payment_reserved}钻，但确认页金额为{dm}，不继续点：{txt2[:150]}")
                    _status, _frame = _tap_payment(cbtn[0]["x"], cbtn[0]["y"],
                                                   "diamond", dm, "fan_team_confirm")
                    payment_blocked = True
                    fan_payment_reserved = 0
                    if _frame is not None:
                        d = _frame; txt2, _ = panel(d)
                else:
                    _diamond_gate = payment_decision(dm, None, paid_diamond=paid_total, paid_coin=paid_coin)
                    if _diamond_gate != "pay":
                        _kind = "payment_over_limit" if dm != 1 or paid_total > 0 or paid_coin > 0 else "payment_amount_unknown"
                        return _stop_payment(_kind, {"diamond": dm},
                                             f"付费确认{dm}钻石不是精确整数1或本轮已付过，停下不付已截图告警：{txt2[:150]}")
                    # 额度先落盘再点确认，保存失败不付。三人房与普通房同一门槛。
                    if not save_possibly_joined(room, prize, clicked_draw, paid_total=paid_total + dm,
                                                coin_paid_total=paid_coin):
                        alog(room, "参加", "付费额度落盘失败，不点确认不付；已点参加可能已参加，留房守到开奖")
                        stay(room, clicked_draw, prize)
                        return False
                    paid_total += dm
                    _status, _frame = _tap_payment(cbtn[0]["x"], cbtn[0]["y"],
                                                   "diamond", dm, "diamond_payment")
                    payment_blocked = True
                    if _frame is not None:
                        d = _frame; txt2, _ = panel(d)
            elif not payment_blocked and fan_payment_reserved:
                # 没有二次确认按钮：底部CTA点击就是提交动作。额度已先落盘，
                # 报告房间和金额，随后仍必须完成原槽位重开核验。
                _alert("payment_submitted", room=room, diamond=fan_payment_reserved, prize=prize,
                       payment_status="submitted_by_fan_cta")
                alog(room, "参加", f"底部粉丝团支付{fan_payment_reserved}钻石已提交，额度已在点击前落盘；房间={room}")
                fan_payment_reserved = 0
                payment_blocked = True
        elif fan_payment_reserved and not payment_blocked:
            # 点完底部CTA面板已任务已完成: CTA就是提交动作, 如实报告。
            _alert("payment_submitted", room=room, diamond=fan_payment_reserved, prize=prize,
                   payment_status="submitted_by_fan_cta")
            alog(room, "参加", f"底部粉丝团支付{fan_payment_reserved}钻石已提交，额度已在点击前落盘；房间={room}")
            fan_payment_reserved = 0
            payment_blocked = True
        # 每次点参加后必须再点开福袋核验(2026-12-17用户重申), 面板开着也要关掉重开
        d = reopen_panel_verify(room, d)
        if d is None and secs and secs > 40:
            # 核验重开失败先重试一次再冻结(2026-12-18陈泽21:49三槽位未打开直接冻结, 评论未发)
            alog(room, "确认", "核验重开失败, 剩余充足重试一次再点福袋图标核验")
            time.sleep(3); _d = room_frame(room, ocr_safe())
            if _d is not None and verification_view(_d, room) in ("target_panel", "room_visible"):
                d = reopen_panel_verify(room, _d)
        if d is None:
            alog(room, "确认", "核验重开失败, 状态不明冻结守房不确认成功")
            note_verify_result(False, room, draw_epoch=clicked_draw)  # 83: 重开失败也计未确认
            res = stay(room, clicked_draw, prize)
            stats["rounds"].append({"room": room, "prize": prize, "draw_at": iso(clicked_draw),
                                     "join_remaining": None, "result": res, "confirmed": False})
            return False
        room_frame(room, d)
        txt2, _ = panel(d)
        secs2 = find_cd(d)
        secs, cd_bad = anchored_secs(secs2, clicked_draw, time.time())
        if cd_bad:
            alog(room, "确认", f"确认重读倒计时{secs2}秒与参加时开奖时间{iso(clicked_draw)}差超过45秒, 判定误读, 按参加时倒计时剩余{secs}秒守房不提前退房", countdown_s=secs, prize=prize)
        full2 = " ".join(texts(d))  # 确认看全屏: 图标区(y150-350)可能显示已参与/等待开奖, panel只取y>350会漏
        if join_confirmed(txt2, txt2, [l["text"] for l in panel(d)[1]], room):
            draw_epoch = max(clicked_draw, time.time() + secs)
            save_possibly_joined(room, prize, draw_epoch, state="joined", paid_total=paid_total)
            note_verify_result(True, room, draw_epoch=draw_epoch)
            stats["joined"] += 1; stats["join_remaining"].append(click_secs)  # 参加时剩余非核验时(Codex统计失真)
            alog(room, "确认", f"参加成功 {prize}，参加时剩余约{secs}秒，真实开奖{iso(draw_epoch)}，守房到开奖",
                 countdown_s=secs, prize=prize, draw_at=iso(draw_epoch))
            for q in list(queue):
                if q["draw"] < draw_epoch + 90 and abs(q["draw"] - draw_epoch) > 90:
                    stats["missed"].append(q["room"])
                    alog(q["room"], "错过", "守房撞时间，记错过"); queue.remove(q)
                elif q.get("draw") == (_ROUND.get().get("claim") or {}).get("claim_draw") and canon_room(q.get("room","")) == canon_room(room):
                    queue.remove(q)  # 同房同批次重复队列(OCR变体), 不是错过; 他房同时间不删, 留给撞时间记错过
            save_queue()
            res = stay(room, draw_epoch, prize, confirmed=True)
            stats["rounds"].append({"room": room, "prize": prize, "draw_at": iso(draw_epoch),
                                     "join_remaining": click_secs, "result": res, "confirmed": True})
            alog(room, "轮次汇总", f"{prize} 开奖{iso(draw_epoch)} 参加时剩余{secs}秒 结果:{res}",
                 prize=prize, draw_at=iso(draw_epoch), countdown_s=secs)
            return True
        alog(room, "确认", f"第{attempt+1}次再点开核验未确认, 待办{panel_pending_tasks(txt2, texts(d))}(全屏)：{full2[:300]}")
        if secs and secs < 20: break
    # 不再盲输固定评论；缺少同帧未完成证据时只守房。
    if clicked_draw:
        # 已点参加无法排除已参加: 绝不退房让位(四家P0), 守到开奖
        note_verify_result(False, room, draw_epoch=clicked_draw)
        alog(room, "参加", "已点参加多次未确认，状态不明，留房守到开奖不退房")
        res = stay(room, clicked_draw, prize)
        stats["rounds"].append({"room": room, "prize": prize, "draw_at": iso(clicked_draw),
                                 "join_remaining": None, "result": res, "confirmed": False})
        return False
    stats["missed"].append(room)
    return False

@_round_scope
def join_panel(room, d, secs, prize):
    """统一异常出口(2026-12-17收尾): 已点参加/可能已参加(点击前已落盘
    possibly_joined)之后任何通信异常(点参加/发送/付费确认tap抛错、核验关/重开
    tap抛错、读屏/ocr超时502、bridge/adb断、stay内异常)一律接到核验未知/
    状态不明守房: 守到开奖、零回列表、零退房、不补记成功、不重复点参加。
    未点参加(无未过期pj)异常保持原样上抛, 不误守。"""
    try:
        return _join_panel_inner(room, d, secs, prize)
    except RoomLost as exc:
        pj = load_possibly_joined()
        alog(room, "身份保护", str(exc))
        if pj and canon_room(pj["room"]) == canon_room(room):
            _append("alerts", {"ts": iso(), "kind": "guard_identity_lost", "room": room,
                               "incident_id": COORD_ID + "-" + str(pj.get("round_id") or pj.get("saved_at")),
                               "escalate": True, "src": "runner"})
            if pj.get("state") == "unknown":
                stay_unknown(room, pj["prize"])
            else:
                stay(room, pj["draw_epoch"], pj["prize"], passive=True)
        raise
    except Exception as e:
        pj = load_possibly_joined() or {}
        draw = pj.get("draw_epoch") or 0
        if pj.get("round_id") != _ROUND.get()["round_id"] or not draw or draw <= time.time() or room_key(pj.get("room", "")) != room_key(room):
            raise
        alog(room, "参加", f"已点参加后通信异常{e}, 统一出口状态不明守房到开奖不退房不回列表不重复点")
        note_verify_result(pj.get("state") == "joined", room,
                           round_id=pj.get("round_id"), draw_epoch=draw)
        res = stay(room, draw, pj.get("prize", prize), confirmed=pj.get("state") == "joined")
        stats["rounds"].append({"room": room, "prize": pj.get("prize", prize),
                                 "draw_at": iso(draw), "join_remaining": None,
                                 "result": res, "confirmed": pj.get("state") == "joined"})
        return pj.get("state") == "joined"

def prize_segment(txt):
    """只看福袋奖品段，避免直播间 overlay 的 iPhone 字样误判（如拍立得轮）"""
    i = txt.find("福袋奖品")
    if i < 0: return txt
    seg = txt[i:i + 260]
    for cut in ("参与任务", "完成任务抽取", "加入粉丝团", "发送评论"):
        j = seg.find(cut, 10)
        if j > 0: seg = seg[:j]
    return seg

@_round_scope
def stay_unknown(room, prize, max_s=1800):
    _PATROL_CUTOFF[0] = None  # 状态不明守房不被巡房预算打断
    """已参加/可能已参加但倒计时未读到: 绝不自动退房(2026-12-15四家汇总, 改掉旧40分钟自动释放)。
    10/25/40分钟只告警升级, 继续守到读到倒计时转stay或开奖结果弹窗。"""
    t0 = time.time()
    global GUARD
    ctx = _ROUND.get()
    ctx["protected"] = True
    GUARD = dict(room=room, prize=prize, state="unknown", draw_epoch=0,
                 round_id=ctx["round_id"], claim=ctx.get("claim"))
    if not save_possibly_joined(room, prize, 0, state="unknown"):
        _guard_alert(room, "guard_write_failed", ctx)
    write_status(room, "守房等开奖", "倒计时未知，等待结束证据")
    alog(room, "守房", "已参加但倒计时未读到，留房轮询不退房(状态不明绝不自动退房)")
    warned = set()
    while True:
        elapsed = time.time() - t0
        for mark, label in ((600, "10分钟告警"), (1500, "25分钟升级告警"), (2400, "40分钟重大异常告警")):
            if elapsed >= mark and mark not in warned:
                warned.add(mark)
                alog(room, "守房", f"状态不明守房{label}: 仍未读到倒计时/结果, 继续守房不退房", t0, prize=prize)
                _guard_alert(room, f"unknown_guard_{mark}", ctx)
                write_status(room, "守房等开奖", f"状态不明{label}继续守房")
        time.sleep(15)
        if DEVICE_LOCK is not None and DEVICE_LOCK.held:
            _check_ownership()
        d = ocr_safe()
        if d is None: continue
        if not same_host(room, d): continue
        secs = find_cd(d)
        if secs and any(t in panel(d)[0] for t in ("超级福袋", "福袋奖品", "等待开奖", "任务已完成")):
            return stay(room, time.time() + secs, prize)
        txt = " ".join(texts(d))
        popup = popup_kind(txt) == "开奖结果" or any(
            l["y"] > 350 and l["text"].strip() in ("开奖结果", "中奖结果", "我知道了") for l in d["lines"])
        if popup and any(l["y"] > 350 and re.fullmatch(r"(很遗憾[，, ]*)?(本轮)?未中奖([，,]好运在路上)?[！!]?", l["text"].strip()) for l in d["lines"]):
            try: close_popup(room, d)
            except Exception as e: alog(room, "守房/开奖", f"开奖后关结果弹窗异常{e}, 已开奖记未中奖")
            _finish_guard(room, "result_popup")
            alog(room, "守房/开奖", "未中奖（弹窗读到）", t0, prize=prize)
            return "未中奖（弹窗读到）"
        if popup and any(l["y"] > 350 and re.fullmatch(r"恭喜(你|您)中奖[！!]?", l["text"].strip()) for l in d["lines"]):
            _finish_guard(room, "result_popup")
            alog(room, "守房/开奖", f"弹窗含中奖字样需核实：{txt[:160]}", t0, prize=prize)
            return "弹窗含中奖字样需核实"

@_round_scope
def handle_panel(room, d, _retry=0, expected=None):
    if not same_host(room, d):
        try:
            d = room_frame(room, d)  # unknown复读, other立刻抛
        except RoomLost:
            alog(room, "身份保护", "主播变化或名片不明，本轮停手")
            return "room_blocked"
    if not is_followed(room):  # 参加函数入口守名单, 仿冒/未关注不进参加(Codex三轮)
        alog(room, "跳过", "本账号未关注, 只抽已关注, 面板不参加"); return "skip"
    t0 = time.time(); txt, _ = panel(d); secs = find_cd(d)
    seg = ocr_fix(prize_segment(txt))
    prize = prize_of(seg)
    _clean = clean_prize_name(seg)
    if _clean and ("平板" in _clean or explicit_non_target_product(seg)):
        prize = _clean
    drawt = iso(time.time() + secs) if secs else "未读到"
    alog(room, "读奖品倒计时", f"{txt[:150]}；倒计时约{secs}秒，真实开奖{drawt}，决策={join_decision(secs, CFG['join_at_s'], CFG['return_lead_s'])}", t0,
         countdown_s=secs, prize=prize, draw_at=drawt if secs else None,
         ocr_ms=d.get("ocr_ms"), shot_ms=d.get("shot_ms"))
    if secs:
        _panel_budget_bind(room, t0 + secs)  # 42: 巡房unknown预算绑定真实轮次
    if expected and secs and abs(t0 + secs - expected["draw"]) > 5 and (
            "任务已完成" in txt or "等待开奖" in txt) and not panel_pending_tasks(txt, texts(d)) and not find(d, ["参与抽奖", "一键发表评论", "去发表评论"]):
        # 另一轮已参加仍须守，但不能把旧认领转绑给它。
        return handle_panel(room, d, _retry=1)
    if join_confirmed(txt, txt, [l["text"] for l in panel(d)[1]], room) and not find(d, ["参与抽奖", "一键发表评论", "去发表评论"]):
        if CFG.get("mode") == "live" and secs:
            note_verify_result(True, room, draw_epoch=time.time() + secs)
            res = stay(room, time.time() + secs, prize, confirmed=True)
            stats["rounds"].append({"room": room, "prize": prize, "draw_at": iso(time.time() + secs),
                                     "join_remaining": None, "result": res, "confirmed": True})
            return "joined"
        if CFG.get("mode") == "live":
            note_verify_result(True, room, draw_epoch=time.time() + 3600)
            res = stay_unknown(room, prize)
            stats["rounds"].append({"room": room, "prize": prize, "draw_at": None,
                                     "join_remaining": None, "result": res, "confirmed": False})
            return "joined"
        return "already"
    _kind = classify_panel(txt, seg, room)
    if _kind == "discount":
        alog(room, "跳过", "页面分类=折扣会员/满减页, 不参加不入队不点送礼/粉丝团, 不冷却")
        return "skip"
    if expected and secs and (canon_room(expected["room"]) != canon_room(room)
                              or abs(t0 + secs - expected["draw"]) > 5):
        alog(room, "返房", "面板与原队列开奖不符，不转用认领或点名资格")
        return "retry_queue"
    is_target = (_kind == "target")
    if is_target:
        record_target_prize(room, prize)
    if not CFG.get("all_prizes") and not is_target:
        if False:  # 整房放行已删(Codex四轮): 会员红包只在is_target_prize认标记, 陈伯洗衣液等非目标照常跳过
            pass
        elif _kind == "uncertain":
            if expected or _is_trio_room(room):
                alog(room, "跳过", "页面分类=不确定(队列返房/三人房), 不参加不冷却保留重试"); return "fail"
            _uw = record_uncertain_cooldown(room, secs)
            alog(room, "跳过", f"页面分类=不确定(奖品未明确), 本轮只读一次, 冷却{_uw//60}分钟到开奖后再巡, 不整时段跳过"); return "fail"
        else:
            qt = queued_target_after(queue, room, time.time(), secs, CFG["return_lead_s"]) if _retry == 0 else None
            if qt:
                alog(room, "跳过", f"非目标奖品{prize}剩余{secs}秒, 同房队列目标轮{qt.get('prize')} {iso(qt['draw'])}开奖在后, 不上冷却, 等本批开奖后重读面板")
                _patrol_sleep(secs + 6); d2 = ocr_safe()
                room_frame(room, d2)
                if d2 is not None and "超级福袋" in panel(d2)[0]:
                    return handle_panel(room, d2, _retry=1)
                alog(room, "返房", "等更早非目标批次开奖后面板未读到, 保留队列目标轮重试进房")
                return "retry_queue"
            _product = explicit_non_target_product(seg)
            wait_s, streak = record_non_target(room, prize, product=_product)
            if _product and not _is_trio_room(room):
                alog(room, "跳过", f"奖品明确变成{_product}(不抽的产品), 只取消1小时到{iso(time.time() + 3600)}, 双台共享, 1小时后再看; 面板原文{prize}")
            else:
                alog(room, "跳过", f"非目标奖品{prize}，统一冷却{wait_s//60}分钟(连续{streak}批, 统一15/30/45)")
            return "skip"
    if re.search(r"观看直播\s*\d+\s*分钟", txt) and "已达成" not in txt:
        alog(room, "跳过", "有观看时长要求"); return "skip"
    if secs is None:
        alog(room, "跳过", "倒计时未读到，不参加"); return "fail"
    if secs < 25 and _retry == 0:
        # 临开奖才发现: 点下去面板翻下一轮易误参加锁房; 等开奖后读下一轮记队列
        alog(room, "跳过", f"剩余{secs}秒太紧不点参加，等开奖后读下一轮")
        _patrol_sleep(secs + 6); d2 = ocr_safe()
        room_frame(room, d2)
        if d2 is not None and "超级福袋" in panel(d2)[0]:
            return handle_panel(room, d2, _retry=1)
        return "fail"
    stats["discovered"] += 1
    if secs > CFG["return_lead_s"]:
        if any(room_key(q.get("room","")) == room_key(room) and q.get("prize") == prize and abs(q["draw"] - (time.time() + secs)) < 90 for q in queue):
            alog(room, "查房发现", f"{prize} 与队列同房同奖品同批次，去重")
            return "queued"
        queue.append({"room": room, "prize": prize, "draw": time.time() + secs, "found_at": iso(), "page_kind": _kind})
        queue.sort(key=lambda q: q["draw"]); save_queue()
        alog(room, "查房发现", f"{prize} 真实开奖{drawt}（剩余{secs}秒>{CFG['return_lead_s']}）记队列离开",
             countdown_s=secs, prize=prize, draw_at=drawt)
        return "queued"
    if CFG.get("mode") != "live":
        alog(room, "查房发现", f"[只读]{prize} 剩余{secs}秒真实开奖{drawt}，只读模式不参加",
             countdown_s=secs, prize=prize, draw_at=drawt)
        if not any(room_key(q.get("room","")) == room_key(room) and q.get("prize") == prize and abs(q["draw"] - (time.time() + secs)) < 90 for q in queue):
            queue.append({"room": room, "prize": prize, "draw": time.time() + secs, "found_at": iso(), "page_kind": _kind})
            queue.sort(key=lambda q: q["draw"]); save_queue()
        return "readonly"
    _low_block = xiaomi_low_gate_block(room, prize, secs)
    if _low_block:
        _draw = time.time() + secs
        if not any(room_key(q.get("room","")) == room_key(room) and abs(q["draw"] - _draw) < 90 for q in queue):
            queue.append({"room": room, "prize": prize, "draw": _draw, "found_at": iso(), "page_kind": _kind})
            queue.sort(key=lambda q: q["draw"]); save_queue()
        alog(room, "跳过", f"低价值门禁(iPhone优先): {_low_block}", countdown_s=secs, prize=prize, draw_at=drawt)
        return "queued"
    _named = bool(expected and expected.get("shared_from") == "user")
    _ROUND.get()["user_round"] = _named
    _allow_double = _named or (canon_room(room) in DOUBLE_ROOMS and 0 < secs <= 100)
    _double_decided = False
    _draw_id = expected["draw"] if expected else t0 + secs
    # 双台协同判定(参加前): 同批次分工/更近iPhone两台都去/跨台撞时间让位
    if COORD is not None and CFG.get("mode") == "live":
        try:
            coord_sync()
            _act, _detail, _tq = COORD.decide(room_key, room, prize, _draw_id,
                                              queue, COORD_PEER[0], time.time(),
                                              can_join=is_followed,
                                              double_room=_allow_double, user_round=_named, my_device=COORD_ID)
            if _act == "join" and "双账号同守" in _detail:
                _double_decided = True  # 对方守同批次且无其他已知轮, 现行双守口径
                alog(room, "协同", _detail, countdown_s=secs, prize=prize, draw_at=drawt)
            if _act != "join":
                # 让位闭环(2026-12-18): 先用本机身份验证目标可执行并建接管任务才让位, 建不了不让位
                _takeover = None
                if _tq and _tq.get("draw", 0) - time.time() >= COORD.takeover_min_s(COORD_ID) and is_followed(_tq.get("room", "")):
                    _takeover = {"room": _tq["room"], "prize": _tq.get("prize"), "draw": _tq["draw"],
                                 "found_at": iso(), "shared_from": "yield_takeover"}
                if _act in ("yield_peer_iphone", "redirect_near") and _takeover is None:
                    alog(room, "协同", f"{_act}目标不可执行(未关注/已过期/无目标), 不让位继续参加本轮: {_detail}",
                         countdown_s=secs, prize=prize, draw_at=drawt)
                else:
                    alog(room, "协同", f"{_act}: {_detail} 本轮{prize}剩余{secs}秒",
                         countdown_s=secs, prize=prize, draw_at=drawt)
                    _draw = time.time() + secs
                    YIELD_SUPPRESS[(room_key(room), int(_draw))] = time.time() + 180
                    YIELD_EVENTS.append({"ts": time.time(), "room": room, "draw": _draw,
                                         "target": _takeover})
                    if _act == "redirect_near" and not any(room_key(q.get("room", "")) == room_key(room) and abs(q["draw"] - _draw) < 90 for q in queue):
                        queue.append({"room": room, "prize": prize, "draw": _draw, "found_at": iso()})
                    if _takeover and not any(room_key(q.get("room", "")) == room_key(_takeover["room"]) and abs(q["draw"] - _takeover["draw"]) < 90 for q in queue):
                        queue.append(_takeover)
                        alog(_takeover["room"], "协同", f"让位接管任务已建 {iso(_takeover['draw'])}开奖, 才退本轮")
                    queue.sort(key=lambda q: q["draw"]); save_queue()
                    return "skip"
        except Exception as _e:
            alog(room, "协同", f"协同判定异常不阻断参加: {_e}")
    if COORD is None or not hasattr(COORD, "try_join_claim"): return "skip"
    if _ROUND.get().get("claim") and _ROUND.get().get("double") and not (_allow_double or _double_decided):
        return "retry_queue"
    if not _ROUND.get().get("claim"):
        _ok, _cd = COORD.try_join_claim(COORD_ID, room_key, room, _draw_id,
                                        prefer_peer=bool(CFG.get("prefer_peer")), account=COORD_ID,
                                        allow_double=_allow_double or _double_decided,
                                        user_round=_named, double_decided=_double_decided)
        _ok = _capture(_ok, _cd)
        alog(room, "协同", f"claim_attempt join result={_ok} reason={_cd.get('reason')} owner={_cd.get('owner')} peer_age={_cd.get('peer_age')}",
             countdown_s=secs, prize=prize, draw_at=drawt)
        if not _ok:
            return "skip"
        coord_publish("参加认领", force=True)
    cq = None if is_redpacket(room) else conflict_top(queue, time.time() + secs, prize, room, peer=COORD_PEER[0])
    if cq:
        alog(room, "跳过", f"撞时间让位: 本轮{prize}开奖{drawt}与队列{cq['room']} {cq.get('prize')}开奖差<180秒, 优先更高档奖品(iPhone>MacBook>其他)不参加本轮",
             countdown_s=secs, prize=prize, draw_at=drawt)
        YIELD_SUPPRESS[(room_key(room), int(time.time() + secs))] = time.time() + 180
        YIELD_EVENTS.append({"ts": time.time(), "room": room, "draw": time.time() + secs,
                             "target": {"room": cq["room"], "prize": cq.get("prize"), "draw": cq["draw"]}})
        return "skip"
    if secs > CFG["join_at_s"]:
        # 未参加不房内干等(Codex P1 165秒空等): 记队列离开巡未覆盖, 临近返房
        _draw = time.time() + secs
        if not any(room_key(q.get("room","")) == room_key(room) and abs(q["draw"] - _draw) < 90 for q in queue):
            queue.append({"room": room, "prize": prize, "draw": _draw, "found_at": iso()})
            queue.sort(key=lambda q: q["draw"]); save_queue()
        alog(room, "查房发现", f"剩余{secs}秒>{CFG['join_at_s']}记队列离开巡房, 不房内干等")
        return "queued"
    _joined = join_panel(room, d, secs, prize)
    if _joined:
        return "joined"
    return "low_gate_deferred" if _ROUND.get().get("deferred_prize") else "fail"

def icon_wait_for(room):
    # 2026-12-21用户定: 所有直播间等图标统一30秒, 取消30/32/42分档, 延长0。
    return int(CFG.get("icon_wait_s", 30))

# 21: 故障按类共享计数, 只有实际业务恢复才清对应类, 不一锅清。
# panelfail只证明进房+读屏恢复, 不清panelfail自身/其他故障, 也不算
# 业务进展; wrong_page/lock_screen中性, 不计数不清零不触发恢复。
_FAULT_RECOVERY = {
    "joined": {"entry_fail", "ui_unresolved", "unresponsive_popup", "navigate_fail", "exit_room", "panelfail"},
    "joined_unknown": {"entry_fail", "ui_unresolved", "unresponsive_popup", "navigate_fail", "exit_room", "panelfail"},
    "already": {"entry_fail", "ui_unresolved", "unresponsive_popup", "navigate_fail", "exit_room", "panelfail"},
    "queued": {"entry_fail", "ui_unresolved", "unresponsive_popup", "navigate_fail", "exit_room", "panelfail"},
    "readonly": {"entry_fail", "ui_unresolved", "unresponsive_popup", "navigate_fail", "exit_room", "panelfail"},
    "fail": set(),
    "retry_queue": {"entry_fail", "ui_unresolved", "unresponsive_popup", "navigate_fail", "exit_room"},
    "low_gate_deferred": {"entry_fail", "ui_unresolved", "unresponsive_popup", "navigate_fail", "exit_room", "panelfail"},
    "nobag": {"entry_fail", "ui_unresolved", "unresponsive_popup", "navigate_fail", "exit_room"},
    "panel_budget_exhausted": {"entry_fail", "ui_unresolved", "unresponsive_popup", "navigate_fail", "exit_room"},
    "skip": {"entry_fail", "ui_unresolved", "unresponsive_popup", "navigate_fail", "exit_room"},
    "room_blocked": {"ui_unresolved"},
    "panelfail": {"entry_fail", "ui_unresolved", "unresponsive_popup", "navigate_fail", "exit_room"},
}
_READ_OK_RESULTS = set(_FAULT_RECOVERY)
_PROGRESS_RESULTS = {"joined", "joined_unknown", "already", "queued", "readonly",
                     "retry_queue", "low_gate_deferred", "nobag", "skip",
                     "panel_budget_exhausted"}

def _fault_limit_hit(fault, room):
    """同一故障自动处理已5次: 停手, 只告警一次(实际恢复后才可再报)。"""
    if _fault_counts.get(fault, 0) < 5:
        return False
    if fault not in _fault_alerted:
        _fault_alerted.add(fault)
        alog(room, "探活", f"同一故障{fault}自动处理已5次, 停手告警不连环强停",
             event="fault_limit", fault=fault)
        _alert("FAULT_LIMIT", room=room, fault=fault)
    return True

def _fault_handled(fault):
    _fault_counts[fault] = _fault_counts.get(fault, 0) + 1
    return _fault_counts[fault]

def _fault_recovered(faults):
    for fault in faults or ():
        _fault_counts.pop(fault, None)
        _fault_alerted.discard(fault)

def _fault_diagnose(room, fault):
    """第2次先诊断(可达): 只读一帧分锁屏/弹窗/空读屏/列表/其他, 不重启。"""
    d = ocr_safe()
    if d is None or not d.get("lines"):
        kind = "empty_ocr"
    elif is_lock_screen(d):
        kind = "lock_screen"
    elif popup_kind(" ".join(texts(d))) == "应用无响应":
        kind = "unresponsive_popup"
    elif is_live_list(d):
        kind = "live_list"
    else:
        kind = "other_page"
    alog(room, "探活检查", f"{fault}第2次诊断: {kind}, 先分清再决定不直接重启",
         event=f"fault_diagnose_{fault}", diagnosis=kind)
    return kind

def _restart_deferred(room, expected, now):
    if guarding_future():
        alog(room, "探活", "正在守房, 不强停抖音")
        return True
    if expected is not None and expected.get("draw", 0) - now < 60:
        alog(room, "探活", "本轮剩余不足60秒, 不强停拖过开奖")
        return True
    if expected is None and any(q.get("draw", 0) - now < CFG.get("return_lead_s", 180) + 60
                                for q in queue):
        alog(room, "探活", "队列有近轮先返房, 强停延后")
        return True
    return False

def note_room_read_result(room, result, expected=None):
    """连续3次进不去/读不到才自动处理; 第2次诊断; 读屏空/锁屏不重启;
    守房/近轮延后且不清计数; 同故障5次停并只告警一次; 意图告警与
    执行日志共用incident_id, 同一次重启只计一次。"""
    if result in ("wrong_page", "lock_screen", "skip_claimed", "patrol_deadline", "gap_pause"):
        return False  # 中性: 不误恢复、不计数、不清零
    if result == "ui_unresolved_list":
        ui_unresolved_streak[0] = 0  # 列表读得清, 不算读不到
        _entry_fail_streak[0] += 1
        alog(room, "探活", f"连续进房失败{_entry_fail_streak[0]}/3次(点4次仍在列表)")
        if _entry_fail_streak[0] == 2:
            _fault_diagnose(room, "entry_fail")
            return False
        if _entry_fail_streak[0] < 3:
            return False
        _now = time.time()
        if _restart_deferred(room, expected, _now):
            return False  # 延后保留计数, 近轮过后仍可处理
        if _fault_limit_hit("entry_fail", room):
            _entry_fail_streak[0] = 0
            return False
        if _now - _last_probe_restart[0] < 600:
            alog(room, "探活", "10分钟内已探活重开过, 不连环强停")
            return False
        d = ocr_safe()
        if d is None or not d.get("lines"):
            alog(room, "探活检查", "连续进房失败但读屏空, 分开记不重启",
                 event="fault_empty_ocr", fault="entry_fail")
            return False
        if is_lock_screen(d):
            alog(room, "探活检查", "锁屏停点等解锁, 不强停不计故障处理",
                 event="fault_lock_screen")
            _entry_fail_streak[0] = 0
            return False
        incident = uuid.uuid4().hex
        _fault_handled("entry_fail")
        _entry_fail_streak[0] = 0
        _last_probe_restart[0] = _now
        if popup_kind(" ".join(texts(d))) == "应用无响应":
            alog(room, "探活", "认出抖音无响应弹窗, 点关闭应用重开",
                 event="entry_unresponsive_popup", incident_id=incident)
            _alert("UNRESPONSIVE_POPUP_RESTART", room=room, incident_id=incident)
            close_popup(room, d, allow_back=True)
        else:
            alog(room, "探活", "连续3间进不去且没认出弹窗, 关闭抖音进程再开(不清缓存不注销)",
                 event="entry_fail_restart", incident_id=incident)
            _alert("ENTRY_FAIL_3_RESTART", room=room, incident_id=incident)
            recover_app(room, incident_id=incident)
        navigate_to_list()
        return True
    if result in _READ_OK_RESULTS:
        ui_unresolved_streak[0] = 0
        if result != "room_blocked":
            _entry_fail_streak[0] = 0
        _fault_recovered(_FAULT_RECOVERY[result])
        if result in _PROGRESS_RESULTS:
            _last_business_progress[0] = time.time()
        return False
    if result != "ui_unresolved":
        return False
    ui_unresolved_streak[0] += 1
    alog(room, "读不到计数", f"连续读不到{ui_unresolved_streak[0]}/3次")
    if ui_unresolved_streak[0] == 2:
        _fault_diagnose(room, "ui_unresolved")
        return False
    if ui_unresolved_streak[0] < 3:
        return False
    _now = time.time()
    if _restart_deferred(room, expected, _now):
        return False
    if _fault_limit_hit("ui_unresolved", room):
        ui_unresolved_streak[0] = 0
        return False
    d = ocr_safe()
    if d is None or not d.get("lines"):
        alog(room, "通道断恢复", "连续3次读不到且复读仍空, 读屏/通道问题不重启抖音",
             event="fault_empty_ocr", fault="ui_unresolved")
        return False
    if is_lock_screen(d):
        alog(room, "通道断恢复", "锁屏停点等解锁, 不强停不计故障处理",
             event="fault_lock_screen")
        ui_unresolved_streak[0] = 0
        return False
    if is_live_list(d):
        alog(room, "通道断恢复", "复读已回直播列表, 页面已恢复不重启",
             event="fault_recovered_list")
        ui_unresolved_streak[0] = 0
        return False
    incident = uuid.uuid4().hex
    _fault_handled("ui_unresolved")
    ui_unresolved_streak[0] = 0
    _last_probe_restart[0] = _now
    alog(room, "通道断恢复", "连续3次读不到, 关闭抖音进程再开(不清缓存不注销)",
         event="ui_unresolved_restart", incident_id=incident)
    _alert("UI_UNRESOLVED_3_RESTART", room=room, incident_id=incident)
    recover_app(room, incident_id=incident)
    navigate_to_list()
    return True

def check_room(room, ax, ay, claimed=False, expected=None):
    # 全部调用方都从关注->直播中列表点入(巡房/翻屏找人/返房find_in_list),
    # 刷视频不走这里。标记来源供host_state: 名字看不清不拦(用户2026-12-21)。
    _prev_entry = _ENTRY_FROM_FOLLOWED_LIST[0]
    _ENTRY_FROM_FOLLOWED_LIST[0] = True
    try:
        result = _check_room_entry(room, ax, ay, claimed, expected)
    finally:
        _ENTRY_FROM_FOLLOWED_LIST[0] = _prev_entry
    note_room_read_result(room, result, expected=expected)
    return result

def _check_room_entry(room, ax, ay, claimed=False, expected=None):
    if expected is not None:
        # 已选返房轮不设巡房预算, 不被普通巡房截止取消
        try:
            return _check_room(room, ax, ay, claimed, expected)
        except RoomLost as exc:
            alog(room, "身份保护", str(exc))
            return "room_blocked"
    previous = _PATROL_CUTOFF[0]
    _PATROL_CUTOFF[0] = _patrol_cutoff(queue, time.time(), room)
    try:
        return _check_room(room, ax, ay, claimed, expected)
    except PatrolYield:
        _pj = load_possibly_joined()
        if _pj and canon_room(_pj.get("room")) == canon_room(room):
            # 已可能参加绝不因预算到期退房: 交主循环recover守房
            _PATROL_CUTOFF[0] = None
            alog(room, "返房截止", "巡房预算到期但已可能参加, 不退房, 交守房恢复")
            return "joined_unknown"
        _PATROL_NEEDS_LIST[0] = True
        alog(room, "返房截止", "普通巡房预算耗尽，停止旧房动作；下次点击头像前先确认列表")
        return "patrol_deadline"
    except RoomLost as exc:
        alog(room, "身份保护", str(exc))
        return "room_blocked"
    finally:
        if _PATROL_CUTOFF[0] is not None:
            _PATROL_CUTOFF[0] = previous


def _entry_frame_state(room, d):
    """进房点按后这一帧算什么: entered=已进目标房(或已在房内待身份复读,
    停点交wait_icon身份保护), list=仍在直播列表可再点, wrong=抽屉/主页/
    锁屏/登录/别人直播间(停点不乱点), unknown=没读清/加载中(停点复读)。"""
    if not d or not d.get("lines"):
        return "unknown"
    if is_live_list(d):
        return "list"
    if is_drawer(d) or is_lock_screen(d) or is_login_page(d):
        return "wrong"
    if page_stable(d):
        return "wrong" if host_state(room, d) == "other" else "entered"
    tx = " ".join(texts(d))
    if any(k in tx for k in ("编辑主页", "编辑资料", "我的关注", "通知消息", "超级福袋助手")):
        return "wrong"
    return "unknown"

def try_enter_room(room, ax, ay):
    """用户2026-12-21 17:41定: 列表点直播间没进去不傻等12秒。
    0/3/6/9秒共点4次(卡片中心与房名落点交替, 每次用新一帧列表
    重新定位房名防列表重排点错房), 12秒仍在列表就走; 哪次进去了
    立刻停点; 进错页面/没读清不继续乱点。返回 (state, d):
    state=entered/list/wrong/unknown。"""
    t0 = time.time(); deadline = t0 + 12; d = None; state = "unknown"
    # 2026-12-26晚间实测: 华为点按本身1.3-4.3秒、OCR3-4秒,
    # 12秒截止把已进房的迟到帧丢弃(bridge OCR被客户端中止)。
    # 仍在列表12秒走不变; 点后读屏/unknown加载帧复读放宽到25秒,
    # 只复读不盲点, 认出entered/list/wrong立刻停。
    read_deadline = t0 + 25
    cx = 180 if ax < 360 else 540; cy = max(300, ay - 150)
    name_hit = None; taps = 0
    for i, offset in enumerate((0, 3, 6, 9)):
        wait = t0 + offset - time.time()
        if wait > 0:
            _patrol_sleep(min(wait, max(0, deadline - time.time())), deadline=deadline)
        if time.time() >= deadline:
            break
        if i == 0 or name_hit is None:
            x, y = cx, cy
        elif i % 2 == 1:
            x, y = name_hit["x"], name_hit["y"]  # 房名落点
        else:
            x, y = cx, max(300, name_hit["y"] - 150)  # 新位置的卡片中心
        tap(x, y, deadline=deadline); taps += 1
        alog(room, "进房", f"点直播间第{taps}次({x},{y}) t+{time.time()-t0:.1f}秒",
             t0, tap={"x": x, "y": y})
        # 点后等2秒页面落稳再截图(0.8秒截到的是转场旧帧, 2026-12-26
        # 晚间列表旧帧与点前一模一样); 读屏截止25秒不丢迟到进房帧。
        settle = min(2.0, max(0, read_deadline - time.time()))
        if settle > 0:
            _patrol_sleep(settle, deadline=read_deadline)
        if time.time() >= read_deadline:
            return state, d
        d = ocr_safe(deadline=read_deadline)
        state = _entry_frame_state(room, d)
        if state == "entered":
            alog(room, "进房", f"第{i+1}次点按已进房, 停点等图标", t0)
            return state, d
        if state == "wrong":
            alog(room, "进房", f"第{i+1}次点按后不在列表也不在目标房, 停点不乱点", t0)
            return state, d
        if state == "list":
            hits = [l for l in d.get("lines", [])
                    if room_key(l["text"]) == room_key(room) and l["y"] >= geo("room_min_y")]
            name_hit = hits[0] if hits else None
            if name_hit is None and i < 3:
                alog(room, "进房", "仍在列表但房名已不在本屏, 不点旧坐标, 提前离开", t0)
                return "list", d
        # unknown=进房加载帧(2026-12-26晚间真坏: 点后0.8秒读屏+OCR
        # 约2.7秒, 读到2-6行加载帧; 原逻辑复读一次过3秒格就放弃,
        # 房间已加载好又被退回列表, 晚间56次unknown只参加1轮)。
        # unknown只复读不盲点, 一直复读到12秒截止或认出entered/
        # list/wrong; 不按3秒格放弃。仍在列表才走下一格点按。
        while state == "unknown":
            if time.time() >= read_deadline:
                alog(room, "进房", "点按后25秒仍没读清, 不盲点, 离开回列表", t0)
                return "unknown", d
            d = ocr_safe(deadline=read_deadline)
            state = _entry_frame_state(room, d)
        if state == "entered":
            return state, d
        if state == "wrong":
            return state, d
        if state == "list":
            hits = [l for l in d.get("lines", [])
                    if room_key(l["text"]) == room_key(room) and l["y"] >= geo("room_min_y")]
            name_hit = hits[0] if hits else None
            if name_hit is None and i < 3:
                return "list", d
    if state == "list":
        alog(room, "进房", f"点{taps}次12秒内仍在直播列表未进房, 离开去看别的", t0)
    return state, d

def _check_room(room, ax, ay, claimed=False, expected=None):
    if expected is None and not claimed:
        _peer = refresh_patrol_peer()
        _blocked, _nxt, _to = patrol_deadline(
            queue, time.time(), CFG.get("return_lead_s", 180), room, peer=_peer)
        if _blocked:
            alog(room, "查房", f"队列{_nxt.get('room')}距返房时刻{_to:.0f}秒(<=90), 不再新开巡房, 回主循环返房")
            return "patrol_deadline"
    if in_gap_window() and not (expected and expected.get("_recover_guard")):
        alog(room, "中间时段", "15:00-20:00不巡房不参加新轮, 跳过进房")
        return "gap_pause"
    # 所有进房入口先扫描认领(P0-4); return_to已参加认领时claimed=True不重复拦
    if COORD is not None and not claimed and hasattr(COORD, "try_scan_claim"):
        _within = 300
        _ok, _cd = COORD.try_scan_claim(COORD_ID, room_key, room, _within, bypass_peer_guard=is_double_room(room) or any(q.get("shared_from") == "user" and room_key(q.get("room","")) == room_key(room) for q in queue))
        alog(room, "协同", f"claim_attempt scan result={_ok} reason={_cd.get('reason')} owner={_cd.get('owner')} peer_age={_cd.get('peer_age')} within_used={_cd.get('within_used')}")
        if not _ok:
            return "skip_claimed"
    COORD_RECENT[room] = time.time(); coord_publish("查房认领", force=True)
    if expected is None:
        globals()["LAST_PANEL_SLOT"] = None; COUPON_SLOTS.clear()
    # 42: 同轮返房(expected开奖相同)沿用剩余预算, 不每次进房重置6次
    _panel_budget_begin(room, expected.get("draw") if expected else None)
    write_status(room, "进房查福袋", "见记录")
    # 进房点法(用户2026-12-21 17:41定): 0/3/6/9秒共点4次, 12秒仍在
    # 列表就走, 进去了立刻停点。主落点卡片中心(ax=65/405为列标记,
    # 中心180/540, 房名y-150为卡片中部), 与房名落点交替。
    t0 = time.time()
    _estate, d = try_enter_room(room, ax, ay)
    if _estate == "entered":
        hit, d, wm = wait_icon(room, icon_wait_for(room), selected_return=expected is not None)
    elif _estate == "list":
        hit, wm = None, {"reason": "list_page", "complete": False, "ui_unresolved": True}
    else:
        diag_shot(room, "entry-wrong-page")
        if _estate == "wrong" and is_lock_screen(d):
            alog(room, "进房", "进房点按后锁屏, 停点等解锁不乱点不计故障", t0)
            return "lock_screen"
        if _estate == "wrong":
            # 43: 错页与读不到分开, 不写ui_unresolved误触发恢复计数
            alog(room, "进房", "进房点按后错页, 不计无图标不计读不到, 回列表", t0)
            navigate_to_list()
            return "wrong_page"
        alog(room, "进房", f"进房点按后页面状态={_estate}, 不计无图标, 回列表", t0)
        navigate_to_list()
        return "ui_unresolved"
    if not hit and wm.get("reason") == "list_page":
        diag_shot(room, "entry-list")
        # 列表没有主播名片，无需退房。仅巡房退避，返房交 return_to 按剩余时间重试。
        if expected is None:
            wait_s, _ = record_no_icon(room, complete=False, reason="list_page")
            alog(room, "跳过", f"等图标原因=list_page, 不计无图标次数, 巡房{wait_s}秒后复查")
        else:
            alog(room, "返房", "等图标原因=list_page, 不计无图标次数, 按返房余量决定重试")
        # 列表页面能读清、只是房名对不上/没进房, 不是读不到:
        # 单独结果清零连续计数, 返房重试逻辑与ui_unresolved相同。
        return "ui_unresolved_list"
    if not hit and wm.get("reason") == "lock_screen":
        return "lock_screen"  # 锁屏不退房点按、不计故障
    if not hit and not same_host(room, d):
        return "room_blocked"
    if not hit and wm.get("reason") == "patrol_deadline":
        exit_room(room); return "patrol_deadline"  # 不计无图标不冷却, 立刻返队列轮
    if not hit and wm.get("complete", True) and not any(q.get("draw",0)-time.time() < CFG.get("return_lead_s",180)+60 for q in queue):
        # 43: 完整等30秒无图标只退房重进一次; 退出后用新列表帧重新定位
        # 同一主播, 绝不传旧坐标; 错页/锁屏/仍在列表分开返回。
        alog(room, "等图标", "完整观察无图标, 退房重进一次再等", event="no_icon_reenter_once")
        d_list = exit_room(room)
        if is_lock_screen(d_list):
            alog(room, "等图标", "退房后锁屏, 停点等解锁不重进", event="no_icon_reenter_lock")
            return "lock_screen"
        if not d_list or not is_live_list(d_list):
            alog(room, "等图标", "退房后不在直播列表(错页/读不清), 不用旧坐标重进",
                 event="no_icon_reenter_wrong_page")
            return "wrong_page" if d_list and d_list.get("lines") else "ui_unresolved"
        coords2 = _relocate_in_list(room, d_list)
        if not coords2:
            wait_s, streak = record_no_icon(room, complete=True)
            alog(room, "等图标", f"退房后新列表未找到同一主播, 不点旧坐标, 完整观察无图标冷却{wait_s//60}分钟",
                 event="no_icon_reenter_not_found")
            return "nobag"
        _estate2, d = try_enter_room(room, coords2[0], coords2[1])
        if _estate2 == "entered":
            hit, d, wm = wait_icon(room, icon_wait_for(room), selected_return=expected is not None)
            if not hit and wm.get("reason") == "patrol_deadline":
                exit_room(room); return "patrol_deadline"
        elif _estate2 == "list":
            return "ui_unresolved_list"
        elif _estate2 == "wrong":
            if is_lock_screen(d):
                return "lock_screen"
            navigate_to_list()
            return "wrong_page"
        else:
            return "ui_unresolved"
    if not hit and wm.get("reason") == "lock_screen":
        return "lock_screen"
    if not hit:
        wait_s, streak = record_no_icon(room, complete=wm.get("complete", True), reason=wm.get("reason"))
        if not wm.get("complete", True):
            alog(room, "跳过", f"等图标原因={wm.get('reason','unknown')}, 不计无图标次数, 2分钟后复查")
            exit_room(room); return "ui_unresolved"
        kind = "琦儿每小时最多查1次" if wait_s >= 3600 else "无图标冷却"
        alog(room, "跳过", f"完整观察无福袋图标(连续{streak}次), {kind}, {wait_s//60}分钟后再查")
        exit_room(room); return "nobag"
    record_icon_found(room)
    d = open_panel(room, hit, tap_limit=4)  # 42首次最多4, 给核验预留2, 合算<=6
    if d is None and _panel_tap_budget[0] <= 0:
        alog(room, "点图标", "有图标但同轮点图标次数已用完(6次), 单列次数耗尽不混无图标, 不计打开失败不重启",
             event="panel_budget_exhausted")
        exit_room(room); return "panel_budget_exhausted"
    if d is None:
        diag_shot(room, "panel-fail")
        panelfail_streak[0] += 1
        alog(room, "点图标", f"福袋页面连续打开失败{panelfail_streak[0]}次")
        if panelfail_streak[0] >= 2:
            # 房内点按连续失效强停一次; 10分钟内不重复强停(2026-12-21:
            # 强停重开落推荐页回不了列表, 连环强停比开不了袋损失更大)
            panelfail_streak[0] = 0
            if _fault_limit_hit("panelfail", room):
                exit_room(room); return "panelfail"
            if time.time() - _panel_last_force[0] >= 600:
                _panel_last_force[0] = time.time()
                incident = uuid.uuid4().hex
                _fault_handled("panelfail")
                _alert("PANELFAIL_RESTART", room=room, incident_id=incident)
                recover_app(room, incident_id=incident); navigate_to_list(); return "panelfail"
            alog(room, "点图标", "福袋页面连续打开失败且10分钟内已强停过, 不再强停, 退房巡房")
        exit_room(room); return "panelfail"
    panelfail_streak[0] = 0
    r = handle_panel(room, d, expected=expected)
    if r == "room_blocked": return r
    coord_publish("守房变化" if r == "joined" else "查房结束", force=True)
    if r == "joined":
        # 开奖后退房前读下一轮真实倒计时记队列(2026-12-17孙铱下一轮没记录教训):
        # 不推算, 读到才记; 队列有240秒内轮次则不耽误返房。最多连读2轮。
        for _next in range(2):
            if any(q["draw"] - time.time() < 240 for q in queue):
                break
            visited_at.pop(room_key(room), None)
            _patrol_sleep(3)
            _panel_budget_begin(room, force_new=True)  # 42: 同房下一轮是新轮, 独立6次
            globals()["LAST_PANEL_SLOT"] = None; COUPON_SLOTS.clear()
            hit2, _d2, _wm2 = wait_icon(room, icon_wait_for(room))
            if not hit2:
                if not same_host(room, _d2): return "room_blocked"
                alog(room, "查房发现", f"开奖后等{icon_wait_for(room)}秒未见下一轮图标, 不推算, 退房巡房")
                break
            d2 = open_panel(room, hit2, tap_limit=4)  # 新轮首次仍预留核验
            if d2 is None:
                break
            r2 = handle_panel(room, d2)
            if r2 == "room_blocked": return r2
            alog(room, "查房发现", f"开奖后下一轮读取结果{r2}")
            if r2 != "joined":
                break
        exit_room(room); return "joined"
    key(4); _patrol_sleep(1); exit_room(room); return r

def scroll_to_top(deadline=None):
    """回关注直播列表顶部: 一直下滑到读到「直播中」分区标题或名单不变。
    2026-12-16小米实测: 关注主播在顶部「直播中」区, 下面是推荐服装店;
    旧逻辑只下滑2次回不到顶, 返房往下翻进服装店连丢3轮。"""
    last_sig = None; same = 0
    for i in range(10):
        if deadline is not None and time.time() > deadline: break
        rooms, d = list_rooms()
        if any("直播中" in l["text"] and l["y"] < 450 and l["x"] < 220 for l in d.get("lines", [])):  # OCR实测读成山直播中
            return rooms, d
        sig = tuple(r[0] for r in rooms)
        if sig == last_sig:
            same += 1
            if same >= 2: return rooms, d
        else:
            same = 0; last_sig = sig
        swipe(360, 500, 360, 1300); _patrol_sleep(2)
    return list_rooms()

def find_in_list(room, deadline=None):
    previous = _PATROL_CUTOFF[0]
    if deadline is not None:
        _PATROL_CUTOFF[0] = deadline if previous is None else min(previous, deadline)
    try:
        return _find_in_list_inner(room, deadline)
    except PatrolYield:
        return None
    finally:
        _PATROL_CUTOFF[0] = previous

def _find_in_list_inner(room, deadline=None):
    # 关注主播在列表顶部「直播中」区(2026-12-16小米实测), 下面是推荐服装店:
    # 先回顶部, 只在顶部2屏找, 没找到回顶部下拉刷新再找一遍, 不往下翻进推荐区。
    def past(): return deadline is not None and time.time() > deadline
    def match(rooms):
        for name, ax, ay in rooms:
            # 列表实际候选严格匹配(Codex三轮): 国岳同款店在国岳前行也不点仿冒行
            if COORD is not None and hasattr(COORD, "same_room_strict"):
                if COORD.same_room_strict(name, room) and is_followed(name): return ax, ay
            elif room_key(name) == room_key(room): return ax, ay
        return None
    for round_ in range(2):
        if past(): return None
        rooms, d = scroll_to_top(deadline)
        hit = match(rooms)
        if hit: return hit
        if past(): return None
        swipe(360, 1200, 360, 500); _patrol_sleep(3)
        if past(): return None
        rooms, d = list_rooms()
        hit = match(rooms)
        if hit: return hit
        if round_ == 0 and not past():
            # 回顶部下拉刷新, 列表重排后目标房可能回到顶部
            rooms, d = scroll_to_top(deadline)
            swipe(360, 500, 360, 1300); _patrol_sleep(4)
    return None

def scan_for_trio():
    """往下翻最多4屏找陈泽/陈伯/旭旭宝宝, 找到没刚查过的立刻进房;
    没找到回顶部。只在trio_scan_due时调用, 守房中主循环走不到这里。"""
    t0 = time.time()
    swipe(360, 500, 360, 1300); time.sleep(2)
    swipe(360, 500, 360, 1300); time.sleep(2)
    seen = []
    for i in range(4):
        _stop, _nxt = patrol_must_stop()
        if _stop:
            alog("列表页", "查房", f"翻屏找三人中队列{_nxt.get('room')}已到返房时刻, 立刻收尾返房")
            navigate_to_list(); return None
        rooms, d = list_rooms()
        seen += [r[0] for r in rooms]
        for name, ax, ay in rooms:
            if canon_room(name) in REDPACKET and is_followed(name) and ay <= 1380 and time.time() - visited_at.get(room_key(name), 0) >= 120 \
                    and room_next_scan(name) <= time.time():
                alog(name, "查房发现", f"翻屏第{i+1}屏找到陈泽/陈伯/旭旭宝宝, 立刻进房(左会员红包右福袋优先点右)")
                visited_at[room_key(name)] = time.time()
                r = check_room(name, ax, ay)
                alog(name, "查房结果", r)
                if r == "room_blocked": return None
                if r == "joined":
                    return name
                # 没守房就继续翻找其余三人, 不首命中就结束整轮扫描
        swipe(360, 1200, 360, 500); time.sleep(3)
    _seen_trio = sorted({canon_room(n) for n in seen if canon_room(n) in REDPACKET})
    alog("列表页", "查房", f"翻屏4屏见到三人{_seen_trio or '无'}原始名{[n for n in seen if canon_room(n) in REDPACKET]}(共读到{len(seen)}个房名), 回顶部继续查房, 15分钟后再翻", t0)
    navigate_to_list()
    return None

@_round_scope
def return_to(q):
    room = q["room"]
    if in_gap_window() and not q.get("_recover_guard"):
        alog(room, "中间时段", "15:00-20:00不返房参加新轮, 队列轮次作废")
        return
    if not is_followed(room):
        alog(room, "协同", "队列房本账号未关注, 不返房参加(只抽已关注名单, 2026-12-17用户)")
        stats["missed"].append(room); return
    if q.get("followed_known") is False:
        alog(room, "协同", "共享轮本账号未关注该主播, 列表找不到不返房找, 交已关注的对方守(2026-12-17孙铱/宜婴实测)")
        return
    if q["draw"] - time.time() > CFG["return_lead_s"]:
        return "retain"  # 未到返房时间不认领不空等, 主循环巡房(Codex二轮: 原先认领后retain, 重选时自拦丢轮)
    if q.get("shared_from") != "user" and not q.get("_recover_guard") and not _is_trio_room(room):
        _skip_to = 0
        if period_skip_active(room):
            _skip_to = max(room_state.get(room_key(room), {}).get("period_skip_until") or 0,
                           prize_skip_until.get(room_key(room), 0))
        elif COORD is not None and hasattr(COORD, "peer_prize_skip_until"):
            try: coord_sync()
            except Exception: pass
            _skip_to = COORD.peer_prize_skip_until(room_key, room, COORD_PEER[0], time.time())
        if _skip_to > time.time():
            alog(room, "跳过", f"本时段奖品已变不抽的产品, 跳过巡房/返房到{iso(_skip_to)}, 队列轮次作废")
            return
    if COORD is not None and hasattr(COORD, "try_join_claim"):
        _ok, _cd = COORD.try_join_claim(COORD_ID, room_key, room, q["draw"],
                                        prefer_peer=bool(CFG.get("prefer_peer")), account=COORD_ID,
                                        allow_double=(canon_room(room) in DOUBLE_ROOMS and 0 < q["draw"] - time.time() <= 100) or q.get("shared_from") == "user",
                                        user_round=q.get("shared_from") == "user")
        _ok = _capture(_ok, _cd)
        _ROUND.get()["double"] = (canon_room(room) in DOUBLE_ROOMS and q["draw"] - time.time() <= 100) or q.get("shared_from") == "user"
        alog(room, "协同", f"claim_attempt return_to result={_ok} reason={_cd.get('reason')} owner={_cd.get('owner')} peer_age={_cd.get('peer_age')}")
        if not _ok:
            return "skip_claimed"
        coord_publish("返房认领", force=True)
    _ROUND.get()["user_round"] = q.get("shared_from") == "user"
    write_status(room, "返房参加", "队列到时")
    alog(room, "返房", f"开始找房，剩余{int(q['draw'] - time.time())}秒")
    if _PATROL_NEEDS_LIST[0]:
        if not _return_list_proven(q["draw"] - 40):
            alog(room, "返房", "巡房中断后未能在预算内证实回列表，保留队列条目重试")
            return "retain"
        _PATROL_NEEDS_LIST[0] = False
    # 找房总时限: 开奖前40秒还没找到就放弃本轮, 主循环立刻取队列下一轮,
    # 不许一轮找房拖死后面撞时间的轮次(2026-12-14 12:29两轮一起过期)
    coords = find_in_list(room, deadline=q["draw"] - 40)
    if not coords:
        # find_in_list只翻4屏约37秒就返回, 远未到deadline(开奖前40秒); 列表会重排/刷新,
        # 2026-12-15 19:17澳版阴购剩余252秒被记错过, 10秒后房间就出现在列表里。
        # 剩余>140秒且没重试过就保留队列再找一次(queue_return_done封顶重试1次, 防拖死撞时间轮次)。
        remaining = q["draw"] - time.time()
        if remaining > 140 and q.get("_return_retries", 0) < 1:
            alog(room, "返房", f"列表4屏未找到房间但剩余{int(remaining)}秒, 保留队列再找一次")
            return "retain"
        alog(room, "返房", "列表未找到房间或找房超时，记错过继续队列"); stats["missed"].append(room)
        return
    if q["draw"] - time.time() < 35:
        alog(room, "返房", f"剩余{int(q['draw']-time.time())}秒太紧，仍尝试进房")
    for attempt in range(2):
        r = check_room(room, coords[0], coords[1], claimed=True, expected=q)
        remaining = q["draw"] - time.time()
        if r == "low_gate_deferred":
            q["_claim_retry_at"] = time.time() + 15
            return "defer_prize"
        if r == "room_blocked":
            alog(room, "返房", "身份不明，停止旧房操作，按返房余量决定重试或记错过")
            if remaining > 120 and not q.get("_return_retries"): return "retain"
            alog(room, "返房", "身份不明不再重试，参加情况待查")
            return
        if r not in ("nobag", "ui_unresolved", "ui_unresolved_list", "retry_queue", "wrong_page", "lock_screen"):
            # 读到别的批次被跳过/面板失败但队列目标轮还远: 保留条目重返一次, 不许吃掉
            if r in ("skip", "fail", "panelfail") and remaining > 120:
                alog(room, "返房", f"本趟结果{r}但队列目标轮还剩{int(remaining)}秒, 保留队列重返一次")
                return "retain"
            return
        if r == "lock_screen":
            break  # 锁屏保留队列等解锁, 不在本趟连点
        # 页面稳定没图标不盲目重进; 页面异常/等更早批次后没读到面板/剩余很足才重进一次
        if attempt == 0 and (r in ("ui_unresolved", "ui_unresolved_list", "retry_queue", "wrong_page") and remaining > 60 or remaining > CFG["join_at_s"] + 60):
            alog(room, "返房", f"{'页面异常' if r.startswith('ui_unresolved') else '等更早批次后重读' if r=='retry_queue' else '剩余时间很足'}，退房重进一次（剩余{int(remaining)}秒）")
            c2 = find_in_list(room, deadline=q["draw"] - 40)
            if c2: coords = c2
            continue
        break
    if q["draw"] - time.time() > 120:
        alog(room, "返房", "本趟未参加但队列目标轮还远, 保留队列重返一次")
        return "retain"
    alog(room, "返房", "图标未出现且不满足重进条件，记错过去下一间"); stats["missed"].append(room)

PAY_KEYS = ["立即支付", "放弃支付", "继续支付", "实付", "收银台", "确认付款", "立即抢购"]
DESKTOP_KEYS = ("小艺建议", "VMALL", "华为商城", "华为视频", "应用市场", "畅连")
def is_douyin_page(d):
    """纯函数可单测: 抖音页面特征(底部首页+朋友/消息导航)且不是华为桌面/登录页。
    2026-12-16 08:53实测: 逾期补刷停在华为桌面(小艺建议/华为视频/VMALL),
    旧判定只排除直播列表/登录/支付, 桌面被误记刷成并更新browse_state。"""
    if not d: return False
    tx = " ".join(texts(d))
    if any(k in tx for k in DESKTOP_KEYS): return False
    if is_login_page(d): return False
    if "首页" in tx and ("朋友" in tx or "消息" in tx): return True
    # 2026-12-17小米实测: 推荐页顶部 热点/直播/团购/关注/商城/推荐 齐全,
    # 但底部首页/朋友未被识图读到, 只认底部会连续误判未刷成(12:15后逾期3小时)。
    # 顶部页签组合桌面页没有, 可作抖音页特征; 仍要求推荐+商城+关注/团购齐全。
    return ("推荐" in tx or "热点" in tx) and "商城" in tx and ("关注" in tx or "团购" in tx)

def is_douyin_recommend_page(d):
    """抖音主页推荐页: 抖音页面特征+推荐字样, 且不在直播列表。"""
    if not is_douyin_page(d): return False
    tx = " ".join(texts(d))
    # 2026-12-17 15:32小米实测: 顶部 热点/直播/团购/关注/商城 齐全但"推荐"二字漏读
    # 15:37实测: 个人主页(编辑主页)也含关注等字样被误判推荐页, 必须排除
    if "编辑主页" in tx: return False
    if is_drawer(d): return False
    return ("推荐" in tx or "热点" in tx) and "正在直播" not in tx

def browse_one():
    """抽满1小时刷1个主页推荐短视频(2026-12-13 18:15用户定): 只看不点赞不评论, 偶尔看评论区; 守房中不调用, 开奖后由主循环执行"""
    t0 = time.time(); watched = False
    try:
        ensure_douyin_foreground("主页推荐")  # 停桌面/别的应用先拉起抖音, 不在桌面按返回空转(E批前台=None漏因)
        for attempt in range(6):  # 2026-12-15实测: 直播间->列表->关注->我 需3次返回才见首页, 3次不够
            d = ocr(); tx = texts(d); alltxt = " ".join(tx)
            if popup_kind(alltxt):
                d = close_popup("主页推荐", d, allow_back=True) or d
                tx = texts(d); alltxt = " ".join(tx)
            if any(k in alltxt for k in PAY_KEYS):
                key(4); time.sleep(1); continue
            if is_drawer(d):
                key(4); time.sleep(1); continue
            if is_douyin_recommend_page(d):
                break
            hit = [l for l in d["lines"] if l["text"].strip() == "推荐" and l["y"] < 250]
            if hit and "编辑主页" not in alltxt:
                tap(hit[0]["x"], hit[0]["y"]); time.sleep(2); break
            hit = [l for l in d["lines"] if l["text"].strip() == "首页" and l["y"] > 1300]
            if hit:
                tap(hit[0]["x"], hit[0]["y"]); time.sleep(1.5); continue
            key(4); time.sleep(2)
        d = ocr(); alltxt = " ".join(texts(d))
        watched = False
        if any(k in alltxt for k in PAY_KEYS):
            key(4); time.sleep(2)
            alog("主页推荐", "刷视频", "遇支付页已返回，不刷", t0)
        elif "正在直播" in alltxt:
            alog("主页推荐", "刷视频", "未切到推荐页(仍在直播列表)，不假装刷过，回列表继续抽", t0)
        elif is_login_page(d):
            # 2026-12-15 12:12实测: 登录页被误记刷过并更新计时, 逾期被掩盖
            alog("主页推荐", "刷视频", "停在登录页，未刷成，不更新上次刷视频时间", t0)
        elif not is_douyin_recommend_page(d):
            # 2026-12-16 08:53实测: 停在华为桌面被误记刷成; 不在抖音推荐页不记刷成,
            # 逾期状态保留, 主循环10分钟后安全空档补刷
            alog("主页推荐", "刷视频", f"不在抖音主页推荐页(前台={foreground_pkg()})，未刷成，不更新上次刷视频时间；页面:{alltxt[:100]}", t0)
        else:
            dwell = random.uniform(18, 30)
            alog("主页推荐", "刷视频", f"刷1个推荐短视频约{dwell:.0f}秒，只看不点赞不评论；页面:{alltxt[:100]}", t0)
            time.sleep(dwell)
            d2 = ocr_safe()
            if d2 is not None and not is_douyin_page(d2):
                alog("主页推荐", "刷视频", "刷完复核不在抖音页面，未记刷成，不更新上次刷视频时间", t0)
            else:
                watched = True
                save_last_browse_at()  # 2026-12-15 21:56刷完回列表识图502崩溃,计时未落盘;确认在抖音页后立刻落盘
            if watched and random.random() < 0.25:
                d = ocr(); alltxt = " ".join(texts(d))
                if "首页" in alltxt and not any(k in alltxt for k in PAY_KEYS):
                    tap(665, 1040); time.sleep(random.uniform(4, 7))
                    alog("主页推荐", "刷视频", "偶尔看一次评论区，只看不评论")
                    key(4); time.sleep(2)
    except Exception as e:
        # 已刷完(watched=True)后异常不抹掉已刷事实;未刷成保持False
        alog("主页推荐", "刷视频", f"异常 {e}，回列表继续抽", t0)
    try:
        d = navigate_to_list()
    except Exception as e:
        # 2026-12-15 21:57:53实测:手机掉线后回列表ocr 502未捕获,整个runner崩溃退出
        d = None
        alog("主页推荐", "刷视频", f"刷完回列表异常 {e}，主循环继续恢复", t0)
    alog("主页推荐", "刷视频", f"{'刷成' if watched else '未刷成'}回直播列表{'成功' if d is not None else '未确认，主循环继续恢复'}", t0)
    return watched

def browse_gap_three():
    """中间时段华为每半小时刷3个主页推荐短视频, 每个打开评论看一下。
    只看不点赞不评论不关注; 小米不刷(母亲账号)。返回刷成个数。"""
    if not CFG.get("gap_browse"):
        return 0
    t0 = time.time(); watched = 0
    try:
        ensure_douyin_foreground("主页推荐")
        for attempt in range(6):
            d = ocr(); tx = texts(d); alltxt = " ".join(tx)
            if popup_kind(alltxt):
                d = close_popup("主页推荐", d, allow_back=True) or d
                tx = texts(d); alltxt = " ".join(tx)
            if any(k in alltxt for k in PAY_KEYS):
                key(4); time.sleep(1); continue
            if is_drawer(d):
                key(4); time.sleep(1); continue
            hit = [l for l in d["lines"] if l["text"].strip() == "推荐" and l["y"] < 250]
            if hit and "编辑主页" not in alltxt:
                tap(hit[0]["x"], hit[0]["y"]); time.sleep(2); break
            hit = [l for l in d["lines"] if l["text"].strip() == "首页" and l["y"] > 1300]
            if hit:
                tap(hit[0]["x"], hit[0]["y"]); time.sleep(1.5); continue
            key(4); time.sleep(2)
        d = ocr(); alltxt = " ".join(texts(d))
        if any(k in alltxt for k in PAY_KEYS) or is_login_page(d) or not is_douyin_recommend_page(d):
            alog("主页推荐", "刷视频", f"中间时段未到推荐页(前台={foreground_pkg()}), 本组未刷成; 页面:{alltxt[:100]}", t0)
            return 0
        _attempt = 0
        while watched < 3 and _attempt < 6:
            _attempt += 1
            if not in_gap_window():
                alog("主页推荐", "刷视频", f"中间时段已结束, 本组刷了{watched}个停下恢复抽奖", t0)
                break
            d = ocr_safe(); _ft = " ".join(texts(d)) if d is not None else ""
            if any(k in _ft for k in ("立即购买", "立即抢购", "不感兴趣", "上滑继续看视频", "更多团购")):
                alog("主页推荐", "刷视频", "中间时段遇广告/团购卡, 不点评论不购买, 上滑下一个")
                swipe(360, 1200, 360, 500); time.sleep(2); continue
            i = watched + 1
            dwell = random.uniform(12, 18)
            alog("主页推荐", "刷视频", f"中间时段第{i}个推荐短视频约{dwell:.0f}秒, 只看不点赞不评论")
            time.sleep(dwell)
            tap(660, 905); time.sleep(random.uniform(4, 7))  # 评论图标(2026-12-19华为720x1560实测, 旧1040是收藏)
            d2 = ocr_safe()
            _ct = " ".join(texts(d2)) if d2 is not None else ""
            _seen = any(k in _ct for k in ("评论", "说点什么", "全部评论", "条评论", "留下你的精彩评论"))
            alog("主页推荐", "刷视频", f"中间时段第{i}个{'已打开评论看一下' if _seen else '点评论后未确认评论页'}; 页面:{_ct[:80]}")
            # 点评论误入别人主页/别页也要返回推荐页, 不留在陌生页面等20:00
            key(4); time.sleep(2)
            d3 = ocr_safe()
            if d3 is None or not is_douyin_page(d3):
                alog("主页推荐", "刷视频", f"中间时段第{i}个看完评论复核不在抖音页, 本组停", t0)
                break
            if _seen:
                watched += 1
                save_last_browse_at()
            if watched < 3:
                swipe(360, 1200, 360, 500); time.sleep(2)
    except Exception as e:
        alog("主页推荐", "刷视频", f"中间时段刷视频异常 {e}, 已刷{watched}个", t0)
    alog("主页推荐", "刷视频", f"中间时段本组刷成{watched}/3个短视频并看评论, 回待命", t0)
    return watched

def _load_status_snapshot():
    try:
        with open(os.path.join(STATE_DIR, "status-now.json"), encoding="utf-8") as saved:
            return json.load(saved)
    except Exception:
        return None
def _explicit_leave_evidence(st, pj):
    """只有晚于可能参加记录的明确离房证据才转返房(Codex五轮): 启动alog
    ("通道")先覆盖status-now房间, 旧判定把"通道"当不在该房误判断房;
    "通道"/汇总/异常日志均不能证明离房。明确证据=status快照在pj之后
    显示已在列表查房, 或已在别的真实房进房/守房/返房, 或守别的轮。"""
    if not st or not pj:
        return False
    try:
        ts = datetime.datetime.fromisoformat(st.get("ts", "")).timestamp()
    except Exception:
        return False
    if time.time() - ts >= 180:
        return False
    if pj.get("saved_at") and ts <= float(pj["saved_at"]) - 1:  # status ts只到秒, 容1秒截断
        return False
    room = st.get("room") or ""
    if room and room_key(room) == room_key(pj.get("room", "")):
        return False
    guard = st.get("guard") or {}
    if guard.get("room") and room_key(guard["room"]) != room_key(pj.get("room", "")) \
            and guard.get("draw_epoch", 0) > time.time():
        return True
    if room == "列表页" and st.get("doing") in ("查房", "查房发现"):
        return True
    if room in ("通道", "汇总", "查房", "主页推荐", "协同", "队列", "列表页"):
        return False
    return st.get("doing") in ("进房查福袋", "守房等开奖", "返房参加", "进房", "点图标", "参加", "确认")
def recover_possibly_joined(status_snapshot=None):
    """先恢复原轮身份。断房证据只允许一次定位返房，不重走参加/付款。"""
    global GUARD
    pj = load_possibly_joined() or GUARD
    if not pj: return
    room = pj["room"]
    ctx = dict(round_id=pj["round_id"], claim=pj.get("claim"), protected=True)
    token = _ROUND.set(ctx)
    GUARD = dict(pj)
    _ENTRY_FROM_FOLLOWED_LIST[0] = True  # 守房恢复经关注列表返房, 已参加不退
    try:
        if pj.get("state") == "unknown" or not pj.get("draw_epoch"):
            return stay_unknown(room, pj.get("prize", ""))
        if pj["draw_epoch"] <= time.time():
            alog(room, "守房", "重启读回原轮开奖已过，记待查")
            _finish_guard(room, "draw_cleanup")
            return
        draw = (ctx["claim"] or {}).get("claim_draw", pj["draw_epoch"])
        queue[:] = [q for q in queue if not (canon_room(q["room"]) == canon_room(room) and q["draw"] == draw)]
        save_queue()
        if _explicit_leave_evidence(status_snapshot, pj) and is_followed(room):
            try:
                hit = find_in_list(room, deadline=pj["draw_epoch"] - 40)
                if hit and time.time() < pj["draw_epoch"]: tap(*hit)
                else: _guard_alert(room, "guard_return_failed", ctx)
            except Exception:
                _guard_alert(room, "guard_return_failed", ctx)
        return stay(room, pj["draw_epoch"], pj.get("prize", ""), confirmed=pj.get("state") == "joined")
    finally:
        _ENTRY_FROM_FOLLOWED_LIST[0] = False
        _ROUND.reset(token)

def _patrol_candidate(name, ay, now=None):
    """主循环选房与探活共用同一候选判断: 让位抑制/关注/跳过名单/
    本机冷却/对方无图标与奖品冷却/对方最近查过/对方已认领已知轮/
    已知远轮/本机已查间隔/底行。任一挡住都不是能去的房。"""
    now = time.time() if now is None else now
    if any(room_key(name) == k and now < v for (k, _dr), v in list(YIELD_SUPPRESS.items())):
        return False
    if not is_followed(name):
        return False
    if any(x in name for x in skip_set) or "正在" in name:
        return False
    if room_next_scan(name) > now:
        return False
    if COORD is not None and hasattr(COORD, "peer_nobag_until") and \
            COORD.peer_nobag_until(room_key, name, COORD_PEER[0], now) > now:
        return False
    if COORD is not None and hasattr(COORD, "peer_prize_skip_until") and \
            COORD.peer_prize_skip_until(room_key, name, COORD_PEER[0], now) > now:
        return False
    if COORD is not None and hasattr(COORD, "peer_recently_checked") and \
            COORD.peer_recently_checked(room_key, name, COORD_PEER[0], now, within=300):
        return False
    for q in list(queue) + list(COORD_SHADOW):
        if room_key(q.get("room", "")) != room_key(name):
            continue
        if q.get("shared_from") == "user":
            continue
        if is_double_room(name) and 0 < q.get("draw", 0) - now <= 100:
            continue
        if _peer_has_claimed_round(q, now):
            return False
    if known_far_round(name, now):
        return False
    cd = 420 if any(a in name for a in CFG.get("a_rooms", [])) else 600
    if now - visited_at.get(room_key(name), 0) < cd:
        return False
    if ay > 1380:
        return False
    return True

def _probe_candidate_available(rooms, now):
    for name, ax, ay in rooms or []:
        if _patrol_candidate(name, ay, now):
            return name
    return None

def probe_no_progress(rooms, now=None):
    """探活补充5点: 5分钟没进展只触发检查, 不直接重启。
    无候选(全冷却/供给)不重启; 锁屏停点; 读屏失败/连接/卡死分开记;
    只有认出无响应弹窗才点关闭应用。守房/近轮/停令优先。"""
    now = now or time.time()
    if now - _last_business_progress[0] < 300:
        return False
    if guarding_future() or load_possibly_joined():
        return False
    if stop_active():
        return False
    if any(q.get("draw", 0) - now < CFG.get("return_lead_s", 180) + 60 for q in queue):
        return False
    if now - _last_probe_check[0] < 300:
        return False
    _last_probe_check[0] = now
    cand = _probe_candidate_available(rooms, now)
    if not cand:
        alog("列表页", "探活检查", "5分钟无进展但无能去的房(全冷却/供给), 只检查不重启", event="probe_check_no_candidate")
        return False
    d = ocr_safe()
    if stop_active():
        return True  # 读屏期间停令生效, 不再点任何按钮
    # 返回True=结束本次操作, 主循环重新读列表; 探活读过新帧后旧rooms
    # 坐标一律作废, 锁屏/读屏空/新帧不是列表更不能沿用旧列表点房。
    if d is None or not d.get("lines"):
        alog("列表页", "探活检查", f"5分钟无进展有候选{cand}但读屏空, 分开记不重启, 结束本次重读", event="probe_check_ocr_fail")
        _alert("PROBE_OCR_FAIL", room="列表页", candidate=cand)
        return True
    if is_lock_screen(d):
        alog("列表页", "探活检查", "锁屏停点等解锁, 不重启不乱点, 结束本次不用旧列表", event="probe_check_lock_screen")
        return True
    if popup_kind(" ".join(texts(d))) == "应用无响应":
        if _fault_limit_hit("unresponsive_popup", "列表页"):
            return True
        incident = uuid.uuid4().hex
        _fault_handled("unresponsive_popup")
        alog("列表页", "探活", "认出抖音无响应弹窗, 点关闭应用重开",
             event="probe_unresponsive_popup", incident_id=incident)
        _alert("UNRESPONSIVE_POPUP_RESTART", room="列表页", incident_id=incident)
        _last_probe_restart[0] = now
        close_popup("列表页", d, allow_back=True)
        navigate_to_list()
        return True
    if not is_live_list(d):
        alog("列表页", "探活检查", "5分钟无进展且新帧不在直播列表, 结束本次重读不用旧列表",
             event="probe_check_not_list")
        return True
    alog("列表页", "探活检查", f"5分钟无进展有候选{cand}, 页面可读无卡死证据, 只检查不重启, 结束本次按新列表选房", event="probe_check_no_restart")
    return True

def biz_alert_check(now=None):
    """业务自愈(2026-12-18): 让位60秒无接管自动建。"""
    now = now or time.time()
    for ev in list(YIELD_EVENTS):
        if now - ev["ts"] < 60:
            continue
        YIELD_EVENTS.remove(ev)
        tgt = ev.get("target")
        if tgt and tgt.get("draw", 0) > now + 20 and is_followed(tgt.get("room", "")) and \
           not any(room_key(q.get("room", "")) == room_key(tgt["room"]) and abs(q["draw"] - tgt["draw"]) < 90 for q in queue):
            queue.append({"room": tgt["room"], "prize": tgt.get("prize"), "draw": tgt["draw"],
                          "found_at": iso(), "shared_from": "yield_selfheal"})
            queue.sort(key=lambda q: q["draw"]); save_queue()
            alog(tgt["room"], "业务自愈", "让位60秒后无接管任务, 已自动建接管队列")
            _append("alerts", {"ts": iso(), "kind": "yield_no_takeover_selfhealed",
                               "room": tgt["room"], "escalate": False, "src": "runner"})

def main():
    global CFG, GUARD
    if _last_config is None or not TOKEN:
        if _last_config is not None:
            _alert("BRIDGE_TOKEN_UNAVAILABLE")
        return
    _status_snapshot = _load_status_snapshot()  # 首次启动日志前保存原快照供恢复(Codex五轮)
    lock = os.path.join(STATE_DIR, "runner.lock")
    if os.path.exists(lock):
        try:
            pid = int(open(lock).read().strip())
            # 2026-12-16 PID复用: 只查PID存在会被复用进程误挡, 用pid_alive核映像名
            if pid_alive and pid_alive(pid):
                print("another runner running pid", pid); return
        except Exception:
            pass
    with open(lock, "w") as pid_file:
        pid_file.write(str(os.getpid()))
    if stop_active():
        clog("runner_stopped", f"生效停令{[(e['file'], e['kind'], e['mode']) for e in _active_stops()]}, runner不启动live")
        # No display writes before ownership. Watchdog restores under its maintenance lock.
        _cleanup_locks(lock)
        return
    if DEVICE_LOCK is None:
        _alert("DEVICE_LOCK_UNAVAILABLE")
        _cleanup_locks(lock)
        return
    ok, reason = DEVICE_LOCK.acquire(wait_s=180)
    clog("device_lock", f"runner acquire ok={ok} {reason}")
    if not ok:
        # No alog before ownership: write_status would publish empty state.
        if "LOCK_UNREADABLE" in reason:
            _alert("LOCK_UNREADABLE", reason=reason)
        print("设备锁忙碌", reason, flush=True)
        _cleanup_locks(lock)
        return
    # Preserve the on-disk round from the very first status publication.
    GUARD = load_possibly_joined() or DEVICE_LOCK.inherited_guard
    if GUARD and DEVICE_LOCK.heartbeat(guard_state=GUARD, force=True) is False:
        raise LockLost("guard startup")
    if DEVICE_LOCK.inherited_guard:
        if not load_possibly_joined() and not _commit(POSSIBLY_JOINED_PATH, GUARD):
            _alert("GUARD_RECOVERY_FAILED")
            return  # do not discard the only remaining copy in the device lock
    load_queue(); load_room_state()
    elog()
    h = health()
    eff = {k: CFG.get(k) for k in ("mode", "run_minutes", "max_joins", "all_prizes", "join_at_s", "return_lead_s", "icon_wait_s", "skip_rooms", "device", "browse_interval_s", "organize_start", "organize_end", "gap_start", "gap_end")}
    eff["icon_wait"] = {"s": CFG.get("icon_wait_s", 30), "extend": CFG.get("icon_wait_extend_s", 0)}
    eff["qier_max_per_hour"] = 1
    eff["non_target_cooldown_min"] = [15, 30, 45]
    eff["display_draw"] = "720x1600/293/60Hz/anim0"
    eff["display_original_on_stop"] = "1080x2400/440/120Hz/anim1.0"
    clog("runner_start", f"effective_config={eff} health={h} queue={queue_str()}")
    alog("通道", "通道断恢复", f"runner启动 effective_config={eff} health={h} 队列:{queue_str()}")
    if not CFG.get("followed_rooms"):
        _p = os.path.join(STATE_DIR, "followed_empty_alerted_at")
        try: _last = float(open(_p, encoding="utf-8").read().strip())
        except Exception: _last = 0
        if time.time() - _last > 3600:
            try: open(_p, "w", encoding="utf-8").write(str(time.time()))
            except Exception: pass
            _append("alerts", {"ts": iso(), "kind": "followed_rooms_empty", "escalate": True, "src": "runner"})
        alog("通道", "跳过", "followed_rooms为空, 停抽不进任何房, 已告警等配置修复")
        _cleanup_locks(lock); return
    _gok,_greason=(gate_check() if CFG.get("four_conditions") else (True, "本机无两条标准门禁"))
    alog("通道","触发检查",_greason)
    if not _gok:
        alog("通道","停抽",f"两条标准不满足不启动: {_greason}")
        restore_original(f"两条标准不满足: {_greason}")
        _cleanup_locks(lock)
        return
    if organize_gate(pj=load_possibly_joined()) == "organize_wait" or gap_gate(pj=load_possibly_joined()) == "gap_wait":
        alog("整理阶段","停抽待命","整理/中间时段启动不切抽奖显示配置, 主循环待命到恢复时间再查两条标准切配置")
    elif CFG.get("four_conditions") and not CFG.get("display_profile"):
        _gate_start(confirmed=True)
    elif not CFG.get("display_profile"):
        pass
    else:
        if CFG.get("four_conditions"):
            _gate_start(confirmed=True)
        _dok,_ddata=apply_display("draw", "两条标准满足开抽前切抽奖配置")
        if not _dok:
            alog("通道","停抽","抽奖显示配置未切成/读回不符, 不按错坐标抽, 恢复原版待重试")
            restore_original("抽奖配置切换失败")
            _cleanup_locks(lock)
            return
    if CFG.get("mode") == "live" and not h.get("ok"):
        alog("通道", "跳过", f"手机/识图health不通, 不启动live health={h}; 两条标准仍满足暂留抽奖配置等通道恢复, 条件失效由watchdog恢复原版")
        _cleanup_locks(lock)
        return
    qualification_table()
    try:
        recover_possibly_joined(_status_snapshot)
    except (GateRevoked, GateUnknownTimeout) as e:
        alog("通道","停抽归还",f"启动恢复守房时两条标准失效/未知超时, 不再操作手机: {e}")
        _gate_stop()
        restore_original(f"启动恢复时门禁失效: {e}")
        _cleanup_locks(lock)
        return
    except Exception as e:
        alog("守房", "续守异常", str(e))
        if GUARD or load_possibly_joined():
            _cleanup_locks(lock)
            return
    deadline = time.time() + CFG.get("run_minutes", 10) * 60
    # 2026-12-19用户: 03:00-08:00整理阶段停抽待命(见主循环organize_gate), 其余时段持续抽
    _organize_waiting = False; _organize_browse_reset = False; _gap_waiting = False
    swipes = 0
    last_list_sig = None
    last_trio_scan = 0
    _last_browse = load_last_browse_at()
    next_browse_at = next_browse_time(_last_browse, time.time(), CFG.get("browse_interval_s", 3600))
    if browse_due(_last_browse, time.time(), CFG.get("browse_interval_s", 3600)) and organize_gate(pj=load_possibly_joined()) != "organize_wait":
        alog("主页推荐", "刷视频", "重启读回上次刷视频已逾期, 安全空档补刷1个(守房/临近队列不打断)")
    _last_gate=0
    _exit_reason="crash_or_unknown"
    try:
        while time.time() < deadline and not stop_active():
            if CFG.get("four_conditions") and _GATE_GUARD is not None:
                _gate_checkpoint()
            if DEVICE_LOCK is not None and DEVICE_LOCK.held:
                _check_ownership()
            CFG = load_config()
            if GUARD or load_possibly_joined():
                recover_possibly_joined()
                continue
            _og = organize_gate(guard=GUARD, pj=load_possibly_joined())
            if _og == "organize_wait":
                _gap_waiting = False
                if not _organize_waiting:
                    _gate_stop()
                    _organize_waiting = True
                    alog("整理阶段", "停抽待命", f"{CFG.get('organize_start', '03:00')}-{CFG.get('organize_end', '08:00')}不巡房/不参加新轮/不返房/不刷视频, 已参加守房收尾不受影响, {CFG.get('organize_end', '08:00')}自动恢复")
                    if DEVICE_LOCK is not None and DEVICE_LOCK.held:
                        if not DEVICE_LOCK.release():
                            _organize_waiting = False
                            continue
                queue[:] = [q for q in queue if q["draw"] > time.time() + 20]
                save_queue(); coord_publish("整理阶段待命")
                # 2026-12-20探活实证: 整理待命每轮刷新status心跳(同中间时段分支),
                # 否则status停更超900秒误报, 且runner真死与待命无法区分
                write_status("整理阶段", "停抽待命", f"{CFG.get('organize_start', '03:00')}-{CFG.get('organize_end', '08:00')}不巡房/不参加新轮/不返房/不刷视频, 已参加守房收尾不受影响, {CFG.get('organize_end', '08:00')}自动恢复")
                time.sleep(30); continue
            _gg = gap_gate(guard=GUARD, pj=load_possibly_joined())
            if _gg == "gap_wait":
                if not _gap_waiting:
                    _gap_waiting = True
                    alog("中间时段", "停抽待命", f"{gap_label()}停抽待命不巡房/不参加新轮/不返房, 已参加守房收尾不受影响, 华为每半小时刷3个短视频看评论")
                    if CFG.get("four_conditions"):
                        _gate_stop()
                        try: restore_original("中间时段不抽")
                        except Exception: pass
                        if DEVICE_LOCK is not None and DEVICE_LOCK.held:
                            if not DEVICE_LOCK.release():
                                _gap_waiting = False
                                continue
                queue[:] = [q for q in queue if q["draw"] > time.time() + 20]
                save_queue(); coord_publish("中间时段停抽待命")
                write_status("主页推荐" if CFG.get("gap_browse") else "列表页", "中间时段停抽待命", f"{gap_label()}不抽待命")
                if CFG.get("gap_browse") and gap_browse_due(load_gap_browse_state()):
                    _slot = gap_browse_slot(); _st = load_gap_browse_state()
                    _n = browse_gap_three()
                    if _n >= 3:
                        save_gap_browse_state({"last_slot": _slot, "last_done_at": time.time(), "count": _n})
                    else:
                        save_gap_browse_state({"last_slot": _st.get("last_slot"), "retry_at": time.time() + 300,
                                               "last_try_at": time.time(), "last_count": _n, "slot": _slot})
                        alog("主页推荐", "刷视频", f"中间时段本组只刷成{_n}/3, 5分钟后同槽重试, 不堆积旧槽")
                time.sleep(20); continue
            if _gg == "guard_finish":
                _rq = [q for q in queue if q.get("_recover_guard") and q["draw"] - time.time() <= CFG.get("return_lead_s", 180)]
                if not _rq:
                    write_status("列表页", "中间时段守房收尾", "只守已参加轮到开奖, 不参加新轮")
                    time.sleep(15); continue
                _q = _rq[0]
                try:
                    _ret = return_to(_q)
                except Exception as e:
                    _ret = None
                    alog(_q["room"], "执行异常", f"中间时段守房收尾返房异常 {e}")
                if _q in queue and _ret != "retain":
                    queue.remove(_q); save_queue()
                continue
            if _gap_waiting:
                if DEVICE_LOCK is not None and not DEVICE_LOCK.held:
                    _ok, _reason = DEVICE_LOCK.acquire(wait_s=180)
                    clog("device_lock", f"中间时段结束重拿锁 ok={_ok} {_reason}")
                    if not _ok:
                        alog("中间时段", "恢复等待", f"恢复时间已到但设备锁被占({_reason}), 不巡房等锁释放")
                        time.sleep(30); continue
                if CFG.get("four_conditions"):
                    _gok, _greason = gate_check()
                    if not _gok:
                        alog("中间时段", "停抽归还", f"恢复时间已到但两条标准不满足不抽: {_greason}")
                        _exit_reason = f"gate_fail: {_greason}"; return
                    _gate_start(confirmed=True)
                    _dok, _ddata = apply_display("draw", "中间时段结束恢复开抽切抽奖配置")
                    if not _dok:
                        alog("中间时段", "停抽", "恢复开抽抽奖显示配置未切成/读回不符, 恢复原版待重试")
                        _exit_reason = "gate_fail: gap_resume_display_fail"; return
                _gap_waiting = False
                next_browse_at = time.time() + CFG.get("browse_interval_s", 3600)
                alog("中间时段", "恢复抽奖", "中间时段结束, 恢复巡房参加")
            if _organize_waiting:
                if DEVICE_LOCK is not None and not DEVICE_LOCK.held:
                    _ok, _reason = DEVICE_LOCK.acquire(wait_s=180)
                    clog("device_lock", f"整理阶段结束重拿锁 ok={_ok} {_reason}")
                    if not _ok:
                        alog("整理阶段", "恢复等待", f"恢复时间已到但设备锁被占({_reason}), 不巡房等锁释放")
                        time.sleep(30); continue
                _gok, _greason = (gate_check() if CFG.get("four_conditions") else (True, ""))
                if not _gok:
                    alog("整理阶段", "停抽归还", f"恢复时间已到但两条标准不满足不抽: {_greason}")
                    _exit_reason = f"gate_fail: {_greason}"; return
                if CFG.get("four_conditions"):
                    _gate_start(confirmed=True)
                _dok, _ddata = (apply_display("draw", "整理阶段结束恢复开抽切抽奖配置") if CFG.get("display_profile") else (True, {}))
                if not _dok:
                    alog("整理阶段", "停抽", "恢复开抽抽奖显示配置未切成/读回不符, 恢复原版待重试")
                    _exit_reason = "gate_fail: organize_resume_display_fail"; return
                _organize_waiting = False
                if not _organize_browse_reset and next_browse_at <= time.time():
                    # 整理阶段不刷视频; 恢复后重新计抽满1小时再刷, 不一开抽先刷
                    next_browse_at = time.time() + CFG.get("browse_interval_s", 3600)
                    _organize_browse_reset = True
                alog("整理阶段", "恢复抽奖", "整理阶段结束且两条标准满足, 已切抽奖配置恢复巡房参加")
            if CFG.get("mode") == "live" and stats["joined"] >= CFG.get("max_joins", 3):
                alog("汇总", "达到max_joins", f"已参加{stats['joined']}轮，停止验证")
                _exit_reason="max_joins"
                break
            import_user_queue()
            queue[:] = [q for q in queue if q["draw"] > time.time() + 20]
            save_queue()
            COORD_BROWSE_DUE[0] = next_browse_at
            coord_sync(); coord_publish()
            _pick_now = time.time()
            _pick_queue = [x for x in queue
                           if x.get("draw", 0) - _pick_now <= effective_return_lead(x, CFG["return_lead_s"])]
            q = (COORD.pick_divided(room_key, _pick_queue, COORD_PEER[0], _pick_now, CFG["return_lead_s"], prio=lambda x: prize_priority(x.get("prize"), x.get("room")), double_rooms=DOUBLE_ROOMS) if COORD is not None and hasattr(COORD, "pick_divided") else pick_queue(_pick_queue, _pick_now, CFG["return_lead_s"]))
            if q and CFG.get("low_value_gate") and not q.get("_recover_guard"):
                _low_block = xiaomi_low_gate_block(q.get("room"), q.get("prize"), int(q["draw"] - time.time()))
                if _low_block:
                    q["_claim_retry_at"] = time.time() + 15
                    if time.time() - _BIZ_ALERTED.get(("low_gate", room_key(q.get("room",""))), 0) > 60:
                        _BIZ_ALERTED[("low_gate", room_key(q.get("room","")))] = time.time()
                        alog(q["room"], "队列取舍", f"低价值门禁(iPhone优先)不返房: {_low_block}, 条目保留巡房找iPhone")
                    save_queue(); q = None
            if q:
                if q is not queue[0]:
                    alog(q["room"], "队列取舍", f"撞时间优先(iPhone>MacBook>其他): 先返{q['room']} {q.get('prize')}, {queue[0]['room']} {queue[0].get('prize')}让位")
                # 2026-12-15 13:23/13:25实测: 先remove落盘再返房, 进程死在返房途中
                # 陈三废13:24:52与植然iPad13:27:01两轮从队列消失再也回不来。
                # 返房完成前保留队列条目(崩溃重启load_queue能读回重返), 完成后才删。
                _return_ok = True; _ret = None
                try:
                    _ret = return_to(q); _return_ok = _ret not in ("retain", "defer_prize")
                except Exception as e:
                    _return_ok = False
                    alog(q["room"], "执行异常", f"{e}\n{traceback.format_exc()[-500:]}")
                    # return_to 的 finally 已按原认领处理，禁止再用 q.draw 猜键。
                finally:
                    if DEVICE_LOCK.lost:
                        raise LockLost("return interrupted")
                    if _ret == "defer_prize" and q["draw"] > time.time() + 20:
                        alog(q["room"], "队列取舍", "点击前复核让位，保留队列条目")
                    elif _ret == "skip_claimed" and q["draw"] - time.time() > 60:
                        # 认领被拒不是任务完成(Codex二轮: 原版删条目丢轮): 保留条目,
                        # 20秒后重试, 对方释放/失败后可合法接管; 期间先巡别的房
                        q["_claim_retry_at"] = time.time() + 20
                        alog(q["room"], "协同", "认领被拒保留队列条目, 20秒后重试接管, 先巡别的房")
                    elif queue_return_done(q, time.time(), _return_ok):
                        if q in queue:
                            queue.remove(q)
                            COORD_SEEN.add((room_key(q.get("room", "")), int(q.get("draw", 0))))  # 本轮已处理完, 影子轮不重复生成同批次
                    else:
                        q["_return_retries"] = q.get("_return_retries", 0) + 1
                        alog(q["room"], "返房", "返房异常保留队列条目, 下一轮重返一次不丢轮")
                    save_queue()
                continue
            if time.time() >= next_browse_at and not GUARD and queue and min(x["draw"] for x in queue) - time.time() <= browse_queue_threshold(next_browse_at, time.time()):
                if time.time() - _BIZ_ALERTED.get("browse_defer", 0) > 600:
                    _BIZ_ALERTED["browse_defer"] = time.time()
                    alog("主页推荐", "刷视频", f"补刷延后: 队列下一轮{min(x['draw'] for x in queue) - time.time():.0f}秒后开奖<=门槛{browse_queue_threshold(next_browse_at, time.time())}秒, 开奖后补刷不静默")
            if time.time() >= next_browse_at and not GUARD and (not queue or min(x["draw"] for x in queue) - time.time() > browse_queue_threshold(next_browse_at, time.time())):
                if COORD is not None:
                    _stag = COORD.browse_stagger(COORD_PEER[0], time.time(), next_browse_at)
                    if _stag:
                        alog("主页推荐", "协同", f"刷视频与对方错开, 延后到{iso(_stag)}")
                        next_browse_at = _stag; continue
                # 抽满1小时刷1个视频; 守房不打断, 队列临近开奖延后; 刷成功才更新落盘时间
                try:
                    _browsed = browse_one()
                except Exception as e:
                    _browsed = False
                    alog("主页推荐", "刷视频", f"刷视频执行异常 {e}，不崩溃，稍后补刷")
                if _browsed:
                    save_last_browse_at()
                    next_browse_at = time.time() + CFG.get("browse_interval_s", 3600)
                else:
                    next_browse_at = time.time() + 600  # 失败不更新, 10分钟后安全空档再补
                    alog("主页推荐", "刷视频", "本次没刷成, 不更新上次刷视频时间, 稍后补刷")
                continue
            if _PATROL_NEEDS_LIST[0]:
                if not _return_list_proven(time.time() + 15):
                    time.sleep(2)
                    continue
                _PATROL_NEEDS_LIST[0] = False
            _patrol_peer = refresh_patrol_peer()
            _pblocked, _pnxt, _pto = patrol_deadline(
                queue, time.time(), CFG["return_lead_s"], peer=_patrol_peer)
            if _pblocked:
                # 队列轮进入返房提前量+90秒: 不新开巡房, 等到返房时刻主循环取轮。
                # alog按result去重, 倒计时变化会产生新result, 所以按同轮+同原因限频。
                _wait = max(1, min(30, _pto)) if _pto and _pto > 0 else 2
                _plog_key = (room_key(_pnxt.get("room", "")), int(_pnxt.get("draw", 0)), "patrol_wait")
                _plog_now = time.time()
                if _plog_now - _PATROL_LOG_AT.get(_plog_key, 0) >= 60:
                    _PATROL_LOG_AT[_plog_key] = _plog_now
                    alog("列表页", "查房", f"队列{_pnxt.get('room')}距返房时刻{_pto:.0f}秒, 不新开巡房等{_wait:.0f}秒返房")
                wait_for_patrol_queue(_wait)
                continue
            try:
                rooms, d = list_rooms()
            except Exception as e:
                alog("查房", "执行异常", str(e))
                h = health(); clog("health_after_ocr_fail", str(h))
                if not h.get("ok"):
                    if CFG.get("four_conditions"):
                        alog("通道","停抽","Windows与本机局域网adb断开, 停抽归还, 等重新连通授权后再由watchdog启动")
                        _exit_reason="health_fail"; return
                    adb_reconnect(); time.sleep(5)
                else:
                    time.sleep(10)
                continue
            if any("你关注的人暂未开播" in t for t in texts(d)):
                if trio_scan_due(now_dt().hour, last_trio_scan, time.time(), queue[0]["draw"] if queue else None):
                    last_trio_scan = time.time()
                    try: scan_for_trio()
                    except Exception as e:
                        alog("列表页", "执行异常", f"空列表翻屏找三人异常 {e}")
                        if GUARD or load_possibly_joined(): continue
                        try: navigate_to_list()
                        except Exception: pass
                    continue
                alog("列表页", "查房", "正在直播列表为空，等60秒刷新")
                time.sleep(60); navigate_to_list(); continue
            if is_lock_screen(d):
                alog("列表页", "查房", "锁屏, 结束本次不用旧列表, 等解锁后重读")
                navigate_to_list()
                continue
            if not is_live_list(d):
                alog("列表页", "查房", "未在列表页，回列表")
                if navigate_to_list() is None:
                    time.sleep(10)
                continue
            import_user_queue()
            _patrol_peer = refresh_patrol_peer()
            _iblocked, _inxt, _ito = patrol_deadline(
                queue, time.time(), CFG["return_lead_s"], peer=_patrol_peer)
            if _iblocked:
                continue  # 新导入轮次只按统一有效提前量/低价值门禁/对方认领判断
            A = CFG.get("a_rooms",[])
            rooms = [r for r in rooms if not is_pseudo_room(r[0]) and len(r[0]) >= 2 and "没有更多" not in r[0]]
            if trio_all_present([r[0] for r in rooms]):
                last_trio_scan = time.time()  # 三人都在当前屏才不用翻屏; 缺任何一个仍按时往下翻找
            elif trio_scan_due(now_dt().hour, last_trio_scan, time.time(),
                               queue[0]["draw"] if queue else None):
                last_trio_scan = time.time()
                try:
                    scan_for_trio()
                except Exception as e:
                    alog("列表页", "执行异常", f"翻屏找三人异常 {e}\n{traceback.format_exc()[-500:]}")
                    if GUARD or load_possibly_joined(): continue
                    try: navigate_to_list()
                    except Exception: pass
                continue
            # 巡房按列表顺序与队列(2026-12-21用户取消名单分档, 不再优先任何人)
            if probe_no_progress(rooms):
                continue
            cand = None
            biz_alert_check()
            for name, ax, ay in rooms:
                if _patrol_candidate(name, ay):
                    cand = (name, ax, ay); break
            if not cand:
                # 列表底部(2026-12-15 01:26-01:38实测空转12分钟): 读到暂时没有更多了,
                # 或上滑后房间一模一样=已到底, 立刻回顶部下拉刷新重新查房,
                # 不再反复上滑同一屏6次+等30秒
                sig = tuple(r[0] for r in rooms)
                at_bottom = any(k in t for t in texts(d)
                                for k in ("暂时没有更多", "没有更多了", "暂无更多"))
                if at_bottom or (swipes > 0 and sig == last_list_sig):
                    alog("列表页", "查房", "列表已到底，回顶部刷新重新查房")
                    scroll_to_top(); swipe(360, 500, 360, 1300); time.sleep(5)
                    swipes = 0; last_list_sig = None; continue
                _plan_now = time.time()
                _plan_draws = [q["draw"] + CFG["return_lead_s"] - effective_return_lead(q, CFG["return_lead_s"])
                               for q in queue]
                _max_swipes, _patrol_wait = patrol_plan(_plan_draws, _plan_now, CFG["return_lead_s"])
                # 2026-12-19全巡实录: 关注主播在列表顶部直播中区, 本屏已无关注房说明已翻进推荐区,
                # 再上滑只读服装店(小米106屏进房4次)。只在本屏仍有关注房(直播区未翻完)时才上滑找更多。
                if swipes < _max_swipes and any(is_followed(n) for n, _x, _y in rooms):
                    # 远期队列空档优先巡房多翻屏找关注房(2026-12-18用户), 近轮只翻1屏防耽误返房;
                    # 推荐服装店被关注判定过滤不进, 只花读屏时间
                    last_list_sig = sig
                    alog("列表页", "查房", "本屏无新房间，上滑查更多")
                    swipe(360, 1200, 360, 500); time.sleep(3); swipes += 1; continue
                if queue:
                    wait_s = _patrol_wait
                    alog("列表页", "查房", f"无新房间，队列下一轮{queue_str()}，远期只排队不守房，回顶部等{wait_s:.0f}秒后继续巡房")
                    # 等队列前先回顶部再清swipes(2026-12-16小米实测: 只清计数不回顶,
                    # 每等60秒再上滑一屏, 越翻越深进服装店区, 返房前还要花约40秒爬回顶部)
                    scroll_to_top()
                    _plan_now = time.time()
                    _plan_draws = [q["draw"] + CFG["return_lead_s"] - effective_return_lead(q, CFG["return_lead_s"])
                                   for q in queue]
                    wait_s = patrol_plan(_plan_draws, _plan_now, CFG["return_lead_s"])[1]
                    wait_for_patrol_queue(wait_s + 1)
                    swipes = 0
                    import_user_queue()
                    _patrol_peer = refresh_patrol_peer()
                    _wb, _wq, _wd = patrol_deadline(
                        queue, time.time(), CFG["return_lead_s"], peer=_patrol_peer)
                    if _wb and _wd is not None and _wd <= 0:
                        continue
                    navigate_to_list(); continue
                alog("列表页", "查房", "无新房间，回顶部等15秒刷新巡房")
                scroll_to_top()
                wait_for_patrol_queue(12)
                import_user_queue()
                _patrol_peer = refresh_patrol_peer()
                _wb, _wq, _wd = patrol_deadline(
                    queue, time.time(), CFG["return_lead_s"], peer=_patrol_peer)
                if _wb and _wd is not None and _wd <= 0:
                    swipes = 0; continue
                navigate_to_list(); swipes = 0; continue
            name, ax, ay = cand
            visited_at[room_key(name)] = time.time()
            try:
                r = check_room(name, ax, ay)
                alog(name, "查房结果", r)
                if r == "skip_claimed":
                    visited_at[room_key(name)] = time.time() - 60  # skip_claimed suppress 60s patrol others
            except Exception as e:
                alog(name, "执行异常", f"{e}\n{traceback.format_exc()[-500:]}")
                if GUARD or load_possibly_joined(): continue
                try: navigate_to_list()
                except Exception: pass
    except (GateRevoked, GateUnknownTimeout) as e:
        _exit_reason=f"gate_fail: {e}"
        alog("通道","停抽归还",f"两条标准失效/未知超时立刻停抽, 不再点按手机: {e}")
        return
    except Exception:
        _exit_reason="crash"
        raise
    else:
        if _exit_reason == "crash_or_unknown":
            _exit_reason="deadline_or_stop_file"
    finally:
        _gate_stop()
        if DEVICE_LOCK.lost:
            raise LockLost("keep guard and claim")
        try: save_queue()
        except Exception: pass
        try:
            if GUARD: write_status(GUARD.get("room", "列表页"), "守房等开奖", "runner退出守房状态已落盘待重启续守")
        except Exception: pass
        # 停抽/拔电/归还恢复原版(2026-12-16用户): 明确停抽或两条标准失效才恢复;
        # 通道/程序瞬时故障且两条标准仍满足时留抽奖配置等watchdog拉起续抽, 不来回切。
        # 正在等开奖时restore_original自己会跳过, 开奖后watchdog按条件失效恢复。
        try:
            if _exit_reason.startswith("gate_fail") or _exit_reason in ("max_joins", "deadline_or_stop_file"):
                restore_original(f"runner结束 {_exit_reason}")
            else:
                _gok2,_greason2=gate_check()
                if not _gok2:
                    restore_original(f"runner结束 {_exit_reason} 且两条标准失效: {_greason2}")
                else:
                    alog("通道","显示配置",f"runner结束 {_exit_reason} 但两条标准仍满足, 暂留抽奖配置等拉起续抽")
        except Exception as _e:
            alog("通道","显示配置",f"退出恢复原版异常 {_e}, 期望配置已落盘待watchdog重试")
        alog("汇总", "runner结束", f"mode={CFG.get('mode')} 参加成功{stats['joined']}轮 发现{stats['discovered']} "
             f"参加时剩余{stats['join_remaining']} 守房{stats['stay_secs']} 错过{stats['missed']} 轮次{stats['rounds']}")
        elog()
        _cleanup_locks(lock)

def run_owned():
    try:
        main()
    except LockLost as exc:
        _alert("DEVICE_LOCK_LOST", reason=str(exc), guard_preserved=bool(GUARD))
        # Never clear possibly_joined, shared claims, display or another runner's PID.
        marker = Path(STATE_DIR) / "runner.lock"
        try:
            if marker.read_text().strip() == str(os.getpid()):
                marker.unlink()
        except OSError:
            pass


if __name__ == "__main__":
    run_owned()