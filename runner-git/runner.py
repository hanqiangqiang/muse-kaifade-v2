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
try:
    import unified as _unified
except Exception:
    _unified=None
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
           "afternoon_value_date": "", "afternoon_value_start": "", "afternoon_value_min": 2000,
           "afternoon_draw_date": "", "afternoon_draw_end": "17:00",
           # batch1 (spec 1.2/1.3): shadow classification + raw events,
           # record-only, per-device switches, default off = pre-batch1
           "batch1_shadow_enabled": False, "batch1_events_enabled": False,
           "batch2_enabled": False, "batch3_enabled": False, "batch4_enabled": False, "batch5_enabled": False, "batch6_enabled": False, "batch7_enabled": False,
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
               "icon_fallback_xy": (45, 265), "icon_tap_dy": -5, "popup_unresponsive_xy": (247, 1288),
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
def afternoon_value_active(dt=None, cfg=None):
    """指定日期下午例外窗: afternoon_value_start(缺省15:00)-20:00,
    非原范围奖品价值超过afternoon_value_min也可抽; 原手机/iPad/MacBook照抽。
    2026-12-30用户定当天17:00-20:00超过2000元产品也抽, 20:00接回黄金时段原范围。
    日期不匹配即不生效, 不改变平日中间时段不抽。"""
    cfg = CFG if cfg is None else cfg
    date = str(cfg.get("afternoon_value_date") or "")
    if not date:
        return False
    dt = dt or now_dt(); cur = dt.hour * 60 + dt.minute
    return dt.strftime("%Y-%m-%d") == date and _in_window(
        cur, _hhmm_min(cfg.get("afternoon_value_start") or cfg.get("gap_start", "15:00"), 900),
        _hhmm_min(cfg.get("gap_end", "20:00"), 1200))
def afternoon_value_eligible(txt="", seg="", prize="", dt=None, cfg=None):
    """下午例外窗内奖品价值是否超过门槛; 返回(eligible, value_yuan)。"""
    cfg = CFG if cfg is None else cfg
    if not afternoon_value_active(dt, cfg):
        return False, None
    val = prize_value_yuan(txt, seg, prize)
    try:
        minimum = float(cfg.get("afternoon_value_min") or 2000)
    except Exception:
        minimum = 2000
    if val is None:
        return None, None  # 价值读不到判不确定, 不判未超过(2026-12-30复审)
    return val > minimum, val
# --- 2027-01-02强韩新口径: 当前小时iPhone福袋房<5间时, 关注房奖品
# 价值>4000元不限类型都参加; 奖品读清且价值能确定才参加, 读不清不猜;
# 撞时间iPhone优先(高价值非手机档位最低, pick/conflict既有取舍让iPhone)。
def explicit_prize_value_yuan(txt="", seg=""):
    """明确价值(元): 奖品段¥/价值X元, 或面板参考价值¥X; 读不到None不推断
    (不用prize_value_yuan的iPhone=9999推断, 非目标类型不猜价)。"""
    vals = []
    sg = seg or ""
    for m in re.finditer(r"[¥￥]\s*([0-9][0-9,]{2,})", sg):
        vals.append(int(m.group(1).replace(",", "")))
    for m in re.finditer(r"价值\s*([0-9][0-9,]{2,})\s*元", sg):
        vals.append(int(m.group(1).replace(",", "")))
    for m in re.finditer(r"参考价值\s*[¥￥]?\s*([0-9][0-9,]{2,})", txt or ""):
        vals.append(int(m.group(1).replace(",", "")))
    return max(vals) if vals else None
def _hour_key(now=None):
    return datetime.datetime.fromtimestamp(
        time.time() if now is None else now).strftime("%Y-%m-%dT%H")
def iphone_rooms_this_hour(now=None, queue_=None, states=None, registry=None):
    """监控计数: 本小时已读清/已排队iPhone福袋的关注房(去重房名列表)。
    来源=登记表(读清即记)+队列本小时开奖iPhone轮+房状态本小时读到iPhone。"""
    now = time.time() if now is None else now
    hour = _hour_key(now); rooms = {}
    if registry is None:
        try:
            registry = json.load(open(os.path.join(
                STATE_DIR, "iphone_rooms_hour.json"), encoding="utf-8"))
        except Exception:
            registry = {}
    if isinstance(registry, dict) and registry.get("hour") == hour:
        for rk, rec in (registry.get("rooms") or {}).items():
            rooms[rk] = (rec or {}).get("room") or rk
    for q in (queue if queue_ is None else queue_) or []:
        try:
            if _hour_key(float(q.get("draw") or 0)) == hour and re.search(
                    r"iPhone|苹果\s*(?:1[678]|Duo|Air)", str(q.get("prize") or ""), re.I):
                rooms[room_key(q.get("room", ""))] = q.get("room")
        except Exception:
            pass
    for rk, st in ((room_state if states is None else states) or {}).items():
        try:
            if _hour_key(float(st.get("last_prize_seen_at") or 0)) == hour and re.search(
                    r"iPhone|苹果\s*(?:1[678]|Duo|Air)",
                    str(st.get("last_prize_type") or ""), re.I):
                rooms[rk] = st.get("last_host") or rk
        except Exception:
            pass
    return sorted(str(v) for v in rooms.values() if v)
def note_iphone_room(room, prize="", now=None):
    """读清iPhone奖品即登记本小时iPhone房(监控计数, 跨重启保留)。"""
    now = time.time() if now is None else now
    path = os.path.join(STATE_DIR, "iphone_rooms_hour.json")
    try:
        reg = json.load(open(path, encoding="utf-8"))
    except Exception:
        reg = {}
    if not isinstance(reg, dict) or reg.get("hour") != _hour_key(now):
        reg = {"hour": _hour_key(now), "rooms": {}}
    if room_key(room) not in reg.setdefault("rooms", {}):
        reg["rooms"][room_key(room)] = {
            "room": room, "prize": prize, "at": now}
        try:
            _atomic_json(path, reg)
        except Exception:
            pass
    return reg
def high_value_eligible(txt="", seg="", prize="", kind=None,
                        iphone_count=None, now=None, cfg=None):
    """新口径判定: 返回(eligible, value_yuan, iphone_rooms_count)。
    True=本小时iPhone房<5且奖品段读清且明确价值>4000; False=不参加
    (iPhone房>=5/价值<=4000/折扣钻石页); None=读不清不猜(段空/不明标记/
    价值读不到)。原目标奖品不走此门。"""
    cfg = CFG if cfg is None else cfg
    if iphone_count is None:
        iphone_count = len(iphone_rooms_this_hour(now=now))
    try:
        max_rooms = int(cfg.get("high_value_iphone_max_rooms") or 5)
        minimum = float(cfg.get("high_value_min") or 4000)
    except Exception:
        max_rooms, minimum = 5, 4000.0
    if kind == "discount" or (txt and "is_diamond_bag" in globals()
                              and is_diamond_bag(txt)):
        return False, None, iphone_count
    sg = (seg or "").strip()
    if not sg or re.search(r"…|\.{2,}|[?？\ufffd]|不明|未知|读不清|待定", sg):
        return None, None, iphone_count
    val = explicit_prize_value_yuan(txt, sg)
    if val is None:
        return None, None, iphone_count
    if iphone_count >= max_rooms:
        return False, val, iphone_count
    return val > minimum, val, iphone_count
def afternoon_draw_active(dt=None, cfg=None):
    """指定日期下午临时抽奖窗(2026-12-30用户定15:00-17:00验证四件调整,
    按正常奖品规则抽, 17:00停抽20:00接回黄金时段; 日期不匹配不生效)。"""
    cfg = CFG if cfg is None else cfg
    date = str(cfg.get("afternoon_draw_date") or "")
    if not date:
        return False
    dt = dt or now_dt(); cur = dt.hour * 60 + dt.minute
    return dt.strftime("%Y-%m-%d") == date and _in_window(
        cur, _hhmm_min(cfg.get("gap_start", "15:00"), 900),
        _hhmm_min(cfg.get("afternoon_draw_end", "17:00"), 1020))
def in_gap_window(dt=None, cfg=None):
    # 停抽待命窗: 中间15:00-20:00 + 2026-12-19用户定01:30-03:00不抽待命到03:00整理
    cfg = CFG if cfg is None else cfg
    dt = dt or now_dt(); cur = dt.hour * 60 + dt.minute
    afternoon_gap = _in_window(cur, _hhmm_min(cfg.get("gap_start", "15:00"), 900), _hhmm_min(cfg.get("gap_end", "20:00"), 1200))
    if afternoon_gap and (afternoon_value_active(dt, cfg) or afternoon_draw_active(dt, cfg)):
        afternoon_gap = False
    return (afternoon_gap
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
    """中间时段每30分钟一个刷视频槽(15:00/15:30/.../19:30), 不在时段返回None。纯函数。
    batch7开: 槽只在15:00-20:00下午时段存在, 01:30/02:00/02:30夜窗
    与20:00整都不刷(brushboard.afternoon_slot); 抽奖时段门in_gap_window
    本身不变。"""
    dt = dt or now_dt()
    if afternoon_value_active(dt, cfg) or afternoon_draw_active(dt, cfg):
        return None
    _b7m = globals().get("batch7_module")
    _b7 = _b7m() if _b7m is not None else None
    if _b7 is not None:
        return _b7.afternoon_slot(dt)
    if not in_gap_window(dt, cfg):
        return None
    return dt.strftime("%Y-%m-%d ") + f"{dt.hour:02d}:{(dt.minute // 30) * 30:02d}"
def gap_browse_due(state, dt=None, cfg=None, now_epoch=None):
    """本槽没刷完且不在失败重试等待内才到期; 错过的旧槽不堆积补刷。纯函数。
    batch7开: 由decide_brush决定(下午只补剩余, 夜窗/整理不刷)。"""
    _b7m = globals().get("batch7_module")
    _b7 = _b7m() if _b7m is not None else None
    if _b7 is not None:
        _state_fn = globals().get("_brush_state")
        if _state_fn is None:
            return False
        return _b7.decide_brush(
            dt or now_dt(), _state_fn(),
            now_epoch if now_epoch is not None else time.time()
        )["action"] == "brush_afternoon"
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

# --- batch1: shadow classification (1.2) + raw events / three layers
# (1.3). Record-only: no hook below changes a formal action, performs
# extra OCR/screenshots, or raises into the formal flow. Switches are
# read from CFG on every call so config reload rolls back without code
# change. Modules shadow.py/events.py deploy next to runner.py; if they
# are absent batch1 silently stays off.
_B1 = {"shadow": None, "events": None, "log": None, "log_day": None,
       "tracker": None, "load_failed": False}
_B1_CTX = {}          # room/expected/round_id for the current step
_B1_LAST_FRAME = [None]


def _b1_on(kind):
    try:
        return CFG.get("batch1_%s_enabled" % kind) is True
    except Exception:
        return False


def _b1_load():
    if _B1["shadow"] is not None or _B1["load_failed"]:
        return _B1["shadow"] is not None
    try:
        for _p in (RUNNER_DIR, os.path.dirname(os.path.abspath(__file__))):
            if _p not in sys.path:
                sys.path.insert(0, _p)
        import shadow as _shadow_mod
        import events as _events_mod
        _B1["shadow"] = _shadow_mod
        _B1["events"] = _events_mod
        _B1["tracker"] = _events_mod.ThreeLayerTracker(
            state_path=os.path.join(STATE_DIR, "batch1-unconfirmed.json"),
            device=str(CFG.get("device_id") or ""),
            account=str(CFG.get("account") or CFG.get("device_id") or ""))
        return True
    except Exception as exc:
        _B1["load_failed"] = True
        try:
            _alert("BATCH1_MODULE_MISSING", error=str(exc)[:200])
        except Exception:
            pass
        return False


def _b1_log():
    if not _b1_load():
        return None
    if _B1["log"] is None or _B1["log_day"] != day():
        _B1["log_day"] = day()
        _B1["log"] = _B1["events"].RawEventLog(
            os.path.join(LOG_DIR, "raw-events-%s.jsonl" % day()))
    return _B1["log"]


def _b1_frame_fields(d):
    """Frame correlation from an /ocr response; old bridge without
    frame fields -> save_state unknown, never a crash/invented path."""
    if _b1_load():
        return _B1["events"].frame_fields_from_response(d)
    return {"request_id": None, "frame_id": None, "frame_path": None,
            "frame_captured_at": None, "frame_save_state": "unknown",
            "frame_kind": None, "frame_region": None}


def _b1_shadow_log():
    """Shadow-only recording: shadow on + events off still lands an
    independent shadow record (Codex batch1.2)."""
    if not _b1_load():
        return None
    if _B1.get("shadow_log") is None or _B1.get("shadow_log_day") != day():
        _B1["shadow_log_day"] = day()
        _B1["shadow_log"] = _B1["events"].RawEventLog(
            os.path.join(LOG_DIR, "shadow-events-%s.jsonl" % day()))
    return _B1["shadow_log"]

def batch1_set_context(room=None, expected=None, round_id=None,
                       action=None):
    # Exact assignment: expected/round/action never carry over from a
    # previous step into a different action.
    _B1_CTX.clear()
    _B1_CTX.update(room=room, expected=expected, round_id=round_id,
                   action=action,
                   device=str(CFG.get("device_id") or ""),
                   account=str(CFG.get("account")
                               or CFG.get("device_id") or ""))


def _b1_observe_ocr(d, request_id=None):
    """Shadow-classify + raw-record one OCR result the formal path
    already obtained. Fully contained: any failure here is invisible
    to the formal flow."""
    try:
        if not (_b1_on("shadow") or _b1_on("events")) or not _b1_load():
            return None
        frame = _b1_frame_fields(d)
        if request_id and not frame.get("request_id"):
            frame["request_id"] = request_id
        _B1_LAST_FRAME[0] = frame
        rec = None
        if _b1_on("shadow"):
            log = _b1_log() if _b1_on("events") else _b1_shadow_log()
            rec = _B1["shadow"].shadow_observe(
                d, _B1_CTX.get("room"), enabled=True,
                record_fn=(lambda r: log.emit(
                    {"kind": "shadow", **r})) if log else None,
                expected=_B1_CTX.get("expected"), frame=frame,
                request_id=frame.get("request_id"),
                device=_B1_CTX.get("device")
                or str(CFG.get("device_id") or ""),
                account=_B1_CTX.get("account")
                or str(CFG.get("account") or CFG.get("device_id") or ""),
                round_id=_B1_CTX.get("round_id"),
                action=_B1_CTX.get("action"),
                popup_kind=popup_kind, popups=POPUPS,
                entry_frame_state=_entry_frame_state,
                is_live_list=is_live_list, is_lock_screen=is_lock_screen,
                is_login_page=is_login_page,
                host_state=globals().get("host_state"))
        if _b1_on("events"):
            log = _b1_log()
            if log is not None:
                log.step(_B1_CTX.get("room"), "ocr",
                         device=_B1_CTX.get("device"),
                         account=_B1_CTX.get("account"),
                         expected=_B1_CTX.get("expected"),
                         actual=(rec or {}).get("shadow_category"),
                         frame=frame,
                         round_id=_B1_CTX.get("round_id"),
                         ocr_lines=len((d or {}).get("lines") or []))
        return rec
    except Exception:
        return None


_B1_LAYER_BY_ACTION = {"进房": "layer1_entry", "查房": "layer1_entry",
                       "参加": "layer2_join_eligible",
                       "确认": "layer3_verify"}


def _b1_raw_alog(room, action, result, kw):
    """Unthrottled raw copy of every alog step (1.3); the throttled
    actions log is unchanged."""
    try:
        if not _b1_on("events") or not _b1_load():
            return
        log = _b1_log()
        if log is not None:
            log.step(room, action,
                     expected=kw.get("expected"),
                     actual=str(result)[:500],
                     layer=_B1_LAYER_BY_ACTION.get(action),
                     frame=_B1_LAST_FRAME[0],
                     device=str(CFG.get("device_id") or ""),
                     account=str(CFG.get("account")
                                 or CFG.get("device_id") or ""),
                     round_id=_B1_CTX.get("round_id"), **kw)
    except Exception:
        pass


def batch1_record(layer_fn, *args, **kw):
    """Three-layer tracker entry point for hooks; contained, record
    only, no alarm in this batch."""
    try:
        if not _b1_on("events") or not _b1_load():
            return None
        kw.setdefault("device", str(CFG.get("device_id") or ""))
        kw.setdefault("account", str(CFG.get("account")
                                     or CFG.get("device_id") or ""))
        if _B1_LAST_FRAME[0]:
            kw.setdefault("frame", _B1_LAST_FRAME[0])
        result = getattr(_B1["tracker"], layer_fn)(*args, **kw)
        if result and result.get("_event"):
            log = _b1_log()
            if log is not None:
                log.emit(result["_event"])
        return result
    except Exception:
        return None


_B1_LAST_HOUR = [None]
_B1_ONLINE_MINUTES = set()
def batch1_hourly_summary(online_minutes=None, effective_supply=None):
    if not _b1_on("events") or not _b1_load():
        return None
    return _B1["tracker"].hourly(online_minutes=online_minutes,
                                 effective_supply=effective_supply)

def _b1_maybe_hourly():
    """On clock-hour rollover, emit previous hour three-layer summary
    (supply/online unknown unless supplied elsewhere)."""
    if not _b1_on("events"):
        return
    instant = now_dt()
    hour = instant.strftime("%Y-%m-%dT%H:00")
    minute = instant.strftime("%Y-%m-%dT%H:%M")
    if minute not in _B1_ONLINE_MINUTES:
        _B1_ONLINE_MINUTES.add(minute)
        log = _b1_log()
        if log is not None:
            log.emit(dict(kind="status_minute", minute=minute, device=CFG.get("device_id")))
    if _B1_LAST_HOUR[0] is None:
        _B1_LAST_HOUR[0] = hour
        return
    if hour == _B1_LAST_HOUR[0]:
        return
    prev = _B1_LAST_HOUR[0]
    _B1_LAST_HOUR[0] = hour
    log = _b1_log()
    if log is not None:
        observed = sum(m[:13]==prev[:13] for m in _B1_ONLINE_MINUTES)
        rows = batch1_hourly_summary(online_minutes={prev:observed}) or []
        row = next((r for r in rows if r["hour"]==prev), None)
        if row is None:
            row = dict(hour=prev,layer1_denominator=0,layer2_denominator=0,
                       layer3_denominator=0,dispatched=0,confirmed_device_rounds=0,
                       confirmed_dedup_rounds=0,unconfirmed_reasons={},
                       online_minutes=observed,effective_supply="unknown",supply_unknown=True)
        log.emit({"kind":"hourly_summary","online_basis":"observed_status_minutes",**row})
        _B1_ONLINE_MINUTES.intersection_update({minute})

# --- batch2-7 loaders + batch2/3 wiring helpers (WIRING-MAP 0.2) ---
# Loaders moved ahead of alog (they used to sit after the __main__
# entry, unreachable).  Switch off / import failure -> None -> every
# call site runs its old code verbatim; switch on -> new module path
# and the old segment is not executed in that branch.  Import path
# follows batch1 _b1_load(): RUNNER_DIR and runner.py's own directory
# go on sys.path first (a bare import silently returned None when the
# module directory was not on sys.path).
_BATCH_MODS = {}
_LAST_REOPEN = [None]        # make_reopen_result of the last force-stop
_LAST_FORCE_DECISION = [None]
_QUEUE_ENTRY_RETRY = [None]  # draw epoch of queue round in entry-retry; defers unreadable-3 close
_COUPON_CLOSE_FAILS = {}     # context -> consecutive coupon close fails
_LAST_REOPEN_LOGGED = [None]
_B3_DEP_WARNED = [False]
_B5_DEP_WARNED = [False]


_BATCH_LOAD_WARNED = set()
def _load_batch_module(cache_key, switch, modname):
    if CFG.get(switch) is not True:
        if switch in CFG and type(CFG.get(switch)) is not bool \
                and switch not in _BATCH_LOAD_WARNED:
            _BATCH_LOAD_WARNED.add(switch)
            try:
                _alert("SWITCH_NOT_BOOLEAN", switch=switch,
                       value=repr(CFG.get(switch)))
            except Exception:
                pass
        return None
    mod = _BATCH_MODS.get(cache_key)
    if mod is None:
        try:
            for _p in (RUNNER_DIR, os.path.dirname(os.path.abspath(__file__))):
                if _p not in sys.path:
                    sys.path.insert(0, _p)
            mod = __import__(modname)
            _BATCH_MODS[cache_key] = mod
        except Exception as exc:
            # Enabled but missing: alarm; batch2 gets a blocking
            # sentinel so dangerous actions stop instead of silently
            # running old force-stop logic. Other batches return None
            # (their call sites alarm via config preflight at startup).
            if switch not in _BATCH_LOAD_WARNED:
                _BATCH_LOAD_WARNED.add(switch)
                try:
                    _alert("BATCH_MODULE_MISSING", switch=switch,
                           module=modname, error=str(exc)[:200])
                except Exception:
                    pass
            if switch == "batch2_enabled":
                class _Blocked:
                    @staticmethod
                    def evaluate_stop_state(**kw):
                        return {"can_launch": False,
                                "blocking_kind": "user",
                                "user_active": True,
                                "maintenance_active": False,
                                "corrupt": True, "record": True,
                                "reason": "batch2_module_missing"}
                    @staticmethod
                    def read_stop_files(state_dir):
                        return {"user": None, "maint": None,
                                "legacy": None}
                    @staticmethod
                    def guard_protection(*a, **kw):
                        return {"protected": True,
                                "reason": "batch2_module_missing",
                                "record": True, "screenshot": True}
                    @staticmethod
                    def decide_force_stop(**kw):
                        return {"action": "record_only_no_close",
                                "close_douyin": False, "path": None,
                                "category": kw.get("category"),
                                "unreadable_streak":
                                    kw.get("unreadable_streak_before", 0),
                                "reason": "batch2_module_missing"}
                    @staticmethod
                    def decide_coupon_handling(context, **kw):
                        return {"action": "record_only_no_close",
                                "close_douyin": False, "path": None,
                                "category": "popup_coupon",
                                "unreadable_streak": 0,
                                "reason": "batch2_module_missing"}
                    @staticmethod
                    def make_reopen_result(success, **kw):
                        return {"success": False,
                                "detail": "batch2_module_missing"}
                    @staticmethod
                    def guard_recovery_decision(rows, **kw):
                        return {"action": "stay_unknown",
                                "protected": True,
                                "reason": "batch2_module_missing"}
                return _Blocked()
            raise RuntimeError("enabled module unavailable: " + modname) from exc
    return mod


def batch2_module():
    """stopguard.py when batch2_enabled, else None (old behaviour)."""
    return _load_batch_module("b2", "batch2_enabled", "stopguard")


def batch3_module():
    """payconfirm.py when batch3_enabled, else None.  Batch3 depends
    on batch2 guard protection (unconfirmed rounds are guarded until
    draw+10s): batch3 on with batch2 off blocks execution."""
    if CFG.get("batch3_enabled") is not True:
        return None
    if batch2_module() is None:
        if not _B3_DEP_WARNED[0]:
            _B3_DEP_WARNED[0] = True
            try:
                alog("通道", "开关依赖",
                     "batch3已开但batch2未开, 未确认守房依赖守房判定, "
                     "batch3阻止付款")
            except Exception:
                pass
        raise RuntimeError("batch3 requires batch2")
    return _load_batch_module("b3", "batch3_enabled", "payconfirm")


def batch4_module():
    return _load_batch_module("b4", "batch4_enabled", "entry")


def _switch_on_567(name):
    v = CFG.get(name)
    return v is True


def batch5_module():
    """schedule.py when batch5_enabled, else None.  Batch5 depends on
    batch4 identity/eligibility three-state supply (WIRING-MAP 4.2):
    batch5 on with batch4 off blocks execution."""
    if CFG.get("batch5_enabled") is not True:
        return None
    if batch4_module() is None:
        if not _B5_DEP_WARNED[0]:
            _B5_DEP_WARNED[0] = True
            try:
                alog("通道", "开关依赖",
                     "batch5已开但batch4未开, 资格三态依赖第4批身份判定, "
                     "batch5阻止调度")
            except Exception:
                pass
        raise RuntimeError("batch5 requires batch4")
    return _load_batch_module("b5", "batch5_enabled", "schedule")


def batch6_module():
    _v6 = CFG.get("batch6_enabled")
    if _v6 is not True:
        return None
    return _load_batch_module("b6", "batch6_enabled", "patrol")


def batch7_module():
    _v7 = CFG.get("batch7_enabled")
    if _v7 is not True:
        return None
    return _load_batch_module("b7", "batch7_enabled", "brushboard")


# --- batch6/7 wiring helpers (WIRING-MAP 5.2/6.2, CALIBERS 4) ---
# Switch off: every helper below is inert and call sites run their old
# code verbatim.  Switch on: patrol.py/brushboard.py decide, runner
# still executes tap/key/swipe/ocr/alert/persist with existing funcs.
_PATROL_CHECKLIST = [None]     # patrol.PatrolChecklist, persisted
_NON_IPHONE_GATE = [None]      # patrol.NonIPhoneHourGate, persisted
_PEER_DEDUP = [None]           # patrol.PeerDedup, persisted
_PATROL_NEEDS_REFRESH = [True]  # next round: refresh once, then begin
_PATROL_ROUND_SEQ = [0]
_PATROL_FLIP_BUDGET = [0]      # screens flipped this round (merge all)
_BRUSH_STATE = [None]          # brushboard.BrushState, persisted
_BRUSH_LAST_TICK = [None]      # golden drawing-time accrual anchor
_BRUSH_FAIL_UNTIL = [0.0]      # golden brush failure retry floor
_BRUSH_NIGHT_LOGGED = [None]   # night no-brush log once per hour
_AFTER_DRAW_NEXT = [None]      # next-round read inside draw..draw+10
_SAME_ROOM_NEXT = [False]      # <=180 same-room dedicated join path
_USER_NOTIFY_SEEN = set()      # reminder notify dedupe (room|draw|kind)


def _b6_mod():
    fn = globals().get("batch6_module")
    return fn() if fn is not None else None


def _b7_mod():
    fn = globals().get("batch7_module")
    return fn() if fn is not None else None


def _state_path(name):
    return os.path.join(globals().get("STATE_DIR") or ".", name)


def _load_state_json(name):
    for path in (_state_path(name), _state_path(name) + ".bak"):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            continue
    return None


def _patrol_checklist():
    mod = _b6_mod()
    if mod is None:
        return None
    if _PATROL_CHECKLIST[0] is None:
        data = _load_state_json("patrol_checklist.json")
        try:
            _PATROL_CHECKLIST[0] = mod.PatrolChecklist.from_dict(data) \
                if isinstance(data, dict) else mod.PatrolChecklist()
        except Exception:
            # corrupt checklist: rebuild from an empty round, never
            # block patrol on a broken state file
            _PATROL_CHECKLIST[0] = mod.PatrolChecklist()
        if _PATROL_CHECKLIST[0].entries:
            _PATROL_NEEDS_REFRESH[0] = False  # resume persisted round
    return _PATROL_CHECKLIST[0]


def _non_iphone_gate():
    mod = _b6_mod()
    if mod is None:
        return None
    if _NON_IPHONE_GATE[0] is None:
        data = _load_state_json("non_iphone_gate.json")
        try:
            _NON_IPHONE_GATE[0] = mod.NonIPhoneHourGate.from_dict(data) \
                if isinstance(data, dict) else mod.NonIPhoneHourGate()
        except Exception:
            _NON_IPHONE_GATE[0] = mod.NonIPhoneHourGate()
        # room_state board fields are a second copy of the stop
        # record: re-import any still-active stop the gate file lost
        now = time.time()
        for rk, st in list(globals().get("room_state", {}).items()):
            if not isinstance(st, dict):
                continue
            until = st.get("period_skip_until") or 0
            if st.get("non_iphone_category") in ("other_phone", "其他手机"):
                continue  # 其他手机旧整小时停巡不恢复导入
            if until > now and st.get("non_iphone_category"):
                _NON_IPHONE_GATE[0].record_stop(
                    st.get("name") or rk, st["non_iphone_category"],
                    st.get("non_iphone_prize") or "", now, until=until)
    return _NON_IPHONE_GATE[0]


def _peer_dedup():
    mod = _b6_mod()
    if mod is None:
        return None
    if _PEER_DEDUP[0] is None:
        data = _load_state_json("peer_dedup.json")
        try:
            _PEER_DEDUP[0] = mod.PeerDedup.from_dict(data) \
                if isinstance(data, dict) else mod.PeerDedup()
        except Exception:
            _PEER_DEDUP[0] = mod.PeerDedup()
    return _PEER_DEDUP[0]


def _save_patrol_state():
    if _b6_mod() is None:
        return
    try:
        if _PATROL_CHECKLIST[0] is not None:
            _atomic_json(_state_path("patrol_checklist.json"),
                         _PATROL_CHECKLIST[0].to_dict())
        if _NON_IPHONE_GATE[0] is not None:
            _atomic_json(_state_path("non_iphone_gate.json"),
                         _NON_IPHONE_GATE[0].to_dict())
        if _PEER_DEDUP[0] is not None:
            _atomic_json(_state_path("peer_dedup.json"),
                         _PEER_DEDUP[0].to_dict())
    except Exception:
        pass


def _patrol_counts_text(cl):
    c = cl.counts()
    return (f"应看{c['should']} 已看{c['seen']} 暂缓{c['deferred']} "
            f"漏点{c['missed']} 待看{c['pending']} "
            f"对账{'ok' if c['reconciled'] else 'MISMATCH'}")


def _patrol_entry_for(cl, room):
    """Checklist entry by exact name, else by room_key variant."""
    e = cl.get(room)
    if e is not None:
        return e
    rk = room_key(room)
    for entry in cl.entries:
        if room_key(entry.room) == rk:
            return entry
    return None


def _patrol_followed_marks(rooms):
    """[(name, followed)] for checklist intake: only followed rooms
    enter (6.1); pseudo/short/bottom-marker names never enter."""
    out = []
    seen_keys = set()
    for name, _ax, _ay in rooms or []:
        if is_pseudo_room(name) or len(name) < 2 or "没有更多" in name:
            continue
        rk = room_key(name)
        if rk in seen_keys:
            continue
        seen_keys.add(rk)
        out.append((name, bool(is_followed(name))))
    return out


def _patrol_begin_round(rooms, now):
    """Begin a checklist round after the one refresh (6.1).  Rooms
    already known under a name variant are not duplicated."""
    cl = _patrol_checklist()
    _PATROL_ROUND_SEQ[0] += 1
    round_id = f"patrol-{int(now)}-{_PATROL_ROUND_SEQ[0]}"
    cl.begin_round(_patrol_followed_marks(rooms), round_id, now,
                   refresh_done=True)
    _PATROL_NEEDS_REFRESH[0] = False
    _PATROL_FLIP_BUDGET[0] = 0
    _save_patrol_state()
    alog("列表页", "巡房清单",
         f"新一轮{round_id} 刷新一次建清单 {_patrol_counts_text(cl)}")
    return cl


def _patrol_merge_screen(rooms, now):
    """Mid-round list read: merge new live rooms, never refresh or
    restart the round, never reset known states (6.1)."""
    cl = _patrol_checklist()
    known = {room_key(e.room) for e in cl.entries}
    marks = [(n, f) for n, f in _patrol_followed_marks(rooms)
             if room_key(n) not in known]
    added = cl.merge_screen(marks, now)
    if added:
        _save_patrol_state()
    return added


def _patrol_apply_peer(now):
    """Sync peer claim/seen-clear/deferred/expired (kept separate)
    into the checklist and the 120s PeerDedup (6.1/6.3).  Peer
    prize skips import into the hour gate (dual-device stop)."""
    mod = _b6_mod()
    if mod is None:
        return
    cl = _patrol_checklist()
    dedup = _peer_dedup()
    peer = COORD_PEER[0] if "COORD_PEER" in globals() else None
    if not peer:
        return
    peer_device = peer.get("device") or "peer"
    for name, rec in (peer.get("patrol_checks") or {}).items():
        if not isinstance(rec, dict):
            continue
        if rec.get("claimed_at"):
            dedup.claim(name, peer_device, rec["claimed_at"])
            if rec.get("expired"):
                dedup.expire_claim(name)
        if rec.get("seen_clear_at"):
            dedup.mark_seen_clear(name, peer_device,
                                  rec["seen_clear_at"],
                                  result=rec.get("result") or "")
        if rec.get("deferred_at"):
            dedup.mark_deferred(name, peer_device, rec["deferred_at"])
    for name, ts in (peer.get("recent_checks") or {}).items():
        if ts and name not in (peer.get("patrol_checks") or {}):
            dedup.claim(name, peer_device, ts)
    if COORD is not None and hasattr(COORD, "peer_patrol_state"):
        for entry in list(cl.entries):
            if entry.state == mod.SEEN:
                continue
            st = COORD.peer_patrol_state(room_key, entry.room, peer, now)
            kind = st.get("kind")
            if kind == "claimed" and st["claimed_at"] > entry.peer_claim_at:
                cl.apply_peer(entry.room, "claimed", st["claimed_at"],
                              current_now=now)
            elif kind == "seen_clear" and \
                    st["seen_clear_at"] > entry.peer_seen_at:
                _rst = room_state.get(room_key(entry.room), {})
                cl.apply_peer(entry.room, "seen_clear",
                              st["seen_clear_at"],
                              result=st.get("result") or "",
                              current_now=now,
                              prize=_rst.get("last_prize_type") or "",
                              draw=_rst.get("last_draw_at") or 0,
                              host=entry.room)
            elif kind == "stale_seen_clear":
                # 300秒前看清已过期: 不计已看, 认领仅暂缓过期重回待看
                cl.apply_peer(entry.room, "seen_clear",
                              st["seen_clear_at"], current_now=now)
            elif kind == "deferred" and \
                    st["deferred_at"] > entry.peer_deferred_at:
                cl.apply_peer(entry.room, "deferred", st["deferred_at"])
            elif kind == "expired":
                cl.apply_peer(entry.room, "expired", now)
    gate = _non_iphone_gate()
    for rk, until in (peer.get("prize_skips") or {}).items():
        if until and until > now:
            # 共享停巡同步: 门记录+共享跳过+下次扫描封顶+看板字段同值
            gate.record_stop(rk, "peer_non_iphone", "", now, until=until)
            prize_skip_until[rk] = max(prize_skip_until.get(rk, 0), until)
            _st = room_state.get(rk)
            if isinstance(_st, dict):
                _st["period_skip_until"] = until
                if (_st.get("next_scan_at") or 0) > until:
                    _st["next_scan_at"] = until
                _st.setdefault("board_note",
                               f"本小时非iPhone停巡到{iso(until)[11:16]}")
    # 对方队列奖品发现也共用停巡记录(读清奖品才触发)
    for _q in peer.get("queue") or []:
        if _q.get("room") and _q.get("prize") and _q.get("draw", 0) > now:
            # 例外窗内对方已排队的明确非原范围奖品, 是对方按>门槛放行的轮,
            # 不在本机记整小时停巡, 否则供给扩了巡房却被停掉。
            if afternoon_value_active() and explicit_non_target_product(_q["prize"]):
                continue
            if mod.prize_category(_q["prize"], room=_q["room"]) == "other_phone":
                # 对方队列其他手机在范围内: 不在本机记整小时停巡,
                # 只暂缓到该轮开奖后恢复巡房
                _clear_hour_stop_for_other_phone(
                    _q["room"], now,
                    _other_phone_resume_at(now, _q.get("draw")))
                continue
            gate.record_discovery(_q["room"], _q["prize"], now,
                                  read_clear=True, source="peer_queue")
    cl.expire_peer_claims(now)
    _save_patrol_state()


def _gate_stop_until(room, now):
    gate = _non_iphone_gate()
    if gate is None:
        return 0.0
    return max(gate.stop_until(room, now),
               gate.stop_until(room_key(room), now))


def _write_non_iphone_board_fields(room, category, prize_display,
                                   until, now):
    """Board annotation fields (WIRED-board card 4): write both the
    non_iphone_* set the board reads first and the period_skip_*
    set it falls back to, plus the prize_change event, one value."""
    mod = _b6_mod()
    label = (mod.CATEGORY_LABELS.get(category, category)
             if mod is not None else category)
    if category == "other_product" and prize_display:
        label = prize_display
    note = f"本小时奖品{label}，停巡到{iso(until)[11:16]}"
    rk, st = _rstate(room)
    st["non_iphone_category"] = label
    st["non_iphone_until"] = iso(until)
    st["non_iphone_prize"] = prize_display
    st["non_iphone_at"] = now
    st["period_skip_until"] = until
    st["period_skip_product"] = prize_display
    st["period_skip_at"] = now
    st["board_note"] = note
    prize_skip_until[rk] = until
    _record_prize_seen(room, st, prize_display, skip_until=until,
                       board_note=note)
    save_room_state()
    return note


def _hour_stop_exempt_category(cat):
    """在范围内奖品不记整小时停巡: iPhone/MacBook/平板既有豁免,
    其他手机(红米等低价值手机)2027-01-02探活补: 彩虹红米轮曾
    触发停巡到15:00整点, 可能漏同房后续iPhone轮。"""
    return cat in ("iphone", "macbook", "tablet", "other_phone")


def _other_phone_resume_at(now, draw_epoch=None):
    """其他手机轮只暂缓到本轮开奖后30秒恢复巡房读下一轮;
    开奖时刻读不到给120秒短复查, 不整小时停巡。"""
    try:
        draw = float(draw_epoch or 0)
    except (TypeError, ValueError):
        draw = 0.0
    if draw > now:
        return min(draw + 30, now + 3630)  # 倒计时误读不拖过1小时
    return now + 120


def _clear_hour_stop_for_other_phone(room, now, resume_at):
    """当前读清其他手机: 清掉已有整小时停巡(门记录/看板字段/
    共享跳过), 下次巡房只暂缓到resume_at(开奖后), 不拖到整点。"""
    gate = _non_iphone_gate()
    if gate is not None and hasattr(gate, "stops"):
        gate.stops.pop(room, None)
        gate.stops.pop(room_key(room), None)
    rk, st = _rstate(room)
    for _f in ("non_iphone_category", "non_iphone_until",
               "non_iphone_prize", "non_iphone_at",
               "period_skip_product", "period_skip_at", "board_note"):
        st.pop(_f, None)
    st["period_skip_until"] = 0
    prize_skip_until.pop(rk, None)
    st["next_scan_at"] = resume_at
    nobag_until[rk] = resume_at
    save_room_state()
    _save_patrol_state()
    return resume_at


def _record_non_iphone_gate(room, prize_text, prize_display=None,
                            read_clear=True, draw_epoch=None):
    """6.2 full-stop trigger at the moment the prize segment is
    read clear: explicit non-target categories stop new patrol
    for this clock hour; in-scope prizes (incl. other phones)
    never hour-stop; queued rounds are never deleted."""
    mod = _b6_mod()
    if mod is None or not read_clear:
        return False
    gate = _non_iphone_gate()
    now = time.time()
    display = prize_display or clean_prize_name(prize_text) or prize_text
    _cat = mod.prize_category(prize_text, room=room)
    if _cat == "iphone":
        note_iphone_room(room, display, now)  # 本小时iPhone房监控计数
    if _cat == "other_phone":
        # 其他手机在范围内: 不整小时停巡, 只暂缓到本轮开奖后恢复
        _st = room_state.get(room_key(room), {})
        _resume = _other_phone_resume_at(
            now, draw_epoch or _st.get("last_draw_at"))
        _clear_hour_stop_for_other_phone(room, now, _resume)
        alog(room, "巡房清单",
             f"其他手机({display})在范围内不整小时停巡, "
             f"开奖后恢复巡房读下一轮 resume={iso(_resume)[11:19]}")
        return False
    if afternoon_value_eligible(prize_text, prize_text, display)[0]:
        return False  # 例外窗>门槛奖品可抽, 不记整小时停巡
    if high_value_eligible(prize_text, prize_text, display)[0]:
        return False  # 新口径>4000可抽(iPhone房<5), 不记整小时停巡
    _existing = gate.stop_record(room, now)
    if _existing and _existing.get("category") == \
            mod.prize_category(prize_text, room=room) and \
            room_state.get(room_key(room), {}).get(
                "non_iphone_prize") == display:
        return True  # same stop already recorded this hour
    _trig, _rec = gate.record_discovery(room, prize_text, now,
                                        read_clear=True, source="discovery")
    if not _trig:
        # iPhone read after a stop expired: missed-iPhone cost count
        cat = mod.prize_category(prize_text, room=room)
        if cat == "iphone":
            st = room_state.get(room_key(room), {})
            secs_hint = st.get("_last_secs")
            if gate.note_iphone_after_stop(
                    room, now,
                    too_late=secs_hint is not None and secs_hint < 25):
                alog(room, "巡房清单",
                     "non_iphone_stop_missed_iphone: 停巡整点解除后"
                     "首巡发现iPhone已太紧, 记代价计数"
                     f"{gate.missed_iphone_count}")
                _save_patrol_state()
        return False
    rec = gate.stop_record(room, now)
    note = _write_non_iphone_board_fields(
        room, rec["category"], display, rec["until"], now)
    # 下次扫描与停巡同值封顶整点, 不被其他冷却max跨整点
    _rk2, _st2 = _rstate(room)
    _st2["next_scan_at"] = rec["until"]
    nobag_until[_rk2] = rec["until"]
    save_room_state()
    _save_patrol_state()
    alog(room, "巡房清单",
         f"奖品明确非iPhone({display}/{rec['category']}), {note}; "
         f"只停新巡查, 已排队{len([q for q in queue if room_key(q.get('room', '')) == room_key(room)])}轮保留返房")
    coord_publish("非iPhone停巡到整点", force=True)
    return True


def _patrol_defer_blockers(cl, rooms, now):
    """Mark every currently-blocked pending room deferred with a
    reason and a retry time (6.1: deferred reason is mandatory,
    cooldown rooms go last).  Returns True if anything changed."""
    mod = _b6_mod()
    gate = _non_iphone_gate()
    dedup = _peer_dedup()
    changed = False
    for entry in list(cl.entries):
        if entry.state not in (mod.PENDING, mod.DEFERRED):
            continue
        if entry.state == mod.DEFERRED and entry.cooldown_until > now:
            # hour-stop removed (e.g. tablet fix): revive at once
            if entry.reason == "non_iphone_this_hour" and not _gate_stop_until(entry.room, now) and room_next_scan(entry.room) <= now:
                entry.state, entry.reason, entry.updated_at = mod.PENDING, "", now
                entry.cooldown_until = entry.next_retry_at = 0.0
                changed = True
            else:
                continue
        name = entry.room
        reason = None
        until = 0.0
        user_named = any(
            room_key(q.get("room", "")) == room_key(name)
            and q.get("shared_from") == "user" for q in queue)
        known_next = any(
            room_key(q.get("room", "")) == room_key(name)
            and q.get("draw", 0) > now for q in queue)
        guarding_room = bool(GUARD and room_key(
            (GUARD or {}).get("room", "")) == room_key(name))
        gate_until = _gate_stop_until(name, now)
        if any(s in name for s in skip_set) or "正在" in name:
            reason, until = "skip_room", mod.next_hour_boundary(now)
        elif any(room_key(name) == k and now < v
                 for (k, _dr), v in list(YIELD_SUPPRESS.items())):
            reason = "yield_suppress"
            until = max(v for (k, _dr), v in YIELD_SUPPRESS.items()
                        if room_key(name) == k)
        elif gate_until and not (user_named or known_next or guarding_room):
            # 主动巡查停; 已排/已守/点名/已知下一轮执行不受影响
            reason, until = "non_iphone_this_hour", gate_until
        elif _identity_unknown_until(name) > now and not (
                user_named or known_next or guarding_room):
            # 身份读不清暂缓到整点; 点名/已知下一轮/守房不受影响
            reason, until = ("identity_unknown_this_hour",
                             _identity_unknown_until(name))
        elif room_next_scan(name) > now:
            reason = ("non_iphone_this_hour" if gate_until
                      else "cooldown")
            until = room_next_scan(name)
            if gate_until:
                until = min(until, gate_until)  # 冷却不跨整点
        elif COORD is not None and hasattr(COORD, "peer_nobag_until") \
                and COORD.peer_nobag_until(
                    room_key, name, COORD_PEER[0], now) > now:
            reason = "peer_cooldown"
            until = COORD.peer_nobag_until(
                room_key, name, COORD_PEER[0], now)
        elif COORD is not None and \
                hasattr(COORD, "peer_prize_skip_until") and \
                COORD.peer_prize_skip_until(
                    room_key, name, COORD_PEER[0], now) > now:
            reason = "non_iphone_this_hour"
            until = COORD.peer_prize_skip_until(
                room_key, name, COORD_PEER[0], now)
        elif known_far_round(name, now):
            reason = "queued_far_round"
            draws = [q["draw"] - effective_return_lead(
                        q, CFG.get("return_lead_s", 180))
                     for q in list(queue) + list(COORD_SHADOW)
                     if room_key(q.get("room", "")) == room_key(name)
                     and q.get("draw", 0) > now]
            until = min(draws) if draws else now + 300
        else:
            dec = dedup.decision(name, COORD_ID, now)
            peer_blocked = dec["blocked"]
            if not peer_blocked and COORD is not None and \
                    hasattr(COORD, "peer_recently_checked"):
                peer_blocked = COORD.peer_recently_checked(
                    room_key, name, COORD_PEER[0], now, within=120)
            if peer_blocked:
                if dec["reason"] == "peer_seen_clear":
                    _chk = dedup.checks.get(name)
                    cl.apply_peer(name, "seen_clear",
                                  _chk.seen_clear_at if _chk else now,
                                  result="peer_seen_clear_120s",
                                  current_now=now, host=name)
                    changed = True
                    continue
                reason = "peer_claimed_unseen"
                claim_at = (dedup.checks.get(name).claim_at
                            if dedup.checks.get(name) else now)
                until = claim_at + mod.DEDUP_WITHIN_S
        if reason:
            cl.mark_deferred(name, now, reason=reason,
                             cooldown_until=max(until, now + 5))
            changed = True
    if changed:
        _save_patrol_state()
    return changed


# 只有看清才计已看: joined/queued/nobag/skip/already/readonly
# 证明面板读清; fail/retry_queue没看清不计已看。
_PATROL_SEEN_RESULTS = {"joined", "joined_unknown", "queued", "nobag", "host_ended",
                        "skip", "already", "readonly"}
_PATROL_DEFERRED_RESULTS = {"skip_claimed": 60, "patrol_deadline": 30, "read_gap_unknown": 120, "read_timeout_unknown": 120,
                            "gap_pause": 300, "low_gate_deferred": 120,
                            "retry_queue": 60, "uncertain": 120}
_PATROL_MISSED_RESULTS = {"ui_unresolved", "ui_unresolved_list",
                          "wrong_room", "room_blocked", "panelfail",
                          "fail"}


def _patrol_mark_result(room, result):
    """Map a check_room result onto the checklist and publish the
    peer state separately: seen-clear / deferred / claim-expired
    are distinct coord marks (6.1).  Guarding interrupts the round;
    it resumes after the guard, never restarts."""
    mod = _b6_mod()
    if mod is None:
        return
    now = time.time()
    cl = _patrol_checklist()
    entry = _patrol_entry_for(cl, room)
    prize = (room_state.get(room_key(room), {})
             .get("last_prize_type") or "")
    if entry is not None:
        _rst = room_state.get(room_key(room), {})
        if result in _PATROL_SEEN_RESULTS:
            cl.mark_seen(entry.room, now, result=result, prize=prize,
                         read_clear=True,
                         draw=_rst.get("last_draw_at") or 0,
                         host=entry.room)
        elif result == "wrong_room" and int(getattr(entry, "attempts", 0) or 0) == 0:
            # 2026-12-30用户批准: 进房页面不对已截图(entry-wrong-page), 只重试一次;
            # 第一次先去下一间, 1分钟后再回来, 不在一间耗90秒(刘媛媛13:48实测)。
            entry.attempts = 1
            cl.mark_deferred(entry.room, now, reason="wrong_room_retry60",
                             cooldown_until=now + 60)
        elif result in _PATROL_DEFERRED_RESULTS:
            _cd = now + _PATROL_DEFERRED_RESULTS[result]
            if result == "uncertain":
                # dot141刘南希: 面板已读清奖品不确定, 继承绝对
                # uncertain_until(draw+30), 不被120秒重试覆盖
                _cd = max(_cd, _rst.get("uncertain_until") or 0,
                          _rst.get("next_scan_at") or 0)
            cl.mark_deferred(
                entry.room, now, reason=result, cooldown_until=_cd)
        elif result == "room_blocked" and \
                _identity_unknown_until(entry.room) > now:
            # 暂缓到整点记deferred不记missed: 不拖住整遍巡房,
            # 也不冒充已看; 新一轮清单由暂缓判断继续拦到整点。
            cl.mark_deferred(
                entry.room, now,
                reason="identity_unknown_this_hour",
                cooldown_until=_identity_unknown_until(entry.room))
        else:
            cl.mark_missed(entry.room, now,
                           reason=result or "unknown_result",
                           retry_after_s=120)
        if result in ("joined", "joined_unknown"):
            cl.interrupt_for_guard()
        _save_patrol_state()
        alog(room, "巡房清单",
             f"结果{result} {_patrol_counts_text(cl)}")
    if COORD is not None:
        try:
            if result in _PATROL_SEEN_RESULTS and \
                    hasattr(COORD, "mark_patrol_seen_clear"):
                COORD.mark_patrol_seen_clear(
                    COORD_ID, room_key, room, result=result, now=now)
            elif result in _PATROL_DEFERRED_RESULTS and \
                    hasattr(COORD, "mark_patrol_deferred"):
                COORD.mark_patrol_deferred(
                    COORD_ID, room_key, room, result=result, now=now)
            elif hasattr(COORD, "mark_patrol_deferred"):
                # missed: not read clear; defer + expire our claim so
                # the peer is free to look (claim != seen-clear)
                COORD.mark_patrol_deferred(
                    COORD_ID, room_key, room, result=result, now=now)
                if hasattr(COORD, "expire_patrol_claim"):
                    COORD.expire_patrol_claim(
                        COORD_ID, room_key, room, now=now)
        except Exception:
            pass


def _patrol_interrupt_for_guard():
    if _b6_mod() is None:
        return
    cl = _patrol_checklist()
    if cl.entries and not cl.counts()["complete"] \
            and not cl.guard_interrupted:
        cl.interrupt_for_guard()
        _save_patrol_state()
        alog("列表页", "巡房清单",
             f"守房/返房中断巡房 {_patrol_counts_text(cl)} 守完续巡不重头")


def _patrol_resume_after_guard():
    if _b6_mod() is None:
        return
    cl = _patrol_checklist()
    if cl.guard_interrupted:
        cl.resume_after_guard()
        _save_patrol_state()
        alog("列表页", "巡房清单",
             f"守完接着巡 {_patrol_counts_text(cl)}")


def _pick_patrol_candidate_b6(rooms, now, flips_exhausted=False):
    """One selection step on the current screen.  Returns a dict:
    visit(cand) / need_flip / wait_cooldown / round_done, always
    with counts and the empty-scan reason when nothing is picked."""
    mod = _b6_mod()
    cl = _patrol_checklist()
    _patrol_merge_screen(rooms, now)
    _patrol_apply_peer(now)
    _patrol_defer_blockers(cl, rooms, now)
    coords = {}
    for name, ax, ay in rooms or []:
        coords.setdefault(room_key(name), (name, ax, ay))
    for _ in range(len(cl.entries) + 2):
        dec = cl.next_room(now)
        if dec["action"] == "visit":
            hit = coords.get(room_key(dec["room"]))
            if hit is not None and hit[2] <= 1380:
                return {"action": "visit", "cand": hit,
                        "counts": cl.counts()}
            if not flips_exhausted:
                return {"action": "need_flip", "room": dec["room"],
                        "empty_reason": mod.EMPTY_TEMPORARILY_UNABLE,
                        "counts": cl.counts()}
            cl.mark_missed(
                dec["room"], now,
                reason="bottom_row_unreachable" if hit
                else "not_on_screen")
            _save_patrol_state()
            continue
        if dec["action"] in ("wait_cooldown", "temporarily_unable"):
            # 900秒以上长暂缓/漏点也不算整遍完成、不刷新新轮:
            # 本次暂时无法继续, 到下次处理时间续巡同一清单。
            return {"action": dec["action"],
                    "wait_until": dec["wait_until"],
                    "empty_reason": dec.get("empty_reason")
                    or mod.EMPTY_NO_ROOM,
                    "counts": cl.counts()}
        if dec["action"] == "guard_first":
            return {"action": "guard_first",
                    "empty_reason": mod.EMPTY_GUARD_INTERRUPT,
                    "counts": cl.counts()}
        if dec["action"] == "round_done":
            # 全部看清或漏点重试用尽暂缓本遍都收尾换新清单;
            # 后者complete=False, empty_reason分开记不冒充已看。
            return {"action": "round_done",
                    "empty_reason": dec.get("empty_reason")
                    or mod.EMPTY_ROUND_COMPLETE,
                    "counts": cl.counts()}
        return {"action": "temporarily_unable",
                "wait_until": dec.get("wait_until") or now + 120,
                "empty_reason": cl.empty_scan_reason(now),
                "counts": cl.counts()}
    return {"action": "temporarily_unable", "wait_until": now + 120,
            "empty_reason": cl.empty_scan_reason(now),
            "counts": cl.counts()}


def _patrol_main_b6(rooms, d):
    """Batch6 main-loop patrol step: refresh once per round, merge
    screens while flipping, visit checklist rooms in order, wait
    legitimately on cooldown, log empty-scan reason + four counts.
    Returns True when the main loop should continue."""
    mod = _b6_mod()
    cl = _patrol_checklist()
    now = time.time()
    # 整遍超时收尾(2026-12-29实测: 09:37一遍卡到16:48, 漏点2间
    # not_on_screen每120秒无限重试, 永不换新清单, 下午0参加):
    # 超30分钟未走完且没守房、队列无近轮返房时, 记下未看完收尾
    # 换新清单; 漏点不冒充已看, 新一遍重新发现再看。
    _round_age = now - cl.started_at if cl.started_at else 0
    _blocked0, _nxt0, _to0 = patrol_deadline(
        queue, now, CFG["return_lead_s"])
    stale = bool(cl.started_at and _round_age > 600
                 and not GUARD and not load_possibly_joined()
                 and not _blocked0)
    if stale and not cl.counts()["complete"]:
        alog("列表页", "巡房清单",
             f"整遍超时收尾 轮龄{_round_age:.0f}秒未走完, 换新清单 "
             f"{_patrol_counts_text(cl)}")
    # a complete-looking round first flips/merges the screens below
    # once (rooms under the fold are not in the checklist yet);
    # only then is it really complete and refreshed as a new round
    _complete = cl.counts()["complete"] and \
        _PATROL_FLIP_BUDGET[0] >= 12
    if _PATROL_NEEDS_REFRESH[0] or not cl.entries or stale \
            or _complete:
        if cl.entries and cl.counts()["round_done"]:
            alog("列表页", "巡房清单",
                 f"整遍收尾 empty_reason="
                 f"{mod.EMPTY_ROUND_COMPLETE if cl.counts()['complete'] else getattr(mod, 'EMPTY_ROUND_DONE_MISSED_FINAL', 'round_done_missed_final')} "
                 f"漏点用尽{cl.counts().get('missed_final', 0)}间暂缓本遍 "
                 f"{_patrol_counts_text(cl)}")
            alog("列表页", "供给",
                 f"巡房供给 确认在播{cl.counts().get('total', len(cl.entries))}间 "
                 f"{_patrol_counts_text(cl)}")
            _elapsed = now - (cl.started_at or now)
            if _elapsed < 120:
                # pace very short rounds legitimately instead of
                # refreshing the list in a tight loop
                wait_for_patrol_queue(120 - _elapsed)
                return True
        # refresh the followed-live list exactly once, then begin
        scroll_to_top()
        swipe(360, 500, 360, 1300)
        time.sleep(3)
        rooms, d = list_rooms()
        if not is_live_list(d) and not rooms:
            alog("列表页", "巡房清单",
                 f"刷新后列表没读清 empty_reason={mod.EMPTY_NOT_READ_CLEAR}")
            wait_for_patrol_queue(15)
            return True
        if any("你关注的人暂未开播" in t for t in texts(d)) \
                and not rooms:
            alog("列表页", "巡房清单",
                 f"无人在播 empty_reason={mod.EMPTY_NOBODY_LIVE} "
                 f"{_patrol_counts_text(cl)}")
            time.sleep(60)
            navigate_to_list()
            return True
        cl = _patrol_begin_round(rooms, time.time())
    _patrol_resume_after_guard()
    flips = 0
    last_sig = None
    while True:
        now = time.time()
        _blocked, _nxt, _to = patrol_deadline(
            queue, now, CFG["return_lead_s"], peer=refresh_patrol_peer())
        if _blocked:
            _patrol_interrupt_for_guard()
            return True
        sel = _pick_patrol_candidate_b6(
            rooms, now,
            flips_exhausted=_PATROL_FLIP_BUDGET[0] >= 12)
        if sel["action"] == "visit":
            name, ax, ay = sel["cand"]
            visited_at[room_key(name)] = now  # record only, no filter
            try:
                r = check_room(name, ax, ay)
                alog(name, "查房结果", r)
            except Exception as e:
                alog(name, "执行异常",
                     f"{e}\n{traceback.format_exc()[-500:]}")
                _patrol_mark_result(name, "ui_unresolved")
                if GUARD or load_possibly_joined():
                    _patrol_interrupt_for_guard()
                    return True
                try:
                    navigate_to_list()
                except Exception:
                    pass
            return True
        if sel["action"] in ("need_flip", "wait_cooldown",
                             "temporarily_unable", "round_done") and \
                _PATROL_FLIP_BUDGET[0] < 12 and flips < 6:
            # list rooms below the fold enter the checklist by
            # flipping and merging screens (never by refreshing);
            # a round is not done and cooldown is not waited out
            # until the screens below have been merged once
            sig = tuple(r[0] for r in rooms)
            at_bottom = any(k in t for t in texts(d) for k in
                            ("暂时没有更多", "没有更多了", "暂无更多"))
            if at_bottom or (flips > 0 and sig == last_sig):
                _PATROL_FLIP_BUDGET[0] = 12
                continue
            last_sig = sig
            alog("列表页", "巡房清单",
                 f"上滑并入下一屏(轮中不刷新不重头) "
                 f"{_patrol_counts_text(cl)}")
            swipe(360, 1200, 360, 500)
            time.sleep(3)
            flips += 1
            _PATROL_FLIP_BUDGET[0] += 1
            rooms, d = list_rooms()
            if not is_live_list(d) and not rooms:
                alog("列表页", "巡房清单",
                     "翻屏后列表没读清 empty_reason="
                     f"{mod.EMPTY_NOT_READ_CLEAR} "
                     f"{_patrol_counts_text(cl)}")
                navigate_to_list()
                return True
            continue
        if sel["action"] in ("wait_cooldown", "temporarily_unable"):
            wait_s = max(1.0, _all_cooldown_wait_s(sel["wait_until"], now, [q["draw"] for q in queue]))
            _full_wait_s = wait_s
            if sel["action"] == "wait_cooldown":
                # 已有看完的房时不能睡到冷却房到期: 封顶到整遍超时点
                # 醒来换新清单复巡已看房(2027-01-02 20:22实测漏轮:
                # seen2+刘南希冷却到21:00, 真睡2275秒绕过600秒收尾)。
                # 全部冷却、无已看房时_seen_repatrol_wait_s原样返回,
                # 保留dot142真睡。队列返房打断在等待循环内不变。
                wait_s = max(1.0, _seen_repatrol_wait_s(
                    wait_s, (sel.get("counts") or {}).get("seen", 0),
                    cl.started_at, now))
            alog("列表页", "巡房清单",
                 f"{'本次暂时无法继续(非整遍完成)' if sel['action'] == 'temporarily_unable' else '只剩冷却房'} "
                 f"empty_reason={sel.get('empty_reason')} "
                 f"下次处理{iso(sel['wait_until'])} "
                 f"合法等待{wait_s:.0f}秒"
                 f"{f'(已看房待复巡,封顶自{_full_wait_s:.0f}秒)' if wait_s < _full_wait_s else ''} "
                 f"{_patrol_counts_text(cl)}")
            _defer_reasons=[getattr(e,"reason",None) for e in cl.entries
                            if getattr(e,"state",None)=="deferred"]
            _all_cd=_explicit_all_cooldown(
                sel["action"], len(queue), _defer_reasons,
                ui_streak=ui_unresolved_streak[0],
                empty_reason=sel.get("empty_reason"))
            if probe_no_progress(rooms, legit_wait=True, all_cooldown=_all_cd):
                return True
            # 真睡到最早冷却截止/返房点: 空队列也不提前返回空转
            wait_for_patrol_queue(wait_s, full_wait=True)
            return True
        # round_done(全部看清) / guard_first
        alog("列表页", "巡房清单",
             f"本轮无房可去 empty_reason={sel.get('empty_reason')} "
             f"{_patrol_counts_text(cl)}")
        if sel["action"] == "guard_first":
            return True
        if not cl.counts()["round_done"]:
            # 还有待看/可重试漏点: 不刷新不重头, 合法等待后续巡
            wait_for_patrol_queue(30)
            return True
        # 整遍收尾(含漏点重试用尽暂缓本遍): 换新清单重新发现,
        # 漏点房下一遍再看, 不在本遍无限重试拖住其他房。
        _PATROL_NEEDS_REFRESH[0] = True
        _save_patrol_state()
        # pace rounds: a very short round waits legitimately so the
        # list is not refreshed in a tight loop
        elapsed = now - (cl.started_at or now)
        wait_for_patrol_queue(max(5.0, min(60.0, 60.0 - elapsed))
                              if elapsed < 60 else 5.0)
        return True


def _brush_device():
    dev = str(CFG.get("device_id") or globals().get("COORD_ID") or "")
    return "xiaomi" if any(k in dev.lower()
                           for k in ("xiaomi", "redmi")) else "huawei"


def _brush_state():
    mod = _b7_mod()
    if mod is None:
        return None
    if _BRUSH_STATE[0] is None:
        data = _load_state_json("brush_state.json")
        try:
            _BRUSH_STATE[0] = mod.BrushState.from_dict(data) \
                if isinstance(data, dict) else None
        except Exception:
            _BRUSH_STATE[0] = None
        if _BRUSH_STATE[0] is None:
            # first run: seed from the legacy browse timers so an
            # overdue golden brush / partly-done afternoon slot is
            # not lost in the switch-over
            st = mod.BrushState(device=_brush_device())
            now = time.time()
            last = load_last_browse_at()
            if last:
                credit = now - last
                if credit >= mod.GOLDEN_INTERVAL_S:
                    st.golden_pending = 1
                    st.golden_due_at = now + mod.stagger_offset_s(
                        st.device)
                elif credit > 0:
                    st.golden_credit_s = int(credit)
            gap = load_gap_browse_state()
            slot = mod.afternoon_slot(now_dt())
            if slot and gap.get("slot") == slot:
                st.slot = slot
                st.slot_done = min(mod.AFTERNOON_TARGET,
                                   int(gap.get("last_count") or 0))
            _BRUSH_STATE[0] = st
            _save_brush_state()
        _BRUSH_STATE[0].device = _brush_device()
    return _BRUSH_STATE[0]


def _save_brush_state():
    if _BRUSH_STATE[0] is not None:
        try:
            if not _atomic_json(_state_path("brush_state.json"), _BRUSH_STATE[0].to_dict()):
                raise OSError("brush checkpoint failed")
        except Exception:
            _BRUSH_FAIL_UNTIL[0] = float("inf")
            _alert("BRUSH_CHECKPOINT_FAILED")
            raise


def _brush_tick(now=None):
    """Accrue golden drawing time (7.1: one brush per full hour of
    drawing, persisted across restarts).  Night/afternoon/organize
    time never accrues; a long process gap is capped."""
    mod = _b7_mod()
    if mod is None:
        return
    now = time.time() if now is None else now
    last = _BRUSH_LAST_TICK[0]
    _BRUSH_LAST_TICK[0] = now
    if last is None or now <= last:
        return
    st = _brush_state()
    # 按有效抽奖时段切分累计, 长守房整段计入不漏时不封顶900;
    # 下午/01:30-03:00待命/03:00后整理区间不计入。
    if st.add_golden_interval(last, now):
        _save_brush_state()


def _brush_decide(guarding=False, now=None):
    mod = _b7_mod()
    if mod is None:
        return None
    now = time.time() if now is None else now
    _peer = (globals().get("COORD_PEER") or [None])[0]
    if COORD is not None and hasattr(COORD, "read_state"):
        try:
            _,_peer = COORD.peer_of(COORD.read_state(),COORD_ID)
            if not COORD.peer_alive(_peer,now):
                _peer = None
        except Exception:
            return {"action":"defer_peer","reason":"协同状态损坏","count":0}
    _peer_browsing = bool(_peer and ((_peer.get("doing") or "") in ("browse","brush","browsing") or "刷视频" in str(_peer.get("doing",""))))
    _peer_due = (_peer or {}).get("browse_due_at")
    return mod.decide_brush(now_dt(), _brush_state(), now,
                            guarding=guarding,
                            peer_browsing=_peer_browsing,
                            peer_due_at=_peer_due)



# --- batch4/5 wiring helpers (WIRING-MAP 3.2/4.2, CALIBERS 1.4) ---
# Switch off: every helper below is inert and call sites run their old
# code verbatim.  Switch on: entry.py/schedule.py decide, runner still
# executes tap/key/ocr/alert/persist with its existing functions.
_PROBE_TIMER = [None]          # entry.ProbeTimer singleton (4.4)
_UNCONFIRMED_TRACKER = [None]  # entry.UnconfirmedTracker, persisted
_NO_ICON_STATE = [None]        # {room|draw: NoIconReentry dict}, persisted
_LAST_ENTRY_DECISION = [None]   # last EntrySession frame_decision
_LAST_ENTRY_COUNT = [None]     # count_unreadable of last try_enter_room
_LAST_ENTRY_DEADLINE = [None]  # entry reread deadline (nameplate cap)
_LAST_IDENTITY_DECISION = [None]
_LAST_OCR_FRAME = [None]       # {request_id, room, ts} of last ocr frame
_LAST_UNREADABLE_FRAME = [None]  # frame key already counted (E7 refine)
_SUPPRESS_UNREADABLE_COUNT = [False]
_ENTERED_AT = {}               # room -> epoch entered (watch duration)
_LAST_LIST_TITLE = {}          # room -> list card title (list_alias)
_LAST_STAY_FRAME = [None]      # stay() final frame (after-draw read)
_READ_SCOPE = ContextVar("logical_read_scope", default=None)
_DISPATCH_DEADLINE = ContextVar("dispatch_deadline", default=None)
_ENTRY_DEADLINE = ContextVar("entry_deadline", default=None)


_PROBE_THREAD = [None]
_PROBE_STATE_PATH = None  # resolved lazily (STATE_DIR may be stubbed)


def _probe_state_path():
    return os.path.join(STATE_DIR, "probe_timer.json")


def _save_probe_timer():
    timer = _PROBE_TIMER[0]
    if timer is not None:
        try:
            _atomic_json(_probe_state_path(), timer.to_dict())
        except Exception:
            pass


def _probe_timer():
    mod = batch4_module()
    if mod is None:
        return None
    if _PROBE_TIMER[0] is None:
        state = {}
        try:
            with open(_probe_state_path(), encoding="utf-8") as fh:
                state = json.load(fh) or {}
        except Exception:
            state = {}
        _PROBE_TIMER[0] = mod.ProbeTimer.from_dict(state)
        if _PROBE_TIMER[0].process_start_at is None:
            _PROBE_TIMER[0].process_start_at = time.time()
    return _PROBE_TIMER[0]


def _probe_mark_first_jump():
    timer = _probe_timer()
    if timer is not None:
        timer.mark_first_jump(time.time())
        _save = globals().get("_save_probe_timer")
        if _save is not None:
            _save()
        _start = globals().get("_start_probe_thread")
        if _start is not None:
            _start()  # independent due check from first jump


def _probe_mark_progress():
    timer = _probe_timer()
    if timer is not None:
        timer.mark_progress(time.time())
        _save = globals().get("_save_probe_timer")
        if _save is not None:
            _save()


def _probe_legit_begin(kind):
    timer = _probe_timer()
    if timer is not None:
        timer.begin_legit_wait(time.time(), kind)
        _save = globals().get("_save_probe_timer")
        if _save is not None:
            _save()


def _probe_legit_end():
    timer = _probe_timer()
    if timer is not None:
        timer.end_legit_wait(time.time())
        _save = globals().get("_save_probe_timer")
        if _save is not None:
            _save()


def _start_probe_thread():
    """Batch4 4.4: independent due check registered at the first
    jump; it fires even while the main loop is blocked in entry or
    join, deducts legit waits, and only ever checks for a real
    unresponsive popup (batch2 decision governs closing)."""
    if batch4_module() is None or _PROBE_THREAD[0] is not None:
        return
    if globals().get("_PROBE_THREAD_DISABLED"):
        return

    def _loop():
        while True:
            timer = _probe_timer()
            if timer is None:
                return
            due = timer.due_in_s(time.time())
            if due is None:
                time.sleep(5)
                continue
            if due > 0:
                time.sleep(min(due, 5))
                continue
            try:
                probe_no_progress(None, legit_wait=False)
            except Exception:
                pass
            time.sleep(30)  # check-only reschedules; no busy loop

    th = threading.Thread(target=_loop, daemon=True,
                          name="probe-due-check")
    _PROBE_THREAD[0] = th
    th.start()


def _unconfirmed_tracker():
    mod = batch4_module()
    if mod is None:
        return None
    if _UNCONFIRMED_TRACKER[0] is None:
        state = {}
        try:
            with open(os.path.join(STATE_DIR, "unconfirmed_tracker.json"),
                      encoding="utf-8") as fh:
                state = json.load(fh) or {}
        except Exception:
            state = {}  # read failure: rebuild from empty (WIRING 0.2.3)
        _UNCONFIRMED_TRACKER[0] = mod.UnconfirmedTracker.from_dict(state)
    return _UNCONFIRMED_TRACKER[0]


def _save_unconfirmed_tracker():
    tracker = _UNCONFIRMED_TRACKER[0]
    if tracker is not None:
        try:
            _atomic_json(os.path.join(STATE_DIR,
                                      "unconfirmed_tracker.json"),
                         tracker.to_dict())
        except Exception:
            pass


def _record_unconfirmed_round(room, confirmed, draw_epoch=None,
                              joined=True, eligible=True):
    """4.4: two consecutive joined-but-unconfirmed rounds -> screenshot
    + alert + tell the user; never close Douyin, never interrupt the
    guard.  Same round / same fault never alerts twice."""
    tracker = _unconfirmed_tracker()
    if tracker is None:
        return None
    ctx = {}
    try:
        ctx = _ROUND.get() or {}
    except Exception:
        ctx = {}
    # Stable round identity (room@draw) so re-entry/restart of the
    # same round never double-counts; one stable fault key so the
    # same fault alerts once until a success clears it.
    round_id = ("%s@%d" % (room, int(draw_epoch))) if draw_epoch else (
        ctx.get("round_id") or "%s@%d" % (room, int(time.time())))
    dec = tracker.record_round(round_id, joined=joined,
                               confirmed=confirmed,
                               fault_key="unconfirmed",
                               eligible=eligible)
    _save_unconfirmed_tracker()
    if dec.get("alert"):
        diag_shot(room, "unconfirmed-2-rounds", force=True)
        _alert("UNCONFIRMED_2_ROUNDS", room=room,
               streak=dec.get("streak"), action=dec.get("action"))
        alog(room, "未确认报警",
             f"连续{dec.get('streak')}轮真正参加未确认, 已截图报警告诉用户, "
             f"不关抖音不打断守房")
    return dec


def _record_panel_fail_b4(room):
    """4.4: panel-open failures counted apart from unconfirmed rounds;
    at 2 only check+alert, never force-stop."""
    tracker = _unconfirmed_tracker()
    if tracker is None:
        return None
    dec = tracker.record_panel_fail()
    _save_unconfirmed_tracker()
    return dec


def _no_icon_key(room, expected=None):
    draw = (expected or {}).get("draw")
    return "%s|%s" % (room, int(draw) if draw else "patrol")


def _no_icon_state():
    if _NO_ICON_STATE[0] is None:
        try:
            with open(os.path.join(STATE_DIR, "no_icon_reentry.json"),
                      encoding="utf-8") as fh:
                _NO_ICON_STATE[0] = json.load(fh) or {}
        except Exception:
            _NO_ICON_STATE[0] = {}
    return _NO_ICON_STATE[0]


def _no_icon_reentry(room, expected=None):
    """5.5 NoIconReentry per room/round episode, persisted; the
    reentry and the return-retry share one quota of 1."""
    mod = batch5_module()
    if mod is None:
        return None, None
    key = _no_icon_key(room, expected)
    return key, mod.NoIconReentry.from_dict(_no_icon_state().get(key))


def _save_no_icon_reentry(key, tracker):
    if key is None or tracker is None:
        return
    _no_icon_state()[key] = tracker.to_dict()
    try:
        _atomic_json(os.path.join(STATE_DIR, "no_icon_reentry.json"),
                     _no_icon_state())
    except Exception:
        pass


def _clear_no_icon_episode(room, expected=None):
    """Icon found / cooldown recorded: episode closed, next visit gets
    a fresh quota (the shared quota is per episode, not forever)."""
    if batch5_module() is None:
        return
    key = _no_icon_key(room, expected)
    if _no_icon_state().pop(key, None) is not None:
        try:
            _atomic_json(os.path.join(STATE_DIR, "no_icon_reentry.json"),
                         _no_icon_state())
        except Exception:
            pass


def _no_icon_use_return_retry(room, expected):
    """5.5: return-retry consumes the same quota as no-icon reentry.
    True = quota was available (and is now used); batch5 off = True
    (old retry behaviour verbatim)."""
    key, tracker = _no_icon_reentry(room, expected)
    if tracker is None:
        return True
    ok = tracker.use_return_retry()
    _save_no_icon_reentry(key, tracker)
    return ok


class _LogicalReadScope:
    """4.3: one logical read = at most 2 requests total (first
    included).  Outer immediate rereads of the same question share
    the scope: after a failed logical read (502/timeout x2) further
    reads in the scope make zero requests instead of amplifying.
    A successful read closes that logical read; the next scheduled
    frame read in the scope starts a fresh budget (frames over time
    are new logical reads, retries of one frame are not)."""

    def __init__(self, logical_id, deadline=None):
        self.logical_id = logical_id
        self.deadline = deadline
        self.budget = None
        self.failed = False
        self._token = None

    def __enter__(self):
        self._token = _READ_SCOPE.set(self)
        return self

    def __exit__(self, *exc):
        _READ_SCOPE.reset(self._token)
        return False


def _logical_read_scope(logical_id, deadline=None):
    return _LogicalReadScope(logical_id, deadline=deadline)


def _run_logical_read(mod, request_fn):
    """Execute request_fn under the current scope / a fresh budget.
    Returns the frame dict; raises the original error on failure
    (502/timeout recorded unknown, blind tap never, unreadable
    count delta always 0)."""
    scope = _READ_SCOPE.get()
    if scope is not None and scope.failed:
        raise RuntimeError("logical_read_budget_exhausted:%s"
                           % scope.logical_id)
    if scope is not None:
        if scope.budget is None or scope.budget.done:
            scope.budget = mod.LogicalReadBudget(
                logical_id=scope.logical_id, deadline=scope.deadline)
        budget = scope.budget
    else:
        budget = mod.LogicalReadBudget(
            logical_id="ocr:%s" % uuid.uuid4().hex)

    def _attempt():
        try:
            return request_fn()
        except Exception:
            if budget.attempts < mod.LogicalReadBudget.MAX_ATTEMPTS:
                _left = (budget.deadline - time.time()
                         if budget.deadline else 2)
                if _left > 0:
                    _patrol_sleep(min(2, _left))
            raise

    result = mod.run_logical_read(_attempt, budget, now_fn=time.time)
    if result["ok"]:
        if budget.deadline and time.time() >= budget.deadline:
            # Gate-lock wait / HTTP overran the deadline: the late
            # frame must not drive the old action.
            if scope is not None:
                scope.failed = True
            raise TimeoutError("logical_read_stale_result")
        return result["result"]
    if scope is not None:
        scope.failed = True
    err = result.get("exception")
    raise err if err is not None else RuntimeError(
        "logical_read_failed:%s" % result.get("error"))


def followed_status(name):
    """4.2 three-state followed check: True = this account follows,
    False = explicitly not followed, None = eligibility unknown
    (followed_rooms empty/missing or strict-match module missing).
    Unknown is never treated as followed and never as unfollowed."""
    followed = CFG.get("followed_rooms")
    if not followed:
        return None
    # 2026-12-29实测修复: 列表标题/名片带日期后缀与截断是常态,
    # 精确相等把琦儿29号8.../王一楠-29L/郭小胖29日等已关注房全判
    # 未关注, 巡房清单只剩标题恰好完整相等的马帅归来一间, 09:10-
    # 09:48 discovered=0。改走coord核心名/关键字命中(完整关注名
    # 出现在标题/名片里即对上, 不简化关注名, 同款/旗舰/店仍拦)。
    if COORD is not None and hasattr(COORD, "followed_known"):
        return COORD.followed_known(room_key, name, followed)
    mod = batch4_module()
    if mod is not None:
        return any(mod.exact_name_match(name, entry) for entry in followed)
    return None


def _identity_phase():
    try:
        ctx = _ROUND.get() or {}
    except Exception:
        ctx = {}
    if ctx.get("identity_phase"):
        return ctx["identity_phase"]
    if ctx.get("protected"):
        return "recovering_guard"
    return "patrol"


def _queue_entry(room, prize, draw, **kw):
    """Queue entry; batch4 on also stores the list-title alias via
    queue_identity_record (alias only finds the card on return,
    identity still recognises the host name)."""
    entry = {"room": room, "prize": prize, "draw": draw,
             "found_at": iso()}
    if _unified is not None: _unified.bind_round_uid(entry)
    observation = kw.pop("observation",None)
    mod = batch4_module()
    if mod is not None:
        evidence = (globals().get("_LAST_IDENTITY_DECISION") or [None])[0] or {}
        if evidence.get("actual_host")==room and evidence.get("action") in ("continue_same","continue_actual"):
            entry.update(host=room,identity_proven=True)
        if CFG.get("batch5_enabled") is True and observation:
            entry["frames"]=[observation]
        alias = kw.pop("list_alias", None) or _LAST_LIST_TITLE.get(room)
        if alias and alias != room:
            entry.update(mod.queue_identity_record(room, alias, draw))
            entry["found_at"] = iso()
    entry.update(kw)
    return entry


def _known_rounds(rounds, peer=None, in_place=False, peer_claimed_fn=None):
    """5.1/5.4 known-rounds supply: every entry annotated with
    eligible three-state (True/False/None, unknown still blocks) and
    peer_claimed (a peer-claimed top round still blocks; entries are
    annotated, never filtered out)."""
    if peer is None:
        peer = COORD_PEER[0] if "COORD_PEER" in globals() else None
    _rounds = list(rounds or [])
    _b5 = batch5_module()
    if _b5 is not None and peer:
        # 统一取有效队列+认领+守房轮: 对方只剩认领/守房也供给,
        # 按本账号资格过滤在下方eligible三态(明确未关注不挡,
        # 未知/已认领仍挡), 不按剩余20秒过滤。
        _seen_keys = {(room_key(q.get("room", "")), int(q.get("draw") or 0))
                      for q in _rounds}
        for _q in _b5.unified_known_rounds(
                peer.get("queue", []), peer.get("claims", []),
                peer.get("guard"), time.time(), room_key_fn=room_key):
            _k = (room_key(_q.get("room", "")), int(_q.get("draw") or 0))
            _q["_peer_supply"] = True
            if _k not in _seen_keys and not any(
                    room_key(x.get("room", "")) == _k[0]
                    and abs((x.get("draw") or 0) - _q["draw"]) < 90
                    for x in _rounds):
                _rounds.append(_q)
    out = []
    for q in _rounds:
        item = q if in_place else dict(q)
        item.setdefault("id", "%s|%s" % (item.get("room"),
                                         int(item.get("draw") or 0)))
        if batch5_module() is not None:
            # 本账号资格为准: followed_status明确结果覆盖对方带来的
            # eligible; 查不到保留原三态(未知仍挡)。
            _own = followed_status(item.get("room")) \
                if item.get("_peer_supply") or "eligible" not in item else None
            if _own is not None:
                item["eligible"] = _own
            elif "eligible" not in item:
                item["eligible"] = item.get("followed_known")
        elif "eligible" not in item:
            if "followed_known" in item:
                item["eligible"] = item.get("followed_known")
        if "peer_claimed" not in item:
            claimed = False
            _fn = peer_claimed_fn or (
                COORD.peer_claimed if COORD is not None
                and hasattr(COORD, "peer_claimed") else None)
            if _fn is not None:
                try:
                    claimed = bool(_fn(
                        room_key, item.get("room"), item.get("draw"),
                        peer, time.time()))
                except Exception:
                    claimed = False
            item["peer_claimed"] = claimed
        out.append(item)
    return out



def _same_prize_for_round(expected, prize):
    """5.4 same-prize check for same_round_decision: unknown queue
    prize (user reminder) is not an explicit switch; otherwise the
    prize tier must match."""
    exp_prize = (expected or {}).get("prize")
    if not exp_prize or exp_prize == "未知待核" or not prize:
        return None  # 未知不算明确换轮, 也不继承资格(模糊)
    _b5 = batch5_module()
    if _b5 is not None:
        _em, _pm = _b5._prize_model(exp_prize), _b5._prize_model(prize)
        if _em and _pm:
            return _em == _pm  # iPhone17 vs 18不同轮, 不只比档位
    return prize_priority(exp_prize) == prize_priority(prize)


def _guard_snapshot():
    """(GUARD, [possibly_joined] or [], load_error) -- the single
    guard-state supply for every force-stop / coupon / probe entry
    (WIRING-MAP 0.2.5).  A corrupt possibly_joined is load_error,
    which guard_protection defaults to protected (the old
    guarding_future() returned False on exception)."""
    try:
        pj = load_possibly_joined()
        return GUARD, ([pj] if pj else []), False
    except Exception:
        return GUARD, [], True


def _stop_snapshot(mod):
    """evaluate_stop_state over the dual stop files (+ legacy).
    read_stop_files keys are user/maint/legacy; evaluate wants
    *_raw -- map explicitly (same mapping as maint/watchdog)."""
    raw = mod.read_stop_files(STATE_DIR)
    return mod.evaluate_stop_state(user_raw=raw.get("user"),
                                   maint_raw=raw.get("maint"),
                                   legacy_raw=raw.get("legacy"))


def _is_guarding():
    """Guard check for non-force-stop callers (restore_original,
    open_panel red-packet page): switch off = guarding_future()
    verbatim; switch on = guard_protection over the snapshot."""
    mod = batch2_module()
    if mod is None:
        return guarding_future()
    guard, guards, load_error = _guard_snapshot()
    return mod.guard_protection(guard, guards, load_error, now=time.time())["protected"]


def _classify_frame(d, room=None):
    """(category, popup_kinds) for decide_force_stop, from batch1
    shadow.classify directly (not gated on the batch1 shadow switch).
    Classify failure / no frame -> (None, ()) so the module defaults
    to record-only, never an invented reason to close."""
    if not d or not d.get("lines"):
        return None, ()
    try:
        if _b1_load() and _B1.get("shadow") is not None:
            rec = _B1["shadow"].classify(
                d, room, popup_kind=popup_kind, popups=POPUPS,
                entry_frame_state=lambda r, frame: _entry_frame_state(r, frame, foreground_checked=True),
                is_live_list=is_live_list, is_lock_screen=is_lock_screen,
                is_login_page=is_login_page,
                host_state=globals().get("host_state"))
            return rec.get("category"), tuple(rec.get("popup_kinds") or ())
    except Exception:
        pass
    # shadow.py absent: fall back to the formal popup/list/room
    # judgements only; anything else stays unknown (record only).
    try:
        kind = popup_kind(" ".join(texts(d)))
        if kind == "应用无响应":
            return "popup_unresponsive", (kind,)
        if kind == "优惠券":
            return "popup_coupon", (kind,)
        if is_live_list(d):
            return "still_on_list", ()
        if page_stable(d):
            return "entered_live_room", ()
    except Exception:
        pass
    return None, ()


def _b2_decide(mod, room=None, d=None, entry_point=None, category=None,
               popup_kinds=None, **kw):
    """Funnel every force-stop exit through decide_force_stop with
    the guard + stop snapshots attached; record the decision."""
    guard, guards, load_error = _guard_snapshot()
    if category is None and d is not None:
        category, kinds = _classify_frame(d, room)
        if popup_kinds is None:
            popup_kinds = kinds
    if "button_xy" not in kw and d is not None:
        _btn = [l for l in d.get("lines", [])
                if "关闭应用" in str(l.get("text", ""))]
        _txt = " ".join(texts(d)) if d.get("lines") else ""
        if len(_btn) == 1 and str(_btn[0].get("text","")).strip() == "关闭应用" and all(
                type(_btn[0].get(k)) in (int,float) and _btn[0][k] > 0 for k in ("x","y")):
            kw["button_xy"] = (_btn[0]["x"], _btn[0]["y"])
        elif category == "popup_unresponsive":
            kw["button_xy"] = False
    _fr = globals().get("_fault_record")
    if _fr is not None:
        _fr("close_douyin", "discovered", entry_point, category=category)
    kw.setdefault("now",time.time())
    dec = mod.decide_force_stop(
        category=category, popup_kinds=popup_kinds or (),
        entry_point=entry_point, guard=guard, guards=guards,
        guard_load_error=load_error, stop_state=_stop_snapshot(mod), **kw)
    if _fr is not None:
        _fr("close_douyin", "decided", entry_point,
            category=dec.get("path") or dec.get("category"),
            detail=dec.get("reason", ""))
    _LAST_FORCE_DECISION[0] = dec
    try:
        alog(room or "列表页", "强停判定",
             f"entry={entry_point} category={dec.get('category')} "
             f"action={dec.get('action')} close={dec.get('close_douyin')} "
             f"reason={dec.get('reason')}")
    except Exception:
        pass
    return dec


def _b2_coupon_decide(mod, room, context):
    guard, guards, load_error = _guard_snapshot()
    dec = mod.decide_coupon_handling(
        context, coupon_close_fails=_COUPON_CLOSE_FAILS.get(context, 0),
        guard=guard, guards=guards, guard_load_error=load_error,
        stop_state=_stop_snapshot(mod))
    _LAST_FORCE_DECISION[0] = dec
    try:
        alog(room or "列表页", "关券判定",
             f"context={context} action={dec.get('action')} "
             f"fails={_COUPON_CLOSE_FAILS.get(context, 0)} "
             f"reason={dec.get('reason')}")
    except Exception:
        pass
    return dec


_COUPON_ONCE = [None]
def _coupon_claim_once(context, d):
    """True if this caller handles the coupon; same frame/context a
    second time -> False (continue original, no reclose/count/reset)."""
    try:
        if _COUPON_ONCE[0] is None:
            for _p in (RUNNER_DIR, os.path.dirname(os.path.abspath(__file__))):
                if _p not in sys.path:
                    sys.path.insert(0, _p)
            import batch012 as _b012
            _COUPON_ONCE[0] = _b012.CouponOnce()
        frame_key = (d or {}).get("request_id") or (d or {}).get("frame_id") \
            or id(d)
        return _COUPON_ONCE[0].claim(context, frame_key)
    except Exception:
        return True

def _fault_try_execute(category, entry_point, action):
    import batch012
    ledger=batch012.FaultLedger(os.path.join(STATE_DIR,"fault-ledger.json"))
    fid=batch012.make_fault_id("close_douyin",device=str(CFG.get("device_id") or ""),category=category)
    ok=ledger.run_close(fid,entry_point,action,
        lambda: not _is_guarding() and _stop_snapshot(batch2_module())["can_launch"])
    if not ok:
        _alert("FAULT_CLOSE_BLOCKED_OR_UNKNOWN",fault_id=fid,entry_point=entry_point)
    return ok


def _fault_record(kind, phase, entry_point, category=None, detail=""):
    if batch2_module() is None:
        return None
    try:
        for _p in (RUNNER_DIR, os.path.dirname(os.path.abspath(__file__))):
            if _p not in sys.path:
                sys.path.insert(0, _p)
        import batch012 as _b012
        led = _b012.FaultLedger(os.path.join(STATE_DIR, "fault-ledger.json"))
        fid = _b012.make_fault_id(
            kind, device=str(CFG.get("device_id") or ""), category=category)
        return led.record(fid, phase, entry_point=entry_point,
                          detail=detail)
    except Exception:
        return None

def _verify_fail_record(room, detail):
    """Batch2 2-15 + batch4 4.5: verify-click failures are
    check+alert / diagnose only, never a force-stop, never move the
    coordinate; record the decision, still return None."""
    _b4m = globals().get("batch4_module")
    mod4 = _b4m() if _b4m else None
    if mod4 is not None:
        frame = (globals().get("_B1_LAST_FRAME") or [None])[0] or {}
        _slot = globals().get("LAST_PANEL_SLOT")
        diag = mod4.verify_tap_diagnostic(
            room, slot=_slot, tap_xy=_slot,
            popup_seen=detail, frame_path=frame.get("frame_path"),
            view=detail, attempts=1)
        try:
            alog(room, "核验诊断",
                 f"action={diag['action']} move_coordinate=False "
                 f"close_app=False slot={diag['slot']} detail={detail} "
                 f"evidence={diag['evidence_needed']}")
        except Exception:
            pass
    mod = batch2_module()
    if mod is None:
        return
    dec = _b2_decide(mod, room=room, entry_point="verify",
                     verify_click_fails=1)
    if dec.get("alert"):
        _alert("VERIFY_CLICK_FAIL", room=room, detail=detail,
               action=dec.get("action"), reason=dec.get("reason"))


# --- batch3 task-area / payment helpers (CALIBERS 2.4 / 3.4) ---
_PANEL_ANCHORS = ("超级福袋", "福袋奖品", "福袋任务", "参与条件")


def task_area_lines(d):
    """Lucky-bag task area = panel anchor row and below (CALIBERS
    2.4), NOT panel()'s fixed y>350 (chat rows live there when the
    panel is closed) and not full screen.  No anchor = panel not
    open = no task area = unconfirmed.  超级福袋助手 notification
    text is not a panel anchor."""
    rows = [l for l in (d or {}).get("lines", []) if l.get("y", 0) > 350]
    anchors = [l for l in rows
               if any(a in l.get("text", "") for a in _PANEL_ANCHORS)
               and "超级福袋助手" not in l.get("text", "")]
    if not anchors:
        return []
    top = min(l["y"] for l in anchors)
    chat = ("加入了直播间", "说点什么", "说些什么", "大家说")
    return [l for l in rows if l["y"] >= top - 20
            and not any(k in l.get("text", "") for k in chat)]


def task_area_text(d):
    return " ".join(l.get("text", "") for l in task_area_lines(d))


def _join_confirmed_gate(room, d):
    """Confirmation gate: switch off = old join_confirmed(panel,
    full, lines) verbatim; switch on = payconfirm over the anchored
    task area only (chat / icon-area text never enters)."""
    # 平台简化页(陈伯实证): 已参与+福袋+人已参与/倒计时, 无未达成无待办
    # =平台已接受参加(2026-12-30用户定已参与算确认); 仍须核验重开同轮在先。
    _ptxt, _prows = panel(d)
    if ("已参与" in _ptxt and "福袋" in _ptxt
            and any(k in _ptxt for k in ("人已参与", "人已参加", "倒计时"))
            and "未达成" not in _ptxt
            and not any(l.get("text", "").strip() in JOIN_KEYS
                        or "未达成" in l.get("text", "")
                        for l in _prows)):
        return True
    mod = batch3_module()
    if mod is None:
        return join_confirmed(panel(d)[0], " ".join(texts(d)), texts(d), room)
    rows = task_area_lines(d)
    return mod.join_confirmed_new(
        room, " ".join(l.get("text", "") for l in rows),
        task_area_lines=rows)


def _payment_ledger(mod, pj, room, draw_epoch=None):
    """This round's ledger: the independent store first (survives
    guard cleanup, restart and re-entry; an unreadable store refuses
    payment), then the pj-carried ledger; a legacy row with paid
    totals becomes already-submitted so no second payment."""
    _get = globals().get("_ledger_store_get")
    if _get is not None:
        stored = _get(mod, room, draw_epoch or (pj or {}).get("draw_epoch"))
        if stored is None:
            return dict(mod.new_ledger(None, room),
                        state="unknown_result")
        if stored.get("state") != "none":
            return stored
    ledger = (pj or {}).get("payment_ledger")
    if isinstance(ledger, dict) and ledger.get("state"):
        return ledger
    ledger = mod.new_ledger((pj or {}).get("round_id"), room)
    if (pj or {}).get("paid_total") or (pj or {}).get("coin_paid_total"):
        ledger = dict(ledger, state="submitted_pending_verify",
                      amount=1,
                      currency=("diamond" if (pj or {}).get("paid_total")
                                else "coin"))
    return ledger


def _annotate_payment_buttons(rows):
    """Mark real payment button rows for decide_payment: is_button
    on known button labels; a bare 确认支付 line stays unmarked
    (dialog title) unless it is the only candidate handled by the
    caller.  Rows are copied, OCR dicts are not mutated."""
    out = []
    for l in rows or ():
        row = dict(l)
        if row.get("text", "").strip() in (
                "确认并不再提醒", "立即支付", "继续支付", "确认付款",
                "确认", "支付", "确认点亮", "点亮"):
            row["is_button"] = True
        out.append(row)
    return out


def _post_join_record(room, confirmed, readable, draw_epoch):
    """batch3开: 核验结果过decide_post_join_action再stay; 未确认
    如实记confirmed=False守到draw+10, 不重复参加/付款。开关关无-op。"""
    # batch4 4.4: every joined round outcome feeds the unconfirmed
    # tracker (deduped by round_id), independent of batch3.
    ctx = globals().get("_ROUND")
    pending = (ctx.get() or {}).get("join_event") if ctx else None
    if pending and pending[0] == room:
        ctx.get().pop("join_event")
        batch1_record("record_verify_result", pending[1], room,
                      "confirmed" if confirmed else ("unconfirmed" if readable else "unknown"),
                      reason=None if confirmed else ("not_confirmed" if readable else "verify_unreadable"))
    _rec = globals().get("_record_unconfirmed_round")
    if _rec is not None:
        _rec(room, confirmed, draw_epoch)
    _mark = globals().get("_probe_mark_progress")
    if _mark is not None:
        _mark()
    mod = batch3_module()
    if mod is None:
        return None
    dec = mod.decide_post_join_action(confirmed, readable=readable,
                                      draw_epoch=draw_epoch)
    try:
        alog(room, "参加后判定",
             f"action={dec['action']} confirmed={dec['confirmed']} "
             f"guard_until={dec['guard_until']} reason={dec['reason']}")
    except Exception:
        pass
    return dec



# --- batch3 independent payment ledger + bag-tap counter stores ---
# Persisted apart from possibly_joined (which is deleted with the
# guard): account + stable round, diamond/coin share one slot, and
# unknown/submitted survive restart and re-entry (Codex 3.2/3.4).
def _store_path(name):
    return os.path.join(STATE_DIR, name)


def _store_lock(path):
    """Exclusive lockfile for atomic read-modify-write; returns the
    lock path or None on timeout (caller must refuse, fail closed)."""
    lock = path + ".lock"
    for _ in range(100):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            return lock
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(lock) > 10:
                    os.remove(lock)
                    continue
            except OSError:
                pass
            time.sleep(0.05)
        except OSError:
            return None
    return None


def _store_unlock(lock):
    if lock:
        try:
            os.remove(lock)
        except OSError:
            pass


def _store_load(path):
    """(store, ok): missing file = empty store; a present but
    unreadable store is ok=False so payment refuses instead of
    resetting the ledger and paying twice."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {}, not os.path.exists(path+".bak")
    except Exception:
        return {}, False
    if not isinstance(data,dict) or any(not isinstance(v,dict) for v in data.values()):
        return {},False
    for v in data.values():
        if path.endswith("payment_ledger.json") and (not v.get("round_id") or
                v.get("state") not in ("reserved","submitted_pending_verify","not_sent",
                                       "unknown_result","notification_determined")):
            return {},False
        if path.endswith("bag_tap_counter.json") and (type(v.get("count")) is not int or v["count"]<0):
            return {},False
    return data, True


def _payment_account():
    return str(CFG.get("device_id") or globals().get("COORD_ID") or "")


def _stable_round_id(room, draw_epoch=None):
    ctx = {}
    try:
        ctx = _ROUND.get() or {}
    except Exception:
        ctx = {}
    if ctx.get("stable_round_id"):
        return str(ctx["stable_round_id"])
    claim = ctx.get("claim") or {}
    if claim.get("claim_key"):
        return str(claim["claim_key"])
    if draw_epoch:
        return "%s@%d" % (room, int(draw_epoch))
    if claim.get("claim_draw"):
        return "%s@%d" % (room, int(claim["claim_draw"]))
    return str(ctx.get("round_id") or room)


def _ledger_store_get(mod, room, draw_epoch=None):
    path = _store_path("payment_ledger.json")
    store, ok = _store_load(path)
    if not ok:
        return None
    return mod.store_get_ledger(store, _payment_account(),
                                _stable_round_id(room, draw_epoch), room)


def _ledger_store_reserve(mod, room, draw_epoch, amount, currency):
    """Atomically reserve before tapping.  Returns (ledger, ok);
    ok=False (already used / store unreadable / lock timeout / write
    failure) means do not tap."""
    path = _store_path("payment_ledger.json")
    lock = _store_lock(path)
    if lock is None:
        return None, False
    try:
        store, ok = _store_load(path)
        if not ok:
            return None, False
        store, ledger, ok = mod.store_reserve(
            store, _payment_account(),
            _stable_round_id(room, draw_epoch), room, amount, currency)
        if not ok:
            return ledger, False
        if not _atomic_json(path, store):
            return None, False
        return ledger, True
    finally:
        _store_unlock(lock)


def _ledger_store_transition(mod, room, draw_epoch, outcome,
                             explicit_evidence=False):
    """Write not_sent/unknown/submitted/notification outcome to the
    independent store; called before the next screen read."""
    path = _store_path("payment_ledger.json")
    lock = _store_lock(path)
    if lock is None:
        return None, False
    try:
        store, ok = _store_load(path)
        if not ok:
            return None, False
        store, ledger, ok = mod.store_transition(
            store, _payment_account(),
            _stable_round_id(room, draw_epoch), room, outcome,
            explicit_evidence=explicit_evidence)
        if not ok:
            return ledger, False
        if not _atomic_json(path, store):
            return None, False
        return ledger, True
    finally:
        _store_unlock(lock)


def _bag_tap_gate(room, draw_epoch=None, phase=None):
    """Batch3: reserve one bag-icon tap in the persistent
    account+round counter (max 6 total across first open, slot
    change, task refill and verify reopen).  Switch off: always
    allowed, nothing counted (old behaviour verbatim)."""
    mod = batch3_module()
    if mod is None:
        return True
    path = _store_path("bag_tap_counter.json")
    lock = _store_lock(path)
    if lock is None:
        return False
    try:
        store, ok = _store_load(path)
        if not ok:
            return False
        store, rec, ok = mod.bag_tap_reserve(
            store, _payment_account(), canon_room(room),
            draw_epoch=draw_epoch, now=time.time(), phase=phase)
        if not _atomic_json(path, store):
            return False
        if not ok:
            alog(room, "点图标",
                 f"点福袋已达合计{rec.get('count')}次上限, "
                 f"拒绝第7下, 未确认仍守房")
        return ok
    finally:
        _store_unlock(lock)


def _bag_tap_bind(room, draw_epoch):
    mod = batch3_module()
    if mod is None or not draw_epoch:
        return
    path = _store_path("bag_tap_counter.json")
    lock = _store_lock(path)
    if lock is None:
        return
    try:
        store, ok = _store_load(path)
        if not ok:
            return
        store, _rec = mod.bag_tap_bind_draw(
            store, _payment_account(), canon_room(room), draw_epoch,
            now=time.time())
        _atomic_json(path, store)
    finally:
        _store_unlock(lock)


def _bag_tap_refund(room):
    mod = batch3_module()
    if mod is None or not hasattr(mod, "bag_tap_refund"):
        return
    path = _store_path("bag_tap_counter.json")
    lock = _store_lock(path)
    if lock is None:
        return
    try:
        store, ok = _store_load(path)
        if ok:
            _atomic_json(path, mod.bag_tap_refund(store, _payment_account(), canon_room(room)))
    finally:
        _store_unlock(lock)


def _bag_tap_new_attempt(room, draw_epoch=None):
    mod = batch3_module()
    if mod is None or not hasattr(mod, "bag_tap_new_attempt"):
        return
    path = _store_path("bag_tap_counter.json")
    lock = _store_lock(path)
    if lock is None:
        return
    try:
        store, ok = _store_load(path)
        if ok:
            _atomic_json(path, mod.bag_tap_new_attempt(store, _payment_account(), canon_room(room), draw_epoch=draw_epoch, now=time.time()))
    finally:
        _store_unlock(lock)


def _foreground_lines(d):
    """Foreground transaction area lines for decide_payment."""
    mod = batch3_module()
    if mod is None:
        return list((d or {}).get("lines", []))
    return mod.foreground_transaction_lines(
        (d or {}).get("lines", []), task_area_lines(d))


def payment_notification_entry(outcome, room=None, draw_epoch=None):
    """batch3通知定性入口(3-11): 读到抖音通知定性(paid/not_paid)时
    回写独立账本+pj终态, 保留原始状态(history/prior_state); 无通知
    时状态停submitted_pending_verify/unknown, 不重复付。余额变化
    不作证据, 此入口不接余额。"""
    mod = batch3_module()
    if mod is None:
        return False
    try:
        pj = load_possibly_joined()
    except Exception:
        pj = None
    target_room = room or (pj or {}).get("room")
    if not target_room:
        return False
    if pj and room and canon_room(pj.get("room", "")) != canon_room(room):
        return False
    draw = draw_epoch or (pj or {}).get("draw_epoch")
    ledger, ok = _ledger_store_transition(mod, target_room, draw, outcome)
    if not ok:
        # fall back to the pj-carried ledger for rounds reserved
        # before the independent store existed
        if pj:
            ledger, ok = mod.ledger_apply_notification(
                _payment_ledger(mod, pj, target_room), outcome)
        if not ok:
            alog(target_room, "付款通知定性",
                 f"outcome={outcome} 账本状态不接受定性, "
                 f"不改账本不补付")
            return False
    if pj:
        record = dict(pj, payment_ledger=ledger)
        _atomic_json(POSSIBLY_JOINED_PATH, record)
    alog(target_room, "付款通知定性",
         f"outcome={outcome} 原始状态{ledger.get('prior_state')} "
         f"账本终态notification_determined, 不自动补付")
    return True

def alog(room, action, result, t0=None, **kw):
    # Gemini 2026-12-20: repeat-log throttle, key actions never throttled,
    # heartbeat (write_status) still updated when throttled.
    _b1_raw_alog(room, action, result, kw)  # batch1: unthrottled raw copy
    t1 = time.time()
    if t0 is None: t0 = t1
    emit, summaries = (True, [])
    if _THROTTLE is not None:
        try:
            emit, summaries = _THROTTLE.check(room, action, result, now=t1)
            # 小修: 等待心跳不节流(45秒心跳被60秒节流窗吞掉会让
            # watchdog误判log_stale); NEVER_THROTTLE关键动作同样强制emit
            if action in _NEVER_THROTTLE or action == "合法等待进度":
                emit = True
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

_MISSED_TERMINAL_SEEN=set()
def _missed_terminal(q, disposition, reason):
    """dot142补修: 每轮只输出一个结构化终态(action=错过+disposition+
    round_uid), 旧诊断文案(返房列表未找到/队列轮终态/过期等)只作
    诊断、不触发看板统计。携带原队列prize/draw_at/round_uid/
    disposition, 同轮多出口按round_uid只记一次。
    disposition: missed/yielded/host_ended/unknown"""
    q=q or {}; room=q.get("room") or "未知房"; draw=q.get("draw") or q.get("draw_epoch") or 0
    uid=q.get("round_uid") or q.get("stable_round_id") or f"{room_key(room)}:{int(draw)}"
    if uid in _MISSED_TERMINAL_SEEN: return False
    _MISSED_TERMINAL_SEEN.add(uid)
    alog(room,"错过",f"{reason} prize={q.get('prize')} draw={iso(draw) if draw else ''} disposition={disposition}",
         prize=q.get("prize"), draw_at=iso(draw) if draw else None,
         round_uid=uid, disposition=disposition)
    stats["missed"].append(room); return True
def _all_cooldown_wait_s(wait_until, now, queue_draws=()):
    """dot142补修合法等待真睡: 睡到最早冷却截止wait_until, 不再
    300秒封顶(封顶会提前醒来空转/误报无产出)。保留的上限只有
    返房时刻: 有队列不越最早draw-180秒返房点。供给刷新不靠提前
    醒: 等待循环每<=2秒导入用户队列/刷新对方状态复核, 新到队列轮
    到返房点即打断等待; 巡房供给(新开播房)等最早冷却到期再发现,
    这正是全冷却合法等待的本意。"""
    w=max(0.0,float(wait_until)-float(now))
    for d in queue_draws or ():
        w=min(w,max(0.0,float(d)-180.0-float(now)))
    return w
def _seen_repatrol_wait_s(wait_s, seen_count, round_started_at, now):
    """只剩冷却房但已有看完的房(seen>0)时, 等待封顶到整遍超时点
    (本遍开始+600秒, 与_patrol_main_b6整遍超时收尾同一口径):
    醒来后stale收尾换新清单, 已看房进入新一遍复巡, 不睡到冷却房
    到期(2027-01-02 20:22 seen2+冷却到整点真睡2275秒漏轮)。
    超时点已过时封顶60秒(旧封顶口径), 不5秒空转; 全部冷却、
    无已看房(seen=0)原样返回, 保留dot142真睡到最早冷却。"""
    if not seen_count:
        return float(wait_s)
    stale_in=float(round_started_at or now)+600.0-float(now)
    return min(float(wait_s), max(60.0, min(600.0, stale_in)))
_READ_FAULT_DEFER_REASONS={"read_timeout_unknown","read_gap_unknown",
    "ui_unresolved","ui_unresolved_list","not_read_clear","panelfail",
    "wrong_room","room_blocked","fail"}
def _explicit_all_cooldown(action, queue_len, defer_reasons=(),
                           ui_streak=0, empty_reason=None):
    """dot142补修: 只有明确全房冷却才免PATROL_NO_ENTRY_OUTPUT。
    temporarily_unable(漏点/读不清等)、有队列、读屏故障计数>0、
    暂缓原因含读屏超时/故障, 一律不豁免。"""
    if action!="wait_cooldown" or queue_len or ui_streak:
        return False
    if empty_reason in ("not_read_clear","read_timeout_unknown",
                        "read_gap_unknown"):
        return False
    reasons=[str(r or "") for r in (defer_reasons or ())]
    if any(r in _READ_FAULT_DEFER_REASONS for r in reasons):
        return False
    return True
def _expired_disposition(q):
    """队列过期终态分类: 低价值门禁明确让位过的轮过期记yielded
    不记missed; 没让位过(真没赶上/读不清)仍记missed。"""
    q=q or {}
    if q.get("_yielded_low_value") or q.get("disposition")=="yielded":
        return "yielded"
    return "missed"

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
_LAST_PANEL_BAD_SLOTS = set()  # 本次open_panel已证实红包/满减槽x, 其倒计时不记福袋队列
_LAST_PANEL_NO_FUDAI = [False]  # 本次只有红包图标/右槽福袋图标未出现=无福袋轮, 不是面板打不开
ui_unresolved_streak = [0]  # 2026-12-24用户定: 连续3次读不到就关闭抖音进程重开
# 2026-12-26用户定: 5分钟探活。华为抖音无响应弹窗挡54分钟, 列表标题
# 还在程序以为在列表页空转, 进房失败(ui_unresolved_list)又清零计数。
_last_business_progress = [time.time()]  # 最近一次真进房读清/参加
_entry_fail_streak = [0]  # 连续点4次仍在列表没进房
_last_probe_restart = [0.0]  # 探活重开10分钟内不重复
_last_probe_check = [0.0]  # 合法等待探活只检查的时间, 5分钟内不重复读屏检查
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
_JOIN_PRIMARY_LAST_PATROL_AT = [0.0]  # 分工: 华为参加优先, 巡房节流计时
_USER_QUEUE_IMPORT_LOCK = threading.Lock()
_coord_pub_at = [0]
_state_alerts = set()
_EXPIRED_QUEUE_SEEN = set()  # (room_key,draw) already logged as missed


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
        # 2026-12-31: status file briefly held by board collector ->
        # PermissionError 5x/day, single replace alarmed each time.
        # Short retry (reader holds are sub-second); only then fault.
        for _delay in (0, 0.2, 0.4, 0.8):
            if _delay:
                time.sleep(_delay)
            try:
                os.replace(tmp, dest)
                return True
            except PermissionError:
                continue
        raise PermissionError("state replace busy after retries")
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
    if _DISPATCH_DEADLINE.get() is not None and time.time() >= _DISPATCH_DEADLINE.get():
        raise TimeoutError("gate_deadline")
    if not CFG.get("four_conditions"):
        return DEVICE_LOCK.perform(func, *args, **kwargs)
    if _GATE_GUARD is None:
        raise GateUnknownTimeout("看守器未启动，禁止设备操作")
    deadline = _DISPATCH_DEADLINE.get()
    with (_GATE_GUARD.action(deadline=deadline) if deadline is not None else _GATE_GUARD.action()):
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
    previous = _coord_pub_at[0]
    _coord_pub_at[0] = time.time()
    def publish(*args, **kwargs):
        ok = COORD.publish(*args, **kwargs)
        if ok is False and doing == "进房" and CFG.get("batch4_enabled") is True:
            _coord_pub_at[0] = previous  # retry on next status, never bypass the lock
        return ok
    try:
        _b6m = globals().get("batch6_module")
        if _b6m is not None and _b6m() is not None:
            # batch6: share the hour-stop records (room_key -> until)
            # and this device's own seen-clear/deferred checklist
            # states; claim/seen/deferred/expired stay separate
            # fields in coord patrol_checks.
            _now = time.time()
            _skips = dict(prize_skip_until)
            _gate = _non_iphone_gate()
            for _room, _rec in list(_gate.stops.items()):
                if _rec.get("until", 0) > _now:
                    _skips[room_key(_room)] = max(
                        _skips.get(room_key(_room), 0), _rec["until"])
            _checks = {}
            for _e in _patrol_checklist().entries:
                if _e.state == "seen" and _e.seen_source == "self":
                    _checks[_e.room] = {
                        "seen_clear_at": _e.updated_at,
                        "result": _e.seen_result}
                elif _e.state == "deferred" and not _e.reason.startswith("peer_"):
                    _checks[_e.room] = {
                        "deferred_at": _e.updated_at,
                        "result": _e.reason}
            try:
                publish(COORD_ID, queue, GUARD, COORD_RECENT,
                              COORD_BROWSE_DUE[0], doing,
                              nobag=dict(nobag_until),
                              prize_skips=_skips,
                              patrol_checks=_checks)
            except TypeError:
                publish(COORD_ID, queue, GUARD, COORD_RECENT,
                              COORD_BROWSE_DUE[0], doing,
                              nobag=dict(nobag_until),
                              prize_skips=_skips)
            return
        publish(COORD_ID, queue, GUARD, COORD_RECENT, COORD_BROWSE_DUE[0], doing, nobag=dict(nobag_until), prize_skips=dict(prize_skip_until))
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
            COORD_SHADOW[:] = []
            _apply_peer = globals().get("_patrol_apply_peer")
            if _apply_peer is not None:
                _apply_peer(time.time())
            return
        now = time.time()
        if hasattr(COORD, "shadow_peer_queue"):
            if batch5_module() is not None:
                # batch5: shadow entries carry eligible three-state
                # (computed for this account) + peer_claimed; a
                # peer-claimed top round still blocks redmi yield.
                try:
                    COORD_SHADOW[:] = COORD.shadow_peer_queue(
                        peer, now,
                        followed_rooms=CFG.get("followed_rooms"),
                        room_key=room_key)
                except TypeError:
                    COORD_SHADOW[:] = _known_rounds(
                        COORD.shadow_peer_queue(peer, now), peer=peer)
            else:
                COORD_SHADOW[:] = COORD.shadow_peer_queue(peer, now)
        else:
            COORD_SHADOW[:] = []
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
                _fk = COORD.followed_known(room_key, q.get("room"), CFG.get("followed_rooms"))
                _entry = {"room": q.get("room"), "prize": q.get("prize"), "draw": q["draw"],
                          "found_at": q.get("found_at"), "shared_from": "shadow_unclaimed",
                          "followed_known": _fk}
                if batch5_module() is not None:
                    _entry["eligible"] = q.get("eligible", _fk)
                    _entry["peer_claimed"] = bool(q.get("peer_claimed"))
                queue.append(_entry)
                alog(q.get("room"), "协同", f"影子轮到期对方未认领, 生成本机条目待原子认领 {q.get('prize')} {iso(q['draw'])}开奖")
        _apply_peer = globals().get("_patrol_apply_peer")
        if _apply_peer is not None:
            _apply_peer(now)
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
    "相机", "耳机", "FreeBuds", "面霜", "香水", "手环", "充电器", "数据线", "钢化膜", "表带", "支架",
    "空调", "冰箱", "洗衣机", "电视机", "音箱", "音响", "键盘", "鼠标", "洗护组合", "洗护")
def explicit_non_target_product(seg):
    """奖品段明确读到不抽的产品名才返回该产品, 否则None(纯函数可单测)。"""
    t = normalize_prize_text(seg or "") if "normalize_prize_text" in globals() else (seg or "")
    for p in EXPLICIT_NON_TARGET_PRODUCTS:
        if p.lower() in t.lower():
            if p in ("电动自行车", "电瓶车", "电动车", "摩托车", "FreeBuds", "面霜", "香水", "洗护组合", "洗护"):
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
    _tab = re.search(r"((?:8|9|10|11|12|13|14)(?:\.\d+)?)\s*英寸"
                     r"(?:[^，。]{0,16}?平|[^，。]{0,16}?(?:代|GB|WiFi|蜂窝|256|128))", t)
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
    if re.search(r"iPad|平板|(?:8|9|10|11|12|13|14)(?:\.\d+)?\s*英寸", t, re.I): return "iPad/平板"
    if re.search(r"红米|Redmi|小米|华为|荣耀|OPPO|vivo|三星|一加|真我|realme", t, re.I): return "其他手机"
    return t or None
prize_skip_until = {}  # room_key -> 本时段跳过到期epoch, 共享给对方台
def _is_trio_room(room):
    return any(x in str(room or "") for x in ("陈泽", "陈伯", "旭旭宝宝"))
def _record_prize_seen(room, st, new_name, skip_until=None, board_note=None):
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
        if board_note:
            ev["board_note"] = board_note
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
    _b6m = globals().get("batch6_module")
    _b6 = _b6m() if _b6m is not None else None
    if _b6 is not None:
        # batch6 6.3: tier residue cleaned from config and stored
        # state together (isolation seed entry deleted whole,
        # other rooms keep normal cooldowns); no hourly seed is
        # re-created.  Legacy seed segment below does not run.
        _cfg2, _rooms2, _removed = _b6.clean_legacy_state(
            CFG, room_state)
        CFG.clear(); CFG.update(_cfg2)
        room_state = _rooms2
        if _removed:
            alog("列表页", "巡房清单",
                 f"删分档残留清理{len(_removed)}项: {_removed[:8]}")
        # expire stale board stop fields so the board never shows
        # last hour's stop as current
        _now = time.time()
        for _st in room_state.values():
            if isinstance(_st, dict) and (_st.get("non_iphone_category") in ("\u5e73\u677f", "MacBook", "other_phone", "\u5176\u4ed6\u624b\u673a") or any(k in str(_st.get("period_skip_product") or "") for k in ("\u5e73\u677f", "iPad", "MacBook"))):
                _until = _st.get("period_skip_until") or 0
                for _f in ("non_iphone_category", "non_iphone_until", "non_iphone_prize", "non_iphone_at", "period_skip_product", "period_skip_at", "board_note"):
                    _st.pop(_f, None)
                _st["period_skip_until"] = 0
                if (_st.get("next_scan_at") or 0) == _until:
                    _st["next_scan_at"] = 0
            if isinstance(_st, dict) and \
                    (_st.get("period_skip_until") or 0) <= _now:
                for _f in ("non_iphone_category", "non_iphone_until",
                           "non_iphone_prize", "non_iphone_at",
                           "period_skip_product", "period_skip_at"):
                    _st.pop(_f, None)
        save_room_state()
        _sync_nobag_until()
        _non_iphone_gate()
        _patrol_checklist()
        _peer_dedup()
        return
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
    琦儿具名规矩每小时最多查1次, 冷却60分钟。
    batch6开: 具名限次删除, 各房同等待(patrol.no_icon_cooldown_s)。"""
    _b6m = globals().get("batch6_module")
    _b6 = _b6m() if _b6m is not None else None
    if _b6 is not None:
        return _b6.no_icon_cooldown_s(consecutive)
    return 900 if consecutive >= 3 else 600 if consecutive == 2 else 300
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
    # batch1: complete observation, no bag -> layer1 only
    batch1_record("record_entry", _B1_CTX.get("round_id")
                  or "entry:%s:%d" % (room, int(now)), room, "no_bag")
    wait_s = min(no_icon_cooldown_s(room, st["consecutive_no_icon"]), 900)
    _psu = st.get("period_skip_until") or 0
    _hour_end = now - (now % 3600) + 3600
    # 2026-12-30: 无图标冷却封顶15分钟; 只有本自然小时内到期的明确非目标整点跳过才保留,
    # 过期/跨小时的旧period_skip不得把无图标冷却拖到48分钟(国岳14:10实测)。
    st["next_scan_at"] = max(now + wait_s, _psu if now < _psu <= _hour_end else 0)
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
    _b6m = globals().get("batch6_module")
    if _b6m is not None and _b6m() is not None and \
            (st.get("period_skip_until") or 0) <= time.time():
        # stop hour over: clear stale board annotation fields
        for _f in ("non_iphone_category", "non_iphone_until",
                   "non_iphone_prize", "non_iphone_at",
                   "period_skip_product", "period_skip_at"):
            st.pop(_f, None)
    save_room_state()

def _panel_owner_mismatch(room, txt):
    """Panel owner tag (【X专属】) naming another followed host proves
    the tap landed in a different room than `room` (2026-12-29 20:25:
    tapped 潮爸老刘 card, panel read 【琦儿专属】FreeBuds, hour-skip
    was booked under 潮爸老刘). Return owner name or None."""
    for m in re.finditer(r"【([^】]{1,16}?)专属】", txt or ""):
        owner = m.group(1).strip()
        # 2026-12-29: 【琦儿专属】 in 琦儿29号8... is same host (date
        # suffix title), not wrong_room; owner substring of room title
        # (or vice versa) = same, impostor shop titles still mismatch.
        if owner and (owner in str(room) or str(room) in owner) and not re.search(r"同款|旗舰|店$", str(room)):
            continue
        if owner and canon_room(owner) != canon_room(room) and is_followed(owner):
            return owner
    return None

def record_non_target(room, prize, product=None):
    # batch1: non-compliant prize -> layer1 only, never layer2/3
    batch1_record("record_entry", _B1_CTX.get("round_id")
                  or "entry:%s:%d" % (room, int(time.time())), room,
                  "prize_noncompliant")
    """非目标奖品: 明确识别出不抽的产品(电瓶车/拍立得等)只取消1小时
    (2026-12-21用户改定, 取代本时段跳过), 双台共享, 1小时后再去看;
    三人房会员红包是iPhone单独入口不取消防误伤。没读清维持15/30/45
    分钟冷却, 不算明确变不抽。"""
    rk, st = _rstate(room); now = time.time()
    st["non_target_streak"] = st.get("non_target_streak", 0) + 1
    wait_s = non_target_cooldown_s(st["non_target_streak"])
    skip_until = None
    board_note = None
    _b6m = globals().get("batch6_module")
    _b6 = _b6m() if _b6m is not None else None
    if _b6 is not None:
        # batch6 6.2: 所有奖品发现入口共用停巡记录; 明确非iPhone
        # (含三人房明确产品)停巡到整点, 奖品不清不触发; 无论第5批
        # 开关如何都不走旧+3600/删同房队列旁路, 已排轮保留。
        if product:
            _display = clean_prize_name(prize, product) or product
            _record_gate = globals().get("_record_non_iphone_gate")
            _trig = bool(_record_gate is not None and _record_gate(
                room, product, _display))
            if is_low_value_phone(product):
                # 其他手机在范围内: 沿用开奖后恢复时刻, 不套非目标冷却
                _next = st.get("next_scan_at") or (now + 120)
                st["next_scan_at"] = _next
                nobag_until[rk] = _next
                save_room_state()
                return int(_next - now), st["non_target_streak"]
            _until = _gate_stop_until(room, now)
            # explicit non-target cancels only this clock hour: generic
            # cooldown must never overrun the hour even if gate missed
            _hour = (int(now) // 3600 + 1) * 3600.0
            _next = min(now + wait_s, _until or _hour)
            if _trig and _until:
                _next = _until
            st["next_scan_at"] = _next
            nobag_until[rk] = _next
            save_room_state()
            return int(_next - now), st["non_target_streak"]
        # 奖品不清: 不触发停巡, 只普通冷却且不跨已有停巡整点
        _until = _gate_stop_until(room, now)
        _next = min(now + wait_s, _until) if _until else now + wait_s
        st["next_scan_at"] = _next
        nobag_until[rk] = _next
        save_room_state()
        return int(_next - now), st["non_target_streak"]
    _b5 = batch5_module()
    if product and not _is_trio_room(room):
        if _b5 is not None:
            # batch5 5.6: clearly-non-target cancels only the rest of
            # the current clock hour (next_clock_hour, not +3600);
            # shared skip / next scan / log share one skip_until;
            # other cooldowns are capped at the hour; already-queued
            # rounds are never deleted (queue deletion segment gone).
            _dec = _b5.non_target_skip_decision(
                now, True,
                other_cooldown_until=max(
                    now + wait_s, st.get("period_skip_until") or 0),
                room=room,
                old_prize=clean_prize_name(st.get("last_prize_type")),
                new_prize=clean_prize_name(prize, product) or product)
            skip_until = _dec["skip_until"]
            board_note = _dec.get("board_note")
            st["period_skip_until"] = skip_until
            st["period_skip_product"] = product
            st["period_skip_at"] = now
            prize_skip_until[rk] = skip_until
            if board_note:
                st["board_note"] = board_note
        else:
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
    _record_prize_seen(room, st, clean_prize_name(prize, product),
                       skip_until=skip_until, board_note=board_note)
    if _b6 is not None:
        # other cooldowns never extend past the stop hour
        _gate_until = _gate_stop_until(room, now)
        _next = max(now + wait_s, skip_until or 0)
        st["next_scan_at"] = min(_next, _gate_until) \
            if _gate_until else _next
    elif _b5 is not None and skip_until:
        # next scan capped at the clock hour, same value everywhere
        st["next_scan_at"] = skip_until
    else:
        st["next_scan_at"] = max(now + wait_s, skip_until or 0,
                                 st.get("period_skip_until") or 0 if (st.get("period_skip_until") or 0) > now else 0)
    nobag_until[rk] = st["next_scan_at"]; save_room_state()
    if skip_until:
        coord_publish("奖品变不抽产品取消到整点" if _b5 is not None
                      else "奖品变不抽产品取消1小时", force=True)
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

def queue_countdown_fallback(secs, expected, now):
    """面板倒计时读不到时用队列真实开奖时刻兜底(纯函数, 2026-12-31
    21:36旭旭宝宝苹果18pro: 队列知21:38:51开奖, 面板奖品目标明确
    但countdown=None被判unknown整轮跳过真漏1轮)。页面倒计时优先;
    读不到且队列轮开奖在未来才用队列时间算剩余, 不编时间。队列
    已过期/无队列返回(None,'none')交短间隔复读/短复查。"""
    if secs is not None:
        return secs, "page"
    try:
        draw = float((expected or {}).get("draw") or 0)
    except (TypeError, ValueError):
        draw = 0
    if draw > now:
        return int(draw - now), "queue"
    return None, "none"

def record_countdown_unknown_recheck(room, wait_s=60):
    """目标奖品明确但倒计时复读仍读不到、又无队列开奖时刻: 不编
    开奖时间, 只记短复查(默认60秒后巡房再看), 不上10分钟不确定
    冷却(那会把本轮直接拖过开奖)。已有更晚停巡/冷却不缩短。"""
    rk, st = _rstate(room); now = time.time()
    until = now + wait_s
    st["countdown_unknown_until"] = until
    st["next_scan_at"] = max(st.get("next_scan_at", 0) or 0, until,
                             st.get("period_skip_until") or 0)
    nobag_until[rk] = st["next_scan_at"]; save_room_state()
    return int(st["next_scan_at"] - now)

def record_panelfail_cooldown(room, wait_s=120):
    """面板打不开同房冷却120秒: 巡房不立刻重进循环(2026-12-31
    21:43-21:49旭旭宝宝三次进房panelfail)。只拦主动巡查,已入
    队列轮返房不受影响(队列路径不看next_scan_at)。已有更晚
    停巡/冷却不缩短。"""
    rk, st = _rstate(room); now = time.time()
    until = now + wait_s
    st["panelfail_until"] = until
    st["next_scan_at"] = max(st.get("next_scan_at", 0) or 0, until,
                             st.get("period_skip_until") or 0)
    nobag_until[rk] = st["next_scan_at"]; save_room_state()
    return int(st["next_scan_at"] - now)

# 身份读不清暂缓(2026-12-30): 同房连续2次进房名片读不清(每次已复读3次)
# 就本自然小时不再主动巡查, 整点再看。与奖品自然小时口径分开:
# 无图标不触发本暂缓(那是record_no_icon的普通冷却); 明确未关注/
# 仿冒店(block_*)不计读不清次数, 照旧立刻拦。只拦主动巡查:
# 已排队返房/用户提醒/已守房走队列路径, 不受本暂缓影响。
_IDENTITY_UNKNOWN_DEFER_AFTER = 2
_IDENTITY_UNREADABLE_ACTIONS = ("reread_name", "hold_followed_unknown")

def _identity_unknown_until(room):
    return room_state.get(room_key(room), {}).get(
        "identity_unknown_until", 0) or 0

def note_identity_result(room, result, expected=None):
    """巡查(expected is None)结果记账: 连续身份读不清达阈值时
    暂缓到下个整点。返回暂缓到期epoch, 未暂缓返回0。"""
    if expected is not None:
        return 0
    rk, st = _rstate(room); now = time.time()
    if result != "room_blocked":
        # 任何非拦截结果都证明这趟身份没卡住, 连续计数清零
        if st.get("identity_unknown_streak"):
            st["identity_unknown_streak"] = 0
            save_room_state()
        return 0
    dec = (globals().get("_LAST_IDENTITY_DECISION") or [None])[0] or {}
    if dec.get("target_room") not in (None, room):
        dec = {}
    action = dec.get("action")
    if action and action not in _IDENTITY_UNREADABLE_ACTIONS:
        # 明确未关注/仿冒/串房: 名片读清了, 不算读不清, 照旧拦
        if st.get("identity_unknown_streak"):
            st["identity_unknown_streak"] = 0
            save_room_state()
        return 0
    hour = int(now // 3600)
    if st.get("identity_unknown_hour") != hour:
        st["identity_unknown_hour"] = hour
        st["identity_unknown_streak"] = 0
    st["identity_unknown_streak"] = \
        st.get("identity_unknown_streak", 0) + 1
    st["identity_unknown_last_at"] = now
    if st["identity_unknown_streak"] < _IDENTITY_UNKNOWN_DEFER_AFTER:
        save_room_state()
        return 0
    until = (hour + 1) * 3600.0
    st["identity_unknown_until"] = until
    st["identity_unknown_streak"] = 0
    # next_scan_at同步: 旧扫屏路径(batch6关)也认这个冷却;
    # 只取max, 不缩短已有更长冷却, 不动奖品停巡字段。
    st["next_scan_at"] = max(st.get("next_scan_at", 0) or 0, until)
    nobag_until[rk] = st["next_scan_at"]
    save_room_state()
    alog(room, "身份保护",
         f"连续{_IDENTITY_UNKNOWN_DEFER_AFTER}次进房名片读不清, "
         f"本小时暂缓主动巡查到{iso(until)}, 整点再看; "
         "已排队返房/用户提醒不受影响")
    return until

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

def save_possibly_joined(room, prize, draw_epoch, state="possibly_joined", paid_total=None, coin_paid_total=None,
                         cleanup_done=None, payment_ledger=None,
                         cleanup_evidence=None):
    """单台同时只守一轮，拒绝覆盖别轮。守房时间和认领时间分开。
    batch2开: 记录带cleanup_done(同轮沿用旧值, stay收尾回写True);
    batch3开: 记录带payment_ledger(同轮沿用旧账本, 新轮new_ledger,
    调用方显式传入的账本优先)。开关关记录形状与旧版逐字相同。"""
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
    _b2 = batch2_module()
    if _b2 is not None:
        record["cleanup_done"] = bool(
            cleanup_done if cleanup_done is not None
            else old.get("cleanup_done"))
        record["cleanup_evidence"] = bool(
            cleanup_evidence if cleanup_evidence is not None
            else old.get("cleanup_evidence"))
    _b3 = batch3_module()
    if _b3 is not None:
        if payment_ledger is not None:
            record["payment_ledger"] = payment_ledger
        elif isinstance(old.get("payment_ledger"), dict):
            record["payment_ledger"] = old["payment_ledger"]
        else:
            record["payment_ledger"] = _payment_ledger(_b3, old, room)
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
            if CFG.get("batch2_enabled") is True and (not isinstance(row,dict) or not row or not row.get("room") or not row.get("state")):
                raise ValueError("invalid guard record")
            if not row: return None
            if not row.get("round_id"):
                row["round_id"] = "legacy-" + hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()
            return row
        except FileNotFoundError: continue
        except Exception:
            if CFG.get("batch2_enabled") is True: raise
            corrupt = True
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
    if batch2_module() is not None:
        # 开奖后满10秒且收尾有证据才清理; 写失败保留守房记录待重启续守,
        # 绝不先清记录再假装收尾完成。
        if reason != "result_popup" and \
                time.time() < float(GUARD.get("draw_epoch") or 0) + 10:
            raise RuntimeError("guard cleanup before draw+10s refused")
        if reason != "result_popup" and not (ctx.get("cleanup_observed") or
                (GUARD.get("cleanup_done") is True and GUARD.get("cleanup_evidence") is True)):
            raise RuntimeError("missing cleanup evidence")
        source = load_possibly_joined()
        if not source or source.get("round_id") != ctx["round_id"]:
            raise RuntimeError("guard source missing, keep guard")
        if not save_possibly_joined(
                room, GUARD.get("prize", ""),
                GUARD.get("draw_epoch", 0),
                state=GUARD.get("state", "possibly_joined"),
                cleanup_done=True, cleanup_evidence=True):
            raise RuntimeError("guard cleanup write failed, keep guard")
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
                     ("植然方适", "植然方适"), ("宜婴红山茶花", "孙铱"), ("孙铱", "孙铱"), ("国岳", "国岳"), ("刘媛媛", "刘媛媛"), ("琦儿", "琦儿"), ("孙坚", "孙坚"), ("巴图", "巴图"), ("贾乃亮", "贾乃亮"), ("潮爸老刘", "潮爸老刘"), ("彩虹夫妇", "彩虹夫妇"), ("秦磊", "秦磊"))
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
    followed_rooms未配置时不限制(旧行为); 配置后名单外房不进不参加。
    batch4开: 三态 followed_status() is True 才算已关注, 资格未知
    (None) hold 不继续, 也不压成明确未关注 (旧调用方签名不变)。"""
    _b4m = globals().get("batch4_module")
    if _b4m is not None and _b4m() is not None:
        return followed_status(name) is True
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
            _b5 = batch5_module()
            _same_batch = (_b5.dedupe_same_batch(kept.get("draw") or 0,
                                                 q.get("draw") or 0)
                           if _b5 is not None else
                           abs((kept.get("draw") or 0) - (q.get("draw") or 0)) < 90)
            if room_key(kept.get("room", "")) == room_key(q.get("room", "")) and _same_batch:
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

def _user_reminder_notify(room, draw, kind, message):
    """提醒找不到/过期显式通知去重: 同房+开奖+类型只通知一次,
    不自搜不自关注。返回是否本次发出。"""
    key = "%s|%s|%s" % (room, int(draw or 0), kind)
    _seen = globals().setdefault("_USER_NOTIFY_SEEN", set())
    if key in _seen:
        return False
    _seen.add(key)
    _alert("USER_REMINDER_" + kind.upper(), room=room,
           draw_at=iso(draw) if draw else None, message=message)
    alog(room, "用户提醒通知", message)
    return True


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
            _b5 = batch5_module()
            if _b5 is not None:
                # batch5 5.3: normalize every reminder first (unknown
                # prize stays unknown, never default iPhone; draw>now
                # kept even within 20s, the +20 early-void is deleted;
                # expired draw<=now deleted + user told; not in the
                # followed list -> tell the user, keep the ticket in
                # queue待确认, never self-search/self-follow; guarding
                # reminder queues without tearing the guard), then
                # dedupe the batch to one ticket per room+draw.
                _decisions = []
                for it in items:
                    if not isinstance(it, dict) or not it.get("room"):
                        all_valid = False
                        continue
                    _room = str(it["room"])
                    _existing = next(
                        (q for q in queue
                         if canon_room(q.get("room", "")) == canon_room(_room)
                         and q.get("shared_from") == "user"
                         and q.get("draw", 0) > now), None)
                    _decisions.append(_b5.normalize_user_reminder(
                        it, now,
                        found_in_followed=followed_status(_room),
                        guarding=bool(GUARD), existing=_existing))
                _tickets = _b5.dedupe_user_reminders(
                    [d.get("ticket") for d in _decisions])
                _ticket_ids = {id(t) for t in _tickets}
                for _dec in _decisions:
                    _ticket = _dec.get("ticket")
                    _room = (_ticket or {}).get("room")
                    if _dec["action"] == "expired_delete_ticket":
                        globals().get("_user_reminder_notify", lambda *a: alog(a[0], "用户提醒通知", a[3]))(
                            _room, (_ticket or {}).get("draw"), "expired",
                            _dec.get("message") or "提醒轮次已过期, 没赶上")
                        continue
                    if _dec["action"] == "duplicate_keep_first_draw":
                        alog(_room, "用户提醒",
                             "重复提醒不顺延, 首次收票绝对开奖固化 "
                             + iso(_ticket["draw"]))
                        continue
                    if _dec["action"] == "invalid_no_time":
                        all_valid = False
                        alog(_room, "用户提醒",
                             "提醒无开奖时间/剩余分钟, 告知用户待补, 不导入")
                        continue
                    if id(_ticket) not in _ticket_ids:
                        continue  # duplicate reminder: one ticket only
                    _draw = _ticket["draw"]
                    hit = None
                    for q in queue:
                        if canon_room(q.get("room", "")) == canon_room(_room) and q.get("draw") == _draw:
                            hit = q
                            break
                    if hit is not None:
                        if hit.get("shared_from") != "user":
                            hit["shared_from"] = "user"
                            hit["source"] = "user"
                            hit["user_priority"] = True
                            alog(_room, "用户提醒", f"已有队列条目补来源标用户提醒 {iso(_draw)}开奖")
                        continue
                    _fk = followed_status(_room)
                    queue.append({
                        "room": _room,
                        "prize": _ticket.get("prize") or "未知待核",
                        "prize_unknown": bool(_ticket.get("prize_unknown")),
                        "draw": _draw, "found_at": iso(),
                        "shared_from": "user", "source": "user",
                        "label": "用户提醒", "user_priority": True,
                        "page_kind": "target",
                        "followed_known": _fk, "eligible": _fk})
                    imported += 1
                    if _dec["action"] == "notify_not_found":
                        globals().get("_user_reminder_notify", lambda *a: alog(a[0], "用户提醒通知", a[3]))(
                            _room, _draw, "not_found",
                            (_dec.get("message") or
                             f"关注列表找不到 {_room}, 请确认")
                            + " 票保留队列待确认, 不自搜不自关注")
                    elif _dec["action"] == "queue_do_not_interrupt_guard":
                        alog(_room, "用户提醒",
                             f"用户提醒轮次导入队列 {_ticket.get('prize') or '未知待核'} "
                             f"{iso(_draw)}开奖 已守房不拆守房, 守完再返")
                    else:
                        alog(_room, "用户提醒",
                             f"用户提醒轮次导入队列 {_ticket.get('prize') or '未知待核'} "
                             f"{iso(_draw)}开奖 本账号关注状态={_fk}")
                items = []  # batch5 branch consumed the snapshot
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
    # batch5: the +20s early-void is deleted (draw>now kept, user
    # reminders within 20s survive a restart); switch off = old +20.
    _keep_after = time.time() if batch5_module() is not None \
        else time.time() + 20
    try:
        q = json.load(open(os.path.join(STATE_DIR, "queue.json"), encoding="utf-8"))
        queue = [x for x in q if x.get("draw", 0) > _keep_after]
    except Exception:
        try:
            q = json.load(open(os.path.join(STATE_DIR, "queue.json.bak"), encoding="utf-8"))
            queue = [x for x in q if x.get("draw", 0) > _keep_after]
        except Exception:
            queue = []
    save_queue()
def prize_priority(prize, room=None):
    # 撞时间优先顺序(2026-12-21用户定): iPhone(0) > MacBook(1) > 其他手机(2),
    # 只在两轮开奖差<180秒只能选一轮时分高下; 差在窗口外按开奖先后两轮都抽。
    # 2026-12-16 23:36实测: 陈伯会员红包队列prize被截断成"总10钻石..."无iPhone字样,
    # 只看奖品文字与琦儿红米同级, 按最早选了琦儿丢陈伯iPhone轮; 红包房按房名判iPhone级。
    _b5 = batch5_module()
    if _b5 is not None:
        # batch5 5.1: tier by prize text only, host-name promotion
        # deleted (陈伯 iPad is tier 3, not iPhone tier); unknown
        # prize maps to 2 for legacy callers.
        _tier = _b5.prize_tier(prize)
        return 2 if _tier is None else _tier
    if room and any(r in str(room) for r in ("陈伯", "陈泽", "旭旭宝宝")): return 0
    _p = _ACCESSORY_RE.sub("", ocr_fix(prize)) if "_ACCESSORY_RE" in globals() else ocr_fix(prize)
    if re.search(r"iPhone|苹果\s*(?:1[678]|Duo)", _p, re.I): return 0
    if re.search(r"MacBook", _p, re.I): return 1
    return 2
def is_low_value_phone(prize):
    """低价值手机(2026-12-19用户双台规则): 非iPhone/MacBook的手机奖品;
    iPad/平板不在此列(供给<5时iPad口径不变)。"""
    _b5 = batch5_module()
    if _b5 is not None:
        return _b5.is_low_value_phone(prize)
    if prize_priority(prize) <= 1: return False  # iPhone/MacBook都不是低价值
    _p = _ACCESSORY_RE.sub("", normalize_prize_text(prize or ""))
    if re.search(r"iPad|平板", _p, re.I): return False
    return bool(re.search(r"红米|Redmi|(?:小米|华为|荣耀|OPPO|vivo|三星|Samsung|一加|OnePlus|真我|realme)\s*[A-Za-z0-9]|手机(?!壳)", _p, re.I))
def xiaomi_low_value_gate(prize, secs, known_rounds, now, room=None):
    """低价值门禁(iPhone优先)纯函数(2026-12-19用户: 有iPhone优先iPhone, 红米除非
    2分钟内开奖且同时iPhone在5分钟之后才参加)。返回(放行, 原因, 最近顶级轮)。
    known_rounds=本机队列+对方影子队列; 同批次/未关注轮不算。"""
    _b5 = batch5_module()
    if _b5 is not None:
        # batch5 5.1: peer-claimed top round still blocks, explicitly
        # ineligible (eligible=False) does not, unknown (None) still
        # blocks; redmi itself >120s does not join.  Known rounds are
        # annotated with eligible/peer_claimed, never filtered.
        _known = _known_rounds(known_rounds)
        _exclude = None
        if room and secs is not None:
            for _q in _known:
                if room_key(_q.get("room", "")) == room_key(room) and \
                        abs((_q.get("draw") or 0) - (now + secs)) < 90:
                    _exclude = _q.get("id")
                    break
        _dec = _b5.redmi_yield_decision(
            prize, secs, _known, now,
            already_guarding=bool(globals().get("GUARD")),
            exclude_id=_exclude)
        _blocking = _dec.get("blocking_round")
        if _dec["allow"]:
            return True, _dec["reason"], _blocking
        if _blocking:
            return False, (f"低价值轮剩余{secs}秒, 但最近iPhone/MacBook轮"
                           f"{_blocking.get('room')} {_blocking.get('prize')}"
                           f"剩余{int(_blocking['draw'] - now)}秒<=300, "
                           f"优先iPhone不参加本轮({ _dec['reason']})"), _blocking
        return False, f"低价值轮剩余{secs}秒>120, 只记队列不守房巡房找iPhone", None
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
    if batch5_module() is None:
        # 对方已认领/已守的顶级轮不挡小米(华为已覆盖, 小米抽低价值不撞它)
        # batch5开删除此剔除: 对方已认领顶级轮仍挡红米让位。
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
                if batch5_module() is not None:
                    try:
                        known.extend(COORD.shadow_peer_queue(
                            peer, now,
                            followed_rooms=CFG.get("followed_rooms"),
                            room_key=room_key))
                    except TypeError:
                        known.extend(COORD.shadow_peer_queue(peer, now))
                    # batch5: peer-claimed top rounds annotated, not
                    # filtered out; they still block redmi yield.
                    known = _known_rounds(known, peer=peer)
                else:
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
    _watch_min = q.get("watch_required_min")
    if _watch_min:
        # 观看任务轮次: 提前量=观看分钟*60+90秒操作余量, 覆盖
        # 低价值120秒上限和用户提醒原提前量, 否则返房时看不够。
        return max(lead, float(_watch_min) * 60 + 90)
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


_PEER_STOPPED_DOING = ("停抽", "待命", "离线", "显示配置", "通道",
                       "整理阶段", "中间时段", "刷视频")

def _peer_alive_now(peer, now, max_age_s=90):
    """分工用对端存活: 状态停更超90秒或明确停抽/待命/离线就不算活着。
    通用协同离线仍是coord.peer_alive的180秒, 这里只管分工干等/让轮,
    收紧不影响认领/接管口径。2026-12-30实测: 小米09:08启动先发布
    巡房清单刷新ts, 随即两条标准不满足退出, 停抽发布被10秒节流吞掉,
    华为09:09按180秒判小米活着在巡干等123秒, 清单3间没人看。"""
    if not peer:
        return False
    if any(s in str(peer.get("doing") or "") for s in _PEER_STOPPED_DOING):
        return False
    return now - float(peer.get("ts", 0) or 0) <= max_age_s

def _peer_patrolling(peer, now):
    """对方真在巡房的证据: 状态新鲜(<=90秒)且近240秒内有真巡房动作
    (查房认领/看清/暂缓)。只有刚刷新的ts不算: 启动发布后立刻退出的
    离线台没有新巡房动作, 华为必须全巡不干等。小米真巡时每间房都
    认领/看清发布, 240秒足够覆盖一间房+合法等待; 证据过期华为先巡,
    查房去重120秒防双看同一间, 分工在小米下一次认领后自动恢复。"""
    if not _peer_alive_now(peer, now):
        return False
    last = 0.0
    for ts in (peer.get("recent_checks") or {}).values():
        try:
            last = max(last, float(ts or 0))
        except (TypeError, ValueError):
            pass
    for rec in (peer.get("patrol_checks") or {}).values():
        if isinstance(rec, dict):
            for k in ("claimed_at", "seen_clear_at", "deferred_at"):
                try:
                    last = max(last, float(rec.get(k) or 0))
                except (TypeError, ValueError):
                    pass
    return bool(last) and now - last <= 240

def _peer_guarding(peer, now):
    guard = (peer or {}).get("guard") or {}
    return bool(guard) and (guard.get("state") == "unknown"
                            or float(guard.get("draw_epoch", 0) or 0) > now)

def _division_defer_join(cfg, q, peer, now):
    """分工(2026-12-30用户定: 小米多巡华为去抽): prefer_peer台(小米)
    发现/排队的普通轮先让华为参加; 华为守房中/离线、用户提醒、续守、
    或只剩<=75秒华为还没接(小米接手门槛40秒)时小米自己参加不漏轮。"""
    if not cfg.get("prefer_peer") or not q:
        return False
    if q.get("shared_from") == "user" or q.get("_recover_guard"):
        return False
    if q.get("watch_required_min"):
        return False  # 观看任务不让轮: 发现台提前进房累计, 让给对方会丢观看进度
    if not _peer_alive_now(peer, now) or _peer_guarding(peer, now):
        return False
    return float(q.get("draw", 0) or 0) - now > 75

def _join_primary_patrol_wait(cfg, queue_items, peer, now, last_patrol_at):
    """华为参加优先: 小米真在巡(有近240秒巡房证据且未守房)时, 队列
    已有20分钟内合格轮就不新开巡房、等返房参加; 无队列时巡房节流
    45秒一间, 小米连续巡。小米守房/离线/没在巡/状态停更超90秒时
    华为恢复全巡不节流不干等。"""
    if cfg.get("patrol_role") != "join_primary":
        return 0.0
    if not _peer_patrolling(peer, now) or _peer_guarding(peer, now):
        return 0.0
    for q in (queue_items or []):
        draw = float(q.get("draw", 0) or 0)
        if now < draw <= now + 1200 and q.get("eligible") is not False \
                and q.get("followed_known") is not False:
            return 30.0
    return max(0.0, min(30.0, 45.0 - (now - float(last_patrol_at or 0))))

def _division_wait(wait_s):
    """分工等待: 每2秒导入用户提醒, 队列轮到返房时刻立刻回主循环。"""
    _probe_legit_begin("queue_wait")
    try:
        end = time.time() + max(0.0, wait_s)
        while time.time() < end:
            import_user_queue()
            now = time.time()
            if any(float(q.get("draw", 0) or 0) - now
                   <= effective_return_lead(q, CFG.get("return_lead_s", 180))
                   for q in queue):
                return
            time.sleep(min(2.0, max(0.0, end - time.time())))
    finally:
        _probe_legit_end()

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
    if draw <= (now if batch5_module() is not None else now + 20):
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
    # 统一方案:对方已认领不挡参加(原peer_claimed过滤删除)

    if CFG.get("low_value_gate") and is_low_value_phone(q.get("prize")) and not (named or recovery):
        known = list(queue_items or [])
        known.extend(list(COORD_SHADOW) if "COORD_SHADOW" in globals() else [])
        if batch5_module() is not None:
            # batch5: annotate eligible/peer_claimed, never filter a
            # peer-claimed top round out of the redmi blockers.
            known = _known_rounds(known, peer=peer,
                                  peer_claimed_fn=peer_claimed_fn)
        else:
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

def prize_value_yuan(txt="", seg="", prize=""):
    """奖品参考价值(元): 先读面板¥金额/价值X元; 读不到时iPhone/MacBook/iPad
    按超过2000计, 其他奖品返回None(下午例外窗不参加, 防把低价值当高价值)。"""
    t = normalize_prize_text((txt or "") + " " + (seg or ""))
    vals = []
    for m in re.finditer(r"[¥￥]\s*([0-9][0-9,]{2,})", t):
        try: vals.append(int(m.group(1).replace(",", "")))
        except Exception: pass
    for m in re.finditer(r"价值\s*([0-9][0-9,]{2,})\s*元", t):
        try: vals.append(int(m.group(1).replace(",", "")))
        except Exception: pass
    if vals:
        return max(vals)
    p = normalize_prize_text(prize or "") + " " + normalize_prize_text(seg or "")
    if re.search(r"iPhone|MacBook|iPad|苹果\s*(?:1[678]|Duo)|会员红包", p, re.I):
        return 9999
    return None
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
    _member_target = room and any(x in str(room) for x in ("陈泽", "旭旭宝宝")) and "会员红包" in t
    if discount and not has_bag and not _member_target:  # 陈泽/旭旭会员红包=iPhone必须参加,满减字样不判折扣页(2026-12-29 21:08实测漏)
        return "discount"
    if is_diamond_bag(t) and not _member_target:
        # 2026-12-31陈伯01:08/01:13: 面板明摆"总1000钻石 1个福袋",
        # 背景游戏宣传横幅的苹果18Pro/小米平板被panel()混进txt,
        # 旧顺序先认宣传字样为目标奖品, 钻石轮被当平板/苹果参加守房,
        # 或被open_panel关掉换红包槽记panelfail连漏。面板奖品位是钻石
        # 就先定非目标, 宣传/聊天里的型号字样不算本轮奖品。
        return "nontarget"
    if is_target_prize(sg, room, t):
        return "target"
    # 2026-12-29潮爸老刘21:11: 福袋里有MacBookNeo but prize segment
    # was coupon text, classified uncertain -> cooldown past draw,
    # never queued. Target model anywhere in bag panel = target.
    if has_bag and re.search(r"MacBook|iPhone|iPad|平板|红米|Redmi", t, re.I) and not explicit_non_target_product(sg):
        return "target"
    if "福袋奖品" in t and sg.strip():
        # 奖品段明确读到且无目标型号: 明确非目标(配件/洗衣液等)
        if explicit_non_target_product(sg) or re.search(r"洗衣|平板|iPad|MacBook|iPhone|苹果|红米|Redmi", sg, re.I):
            return "nontarget"
        return "uncertain"
    # 2026-12-30陈伯00:40/00:43: 简化页"福袋 人已参与 总1000钻石 参与条件"
    # 奖品明确是钻石(不在手机/iPad/MacBook范围), 旧分类uncertain致巡房fail
    # 反复重进、还挡住同房其他图标。明确钻石=非目标, 不参加不冷却。
    if has_bag and re.search(r"总\s*\d*\s*钻", t):  # 数字被OCR拆丢(总 钻石)也是钻石奖品,2026-12-31陈伯00:29
        return "nontarget"
    return "uncertain"
def is_diamond_bag(txt):
    """明确钻石奖品福袋(面板奖品位总N钻石): 非目标, 跳过不冷却。
    型号否决只认奖品位: 福袋奖品段内型号, 或简化页奖品位"苹果18pro一台",
    或人已参加之后面板段内型号。背景宣传横幅/聊天里的苹果/平板字样
    不否决(2026-12-31陈伯: 宣传苹果18Pro+小米平板, 面板实为总1000钻石)。"""
    t = normalize_prize_text(txt or "")
    if not re.search(r"总\s*\d*\s*钻", t):
        return False
    if not any(k in t for k in ("人已参加", "人已参与", "参与条件", "去发表评论")):
        return False
    _model = r"iPhone|iPad|MacBook|苹果\s*(?:1[678]|Duo)|红米|Redmi|平板"
    if "福袋奖品" in t and "prize_segment" in globals() and re.search(_model, prize_segment(t), re.I):
        return False
    if re.search(r"(?:iPhone|iPad|MacBook|苹果\s*(?:1[678]|Duo)|红米|Redmi)[^，。；]{0,12}一台", t, re.I):
        return False
    _i = max(t.rfind("人已参加"), t.rfind("人已参与"))
    if _i >= 0 and re.search(_model, t[_i:], re.I):
        return False
    return True
def is_target_prize(seg, room=None, txt=""):
    """奖品段是否手机/iPad/MacBook(Codex四轮): 配件段先剥掉再判
    (iPhone17手机壳/华为耳机曾进参加); 陈泽/旭旭宝宝会员红包=iPhone
    只认会员红包标记, 不整房放行(陈伯房洗衣液曾进参加)。"""
    clean = _ACCESSORY_RE.sub("", normalize_prize_text(seg or ""))
    if re.search(r"\d+(?:\.\d+)?\s*英寸[^，。]{0,16}?平|iPhone|iPad|平板|MacBook|苹果\s*(?:1[678]|Duo)|红米|Redmi|(?:小米|华为|荣耀|OPPO|vivo|三星|Samsung|一加|OnePlus|真我|realme)\s*\d|手机(?!壳)", clean, re.I):  # 品牌不能单独当手机(Codex五轮)
        return True
    # 用户定会员红包必须参加,不再CFG默认关
    if room and any(x in str(room) for x in ("陈泽", "旭旭宝宝")) \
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
    _b5 = batch5_module()
    # 未知奖品不得抢明确手机轮前面(2027-01-02陈三废未知180秒到期,
    # 刘南希Pura低价值120秒尚未到期被未知先取走): qs含尚未到期近轮
    # 上下文时, 差<180秒且不能两轮都赶上, 更高档明确轮挡住低档/
    # 未知轮出发; 明确轮到期后按原档序/低价值门禁处理, 参数不变。
    def _tier99(q):
        if _b5 is not None:
            _t = _b5.prize_tier(q.get("prize"))
            return 99 if _t is None else _t
        return prize_priority(q.get("prize"), q.get("room"))
    def _both(a, b):
        if _b5 is not None:
            return _b5.both_feasible(
                {"draw": min(a["draw"], b["draw"])},
                {"draw": max(a["draw"], b["draw"])})
        return abs(a["draw"] - b["draw"]) - 10 >= 120
    # 有效阻挡者: 已被更高档淘汰的候选不得继续挡低档(Codex复审
    # 连锁阻挡: 未知70/Pura180/iPhone290, Pura被iPhone淘汰后
    # 未知应能出发与iPhone兼顾)
    _effective = []
    for q in sorted(qs, key=lambda x: (_tier99(x), x["draw"])):
        if q.get("followed_known") is False or q.get("eligible") is False:
            continue
        if any(_tier99(o) < _tier99(q)
               and abs(o["draw"] - q["draw"]) < 180 and not _both(o, q)
               for o in _effective):
            continue
        _effective.append(q)
    due = [q for q in due if q.get("shared_from") == "user" or not any(
        o is not q and _tier99(o) < _tier99(q)
        and abs(o["draw"] - q["draw"]) < 180 and not _both(o, q)
        for o in _effective)]
    if not due: return None
    if _b5 is not None:
        # batch5 5.3/5.4: user reminder highest priority; only when
        # the earliest two due rounds collide (<180s apart and the
        # second draws within join_at+60s operation time, so both
        # cannot be done) does prize tier decide; otherwise the
        # earlier draw goes first (enough time for both: do not drop
        # a MacBook/other-phone round to wait for iPhone).
        # 先判都赶得上, 只能选一才奖品排序(MacBook30/iPhone180
        # 都赶得上先MacBook, 不用粗only_one)
        return _b5.pick_next_round(due, now, only_one=None)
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
    _b5 = batch5_module()
    if _b5 is not None:
        # batch5: peer-claimed higher-tier round still blocks (claim
        # exclusion deleted); explicitly ineligible does not, unknown
        # still does.  Collision choice via pick_next_round.
        _cands = [q for q in _known_rounds(qs, peer=peer)
                  if q.get("eligible") is not False
                  and prize_priority(q.get("prize"), q.get("room")) < _tier
                  and abs(q["draw"] - draw_epoch) < 180]
        if not _cands:
            return None
        _current = {"room": room, "prize": prize, "draw": draw_epoch}
        _picked = _b5.pick_next_round(
            [_current] + _cands, time.time(), only_one=None)
        if _picked is _current:
            return None  # 都赶得上, 先本轮不让位
        if _picked is not None:
            # return the original queue object, not the annotation copy
            for q in qs:
                if q.get("room") == _picked.get("room") and \
                        q.get("draw") == _picked.get("draw"):
                    return q
            return _picked
        return None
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

def wait_for_patrol_queue(max_wait_s, full_wait=False):
    """等待巡房返房窗口时，每≤2秒导入新提醒并复核同一资格判断。
    返回True表示应回主循环处理到期返房；无合格候选(如对方已认领)则提前返回巡房。
    full_wait=True(dot142补修全冷却合法等待): 空队列/无候选也真睡满
    max_wait_s到最早冷却截止, 只被到期返房轮打断, 不提前醒空转。"""
    _probe_legit_begin("queue_wait")  # batch4: legit wait, deducted
    try:
        return _wait_for_patrol_queue_inner(max_wait_s, full_wait=full_wait)
    finally:
        _probe_legit_end()

def _wait_for_patrol_queue_inner(max_wait_s, full_wait=False):
    start = time.time(); _hb = start
    while time.time() - start < max(0.0, max_wait_s):
        # dot144: 合法等待写进度心跳(actions+status), watchdog按
        # actions停更>120秒判log_stale, 长等待每45秒报剩余防反复触发
        if time.time() - _hb >= 45:
            _hb = time.time()
            try:
                alog("列表页", "合法等待进度",
                     f"等待剩余{max(0.0, max_wait_s - (_hb - start)):.0f}秒 "
                     f"full_wait={bool(full_wait)}")
            except Exception:
                pass
        import_user_queue()
        peer = refresh_patrol_peer()
        blocked, nxt, to_return = patrol_deadline(
            queue, time.time(), CFG.get("return_lead_s", 180), peer=peer)
        if blocked and to_return is not None and to_return <= 0:
            return True
        if nxt is None and not full_wait:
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
_PROCESS_STATUS = [None]
_PROCESS_STARTED_AT = time.time()
def process_status():
    """Batch0: actual loaded paths/sha256, start time, effective switches."""
    switches = {k:v for k,v in CFG.items() if k.startswith("batch") and k.endswith("_enabled")}
    loaded = {k:getattr(v,"__file__",None) for k,v in _BATCH_MODS.items()}
    if _PROCESS_STATUS[0] is None or _PROCESS_STATUS[0].get("requested")!=switches or _PROCESS_STATUS[0].get("loaded")!=loaded:
        try:
            from config_check import process_status as _ps
            _PROCESS_STATUS[0] = _ps(
                "runner",
                [os.path.abspath(__file__), "stopguard.py", "shadow.py",
                 "events.py", "config_check.py", "batch012.py",
                 "coord.py", "maint.py", "watchdog.py"]+[f for f in loaded.values() if f],
                raw_config=CFG, started_at=_PROCESS_STARTED_AT)
            _PROCESS_STATUS[0].update(requested=switches,loaded=loaded)
        except Exception as exc:
            _PROCESS_STATUS[0] = {"process": "runner",
                                  "error": type(exc).__name__}
    return _PROCESS_STATUS[0]

def _iphone_hour_monitor():
    try:
        _rooms = iphone_rooms_this_hour()
        return {"hour": _hour_key(), "count": len(_rooms), "rooms": _rooms,
                "high_value_open": len(_rooms) < int(
                    CFG.get("high_value_iphone_max_rooms") or 5)}
    except Exception:
        return {"hour": _hour_key(), "count": None, "rooms": [],
                "high_value_open": False}
def write_status(room, doing, last):
    if DEVICE_LOCK is not None and DEVICE_LOCK.held:
        _check_ownership()
    coord_publish(doing)
    status = {"ts": iso(), "room": room, "doing": doing, "last": last, "guard": GUARD,
              "queue_next": queue_str(), "queue": queue, "shadow_queue": COORD_SHADOW, "stats": stats,
              "mode": CFG.get("mode"), "code_ver": CODE_VER,
              "iphone_rooms_hour": _iphone_hour_monitor()}
    if any(k.startswith("batch") and k.endswith("_enabled") and v is True
           for k, v in CFG.items()):
        status["process"] = process_status()
    # _commit使用同目录唯一临时文件、读回校验、单次os.replace, 不走_atomic_json的
    # 最长数秒重试/备份移动/直写兜底, 避免心跳状态写入拖慢主循环或暴露半截JSON。
    try:
        _commit(os.path.join(STATE_DIR, "status-now.json"), status)
    except Exception:
        pass
    _hm = globals().get("_b1_maybe_hourly")
    if _hm is not None:
        try:
            _hm()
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

def _io_deadline():
    scope = _READ_SCOPE.get()
    return min((v for v in (_DISPATCH_DEADLINE.get(), _ENTRY_DEADLINE.get(),
                            getattr(scope, "deadline", None)) if v is not None), default=None)

def _unified_patrol_idle(now,targets):
    return _unified.patrol_sleep_s(now,targets) if _unified else 30
def _patrol_sleep(seconds):
    left = _patrol_remaining()
    delay = seconds if left is None else min(seconds, left)
    deadline = _io_deadline()
    if deadline is not None:
        delay = min(delay, max(0, deadline-time.time()))
    if CFG.get("four_conditions") and _GATE_GUARD is not None:
        if deadline is None:
            _GATE_GUARD.wait(delay)
        else:
            _GATE_GUARD.wait(delay, deadline=deadline)
    else:
        time.sleep(delay)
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

def _req_http(path, data=None, timeout=15, request_id=None):
    # 单步超时上限15秒(2026-12-14 12:25停更): 读屏正常3-8秒, 点按/滑动<2秒;
    # 旧40秒让单步卡住最长拖40秒、读屏重试拖124秒, 队列轮次直接过期
    headers = {"X-Token": TOKEN, "Content-Type": "application/json"}
    if request_id:  # batch1: shared bridge<->runner request_id
        headers["X-Request-Id"] = request_id
    r = urllib.request.Request(BASE + path,
        data=json.dumps(data).encode() if data else None,
        headers=headers)
    with urllib.request.urlopen(r, timeout=timeout) as f:
        b = f.read()
        return json.loads(b) if b[:1] == b"{" else b

def _req(path, data=None, timeout=15):
    left = _patrol_remaining()
    if left is not None:
        timeout = min(float(timeout), float(left))
    _scope = _READ_SCOPE.get() if "_READ_SCOPE" in globals() else None
    if _scope is not None and getattr(_scope, "deadline", None):
        _left = _scope.deadline - time.time()
        if _left <= 0:
            raise TimeoutError("logical_read_deadline_passed")
        timeout = min(float(timeout), float(_left))
    base_path = str(path).split("?", 1)[0]
    readonly = base_path in ("/ocr", "/health", "/shot")
    # batch1: mint request_id for /ocr so bridge frame records and
    # runner events share one id; gate-guard path keeps the old call
    # shape (bridge mints the id and returns it in the response).
    request_id = None
    if base_path == "/ocr" and (_b1_on("shadow") or _b1_on("events")
                                or CFG.get("batch2_enabled") is True
                                or CFG.get("batch4_enabled") is True):
        request_id = uuid.uuid4().hex
        _B1_CTX["request_id"] = request_id
    deadline = _io_deadline()
    if deadline is not None:
        def bounded():
            remaining = min(timeout, deadline - time.time())
            if remaining <= 0:
                raise TimeoutError("http_deadline")
            return _req_http(path, data, remaining, request_id=request_id)
        if CFG.get("four_conditions") and readonly and _GATE_GUARD is not None:
            return _GATE_GUARD.call_readonly(bounded, deadline=deadline)
        return bounded()
    if CFG.get("four_conditions") and readonly and _GATE_GUARD is not None:
        return _GATE_GUARD.call_readonly(_req_http, path, data, timeout,
                                         request_id=request_id)
    return _req_http(path, data, timeout, request_id=request_id)

def _ocr_once(t0):
    d = _req("/ocr")
    _ocr_seq[0] += 1
    _append("ocr-raw", {"seq": _ocr_seq[0], "ts": iso(), "dur_ms": int((time.time()-t0)*1000),
                        "lines": d.get("lines", []),
                        "shot_ms": d.get("shot_ms"), "ocr_ms": d.get("ocr_ms"),
                        **(_b1_frame_fields(d) if (_b1_on("shadow") or _b1_on("events")) else {})})
    _b1_observe_ocr(d, _B1_CTX.get("request_id"))  # batch1 shadow+raw
    # batch4: remember which frame this was (request_id) so a later
    # unreadable count can tell an independent failure from a reread
    # of the same frame (E7 refinement).
    _frame = d.get("frame") or {}
    _rid = (d.get("request_id") or _frame.get("request_id")
            or _B1_CTX.get("request_id") or "seq:%d" % _ocr_seq[0])
    _LAST_OCR_FRAME[0] = {"request_id": _rid, "ts": time.time()}
    return d

def ocr():
    t0 = time.time()
    _b4 = batch4_module()
    if _b4 is not None:
        # batch4 4.3: one logical read = 2 requests total including
        # the first (range(3) deleted); outer rereads in the same
        # scope share the budget and cannot amplify a 502; failure
        # is unknown, never a blind tap, never +1 unreadable.
        try:
            return _run_logical_read(_b4, lambda: _ocr_once(t0))
        except Exception as e:
            clog("ocr_fail", str(e))
            return {"lines": [], "ocr_failed": True, "err": str(e)}
    last = None
    for i in range(3):
        try:
            return _ocr_once(t0)
        except Exception as e:
            last = e; _patrol_sleep(2)
    clog("ocr_fail", str(last))
    return {"lines": [], "ocr_failed": True, "err": str(last)}
def ocr_safe():
    try: return ocr()
    except Exception: return None
def ocr_region(region):
    """裁剪识图(2026-12-17提速): 只截左上角图标区轮询, 图标一弹出立刻点。"""
    def _region_once():
        d = _req(f"/ocr?region={region[0]},{region[1]},{region[2]},{region[3]}")
        _b1_observe_ocr(d, _B1_CTX.get("request_id"))  # region frame, marked
        return d
    _b4 = batch4_module()
    if _b4 is not None:
        # region frames share the logical-read budget of their scope
        return _run_logical_read(_b4, _region_once)
    return _region_once()
def ocr_region_safe(region):
    try: return ocr_region(region)
    except Exception: return None
def _action_req(path, data, retries=0):
    # bridge 502/超时接住不崩溃(2026-12-18 23:27上滑502未接住崩溃2分26秒,
    # 00:38/01:1x同型): 502时动作是否已执行未知, tap/key绝不盲重试(防重复
    # 参加/付费), 返回ok=False交后续读屏核实真实状态; swipe只在列表/刷视频
    # 用, 有界重试1次。状态以读屏为准, 不以动作回执为准。
    last = None
    _deadline = _DISPATCH_DEADLINE.get() \
        if "_DISPATCH_DEADLINE" in globals() else None

    def _dispatch(path_, data_):
        if _deadline is not None and time.time() >= _deadline:
            return {"ok": False, "err": "dispatch_deadline",
                    "dispatched": False}
        return _req(path_, data_)

    for i in range(retries + 1):
        try:
            return _device_action(_dispatch, path, data)
        except GateBusy:
            return {"ok": False, "err": "gate_busy", "dispatched": False}
        except TimeoutError as exc:
            if str(exc) in ("gate_deadline", "action_lock_deadline", "http_deadline"):
                return {"ok": False, "err": str(exc), "dispatched": False}
            return {"ok": False, "err": str(exc)}
        except Exception as e:
            last = e
            clog("action_fail", f"{path} 第{i+1}次失败 {e}")
            if i < retries:
                _patrol_sleep(2)
    return {"ok": False, "err": str(last)}
def tap(x, y):
    # 普通点按input tap(2026-12-21 17:02-17:10实测: 同点滑动120ms点底栏
    # 「我」下午几十次全失败、17:02又失败, 改input tap同坐标一次进主页,
    # 随后关注/直播中/福袋图标均由input tap打开; 点按仍间歇被吞, 回列表
    # 重试走nav_tap换落点/换手法, 不靠单一手法硬点)
    if _unified is not None:
        return _unified.tap_checked(STATE_DIR, lambda: _action_req("/tap", {"x": int(x), "y": int(y)}))
    return _action_req("/tap", {"x": int(x), "y": int(y)})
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

def _icon_time_hit(l):
    """Pure mm:ss icon hit guard (dot136 fake clock): in-content phone
    clock 11:34 at (244,249) was taken as bag countdown. True bag
    countdown slots sit x<=235, y>=255 (Huawei 264-276, Xiaomi ~321);
    clock/background digits outside that band are not bag icons."""
    import re as _re
    if not _re.fullmatch(r"[7]?\d{1,2}[:：]\d{2}", str(l.get("text","")).strip()):
        return False
    return l.get("x",999) <= 235 and 255 <= l.get("y",0) < 340

def _icon_digit_anomaly(l):
    """dot139: OCR dropped colon, true 02:38 read as 70238 at (140,272).
    Digit shape alone is NOT a hit (dot136 fake clock); it only triggers
    one visual pink-bag check. Slot band same as _icon_time_hit."""
    import re as _re
    # dot140: true 02:39 read as 00239 (extra leading 0) at (140,271),
    # pink 待参与 bag in diag frame; 00MMSS shape too. Visual gate decides.
    m = _re.fullmatch(r"(?:7|0|00)?(\d{2})(\d{2})", str(l.get("text","")).strip())
    if not m or int(m.group(1)) > 59 or int(m.group(2)) > 59:
        return False
    return l.get("x",999) <= 235 and 255 <= l.get("y",0) < 340

def _pink_bag_ratio(png, x, y):
    """Visual pink lucky-bag evidence in the slot above the countdown
    text. Calibrated on raw frames: true pink bag slot 15.5% pink,
    fake-clock frame slot 0%. Returns None when undecodable."""
    try:
        import io as _io
        from PIL import Image as _Image
        im = _Image.open(_io.BytesIO(png)).convert("RGB")
        sx = im.size[0] / 720.0
        box = im.crop((max(0,int((x-45)*sx)), max(0,int((y-95)*sx)),
                       int((x+45)*sx), int((y+15)*sx)))
        px = list(box.getdata())
        if not px:
            return None
        pink = sum(1 for r,g,b in px
                   if r > 180 and 60 < g < 170 and b > 100 and r > g + 40)
        return pink / len(px)
    except Exception:
        return None

def _visual_bag_hit(l, ratio):
    """Icon exists, seconds unknown: anomaly digits + visual pink bag.
    Draw time is still read only from the opened panel."""
    return bool(_icon_digit_anomaly(l) and ratio is not None and ratio >= 0.08)

def _panel_open_ok(txt):
    """Panel-open evidence (dot135 ad misread): 超级福袋 alone in ad/
    comment text is not a panel; require a task-area anchor too."""
    return any(k in txt for k in ("福袋奖品","福袋任务","参与条件",
        "一键发表评论","去发表评论","人已参加","人已参与","等待开奖",
        "任务已完成","抽奖任务","参与抽奖","参与任务抽奖","发送评论"))

def _comment_success(txt):
    return any(k in txt for k in ("已成功参与","成功参与","参加成功","参与成功"))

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
    ("会员页", ("充值并支付",), None),      # 点"我知道了", 绝不充值; 左侧"待抢专属会员"浮卡不是弹窗(2026-12-29旭旭宝宝截图), 误认会让open_panel直接放弃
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

def _foreground_popup_kind(d, room=None):
    """Foreground-first popup kind (unresponsive > coupon > payment >
    rest), regardless of background list/room text. Batch2 only."""
    if batch2_module() is None or not d:
        return None
    _cat, kinds = _classify_frame(d, room)
    for want in ("应用无响应", "优惠券", "支付/团购"):
        if want in kinds:
            return want
    return kinds[0] if kinds else None

def _foreground_handle(room, d, context):
    """If a foreground unresponsive/coupon popup is present, handle it
    once via close_popup and return the new frame; else None. This is
    the entry-point funnel so list/room recognition never wins over a
    foreground popup (557-frame + 00:11 scenes)."""
    if batch2_module() is None or not d:
        return None
    kind = _foreground_popup_kind(d, room)
    if kind in ("应用无响应", "优惠券"):
        return close_popup(room, d, context=context)
    return None

def close_popup(room, d, allow_back=False, context="close_popup",
                entry_point=None):
    """读屏有弹窗就按X关掉, 关完复读确认。返回新读屏; 无弹窗返回None。
    返回键在直播间会退房(09:43实测), 默认不用, 只有allow_back(列表/刷视频)才用。
    batch2开: 无响应弹窗先过decide_force_stop(守房/停令只记录不关,
    返回原帧不冒充无弹窗), 优惠券先过decide_coupon_handling(只关券
    继续原动作, 失败只计数记录永不强停); 其余弹窗段不变。"""
    txt = " ".join(texts(d)); kind = popup_kind(txt)
    _cv = globals().get("_capture_verify_result")
    if _cv is not None:
        try:
            _cv(room, d)
        except Exception:
            pass
    _bf = globals().get("_late_result_backfill")
    if _bf is not None:
        try:
            _bf(room, d, context=context)
        except Exception:
            pass
    _b2 = batch2_module()
    if _b2 is not None:
        _fgk = globals().get("_foreground_popup_kind")
        if _fgk is not None:
            kind = _fgk(d, room) or kind
    if not kind: return None
    t0 = time.time()
    if kind == "应用无响应":
        if _b2 is None:
            if guarding_future(): return None
        else:
            _dec = _b2_decide(_b2, room=room, d=d,
                              entry_point=entry_point or context,
                              category="popup_unresponsive",
                              popup_kinds=(kind,))
            if not _dec["close_douyin"]:
                _LAST_REOPEN[0] = _b2.make_reopen_result(
                    False, stage="close_popup_unresponsive",
                    detail=_dec["reason"])
                alog(room, "关弹窗",
                     f"应用无响应但强停判定不关({ _dec['reason']}), "
                     f"只记录不点关闭应用", t0)
                return d
        btn = find(d, ["关闭应用"])
        if _b2 is not None:
            if not _dec.get("button_xy") or _is_guarding() or not _stop_snapshot(_b2)["can_launch"]:
                return d
            if not _fault_try_execute("unresponsive", entry_point or context,
                                      lambda: tap(*_dec["button_xy"])):
                _LAST_REOPEN[0] = _b2.make_reopen_result(False, detail="close_tap_unconfirmed_or_blocked")
                return d
        elif btn:
            tap(btn[0]["x"], btn[0]["y"])
        else:
            tap(*tuple(geo("popup_unresponsive_xy")))
        _patrol_sleep(3)
        if _b2 is not None and (_is_guarding() or not _stop_snapshot(_b2)["can_launch"]):
            return d
        # 关闭后重开抖音, 后续navigate_to_list走我→关注→直播中回列表
        try:
            _device_run(["adb", "-s", CFG["device"], "shell", "monkey", "-p", "com.ss.android.ugc.aweme",
                            "-c", "android.intent.category.LAUNCHER", "1"],
                           capture_output=True, timeout=20 if _patrol_remaining() is None else min(20, _patrol_remaining()))
        except Exception as e:
            alog(room, "关弹窗", f"应用无响应点关闭应用后重开抖音失败 {e}", t0)
            d2 = ocr_safe()
            if _b2 is not None:
                _LAST_REOPEN[0] = _b2.make_reopen_result(
                    False, stage="close_popup_unresponsive",
                    category_after=_classify_frame(d2, room)[0],
                    detail=str(e))
            return d2
        _patrol_sleep(8)
        d2 = ocr_safe()
        gone = d2 is not None and popup_kind(" ".join(texts(d2))) != kind
        if _b2 is not None:
            _LAST_REOPEN[0] = _b2.make_reopen_result(
                gone, stage="close_popup_unresponsive",
                category_after=_classify_frame(d2, room)[0])
        alog(room, "关弹窗", f"应用无响应点关闭应用重开抖音{'成功' if gone else '未确认'}, 不点等待", t0)
        return d2
    if kind == "优惠券" and _b2 is not None:
        _claim = globals().get("_coupon_claim_once")
        if _claim is not None and not _claim(context, d):
            alog(room, "关弹窗", "优惠券本帧已处理一次, 不重复关不增不清计数, 续原动作", t0)
            return d
        _cdec = _b2_coupon_decide(_b2, room, context)
        if _cdec["action"] != "close_coupon_only":
            alog(room, "关弹窗",
                 f"优惠券判定不操作({_cdec['reason']}), 只记录", t0)
            return d
    if _b2 is not None and kind not in ("优惠券",):
        _stop = _stop_snapshot(_b2)
        if not _stop["can_launch"]:
            alog(room, "关弹窗", f"停令生效不操作{kind}弹窗, 只记录", t0)
            return d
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
    if kind == "优惠券" and _b2 is not None:
        # 券只处理一次续原动作: 不增不清任何计数, 永不升级强停。
        pass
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
    if _is_guarding():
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

def recover_app(room, decision=None):
    """adb force-stop + monkey 重开。开关关: 旧行为原样(含巡房预算
    PatrolYield)。开关开: 调用方必须先过decide_force_stop且
    close_douyin=True才许调用, 函数内再复查守房+停令防竞态;
    巡房预算不再拦强停(近轮不挡); 成功/失败都返回make_reopen_result
    并存_LAST_REOPEN供上层取(旧坐标禁用判定靠它)。"""
    _b2 = batch2_module()
    if _b2 is None:
        left = _patrol_remaining()
        if left is not None and left < 45:
            raise PatrolYield()  # 预算不够强停重开, 先返房, 不拖过返房时刻
        t0 = time.time()
        try:
            _device_run(["adb", "-s", CFG["device"], "shell", "am", "force-stop", "com.ss.android.ugc.aweme"],
                           capture_output=True, timeout=15 if left is None else min(15, left))
            _patrol_sleep(2)
            left = _patrol_remaining()
            _device_run(["adb", "-s", CFG["device"], "shell", "monkey", "-p", "com.ss.android.ugc.aweme",
                            "-c", "android.intent.category.LAUNCHER", "1"],
                           capture_output=True, timeout=20 if left is None else min(20, left))
        except PatrolYield:
            raise
        except Exception as e:
            alog(room, "通道断恢复", f"强制停止抖音重开异常 {e}, 交主循环读屏再判", t0)
            return
        _patrol_sleep(8)
        alog(room, "通道断恢复", "强制停止抖音重开", t0)
        return
    t0 = time.time()
    if not decision or not decision.get("close_douyin"):
        _LAST_REOPEN[0] = _b2.make_reopen_result(
            False, detail="blocked_no_force_stop_decision")
        alog(room, "通道断恢复",
             "recover_app未过强停判定(close_douyin非True), 不执行adb强停", t0)
        return _LAST_REOPEN[0]
    _guard, _guards, _load_err = _guard_snapshot()
    if (_b2.guard_protection(_guard, _guards, _load_err)["protected"]
            or not _stop_snapshot(_b2)["can_launch"]):
        _LAST_REOPEN[0] = _b2.make_reopen_result(
            False, detail="blocked_guard_or_stop")
        alog(room, "通道断恢复",
             "强停执行前复查守房/停令命中, 不执行adb强停只记录", t0)
        return _LAST_REOPEN[0]
    _method = decision.get("execution_method") or (
        "tap_close_app" if decision.get("path") == "unresponsive"
        else "force_stop")
    if _method == "tap_close_app" and not decision.get("button_xy"):
        _LAST_REOPEN[0] = _b2.make_reopen_result(
            False, detail="unresponsive_button_not_locatable_no_force_stop")
        alog(room, "通道断恢复",
             "无响应但关闭应用按钮不可定位, 不点不force-stop只记录", t0)
        return _LAST_REOPEN[0]
    def close_action():
        if _method == "tap_close_app":
            return tap(*decision["button_xy"])
        result = _device_run(["adb", "-s", CFG["device"], "shell", "am", "force-stop", "com.ss.android.ugc.aweme"],
                             capture_output=True, timeout=15)
        return {"ok": getattr(result,"returncode",0)==0,"dispatched":True}
    try:
        if not _fault_try_execute(decision.get("path"),decision.get("entry_point") or "recover_app",close_action):
            _LAST_REOPEN[0] = _b2.make_reopen_result(False,detail="fault_limit_6th_execution_prohibited_or_unconfirmed")
            return _LAST_REOPEN[0]
        time.sleep(3 if _method=="tap_close_app" else 2)
        if _is_guarding() or not _stop_snapshot(_b2)["can_launch"]:
            raise RuntimeError("reopen_blocked_guard_or_stop")
        _device_run(["adb", "-s", CFG["device"], "shell", "monkey", "-p", "com.ss.android.ugc.aweme",
                        "-c", "android.intent.category.LAUNCHER", "1"],
                       capture_output=True, timeout=20)
    except Exception as e:
        alog(room, "通道断恢复", f"关闭抖音重开异常 {e}, 交主循环读屏再判", t0)
        _LAST_REOPEN[0] = _b2.make_reopen_result(False, detail=str(e))
        return _LAST_REOPEN[0]
    time.sleep(8)
    try:
        _d2 = ocr_safe()
    except BaseException as e:
        # 巡房预算到期(PatrolYield)不吞: 先存reopen结果供上层
        # 判定旧坐标禁用, 再上抛交返房逻辑。
        _LAST_REOPEN[0] = _b2.make_reopen_result(
            False, detail="reopen_read_interrupted:%s" % type(e).__name__)
        raise
    _cat_after = _classify_frame(_d2, room)[0]
    # Reopen success requires navigating 我→关注→直播中 and proving
    # the following-live list; feed/live alone is not proof, and
    # failure forbids old coordinates (caller re-finds the card).
    _nav = globals().get("navigate_to_list")
    _nav_d = None
    if _cat_after != "popup_unresponsive" and _nav is not None:
        try:
            _nav_d = _nav()
        except Exception:
            _nav_d = None
    _ok = bool(_nav_d is not None and is_live_list(_nav_d))
    _LAST_REOPEN[0] = _b2.make_reopen_result(
        _ok, category_after=_classify_frame(_nav_d, room)[0]
        if _nav_d is not None else _cat_after,
        detail="navigated_me_following_live" if _ok
        else "reopen_navigate_following_live_failed_old_coord_forbidden")
    _fr = globals().get("_fault_record")
    if _fr is not None:
        _fr("close_douyin", "result", "recover_app",
            category=decision.get("path"),
            detail="reopen_ok=%s" % _ok)
        if _ok:
            _fr("close_douyin", "recovered", "recover_app",
                category=decision.get("path"))
    alog(room, "通道断恢复",
         f"关闭抖音重开 reopen_success={_ok} category_after={_cat_after} "
         f"method={_method}", t0)
    return _LAST_REOPEN[0]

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
            _b2 = batch2_module()
            if _b2 is not None:
                # batch2开: 导航失败本身不关抖音, 以当前帧分类过
                # decide_force_stop(无响应/真读不清满3两条路径);
                # 600秒限频删除(两条路径本身限频)。
                _cur = ocr_safe()
                _dec = _b2_decide(
                    _b2, room="列表页", d=_cur, entry_point="navigate",
                    unreadable_streak_before=ui_unresolved_streak[0],
                    independent_failure=True)
                ui_unresolved_streak[0] = _dec["unreadable_streak"]
                if (_dec["close_douyin"] and _queue_retry_draw()
                        and _dec.get("category") == "unreadable"):
                    alog("列表页", "通道断恢复",
                         "回列表失败但队列轮进房重试中, 强停延后不打断本轮")
                    return None
                if _dec["close_douyin"]:
                    alog("列表页", "通道断恢复",
                         f"连续回列表失败3次且强停判定命中({_dec['reason']}), "
                         f"强制停止抖音重开")
                    recover_app("列表页", decision=_dec)
                    continue
                alog("列表页", "通道断恢复",
                     f"连续回列表失败3次但强停判定不关({_dec['reason']}), "
                     f"退避45秒读屏复查")
                _patrol_sleep(45)
                return None
            if time.time() - _nav_last_force[0] < 600:
                alog("列表页", "通道断恢复", "回列表仍失败且10分钟内已强停过, 不再强停, 退避45秒读屏复查")
                _patrol_sleep(45)
                return None
            _nav_last_force[0] = time.time()
            alog("列表页", "通道断恢复", "连续回列表失败3次, 强制停止抖音重开(10分钟内只此一次)")
            recover_app("列表页")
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
            d = close_popup("列表页", d, allow_back=True, context="navigate") or d
            _fgk = globals().get("_foreground_popup_kind")
            if _fgk is not None and _fgk(d, "列表页"):
                continue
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
        d = close_popup("列表页", d, allow_back=True, context="navigate") or ocr()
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
    rooms = []
    for l in d["lines"]:
        if (l["y"] >= geo("room_min_y") and l["text"] not in ("红包", "卖货") and 2 <= len(l["text"]) <= 12
                and not re.search(r"卖货|直播间|万人|热销|消费券|大促|欢迎|商品|推荐|直播中|正在直播|10万|收官|决赛|来也|大舞台|正在|我的关注|综合排序|全部|已关注|群聊|作品未看|店铺|橱窗|隐私|暂时没有更多|没有更多了|暂无更多", l["text"])):
            ax = 65 if l["x"] < 360 else 405
            rooms.append((l["text"], ax, l["y"]))
    # 2026-12-30我是晴天: 卡面顶部横幅含博主名(y1149)被当房名行,
    # 点位ay-150落到上一行琦儿卡。真房名行下方25-70px有副标题行;
    # 关注名候选无副标题行时是横幅/标题, 点位下移到同列下方
    # 180-320px的卡面底部行, 进房点卡中心才落在目标卡内。
    _adj = []
    for _name, _ax, _ay in rooms:
        _col = _ax < 360
        _has_sub = any((l["x"] < 360) == _col and 25 <= l["y"] - _ay <= 70
                       for l in d["lines"])
        if not _has_sub and is_followed(_name):
            _below = [l["y"] for l in d["lines"]
                      if (l["x"] < 360) == _col and 180 <= l["y"] - _ay <= 320]
            if _below:
                _ay = min(_below)
        _adj.append((_name, _ax, _ay))
    rooms = _adj
    alog("列表页", "查房发现", f"列表房间{[r[0] for r in rooms]}")
    rooms = [r for r in rooms if not is_pseudo_room(r[0])]  # 伪房名不进候选/找房, 防绕冷却进真房
    if batch4_module() is not None:
        # First discovery: remember card titles as find-only
        # candidates; authorization still needs the nameplate.
        _load = globals().get("_load_list_aliases")
        if _load is not None:
            _load()
        for _name, _ax, _ay in rooms:
            _LAST_LIST_TITLE.setdefault(_name, _name)
    return rooms, d

def exit_room(room):
    t0 = time.time()
    for i in range(2):
        tap(*geo("exit_xy")); _patrol_sleep(1.2); d = ocr_safe()
        _fh = globals().get("_foreground_handle")
        if d is not None and _fh is not None:
            _d2 = _fh(room, d, "exit_room")
            if _d2 is not None:
                d = _d2  # 退房X识图实测(677,168)
        if d is not None and is_live_list(d):
            alog(room, "退房", f"点退房X(677,168)第{i+1}次回列表", t0, tap={"x": 677, "y": 168}); return d
        if d is not None and popup_kind(" ".join(texts(d))):
            _pk = popup_kind(" ".join(texts(d)))
            d = close_popup(room, d, context="exit_room") or d  # 弹窗挡退房X先关弹窗
            if is_live_list(d):
                alog(room, "退房", "关弹窗后已回列表", t0); return d
            if batch2_module() is not None:
                # batch2开: 关券走decide_coupon_handling只关券继续退房
                # 循环, 失败计数只记录永不强停(旧关2次失败强停删除);
                # 无响应走close_popup内decide_force_stop。
                pass
            elif popup_kind(" ".join(texts(d))) == _pk:
                _coupon_fails = globals().get("_exit_coupon_fails", 0) + 1
                globals()["_exit_coupon_fails"] = _coupon_fails
                if _coupon_fails >= 2:
                    globals()["_exit_coupon_fails"] = 0
                    alog(room, "退房", f"{_pk}弹窗关2次失败, 强停抖音升级回列表(D批, 不再耗200秒)", t0)
                    recover_app(room); d = navigate_to_list()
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
    _b2 = batch2_module()
    if _b2 is not None:
        # batch2开: 退房失败本身不关抖音, 分类当前帧过
        # decide_force_stop, 命中两条路径才强停。
        _cur = d if d is not None else ocr_safe()
        _dec = _b2_decide(
            _b2, room=room, d=_cur, entry_point="exit_fallback",
            unreadable_streak_before=ui_unresolved_streak[0],
            independent_failure=True)
        ui_unresolved_streak[0] = _dec["unreadable_streak"]
        if not _dec["close_douyin"]:
            alog(room, "退房",
                 f"返回键后仍未回列表但强停判定不关({_dec['reason']}), "
                 f"交主循环读屏再判", t0)
            return ocr()
        alog(room, "退房", "返回键也无效且强停判定命中，强制停止抖音重开", t0)
        recover_app(room, decision=_dec); d = navigate_to_list()
        if d is not None:
            alog(room, "退房", "强停重开后回列表", t0); return d
        alog(room, "退房", "强停重开后仍未能回列表", t0); return ocr()
    alog(room, "退房", "返回键也无效，强制停止抖音重开", t0)
    recover_app(room); d = navigate_to_list()
    if d is not None:
        alog(room, "退房", "强停重开后回列表", t0); return d
    alog(room, "退房", "强停重开后仍未能回列表", t0); return ocr()

def page_stable(d):
    """页面是否已加载成直播间(区分真无图标与未加载完整): 有直播间标志文字才算稳定。"""
    if not d or len(d.get("lines", [])) < 5: return False
    txt = " ".join(texts(d))
    if any(k in txt for k in ("加载中", "正在加载", "网络异常", "点击重试")): return False
    if is_live_list(d): return False  # 仍停直播列表不算进房稳定(Codex三轮: 列表页含直播/关注曾被算完整观察无图标)
    return any(k in txt for k in ("关注", "粉丝", "直播", "评论", "说点什么", "购物", "福袋", "红包"))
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
def _host_nameplate(d):
    """Nameplate name when exactly one readable name row, else None
    (name not read clear).  Shared by old/new host_state paths."""
    offset = geo("exit_xy")[1] - GEO_DEFAULT["exit_xy"][1]
    names = [l for l in d.get("lines", []) if 100 <= l.get("x", 0) <= 320
             and 82 + offset <= l.get("y", 0) <= 102 + offset
             and re.search(r"[A-Za-z\u4e00-\u9fff]", l["text"])
             and not re.search(r"点赞|本场|人气第|^(已关注|关注|会员|小时榜)$", l["text"].strip())]
    if len(names) != 1 or names[0].get("score", 1) < .85:
        return None
    return names[0]["text"].strip() or None

def _save_list_alias(actual, title):
    """First trustworthy nameplate: save host + card title.  The
    title alias only finds the card later; it never authorizes."""
    if not actual or not title or actual == title:
        return
    _LAST_LIST_TITLE[actual] = title
    try:
        path = os.path.join(STATE_DIR, "list_aliases.json")
        data = {}
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh) or {}
        except Exception:
            data = {}
        data[actual] = title
        _atomic_json(path, data)
    except Exception:
        pass


def _load_list_aliases():
    try:
        with open(os.path.join(STATE_DIR, "list_aliases.json"),
                  encoding="utf-8") as fh:
            data = json.load(fh) or {}
        for k, v in data.items():
            _LAST_LIST_TITLE.setdefault(k, v)
    except Exception:
        pass


def host_state(room, d):
    """same=名片确属本房; other=名片确属他人/仿冒(立刻拦);
    unknown=名片没读清。用户2026-12-21 17:46定: 从关注直播中列表
    点进去就信是本人, 名字看不清不拦(身份太严曾拦掉三人5轮);
    明确别人/同款旗舰店仿冒才拦; 非关注列表来源读不清仍unknown拦。
    batch4开: 改走 entry.identity_decision (四身份分开, 精确相等
    不简化, 名不清补读不沿用旧身份, 资格未知 hold, 仿冒/未关注
    拦, 串房按实际主播记账不继承), 映射回 same/other/unknown,
    全部旧调用方签名不变; 关注列表来源信本人放行与 core_match/
    canon 简化回落在本分支删除。"""
    if not d or is_live_list(d) or is_lock_screen(d) or is_login_page(d):
        return "other"

    def _nameplate(frame):
        offset = geo("exit_xy")[1] - GEO_DEFAULT["exit_xy"][1]
        # 2026-12-30憨憨金: 大标题林清轩年终补x289压名牌被当主播名
        # 判未关注拦房(福袋iPhone18pro在屏)。真名牌中心x<=~240,
        # 收窄到260排除标题行; 读不到名牌按读不清不拦(关注列表进房)。
        names = [l for l in frame.get("lines", [])
                 if 80 <= l.get("x", 0) <= 260
                 and 70 + offset <= l.get("y", 0) <= 120 + offset
                 and re.search(r"[A-Za-z\u4e00-\u9fff]", l["text"])
                 and not re.search(r"点赞|本场|人气第|^(已关注|关注|会员|小时榜)$",
                                   l["text"].strip())]
        names = [l for l in names if l.get("score", 1) >= .5]
        if not names:
            return None
        # 2026-12-29琦儿/潮爸老刘room_blocked: 名牌区多行(房名+
        # 优质主播/会员等), 旧法挑最高分行挑到通用标签, 被判未关注
        # 他人丢房。先挑与目标房名两字命中的行; 多行都对不上=
        # 读不清(None不拦, 关注直播中进房默认正确), 不冒充他人。
        _b4x = globals().get("batch4_module")
        _b4x = _b4x() if _b4x else None
        for l in names:
            t = l["text"].strip()
            if _b4x is not None and _b4x.keyword_name_match(t, room):
                return t
            if room and len(str(room)) >= 2 and str(room)[:2] in t:
                return t
        if len(names) == 1:
            _t = names[0]["text"].strip()
            # 名牌区只剩一行长标题/活动字样(2026-12-31蒙安夫返房
            # 身份误判): 不是主播名片, 按读不清不拦, 不冒充他人
            # 触发未关注拦截; 短名片照旧返回走身份判定。
            if len(_t) > 10 or (re.search(r"专场|直播间|福袋|年终|大促|电瓶车|摩托车", _t)
                                and str(room) not in _t):
                return None
            return _t or None
        return None

    _b4m = globals().get("batch4_module")
    _b4 = _b4m() if _b4m else None
    if _b4 is not None:
        _actual = _nameplate(d)
        _ctx = {}
        try:
            _ctx = _ROUND.get() or {}
        except Exception:
            _ctx = {}
        _alias = (_ctx.get("list_alias")
                  or (globals().get("_LAST_LIST_TITLE") or {}).get(room))
        _dec = _b4.identity_decision(
            _b4.IdentityContext(
                queue_target=room, actual_host=_actual,
                list_alias=_alias,
                joined_identity=_ctx.get("joined_identity"),
                paid_identity=_ctx.get("paid_identity")),
            followed_status, phase=_identity_phase(),
            in_live_room=True,
            shared_queue=bool(_ctx.get("shared_queue")))
        _dec = dict(_dec, frame_id=id(d), target_room=room)
        if "_LAST_IDENTITY_DECISION" in globals():
            _LAST_IDENTITY_DECISION[0] = _dec
        if _dec["action"] in ("continue_same", "continue_actual"):
            # Actual host travels with this action; the card title
            # (queue target / list alias) is saved only now that a
            # complete trustworthy nameplate authorized it.
            if isinstance(_ctx, dict) and _ctx:
                _ctx["actual_host"] = _dec["actual_host"]
                _ctx["queue_target"] = room
                if _alias:
                    _ctx["list_alias"] = _alias
            _save = globals().get("_save_list_alias")
            if _save is not None:
                _save(_dec["actual_host"], _alias or room)
            return "same"
        if _dec["action"] in ("reread_name", "hold_followed_unknown"):
            return "unknown"
        return "other"  # block_impostor/block_unfollowed/block_no_transfer
    name = _nameplate(d)
    if name is None:
        # 名片没读清/被挡: 关注列表点入且目标在关注名单 -> 信是本人放行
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
    # 标题卡: 房内底部评论框在屏=已在直播间, 名牌区标题文字误判
    # 不拦(2026-12-29潮爸老刘entered后room_blocked); 仿冒名牌仍拦。
    if d and any(("说点" in l.get("text", "") or "福袋里有" in l.get("text", "")) and l.get("y", 0) > 200
                 for l in d.get("lines", [])):
        _np = _host_nameplate(d) or ""
        if not (re.search(r"同款|旗舰|店$", _np) and room not in _np):
            return d
    # 名片没读清先复读2次(2026-12-21: 一帧OCR漏读就拦死进房/核验);
    # 名片确属他人/列表/锁屏/登录立刻拦,不复读不放宽跨房保护。
    # batch4: 外层复读共用一个逻辑读预算 (总共2次请求, 502不放大,
    # 不增真读不清); 名不清补读受预算/截止约束, 不沿用旧身份。
    _b4m = globals().get("batch4_module")
    if _b4m is not None and _b4m() is not None:
        _dl = (globals().get("_LAST_ENTRY_DEADLINE") or [None])[0]
        with _logical_read_scope("room_frame:%s:%s" % (room, id(d)),
                                 deadline=_dl):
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
                else:
                    break  # budget exhausted / 502: unknown, no blind tap
        raise RoomLost("无法确认原主播，停止本次房内操作")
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


def room_frame_verify(room, d):
    """核验阶段帧(2026-12-31 20:39憨憨金: 已参加iPhone17, 核验重开
    名牌被大标题压住读不清被身份保护拦, 确认层没过记待查)。
    已参加轮次核验优先: 帧已正向证实目标面板/直播界面/弹窗且无
    仿冒名牌、无面板专属名不一致时, 名片读不清/名字变体不拦;
    列表/锁屏/登录/仿冒/专属名不一致仍抛RoomLost拦。"""
    try:
        return room_frame(room, d)
    except RoomLost:
        if not d or is_live_list(d) or is_lock_screen(d) or is_login_page(d):
            raise
        _np = _host_nameplate(d) or ""
        if re.search(r"同款|旗舰|店$", _np) and room not in _np:
            raise
        _mm = globals().get("_panel_owner_mismatch")
        if _mm is not None and _mm(room, panel(d)[0]):
            raise
        _view = verification_view(d, room)
        if _view in ("target_panel", "room_visible", "other_popup"):
            alog(room, "身份保护",
                 f"核验阶段名片读不清/变体不拦(view={_view}), 已参加核验优先继续")
            return d
        raise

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
        _b4m = globals().get("batch4_module")
        _b4 = _b4m() if _b4m else None
        if _b4 is not None:
            # Batch4: comment passes the same identity veto --
            # impostor (国岳同款店), unfollowed, unknown eligibility
            # and no-transfer all block, composer evidence or not.
            _ctx = {}
            try:
                _ctx = _ROUND.get() or {}
            except Exception:
                _ctx = {}
            _dec = _b4.identity_decision(
                _b4.IdentityContext(
                    queue_target=room, actual_host=nm,
                    joined_identity=_ctx.get("joined_identity"),
                    paid_identity=_ctx.get("paid_identity")),
                followed_status, phase=_identity_phase(),
                in_live_room=True)
            if _dec["action"] not in ("continue_same",):
                return False
        elif is_followed(nm) and not (COORD is not None and hasattr(COORD, "core_match")
                                     and COORD.core_match(nm, room)):
            return False  # 名片确属他人: 真跨房, 拦
    _b4m = globals().get("batch4_module")
    if _b4m is not None and _b4m() is not None and not (
            len(names) == 1 and names[0].get("score", 1) >= .85):
        # Nameplate hidden by the composer: only a host already
        # confirmed for this round (actual/joined identity) may
        # send; composer evidence alone never authorizes.
        _ctx = {}
        try:
            _ctx = _ROUND.get() or {}
        except Exception:
            _ctx = {}
        if room not in (_ctx.get("actual_host"),
                        _ctx.get("joined_identity")):
            return False
    lines = d.get("lines", [])
    has_send = any(l["text"].strip() == "发送" and l.get("y", 0) > 350 for l in lines)
    has_preset = any(("点点关注" in l["text"] or "大家说" in l["text"]) for l in lines)
    return bool(has_send and has_preset)

def room_frame_after_comment_tap(room, d):
    if d is not None and (same_host(room, d) or comment_composer_ok(room, d)):
        return d
    return room_frame(room, d)  # 抛RoomLost, 保持原保护


def _read_gap_urgent_wait(remaining):
    """队列轮读屏盲区留房重试的单次等图标秒数(纯函数可单测)。
    2026-12-31 20:13黄子韬iPhone18: 剩73秒进房,等图标30秒盲区13秒,
    剩26秒被按普通巡房口径退房记120秒复查,确认漏轮。队列轮已知奖品/
    开奖时间且剩余<=120秒时退房重进已来不及(退房+找卡+进房+再等30秒),
    应留在房里短间隔重试读屏/图标;留到开奖前15秒为止(再晚点开面板+
    参加也来不及,不盲点)。剩余>120秒不走这里,仍按原口径退房重进/
    保留队列;剩余<=18秒不再重试,交调用方截图记错过。"""
    try:
        remaining = float(remaining)
    except (TypeError, ValueError):
        return None
    if remaining <= 18 or remaining > 120:
        return None
    return max(3.0, min(15.0, remaining - 15.0))

_QUEUE_ENTRY_RETRY_RESULTS = ("ui_unresolved", "ui_unresolved_list",
                              "wrong_room", "retry_queue",
                              "read_gap_unknown", "read_timeout_unknown", "nobag")

def _queue_entry_retry(remaining, result):
    """队列轮进房阶段读不清是否还应重试(纯函数可单测)。
    2026-12-31 20:27黄子韬iPhone18: 剩76秒返房, 进房补读14秒+
    回列表13秒, 判定重试时只剩44秒, 旧条件remaining>60直接记错过,
    开奖前没再重试。队列轮已知奖品/开奖时间, 只要剩余>18秒(还能
    进房+点图标+参加)就短间隔重试到开奖前15秒左右; 普通巡房不走
    这里(expected=None), 口径不变。nobag队列轮也重试(2026-12-31
    21:55憨憨金iPhone17剩148秒返房,读屏超时后等30秒无图标完整
    观察,21:56:33无图标冷却5分钟退房记错过;队列轮图标晚渲染/
    进房异常不得直接放弃,退房重进重试到开奖前,冷却只适用巡房)。"""
    try:
        remaining = float(remaining)
    except (TypeError, ValueError):
        return False
    return result in _QUEUE_ENTRY_RETRY_RESULTS and remaining > 18

def _queue_icon_wait(remaining, default=30):
    """队列轮已进房时等图标窗口封顶(纯函数): 剩余<45秒不再等满
    30秒拖过开奖, 只等到开奖前15秒留面板+参加时间; 剩余>=45秒
    用默认30秒。返回(wait_s, urgent)。"""
    try:
        remaining = float(remaining)
    except (TypeError, ValueError):
        return default, False
    if remaining >= 45:
        return default, False
    return max(1.0, min(float(default), remaining - 15.0)), True

def _queue_retry_draw():
    draw = _QUEUE_ENTRY_RETRY[0]
    try:
        return float(draw) if draw and float(draw) - time.time() > 18 else None
    except (TypeError, ValueError):
        return None

def wait_icon(room, wait=30, selected_return=False, urgent_wait=False):
    """返回 (hits, d, meta): meta含icon_first_seen_s(首次可见秒数, 供50次样本校准)、
    complete(完整观察且页面稳定, 无图标才可计数)、ui_unresolved(页面未加载完整)。"""
    ensure_screen_awake(room)
    t0 = time.time(); last_d = None; stable_reads = 0; last_kind = "unknown"
    empty_streak = 0; wake_tries = 0; _unknown_streak = 0; _poll = 0; _poll_ms = []; _list_full = 0; _visual_checked = False
    last_good_frame_ts = None  # 最后全屏in_room帧时刻, 盲区>10秒不判完整观察
    _read_timeout = False  # dot140: 窗口内读屏超时不得记完整无图标
    # 2026-12-17实测: 华为图标首次可见中位08时20.6秒->11时31.7秒, 12时26次等图标只发现1次;
    # 同房探针区域识图06:20命中、全屏命中, 裁剪没坏, 是图标渲染晚于30/32秒窗口。
    # 读到福袋卡片(福袋里有/福袋免费抢/左上角福袋)证明本房有福袋、倒计时未渲染时延长到65秒,
    # 真无福袋房不延长、不拖巡房。
    _b6wait = batch6_module()
    if _b6wait is not None and not urgent_wait:
        wait = _b6wait.icon_wait_s()  # 30秒无延长, 旧延长分支隔离; urgent_wait=队列轮盲区留房短重试, 用调用方给的短窗口
    deadline = t0 + wait; _extended = False
    _b4m = globals().get("batch4_module")
    _read_scope = None
    if _b4m is not None and _b4m() is not None:
        _idec = (globals().get("_LAST_IDENTITY_DECISION")
                 or [None])[0] or {}
        _edl = (globals().get("_LAST_ENTRY_DEADLINE") or [None])[0]
        if _edl and _idec.get("action") not in (
                "continue_same", "continue_actual"):
            pass  # 统一方案:25秒只约束进房确认,等图独立30秒不压缩
        _read_scope = _logical_read_scope(
            "wait_icon:%s:%d" % (room, int(t0)), deadline=deadline)
    while time.time() < deadline:
        _stop, _nxt = (False, None) if selected_return else patrol_must_stop(room)
        if _stop and _nxt is not None:
            alog(room, "等图标", f"队列{_nxt.get('room')}已到返房时刻, 巡房立刻收尾返房不拖过", t0)
            return None, last_d, {"icon_first_seen_s": None, "complete": False,
                                  "ui_unresolved": True, "reason": "patrol_deadline"}
        _poll += 1; _pt = time.time(); _full = (_poll == 1 or _poll % 5 == 0)
        if _read_scope is not None:
            _read_scope.deadline = deadline
            with _read_scope:
                d = ocr_safe() if _full else ocr_region_safe((0, 170, 360, 260))
        else:
            d = ocr_safe() if _full else ocr_region_safe((0, 170, 360, 260))
        _poll_ms.append(int((time.time() - _pt) * 1000))
        if d is None or (_full and not d.get("lines")):
            # 末帧超时/空帧不丢已读到的完整帧: 完整观察结论靠stable_reads/
            # last_kind, 清掉last_d会让调用方把完整观察无图标误记
            # ui_unresolved进真读不清计数(2026-12-30 09:20-09:25秦磊等
            # 完整观察无图标满3次误强停抖音52秒)。从没读到帧时last_d仍None。
            empty_streak += 1
            if d is None:
                _read_timeout = True
                alog(room, "等图标", "读屏超时，不盲点，等待重试", t0)
            wake_tries, lock_stop = maybe_wake_in_wait(room, empty_streak, wake_tries)
            if lock_stop:
                return None, None, {"icon_first_seen_s": None, "complete": False, "ui_unresolved": True}
            if wake_tries and empty_streak >= 2:
                empty_streak = 0
            _patrol_sleep(3 if d is None else 0.5); continue
        empty_streak = 0
        if _full: last_d = d
        if _full:
            _fh = globals().get("_foreground_handle")
            if _fh is not None:
                _d2 = _fh(room, d, "wait_icon")
                if _d2 is not None:
                    d = _d2; last_d = d
            _alltxt = " ".join(texts(d))
            if "直播已结束" in _alltxt and any(k in _alltxt for k in ("开播通知", "提前预约", "预约", "已结束")):
                alog(room, "等图标", "主播已结束直播(host_ended),不记无图标冷却", t0,
                     icon_complete=False, icon_reason="host_ended")
                return None, d, {"icon_first_seen_s": None, "complete": False,
                                 "ui_unresolved": False, "reason": "host_ended"}
            if "预约直播" in _alltxt and not icon_hits(d) and page_stable(d):
                alog(room, "等图标", "预约直播无福袋图标, 完整观察记无图标冷却不反复进房",
                     t0, icon_complete=True, icon_reason="scheduled")
                return None, d, {"icon_first_seen_s": None, "complete": True,
                                 "ui_unresolved": False, "reason": "scheduled"}
            last_kind = "list_page" if is_live_list(d) else ("loading" if any(k in _alltxt for k in ("加载中", "正在加载", "网络异常", "点击重试")) else ("in_room" if page_stable(d) else "unknown"))
            if last_kind == "in_room" and not same_host(room, d):
                if host_state(room, d) == "other":
                    _idec = (globals().get("_LAST_IDENTITY_DECISION")
                             or [None])[0] or {}
                    raise RoomLost(
                        "房内名片确属他人，停止等图标"
                        f"(actual={_idec.get('actual_host')},"
                        f"action={_idec.get('action')})")
                _unknown_streak += 1
                if _unknown_streak >= 3:
                    raise RoomLost("房内名片连续3次没读清，停止等图标")
                alog(room, "身份保护", f"名片没读清第{_unknown_streak}次, 复读不拦死", t0)
            elif last_kind == "in_room":
                _unknown_streak = 0
            if page_stable(d): stable_reads += 1
            if last_kind == "in_room" and page_stable(d):
                last_good_frame_ts = time.time()
            _coupon_xs = [l["x"] for l in d.get("lines", []) if "券" in l.get("text", "")
                          and geo("icon_y")[0] < l["y"] < geo("icon_y")[1] and l["x"] < 300]
            globals()["LAST_COUPON_X"] = _coupon_xs[0] if _coupon_xs else None
            _list_full = _list_full + 1 if last_kind == "list_page" else 0
            if _list_full >= 2 and time.time() - t0 >= 12:
                # 点头像12秒后两次全屏仍是直播列表=未进房, 不等满30/32/42秒
                # (2026-12-18 list_page 8次, 陈泽22:08:23/旭旭同型漏已排队iPhone轮);
                # 等图标窗口本身不变, 进房后无图标仍等满窗口
                alog(room, "等图标", f"等{round(time.time()-t0)}秒仍在直播列表未进房, 提前结束等待, 不计无图标", t0,
                     icon_wait_s=round(time.time()-t0), icon_complete=False, icon_reason="list_page")
                return None, last_d, {"icon_first_seen_s": None, "complete": False,
                                      "ui_unresolved": True, "reason": "list_page"}
        if _b6wait is None and not _extended and any(re.search(r"福袋.{0,3}有|福袋免费抢|左上角福袋", l["text"]) for l in d.get("lines", [])):
            _ext = float(CFG.get("icon_wait_extend_s", 0) or 0)
            if t0 + _ext > deadline:
                deadline = t0 + _ext; _extended = True
                alog(room, "等图标", f"已读到福袋卡片但倒计时未渲染, 等图标延长到{int(_ext)}秒", t0)
        if _full:
            if popup_kind(" ".join(texts(d))):
                last_d = room_frame(room, close_popup(room, room_frame(room, d), context="enter_room")); continue
        # y收窄240-320: 2026-12-15 17:01陈三废返房把时钟17:01(y225)误认倒计时点错丢iPhone轮;
        # 当天303次图标命中302次y264-276, 唯一y225即误认。时钟/时间叠字在y225一带, 不得当福袋图标。
        hits = [l for l in d["lines"] if geo("icon_y")[0] < l["y"] < geo("icon_y")[1] and l["x"] < 300 and
                ("待参与" in l["text"] or "红包" in l["text"] or _icon_time_hit(l))]
        if not hits and not _visual_checked:
            # dot139无冒号真图标: 数字异常只触发一次视觉粉袋核验,
            # 粉袋存在才判图标存在(秒数未知,开奖只认面板); 假时钟
            # 无粉袋不放行。正常路径不增截图。
            _anom = [l for l in d["lines"] if _icon_digit_anomaly(l)]
            if _anom:
                _visual_checked = True
                try:
                    _png = _req("/shot", timeout=15)
                except Exception:
                    _png = None
                for _l in _anom:
                    _ratio = _pink_bag_ratio(_png, _l["x"], _l["y"]) \
                        if isinstance(_png, bytes) else None
                    alog(room, "等图标",
                         f"倒计时无冒号异常{_l['text']}@({_l['x']},{_l['y']}) "
                         f"视觉粉袋占比{_ratio if _ratio is None else round(_ratio,3)}", t0)
                    if _visual_bag_hit(_l, _ratio):
                        hits = [dict(_l, text="粉袋图标", visual=True,
                                     secs_unknown=True)]
                        break
        if hits:
            room_frame(room, last_d)
            first_seen_s = round(time.time() - t0, 1)
            if is_redpacket(room):
                # 三人房左上角有三个图标(会员红包/福袋/红包), 渲染时间不同;
                # 只读到一个就点常点到会员红包页(2026-12-14 22:54陈伯实测)。
                # 先收集最多15秒/凑齐3个位置再点, 逐个试, 误开会员页关掉换下一个。
                seen = {max(0, round((h["x"] - 58) / 85)): h for h in hits}  # 槽位85px: x58/60同槽,旧/40拆两槽漏收福袋图标(2026-12-29旭旭)
                collect_until = min(t0 + wait, time.time() + 15)
                no_new = 0
                # 只读到左槽(会员红包)时不等2轮就走: 收满收集窗重扫
                # 右槽福袋图标晚渲染(2026-12-31 21:43-21:49旭旭宝宝
                # 三次只读到左槽58,右槽没渲染,点左开会员卡盲点右槽
                # 空位panelfail循环重进约6分钟;截图右槽确无图标)。
                while len(seen) < 3 and time.time() < collect_until and (
                        no_new < 2 or all(h["x"] < 100 for h in seen.values())):
                    _patrol_sleep(2); d2 = ocr_safe()
                    if d2 is None:
                        # 读屏502/通道断不是身份不明(2026-12-30 01:00陈伯:
                        # 名牌已确认、图标已发现,收集复读502被room_frame(None)
                        # 判身份不明停操作)。停止收集,用已发现图标继续点面板,
                        # 通道真断时open_panel首点后读屏失败再走保留队列。
                        alog(room, "等图标", "收集图标复读失败(通道/502),不判身份不明,用已发现图标继续", t0)
                        break
                    room_frame(room, d2)
                    d = d2; before = len(seen)
                    for h in icon_hits(d):
                        seen[max(0, round((h["x"] - 58) / 85))] = h
                    no_new = no_new + 1 if len(seen) == before else 0
                hits = list(seen.values())
            hits = sorted(hits, key=lambda h: 0 if h["x"] > 100 else 1)
            alog(room, "等图标", f"发现{[(h['text'], h['x'], h['y']) for h in hits]}，优先点右图标，图标首次可见{first_seen_s}秒(窗口{wait}秒)", t0,
                 ocr_ms=d.get("ocr_ms"), shot_ms=d.get("shot_ms"),
                 icon_first_seen_s=first_seen_s, icon_wait_s=wait, poll_n=_poll, poll_ms_median=sorted(_poll_ms)[len(_poll_ms)//2] if _poll_ms else None)
            return hits, d, {"icon_first_seen_s": first_seen_s, "complete": True, "ui_unresolved": False}
        _patrol_sleep(0.2)
    # dot140诊断帧粉袋重判: 超时/异常数字致无命中时, 退房前用一帧
    # 截图在右槽位视觉核验粉袋(待参与), 命中判图标存在秒数未知,
    # 开奖只认面板; 无粉袋不放行(假时钟同槽0%)。只此一次。
    if not _visual_checked and last_kind == "in_room" and \
            (_read_timeout or selected_return):
        # dot141彩虹红米真漏: 已知队列返房OCR只读券、无倒计时
        # 无异常数字, 142123帧粉袋01:37占比14.6%。退房前一帧
        # 图形证据重判, 不放宽数字正则(136假时钟同槽0%不放行)。
        _visual_checked = True
        try:
            _png = _req("/shot", timeout=15)
        except Exception:
            _png = None
        if isinstance(_png, bytes):
            for _sx, _sy in ((140, 271), (58, 271)):
                _ratio = _pink_bag_ratio(_png, _sx, _sy)
                alog(room, "等图标",
                     f"诊断帧粉袋重判槽({_sx},{_sy})占比"
                     f"{_ratio if _ratio is None else round(_ratio,3)}", t0)
                if _ratio is not None and _ratio >= 0.08:
                    _hit = [{"text": "粉袋图标", "x": _sx, "y": _sy,
                             "visual": True, "secs_unknown": True}]
                    return _hit, last_d, {"icon_first_seen_s": round(time.time()-t0,1),
                                          "complete": True, "ui_unresolved": False}
    # 真实失败原因分开记(Codex三轮): 直播间内无图标才计完整观察; 仍在列表/加载/未知不计
    _gap = (deadline - last_good_frame_ts) if last_good_frame_ts else None
    complete = _unified.icon_complete(stable_reads,last_kind,time.time()-t0,truncated=False,last_frame_gap_s=_gap) if _unified else (stable_reads>=1 and last_kind=="in_room" and time.time()-t0>=30.0 and (_gap is None or _gap <= 10.0))
    if _read_timeout:
        complete = False  # dot140: 读屏超时没看清, 不得记完整无图标
    # 读屏盲区>10秒: 没看清不等于无图标, 不记冷却不计强停, 2分钟复查
    _read_gap = (not complete and stable_reads >= 1 and last_kind == "in_room"
                 and _gap is not None and _gap > 10.0)
    reason = "in_room_no_icon" if complete else ("read_timeout_unknown" if _read_timeout and last_kind == "in_room" else ("read_gap_unknown" if _read_gap else last_kind))
    _waited = round(deadline - t0)
    _msg = {"in_room_no_icon": f"等{_waited}秒直播间内无福袋图标(完整观察)",
            "list_page": f"等{_waited}秒仍在直播列表未进房, 不计无图标",
            "loading": f"等{_waited}秒页面加载未完成, 不计无图标",
            "read_gap_unknown": f"等{_waited}秒读屏盲区{round(_gap or 0)}秒, 没看清不判无图标, 2分钟后复查",
            "read_timeout_unknown": f"等{_waited}秒窗口内读屏超时, 没看清不判完整无图标, 2分钟后复查"}.get(reason, f"等{_waited}秒页面状态未知未识别到图标, 不计无图标")
    alog(room, "等图标", _msg, t0, icon_wait_s=_waited, icon_complete=complete, icon_reason=reason)
    return None, last_d, {"icon_first_seen_s": None, "complete": complete,
                          "ui_unresolved": (not complete and reason not in ("read_gap_unknown", "read_timeout_unknown")),
                          "reason": reason}

def icon_candidates(hits):
    """点图标候选(纯函数可单测): 右图标优先(hit倒计时文本上方38px), 左(60,255)兜底;
    同侧只留一个, 避免同侧换坐标重复误开券。2026-12-14实测: 左(60,255)误开券208/打开71,
    右(~142,235)打开率明显高; 误开券后同坐标重试131次仍误开券。"""
    cands = []
    _dy = geo("icon_tap_dy") if "icon_tap_dy" in (CFG.get("geometry") or {}) else (-37 if geo("icon_y")[1] > 320 else -5)
    for h in sorted(hits, key=lambda h: 0 if h["x"] > 100 else 1):
        # 华为dy=-5点左下能开不改; 小米倒计时y321图形中心y-37, 点底边被吞(2026-12-30彩虹夫妇)
        c = (max(45, h["x"] - 12), h["y"] + _dy)
        if all(abs(c[0] - u[0]) >= 40 for u in cands):
            cands.append(c)
    for c in (tuple(geo("icon_fallback_xy")),):  # 删(140,255)盲点: 只用OCR图标位置, 左坐标仅兜底
        _coupon_x = globals().get("LAST_COUPON_X")
        if _coupon_x is not None and abs(c[0] - _coupon_x) < 40:
            continue  # OCR读到券字槽位, 兜底点必开券不用
        if any(abs(c[0] - _s) < 25 for _s in COUPON_SLOTS):
            continue
        if all(abs(c[0] - u[0]) >= 40 for u in cands):
            cands.append(c)
    return cands

def icon_hits(d):
    return [l for l in d.get("lines", []) if geo("icon_y")[0] < l["y"] < geo("icon_y")[1] and l["x"] < 300 and
            ("待参与" in l["text"] or "红包" in l["text"] or "参与" in l["text"] or
             _icon_time_hit(l))]

def _panel_cands_after_bad(fresh, remaining, tried, bad_slots):
    """误开红包/满减/券页后候选(纯函数): 实测新图标优先, 未试兜底槽保留;
    已证实坏槽同槽换y也不重试。2026-12-30 23:29旭旭宝宝只读到左红包槽,
    fresh替换剩余候选致145/230兜底槽从未点到, 还重复点左槽底边panelfail。"""
    merged = []
    for c in list(fresh) + list(remaining):
        if any(abs(c[0] - b) < 40 for b in bad_slots):
            continue
        if any(abs(c[0] - tx) < 40 and abs(c[1] - ty) < 25 for tx, ty in tried):
            continue
        if any(abs(c[0] - u[0]) < 40 for u in merged):
            continue
        merged.append(c)
    return merged

def _fresh_panel_cands(room, d):
    """关错页/未打开后复读图标的候选: 三人房必须与首轮同口径点图形中心
    (x, y-37)并按倒计时最长优先。旧代码用icon_candidates复读, 华为dy=-5
    且x-12, 候选被降级成(47,268)/(131,267)底边并挤掉未试的图形中心槽,
    2026-12-31 00:18陈伯苹果18Pro轮返房后连点底边打不开漏轮。"""
    if d is None:
        return []
    if not is_redpacket(room):
        return icon_candidates(icon_hits(d))
    def _secs(h):
        m = re.fullmatch(r"(\d{1,2})[:：](\d{2})", str(h.get("text", "")).strip())
        return int(m.group(1)) * 60 + int(m.group(2)) if m else -1
    cands = []
    for h in sorted(icon_hits(d), key=lambda h: (-h["x"], -_secs(h))):  # 读到的最右槽先点(2026-12-31 21:36旭旭144槽是福袋面板,旧序左58先点开会员卡);左槽会员卡最后
        c = (h["x"], h["y"] - 37)
        if all(abs(c[0] - u[0]) >= 40 for u in cands):
            cands.append(c)
    return cands

def open_panel(room, hit, prefer_slot=None):
    # 点一次先读状态再决定下一次点哪边(2026-12-14 GPT损耗结论简单先做):
    # 打开->返回; 误开券->关券后复核图标位置并换边, 不重复同坐标/同侧;
    # 未打开->换边一次。最多3次, 两边都试过就停, 不原地循环误开券。
    hits = hit if isinstance(hit, list) else [hit]
    _LAST_PANEL_BAD_SLOTS.clear(); _LAST_PANEL_NO_FUDAI[0] = False
    _bag_tap_new_attempt(room)  # 重返/新尝试给新预算,不被上次点满6次拦
    if is_redpacket(room):
        # 三人房福袋约10分钟一轮, 红包/会员图标倒计时不到1分钟;
        # 先点倒计时最长的图标(2026-12-14 23:05陈伯: 福袋09:52, 红包00:29/00:48)
        def _secs(h):
            m = re.fullmatch(r"(\d{1,2})[:：](\d{2})", str(h.get("text", "")).strip())
            return int(m.group(1)) * 60 + int(m.group(2)) if m else -1
        hits = sorted(hits, key=lambda h: (-h["x"], -_secs(h)))  # 读到的最右槽真先点,左槽会员卡最后(21:36日志写优先右图标实际先点左槽)
        cands = []
        for h in hits:
            c = (h["x"], h["y"] - 37)  # 点图标图形中心,倒计时文字下方266是底边易被吞
            if all(abs(c[0] - u[0]) >= 40 for u in cands):
                cands.append(c)
        if any(k in room for k in ("旭旭宝宝", "陈泽")) and not prefer_slot \
                and hits and all(h["x"] < 100 for h in hits):
            # 已知左槽=会员红包页的房只读到左槽: 不先点左槽耗时间
            # (21:56:48返房剩146秒,21:57:53先点左槽开会员卡,
            # 21:58:39右槽仍打不开,21:59:14轮确认漏)。直接等/重扫
            # 右槽福袋图标(倒计时x>=100才算证实存在,图形中心
            # (x,y-37)点),约12秒不出现判失败不点左槽不盲点空位。
            alog(room, "点图标", "只读到左槽会员红包图标,不先点左槽,等/重扫右槽福袋图标")
            for _poll_i in range(6):
                _patrol_sleep(2); _dp = ocr_safe()
                if _dp is None or is_live_list(_dp):
                    continue
                room_frame(room, _dp)
                _fresh_hits = [h for h in icon_hits(_dp) if h["x"] >= 100]
                if _fresh_hits:
                    alog(room, "点图标",
                         f"重扫到右槽图标{[(h['text'], h['x'], h['y']) for h in _fresh_hits]},直接点右槽")
                    return open_panel(room, _fresh_hits)
            alog(room, "点图标", "重扫约12秒右槽福袋图标未出现,不点左槽会员卡,判无福袋轮(只有会员红包图标)")
            _LAST_PANEL_NO_FUDAI[0] = True
            return None
        # 只点证实存在的图标,不盲点空槽(2026-12-31 21:44截图:左上
        # 粉色信封外右槽确无图标,盲点(145,235)无页面耗13秒记
        # panelfail)。只读到左槽开会员卡关掉后,下方重扫等右槽
        # 渲染出现才点;始终不出现就判失败入队列/冷却,不点空位。
        if prefer_slot:  # 核验重开: 先点刚才打开面板的同一槽位, 不先试优惠券/人气红包槽位
            cands = [prefer_slot] + [c for c in cands if abs(c[0] - prefer_slot[0]) >= 40]
    else:
        cands = icon_candidates(hits)
        if prefer_slot:  # 普通房核验也优先本轮刚成功位置(Codex五轮: 陈三废成功(140,235)核验先点(60,255)耗14秒)
            cands = [prefer_slot] + [c for c in cands if abs(c[0] - prefer_slot[0]) >= 40]
    tried = []
    _bad_slots = set()  # 本次已证实满减/红包页槽位,第2轮不再重试浪费6次上限
    _orig_cands = list(cands)
    _taps = [0]; _pass = [1]; _last_d = [None]
    while _taps[0] < 6:
        if not cands:
            # 第一轮各槽位都点过未打开、且最后读屏图标还在: 点按被吞/面板晚开
            # (2026-12-18 23点后打开4未打开16, 坐标与成功时一致非坐标错),
            # 允许第二轮换槽重试, 总点按仍<=6, 误开券槽位不重试, 不延长等图标。
            if _pass[0] >= 3 or _last_d[0] is None or is_live_list(_last_d[0]):
                break
            _pass[0] += 1
            # 第二轮点原始槽位倒计时文字处(图形处点按被吞时换落点),
            # 第三轮回图形处; 原始槽位优先, 最后读屏新图标随后, 券槽剔除
            _hits_now = _fresh_panel_cands(room, _last_d[0])
            _base = _hits_now if _hits_now else list(_orig_cands)  # 有实测图标只重试实测槽位,不盲点空槽
            _src = list(_base) if _pass[0] == 2 else [(c[0], c[1] - 32) for c in _base]  # 第2轮同落点重试(点按间歇被吞), 第3轮才换图形中心
            fresh = []
            for c in _src + _fresh_panel_cands(room, _last_d[0]):
                if any(abs(c[0] - _b) < 40 for _b in _bad_slots):
                    continue
                if any(abs(c[0] - _s) < 25 for _s in COUPON_SLOTS):  # 精确券槽, 右槽|117-60|=57不误剔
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
        if any(abs(cx - tx) < 40 and abs(cy - ty) < 25 for tx, ty in tried):
            continue  # 同坐标不重复点; 同槽换y(图形中心)允许重试一次
        _gate = globals().get("_bag_tap_gate")
        # 计数认轮次: 用图标倒计时最长者估本轮开奖时间绑计数(2026-12-29)
        _secs = []
        for _h in hits:
            _m = re.fullmatch(r"(\d{1,2})[:：](\d{2})", str(_h.get("text", "")).strip())
            if _m: _secs.append(int(_m.group(1)) * 60 + int(_m.group(2)))
        _draw_ep = time.time() + max(_secs) if _secs else None
        if _gate is not None and not _gate(room, draw_epoch=_draw_ep):
            return None  # 合计6次已满, 拒绝第7下
        tried.append((cx, cy)); _taps[0] += 1
        t0 = time.time()
        tap(cx, cy); method = "tap"  # 去长按(四家P0, 实测长按打开0次), 全部普通点按
        _patrol_sleep(1.2); d = room_frame(room, ocr_safe()); _last_d[0] = d; txt, _ = panel(d)
        alltxt = " ".join(texts(d))
        if is_live_list(d) and not (
                batch2_module() is not None and popup_kind(alltxt)):
            alog(room, "点图标", f"{method}({cx},{cy})后已回直播列表，停止点图标防进错房", t0,
                 tap={"x": cx, "y": cy, "method": method})
            return None
        if popup_kind(alltxt):
            kind = popup_kind(alltxt)
            COUPON_SLOTS.add(cx); _taps[0] = max(0, _taps[0]-1); _bag_tap_refund(room)
            _capture_draw_result(room, d)
            alog(room, "点图标", f"{method}({cx},{cy})误开{kind}弹窗，按X关闭不领取，关后换边", t0,
                 tap={"x": cx, "y": cy, "method": method})
            d2 = room_frame(room, close_popup(room, d, context="open_panel"))  # 房内不用返回键, 会退房; 返回关后复读屏
            if d2 is None or popup_kind(" ".join(texts(d2))):
                alog(room, "点图标", "关弹窗后复读仍有弹窗/读不到, 停止点图标不盲点", t0)
                return None
            if not is_live_list(d2):
                # 关券后复核图标位置: 用复读屏的图标位置重排候选, 已试同侧剔除
                fresh = _fresh_panel_cands(room, d2)
                cands = _panel_cands_after_bad(fresh, cands, tried, {cx})
            continue
        ok = _panel_open_ok(txt) or "会员红包" in txt
        if not ok:
            # 陈伯房实测(2026-12-14 22:52截图): 点(144,235)后1.5秒页面还没打开,
            # 稍后读屏页面已打开(福袋/去发表评论); 旧逻辑2秒判未打开就点下一个图标,
            # 把刚打开的页面点关, 三个图标轮流点永远打不开。判未打开前等3秒复读一次。
            _patrol_sleep(3); d = room_frame(room, ocr_safe()); _last_d[0] = d; txt, _ = panel(d)
            if popup_kind(" ".join(texts(d))):
                kind = popup_kind(" ".join(texts(d)))
                COUPON_SLOTS.add(cx); _taps[0] = max(0, _taps[0]-1); _bag_tap_refund(room)
                _capture_draw_result(room, d)
                alog(room, "点图标", f"{method}({cx},{cy})复读误开{kind}弹窗，按X关闭不领取，关后换边", t0,
                     tap={"x": cx, "y": cy, "method": method})
                d2 = room_frame(room, close_popup(room, d, context="open_panel"))
                if d2 is None or popup_kind(" ".join(texts(d2))):
                    return None
                fresh = _fresh_panel_cands(room, d2)
                cands = _panel_cands_after_bad(fresh, cands, tried, {cx})
                continue
            ok = _panel_open_ok(txt) or "会员红包" in txt
        alog(room, "点图标", f"{method}图标中心({cx},{cy})，页面{'打开' if ok else '未打开'}", t0,
             tap={"x": cx, "y": cy, "method": method}, ocr_ms=d.get("ocr_ms"), shot_ms=d.get("shot_ms"))
        _member_target = any(x in str(room) for x in ("陈泽", "旭旭宝宝")) and "会员红包" in txt
        # 2026-12-29 21:39/21:45旭旭宝宝: 左槽会员红包卡只有"关注 领取/满120钻减90钻",
        # 无评论/粉丝团任务按钮, 不是参加面板; 认它join必无按钮退出漏轮。
        # 会员红包奖品仍是目标(is_target_prize认), 但入口是福袋槽的任务面板, 卡关掉换槽。
        _member_card_only = _member_target and not any(
            k in txt for k in ("去发表评论", "一键发表评论", "参与条件", "人已参加", "超级福袋"))
        wrong_panel = is_redpacket(room) and not _member_target and \
            not any(k in txt for k in ("去发表评论", "人已参加", "超级福袋", "参与条件")) and \
            (any(k in txt for k in ("需1钻", "随机开奖", "可抢红包", "送人气票")) or
             classify_panel(txt) == "discount" or
             ("陈伯" in room and ("会员红包" in txt or "送你会员" in txt))) or _member_card_only
        if wrong_panel or (ok and classify_panel(txt) == "discount"):
            # 面板晚渲染首读常只读到红包/满减片段(2026-12-29 21:01旭旭216福袋槽首读判红包页关掉,
            # 第2轮同槽才打开);关页前等2秒复读,读到福袋字样就认,不关真福袋页
            _patrol_sleep(2); _d3 = room_frame(room, ocr_safe()); _txt3, _ = panel(_d3)
            if any(k in _txt3 for k in ("超级福袋", "去发表评论", "人已参加", "参与条件", "福袋奖品")):
                globals()["LAST_PANEL_SLOT"] = (cx, cy)
                return _d3
            d, txt = _d3, _txt3; _last_d[0] = d
            _member_card_only = any(x in str(room) for x in ("陈泽", "旭旭宝宝")) and "会员红包" in txt and not any(
                k in txt for k in ("去发表评论", "一键发表评论", "参与条件", "人已参加", "超级福袋"))
            wrong_panel = _member_card_only or (is_redpacket(room) and not (any(x in str(room) for x in ("陈泽", "旭旭宝宝")) and "会员红包" in txt) and \
                not any(k in txt for k in ("去发表评论", "人已参加", "超级福袋", "参与条件")) and \
                (any(k in txt for k in ("需1钻", "随机开奖", "可抢红包", "送人气票")) or classify_panel(txt) == "discount"))
        if wrong_panel:
            # 陈伯三个图标只有一个是福袋, 其余是会员满减券/人气红包页;
            # 误开就关掉换下一个, 不把红包页当福袋页, 也不让下一次点按被关页消耗
            # (2026-12-14 23:05: 先点红包页未认出, 点福袋图标那一下只关了红包页)。
            # 陈泽/旭旭会员红包含iPhone, 会员页不在此关; 人气红包页三人房都关。
            _bad_slots.add(cx); _LAST_PANEL_BAD_SLOTS.add(cx); COUPON_SLOTS.add(cx); _taps[0] = max(0, _taps[0]-1); _bag_tap_refund(room)
            alog(room, "点图标", f"({cx},{cy})打开的是红包页不是福袋页，关掉换下一个图标 页文:{txt[:80]}", t0)
            # 实测点上方空白关不掉, 返回键关页不退房(2026-12-14 22:58)
            if _is_guarding(): return None
            key(4); _patrol_sleep(3); d2 = ocr_safe()
            room_frame(room, d2)
            if d2 is None or is_live_list(d2):
                return None
            fresh = _fresh_panel_cands(room, d2)
            for _poll_i in range(5):  # 福袋图标晚渲染,重扫右槽约10秒再判失败:关满减/红包页后等新槽位出现再点,不盲点空槽耗6次
                if _panel_cands_after_bad(fresh, [], tried, _bad_slots):
                    break
                _patrol_sleep(2); _dp = ocr_safe()
                if _dp is None or is_live_list(_dp):
                    break
                room_frame(room, _dp); _last_d[0] = _dp; fresh = _fresh_panel_cands(room, _dp)
            cands = _panel_cands_after_bad(fresh, cands, tried, _bad_slots)  # 实测优先,未试兜底槽保留,坏槽不重试
            continue
        if ok and (classify_panel(txt) == "discount" or is_diamond_bag(txt)) and cands \
                and not any(k in txt for k in ("去发表评论", "参与条件", "人已参加", "超级福袋", "福袋奖品")):
            # 满减/折扣页不是福袋页(2026-12-29旭旭宝宝19:16点左槽开满减页整房跳过,
            # 07:26/07:19图标没试): 关掉换下一个槽位, 不整房放弃。
            # 但已读到去发表评论/参与条件等真福袋面板标记时, 面板已经打开
            # (2026-12-31陈伯01:08左槽开总1000钻石福袋面板, 旧逻辑当满减/
            # 钻石页关掉, 再点中槽会员红包, 两槽都记坏记panelfail退房,
            # 01:09/01:12重复进房同错连漏): 交回handle_panel按奖品分类
            # 跳过/参加, 不关真面板、不记打开失败。
            _bad_slots.add(cx); _LAST_PANEL_BAD_SLOTS.add(cx); COUPON_SLOTS.add(cx); _taps[0] = max(0, _taps[0]-1); _bag_tap_refund(room)
            alog(room, "点图标", f"({cx},{cy})打开的是满减/钻石页, 关掉换下一个图标", t0)
            if _is_guarding(): return d
            key(4); _patrol_sleep(3); d2 = ocr_safe(); room_frame(room, d2)
            if d2 is None or is_live_list(d2):
                return None
            fresh = _fresh_panel_cands(room, d2)
            for _poll_i in range(5):  # 福袋图标晚渲染,重扫右槽约10秒再判失败:关满减/红包页后等新槽位出现再点,不盲点空槽耗6次
                if _panel_cands_after_bad(fresh, [], tried, _bad_slots):
                    break
                _patrol_sleep(2); _dp = ocr_safe()
                if _dp is None or is_live_list(_dp):
                    break
                room_frame(room, _dp); _last_d[0] = _dp; fresh = _fresh_panel_cands(room, _dp)
            cands = _panel_cands_after_bad(fresh, cands, tried, _bad_slots)  # 实测优先,未试兜底槽保留,坏槽不重试
            continue
        if ok:
            globals()["LAST_PANEL_SLOT"] = (cx, cy)
            return d
        # 未打开: 用本次读屏复核图标位置, 下一次换边; 已证实红包/满减坏槽不重试
        # (2026-12-30 23:47旭旭145槽未打开后fresh左槽底边又误开红包页)
        fresh = _fresh_panel_cands(room, d)
        cands = _panel_cands_after_bad(fresh, cands, tried, _bad_slots)
    if _bad_slots and _orig_cands and all(
            any(abs(c[0] - b) < 40 for b in _bad_slots)
            for c in _orig_cands):
        # 读到的图标全证实是红包/满减页(2026-12-31 22:11旭旭宝宝
        # 141团粉+58会员): 本房当前无福袋轮, 不是面板打不开,
        # 其倒计时不得记未知队列返房循环。
        _LAST_PANEL_NO_FUDAI[0] = True
    return None

def diamond_fee(txt):
    """参加付费钻石数: 奖池"总10000钻石"/满减券"满N钻减N钻"不是参加费, 先剔除再找。
    2026-12-15 21:10-21:12陈泽三连误判总10000钻石为付费>1, 整轮丢掉。"""
    t = re.sub(r"总\s*\d+\s*钻(?:石)?", "", txt or "")
    t = re.sub(r"满\s*\d+\s*钻\s*减\s*\d+\s*钻", "", t)
    ms = [int(x) for x in re.findall(r"(\d+)\s*钻(?:石)?", t)]
    return max(ms) if ms else None  # 同屏1钻+5钻取最大, 超1停(Codex P0)

def coin_fee(txt):
    """支付页抖币金额(2026-12-21用户定: 1抖币直接付, 超过1停下找用户)。
    只认带抖币单位的金额, 取最大防同屏小额掩盖大额; 读不到返回None不付。"""
    ms = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*抖币", txt or "")]
    return max(ms) if ms else None

def payment_decision(diamond, coin, paid_diamond=0, paid_coin=0, trio=False):
    """支付分界纯函数: 每轮只允许一次、且金额明确不超过1钻/1抖币。
    trio 参数仅为兼容旧调用保留；三人房不再豁免金额上限。"""
    if diamond is None and coin is None:
        return None
    # 两种币不能各付一次；已经预落盘/支付过任一种，本轮不再触发第二笔。
    if (paid_diamond or 0) > 0 or (paid_coin or 0) > 0:
        return "stop"
    # 同一屏同时识别出两种金额，无法确认实际扣款路径，按不明确处理。
    if diamond is not None and coin is not None:
        return "stop"
    if diamond is not None and diamond > 1:
        return "stop"
    if coin is not None and coin > 1:
        return "stop"
    return "pay"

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
            alog(room, "参加成功截图" if confirmed else "守房截图未确认", f"{fn} {len(b)}字节 有效PNG", t0, shot_path=fn, shot_confirmed=bool(confirmed))
            return fn
        alog(room, "参加成功截图" if confirmed else "守房截图未确认", f"截图无效 {len(b) if isinstance(b, bytes) else type(b)}", t0)
    except Exception as e:
        alog(room, "参加成功截图" if confirmed else "守房截图未确认", f"失败 {e}", t0)
    return None

_diag_shot_at = {}
def diag_shot(room, tag, force=False):
    """问题截图(进房/开袋/核验失败): 同房同类10分钟最多一张, 防刷屏;
    只作证据, 绝不作参加成功证据。"""
    k = (room_key(room), tag)
    if not force and time.time() - _diag_shot_at.get(k, 0) < 600:
        return None
    _diag_shot_at[k] = time.time()
    t0 = time.time()
    safe_room = re.sub(r'[<>:"/\\|?*]', "_", room)
    fn = os.path.join(SHOT_DIR, f"diag-{tag}-{safe_room}-{now_dt().strftime('%H%M%S')}.png")
    try:
        b = _req("/shot", timeout=15)
        if isinstance(b, bytes) and len(b) > 50000 and b[:4] == b"\x89PNG":
            open(fn, "wb").write(b)
            alog(room, "问题截图", f"{tag} {fn} {len(b)}字节", t0, shot_path=fn, shot_tag=tag)
            return fn
    except Exception as e:
        alog(room, "问题截图", f"{tag} 失败 {e}", t0)
    return None

_LAST_DRAW_RESULT = [None]
# actual_joined与程序confirmed分开(2027-01-02彩虹09:18实际参加
# 未中、核验失败confirmed=false且汇总缺失): 正向参加证据单独记,
# 不把未确认升级成确认。pending结果登记供迟到明确结果帧补账。
_ACTUAL_JOINED = {}
_PENDING_RESULT = {}
_VERIFY_RESULT = {}
_BACKFILLED_POPUPS = {}
_AMBIGUOUS_POPUPS = {}
_LAST_SAME_HOST = {}
def _round_key(room, draw):
    return (room_key(room or ""), int(draw or 0))
def _mark_actual_joined(room, draw, evidence=""):
    if not room or not draw:
        return False
    _ACTUAL_JOINED[_round_key(room, draw)] = {
        "room": room, "draw": float(draw), "ts": time.time(),
        "evidence": str(evidence)[:120]}
    try:
        ctx = _ROUND.get()
        if ctx is not None:
            # 绑定轮次键, 防污染当前其他轮上下文(Codex复审)
            ctx["actual_joined"] = True
            ctx["actual_joined_key"] = _round_key(room, draw)
    except Exception:
        pass
    return True
def _actual_joined(room, draw):
    if not draw:
        return False
    rk = room_key(room or "")
    return any(k[0] == rk and abs(k[1] - int(draw)) <= 2
               for k in _ACTUAL_JOINED)
def _explicit_result(txt):
    txt = str(txt or "")
    # 否定先行: 未抽中/未中奖不得因含中奖/抽中误判won(Codex复审)
    if any(k in txt for k in ("未中奖", "没中奖", "未抽中", "没抽中",
                               "未中", "没中", "未能获得", "没有获得",
                               "未获得", "没获得")):
        return "lost"
    if any(k in txt for k in ("恭喜你中奖", "你已中奖", "中奖了",
                               "恭喜中奖", "获得本轮奖品")):
        return "won"
    return None
def _capture_actual_joined(room, frame, draw_epoch=None):
    """同房正向参加证据才记actual_joined; 跨房/优惠券帧不算。
    只记录不点按, 不改变confirmed判定。"""
    if not room or not frame:
        return False
    txt = " ".join(texts(frame))
    if "优惠券" in txt or popup_kind(txt) == "优惠券":
        return False
    evidence = None
    for k in ("已成功参与", "成功参与抽奖", "你已成功参与", "参与成功"):
        if k in txt:
            evidence = k; break
    if evidence is None and "已参与" in txt and "福袋" in txt:
        evidence = "已参与+福袋"
    if evidence is None and "任务已完成" in txt and "等待开奖" in txt:
        evidence = "任务已完成等待开奖"
    if evidence is None:
        return False
    if not same_host(room, frame):
        return False
    if not draw_epoch:
        # 无draw不采信, 防换轮已参与污染原轮(Codex复审)
        return False
    cd = find_cd(frame)
    if cd is not None and abs(time.time() + cd - float(draw_epoch)) > 45:
        return False
    return _mark_actual_joined(room, draw_epoch, evidence)

def _popup_result_kind(frame):
    """结果弹窗极性只认居中区域+结构标记, 聊天/券不算(dot137)。"""
    if not frame:
        return None
    txt = " ".join(texts(frame))
    if "优惠券" in txt or popup_kind(txt) == "优惠券":
        return None
    _lines = frame.get("lines", []) if isinstance(frame, dict) else []
    _popup_txt = " ".join(str(l.get("text", "")) for l in _lines
                          if l.get("x", 0) >= 120
                          and 300 <= l.get("y", 0) <= 1250)
    kind = _explicit_result(_popup_txt)
    if kind == "lost" and any(k in _popup_txt for k in (
            "好运在路上", "我知道了", "抽中名单", "幸运观众")):
        return "lost"
    if kind == "won" and any(k in _popup_txt for k in (
            "我知道了", "奖品已放入", "查看奖品")):
        return "won"
    return None
def _verify_result_decision(frame, draw, now, host):
    """核验阶段结果弹窗归属本轮判定(纯函数): 同房+开奖窗内才算。"""
    if not draw or host != "same":
        return None
    if not (float(draw) - 5 <= now <= float(draw) + 180):
        return None
    return _popup_result_kind(frame)
def _capture_verify_result(room, frame, draw=None):
    """核验阶段遇同轮结果弹窗先存本轮上下文再关(dot137刘南希12:01:
    12:01:42明确未中被当普通弹窗关掉继续重试记待查)。只存结果,
    不提升confirmed; stay/_record_round统一汇总明确结果。"""
    if not room or not frame:
        return None
    if not draw:
        try:
            claim = (_ROUND.get() or {}).get("claim") or {}
            draw = claim.get("claim_draw")
        except Exception:
            draw = None
    if not draw:
        return None
    try:
        host = host_state(room, frame)
    except Exception:
        return None
    kind = _verify_result_decision(frame, draw, time.time(), host)
    if not kind:
        return None
    key = _round_key(room, draw)
    if key not in _VERIFY_RESULT:
        _VERIFY_RESULT[key] = {"room": room, "draw": float(draw),
                               "kind": kind, "ts": time.time()}
        _mark_actual_joined(room, draw, "verify_stage_result")
        alog(room, "结果补账",
             f"核验阶段结果弹窗已存本轮 kind={kind} 开奖{iso(draw)} "
             f"confirmed不提升 actual_joined=True",
             draw_at=iso(draw), actual_joined=True)
    return kind
def _verify_result(room, draw):
    if not draw:
        return None
    rk = room_key(room or "")
    for k, v in _VERIFY_RESULT.items():
        if k[0] == rk and abs(k[1] - int(draw)) <= 10:
            return v.get("kind")
    return None
def _register_pending_result(room, prize, draw, confirmed, record=None):
    if not room or not draw:
        return
    _PENDING_RESULT[_round_key(room, draw)] = {
        "room": room, "prize": prize, "draw": float(draw),
        "confirmed": bool(confirmed), "record": record,
        "ts": time.time()}
def _late_result_backfill(room, frame, context=""):
    """迟到明确开奖结果补账(2027-01-02彩虹08:18/08:33): stay已记
    pending后, 退房关弹窗前同轮明确未中/中奖帧先补原轮再关。
    只认pending登记的原draw时间窗+结果弹窗标记, 邻轮/跨房/券不串,
    不增截图不延长守房, 补一次即删登记不重复。"""
    if not room or not frame or not _PENDING_RESULT:
        return False
    txt = " ".join(texts(frame))
    if "优惠券" in txt or popup_kind(txt) == "优惠券":
        return False
    # 结果极性只认弹窗居中区域文本, 全屏聊天不参与(Codex终审)
    _lines = frame.get("lines", []) if isinstance(frame, dict) else []
    _popup_txt = " ".join(str(l.get("text", "")) for l in _lines
                          if l.get("x", 0) >= 120
                          and 300 <= l.get("y", 0) <= 1250)
    kind = _explicit_result(_popup_txt)
    if not kind:
        return False
    if kind == "lost" and not any(k in _popup_txt for k in (
            "好运在路上", "我知道了", "抽中名单", "幸运观众")):
        return False
    if kind == "won" and not any(k in _popup_txt for k in (
            "我知道了", "奖品已放入", "查看奖品")):
        return False
    txt = _popup_txt
    now = time.time()
    try:
        _hs = host_state(room, frame)
    except Exception:
        return False
    # 只认正向同房, unknown禁止自动补账(Codex复审)
    if _hs != "same":
        return False
    # 同房同极性弹窗180秒内只消费一次, OCR交替漏读不绕过;
    # 下一轮真补账被挡时pending保留待查, 不误补(Codex终审)
    _popup_key = (room_key(room), kind)
    if now - _AMBIGUOUS_POPUPS.get(_popup_key, 0) <= 180:
        return False
    if now - _BACKFILLED_POPUPS.get(_popup_key, 0) <= 180:
        # 同一持续弹窗已消费, OCR标记增减也不得跨轮重复补账;
        # 弹窗消失(close_popup非结果帧)时清消费登记
        return False
    cands = [v for v in _PENDING_RESULT.values()
             if room_key(v["room"]) == room_key(room)
             and v["draw"] <= now <= v["draw"] + 180]
    if len(cands) != 1:
        # 候选不唯一不自动补且登记弹窗消费, 防候选过期后
        # 同一弹窗重新归属剩余轮(Codex复审)
        if cands:
            _AMBIGUOUS_POPUPS[_popup_key] = now
        return False
    pend = cands[0]
    _BACKFILLED_POPUPS[_popup_key] = now
    res = "未中奖（迟到弹窗补账）" if kind == "lost" else "中奖（迟到弹窗补账，需核实）"
    _mark_actual_joined(pend["room"], pend["draw"], "explicit_draw_result")
    rec = pend.get("record")
    if isinstance(rec, dict):
        rec["result"] = res
        rec["actual_joined"] = True
    _PENDING_RESULT.pop(_round_key(pend["room"], pend["draw"]), None)
    alog(pend["room"], "结果补账",
         f"{pend.get('prize')} 开奖{iso(pend['draw'])} 结果:{res} "
         f"confirmed={pend['confirmed']} actual_joined=True",
         prize=pend.get("prize"), draw_at=iso(pend["draw"]),
         confirmed=pend["confirmed"], actual_joined=True)
    return True
def _record_round(room, prize, draw, join_remaining, res, confirmed):
    """所有守完出口统一汇总: actual_joined与confirmed分开记,
    pending登记供迟到补账, 轮次汇总每轮只发一次。"""
    _vk = _verify_result(room, draw) if draw else None
    if _vk and "待查" in str(res or ""):
        res = ("未中奖（核验阶段弹窗补账）" if _vk == "lost"
               else "中奖（核验阶段弹窗补账，需核实）")
    actual = bool(confirmed or (draw and _actual_joined(room, draw))
                  or _explicit_result(res))
    try:
        ctx = _ROUND.get()
        _ck = ctx.get("actual_joined_key") if ctx else None
        if ctx is not None and ctx.get("actual_joined") and draw and _ck \
                and _ck[0] == room_key(room) \
                and abs(_ck[1] - int(draw)) <= 2:
            actual = True
    except Exception:
        pass
    if actual and draw:
        _mark_actual_joined(room, draw, "record_round")
    rec = {"room": room, "prize": prize,
           "draw_at": iso(draw) if draw else None,
           "join_remaining": join_remaining, "result": res,
           "confirmed": bool(confirmed), "actual_joined": actual}
    stats["rounds"].append(rec)
    if draw and "待查" in str(res or ""):
        _register_pending_result(room, prize, draw, confirmed, record=rec)
    elif draw:
        _PENDING_RESULT.pop(_round_key(room, draw), None)
    alog(room, "轮次汇总",
         f"{prize} 开奖{iso(draw) if draw else None} "
         f"参加时剩余{join_remaining}秒 结果:{res} "
         f"confirmed={bool(confirmed)} actual_joined={actual}",
         prize=prize, draw_at=iso(draw) if draw else None,
         confirmed=bool(confirmed), actual_joined=actual)
    return rec
def _capture_draw_result(room, frame):
    """开奖结果帧保留(2026-12-31 dot第60/61轮): ally22:20/22:41/23:01
    原始OCR读到未中奖,却在open_panel嵌套关弹窗时丢帧,stay只读旧
    result_frame记待查。凡正向读到未中奖/中奖弹窗,关弹窗前先存
    同房结果帧+时刻,stay按开奖窗口取用,不增加等待/截图。"""
    if frame is None:
        return None
    txt = " ".join(texts(frame))
    if "未中奖" in txt or ("中奖" in txt and "本轮" in txt and "抽中" in txt):
        _LAST_DRAW_RESULT[0] = {"room": room, "ts": time.time(),
                                "txt": txt, "frame": frame}
        return _LAST_DRAW_RESULT[0]
    return None

def _draw_result_txt(room, draw_epoch):
    cap = _LAST_DRAW_RESULT[0]
    if cap and cap.get("room") == room and \
            draw_epoch - 5 <= cap.get("ts", 0) <= draw_epoch + 25:
        return cap.get("txt") or ""
    return ""


def _after_draw_read_next(room, draw_epoch, frame=None):
    """开奖后读下一轮进原开奖..开奖+10秒窗口: 关结果弹窗/找图标/
    开面板/读秒数奖品/分类/停巡记录嵌套共用同一截止; 未清按时
    离开不推算。结果存_AFTER_DRAW_NEXT供_check_room专用路径。"""
    _b5 = batch5_module()
    deadline = draw_epoch + 10
    info = {"room": room, "draw_epoch": draw_epoch, "deadline": deadline,
            "read_clear": False, "decision": None, "frame": frame}
    globals().setdefault("_AFTER_DRAW_NEXT", [None])[0] = info
    if _b5 is None:
        return info
    d = frame
    if d is None and time.time() < deadline:
        d = ocr_safe()
    info["frame"] = info["result_frame"] = d
    _capture_draw_result(room, d)
    if d is not None and same_host(room, d):
        _txt = " ".join(texts(d))
        if popup_kind(_txt) == "开奖结果" or "未中奖" in _txt:
            try:
                close_popup(room, d, context="stay")
            except Exception:
                pass
            if time.time() < deadline:
                d = ocr_safe() or d
                info["frame"] = d
    if time.time() > deadline or d is None or not same_host(room, d):
        info["decision"] = _b5.next_round_decision(
            draw_epoch, time.time(), read_clear=False)
        return info
    hits = icon_hits(d)
    if not hits:
        info["decision"] = _b5.next_round_decision(
            draw_epoch, time.time(), read_clear=False)
        return info
    d2 = open_panel(room, hits)
    _cap = _LAST_DRAW_RESULT[0]
    if _cap and _cap.get("room") == room:
        info["result_frame"] = _cap.get("frame") or info["result_frame"]
        info["result_txt"] = _cap.get("txt") or ""
    if d2 is None or time.time() > deadline:
        info["decision"] = _b5.next_round_decision(
            draw_epoch, time.time(), read_clear=False)
        return info
    txt2, _ = panel(d2)
    secs2 = find_cd(d2)
    seg2 = ocr_fix(prize_segment(txt2))
    prize2 = prize_of(seg2)
    clean2 = clean_prize_name(seg2)
    if clean2 and ("平板" in clean2 or explicit_non_target_product(seg2)):
        prize2 = clean2
    kind2 = classify_panel(txt2, seg2, room)
    eligible = kind2 == "target" or afternoon_value_eligible(txt2, seg2, prize2)[0] or high_value_eligible(txt2, seg2, prize2, kind=kind2)[0]
    # 读清下一轮入队/留房都记停巡(6.2旁路闭合)
    if kind2 in ("target", "nontarget") and secs2 is not None:
        _rg = globals().get("_record_non_iphone_gate")
        if _rg is not None:
            _rg(room, seg2, clean2 or prize2,
                draw_epoch=(time.time() + secs2) if secs2 else None)
    dec = _b5.next_round_decision(
        draw_epoch, time.time(), next_secs=secs2,
        prize_eligible=eligible, read_clear=secs2 is not None)
    info.update({"read_clear": secs2 is not None, "secs": secs2,
                 "prize": prize2, "seg": seg2, "kind": kind2,
                 "eligible": eligible, "panel_frame": d2,
                 "decision": dec, "read_at": time.time()})
    alog(room, "查房发现",
         f"开奖后窗口内读下一轮 {prize2} 剩余{secs2}秒 "
         f"action={dec['action']} reason={dec['reason']}")
    return info


def _cd_decision(now, anchor_epoch, current_epoch, secs):
    """守房倒计时回写判定(纯函数, 可离线测)。
    anchor=参加时记的开奖锚点(守房结束判断只认它, 永不改);
    current=当前显示值(GUARD.draw_epoch, 看板读它)。
    返回 (accept, candidate_epoch, reason)。"""
    if secs is None:
        return False, None, "unreadable"          # 读不清不覆盖
    if anchor_epoch - now <= 10:
        return False, None, "last_10s"            # 开奖前最后10秒不改
    candidate = now + secs
    if abs(candidate - current_epoch) > 90:
        return False, candidate, "jump_gt_90"     # 多半读到下一轮/别的图标
    if abs(candidate - anchor_epoch) > 90:
        return False, candidate, "drift_gt_90"    # 防小步漂移走远
    return True, candidate, "ok"

def _guard_countdown_refresh(room, anchor_epoch):
    """守房中读一帧面板倒计时回写 GUARD.draw_epoch(看板随 write_status 跟上)。
    只读屏: 不点按、不退房; 确认同房才采信。读不清/差>90/最后10秒不覆盖。"""
    try:
        if anchor_epoch - time.time() <= 10:
            return
        d = ocr_safe()
        if not d or not same_host(room, d):
            return
        secs = find_cd(d)
        accept, candidate, reason = _cd_decision(
            time.time(), anchor_epoch, GUARD.get("draw_epoch", anchor_epoch), secs)
        if not accept:
            if reason in ("jump_gt_90", "drift_gt_90"):
                alog(room, "守房倒计时回写",
                     f"不采信 secs={secs} candidate={iso(candidate)} "
                     f"anchor={iso(anchor_epoch)} reason={reason}")
            return
        old = GUARD.get("draw_epoch", anchor_epoch)
        GUARD["draw_epoch"] = candidate
        GUARD["draw_epoch_anchor"] = anchor_epoch
        GUARD["draw_epoch_source"] = "guard_panel"
        if abs(candidate - old) >= 3:
            alog(room, "守房倒计时回写",
                 f"secs={secs} {iso(old)}->{iso(candidate)} anchor={iso(anchor_epoch)}")
    except Exception as e:
        alog(room, "守房倒计时回写", f"异常不覆盖 {type(e).__name__}: {e}")

def stay(room, draw_epoch, prize="", confirmed=False, passive=False,
         record_join=True):
    global GUARD
    _PATROL_CUTOFF[0] = None  # 已参加/可能参加守房不被巡房预算打断
    t0 = time.time()
    ctx = _ROUND.get()
    GUARD = dict(room=room, draw_epoch=draw_epoch, prize=prize, round_id=ctx["round_id"],
                 claim=ctx.get("claim"), state="joined" if confirmed else "unconfirmed")
    if batch2_module() is not None:
        GUARD["cleanup_done"] = False
    ctx["protected"] = True
    if not save_possibly_joined(room, prize, draw_epoch, state=GUARD["state"],
                                cleanup_done=False):
        _guard_alert(room, "guard_write_failed", ctx)
    write_status(room, "守房等开奖", "参加成功" if confirmed else "已点参加未确认守房")
    if not passive: shot(room, confirmed)
    # 2026-12-21用户定: 点了参加记住当时倒计时, 确认不了也不提前退,
    # 守到开奖后10秒, 到点无论如何退房去下一间, 中没中事后查通知。
    _b5stay = batch5_module()
    end = draw_epoch if _b5stay is not None else draw_epoch + 10
    while time.time() < end:
        if not passive:
            _guard_countdown_refresh(room, draw_epoch)
        write_status(room, "守房等开奖", "参加成功" if confirmed else "已点参加未确认守房")
        if not passive: ensure_screen_awake(room)  # 守房中息屏只唤醒不退房, 亮屏不按键
        time.sleep(min(20, max(1, end - time.time())))
    if _b5stay is not None:
        # 开奖..开奖+10窗口内读下一轮, 嵌套共用截止; 未清按时离开
        deadline = draw_epoch + 10
        token = _DISPATCH_DEADLINE.set(deadline)
        try:
            _info = _after_draw_read_next(room, draw_epoch)
        finally:
            _DISPATCH_DEADLINE.reset(token)
        d = _info.get("result_frame") or _info.get("frame")
        while time.time() < deadline:
            time.sleep(max(0, min(1, deadline - time.time())))
        if d is None:
            d = ocr_safe()
    else:
        d = ocr_safe()
    if "_LAST_STAY_FRAME" in globals():
        _LAST_STAY_FRAME[0] = d
    txt = " ".join(texts(d)) if same_host(room, d) else ""
    _cap_txt = _draw_result_txt(room, draw_epoch)
    if _cap_txt and "未中奖" not in txt:
        txt = _cap_txt + " " + txt
    if batch3_module() is not None and txt:
        # 事后查通知定性: only an explicit payment notification
        # determines the ledger; balance movement never does.
        if any(k in txt for k in ("支付失败", "付款失败", "未支付成功")):
            payment_notification_entry("not_paid", room, draw_epoch)
        elif any(k in txt for k in ("支付成功", "付款成功", "已支付1")):
            payment_notification_entry("paid", room, draw_epoch)
    _vk = _verify_result(room, draw_epoch)
    if _vk == "lost":
        res = "未中奖（核验阶段弹窗补账）"
    elif _vk == "won":
        res = "中奖（核验阶段弹窗补账，需核实）"
    elif "未中奖" in txt:
        res = "未中奖（弹窗读到）"
        try:
                if not passive and _b5stay is None: close_popup(room, d, context="stay")  # 结果弹窗点X, 不点我知道了(会开商品页)
        except Exception as e: alog(room, "守房/开奖", f"开奖后关结果弹窗异常{e}, 已开奖记未中奖不退房重进")
    elif "中奖" in txt:
        res = f"弹窗含中奖字样需核实：{txt[:160]}"
    else:
        res = "开奖弹窗未读到结果，记待查"
    stay_s = int(time.time() - t0)
    # 2026-12-30真故障修: 已守满开奖+10秒即收尾记待查(用户定规), 开奖后帧读不清房名
    # 不得抛missing cleanup evidence卡死runner并在重启续守时死循环。
    ctx["cleanup_observed"] = bool(d and same_host(room, d)) or time.time() >= draw_epoch + 10
    if not (d and same_host(room, d)):
        alog(room, "守房/开奖", "开奖后帧未确认同房, 已守满开奖+10秒收尾记待查事后查通知")
    if d and same_host(room, d):
        _LAST_SAME_HOST[room_key(room)] = time.time()
    if _explicit_result(res) or _capture_actual_joined(room, d, draw_epoch):
        _mark_actual_joined(room, draw_epoch, "stay_result_frame")
    if "待查" in res:
        _register_pending_result(room, prize, draw_epoch, confirmed)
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

def panel_pending_tasks(panel_txt, line_texts):
    """核验面板待办(纯函数): 粉丝团/评论按钮还在且未见已达成才算待办。
    2026-12-15样本"加入购物粉丝团 已达成/发送评论:.. 已达成"不是待办;
    已达成个数少于任务个数时保守记待办, 靠clicked_kinds只补没点过的那种。"""
    txt = panel_txt or ""
    tasks = []
    if any(any(k in t for k in FAN_KEYS) and "已达成" not in t for t in line_texts): tasks.append("fan")
    if any(any(k in t for k in COMMENT_KEYS) and "已达成" not in t for t in line_texts): tasks.append("comment")
    if "fan" in tasks and any(k in txt for k in ("已加入粉丝团", "已点亮", "粉丝团任务已完成")):
        tasks.remove("fan")
    # 三人面板"点亮粉丝团 已达成"常被OCR拆行, 上面逐行判定误报fan待办
    # (2026-12-18陈泽22:16核验待办[fan,comment], 粉丝团其实已达成)
    if "fan" in tasks and re.search(r"(?:点亮粉丝团|加入粉丝团|点亮粉丝灯牌|点亮灯牌|加入购物粉丝团)\s*已达成", txt):
        tasks.remove("fan")
    if "comment" in tasks and re.search(r"(?:发送评论|发表评论)[^未]{0,12}已达成", txt):
        tasks.remove("comment")
    if tasks and "未达成" not in txt and txt.count("已达成") >= len(tasks):
        tasks = []
    if any("参与抽奖" in t for t in line_texts):
        tasks.append("other")
    return tasks
def task_buttons(d, room=None):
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
    _b3 = batch3_module()
    if _b3 is not None:
        # batch3开: 单句(任务已完成或等待开奖)不算确认, 不吞待办
        # 按钮; 任务区两句齐全(同行/相邻行)才无按钮可点。
        _area = task_area_lines(d)
        if _b3.decide_join_confirmation(
                room, " ".join(l.get("text", "") for l in _area),
                task_area_lines=_area)["confirmed"]:
            return []
    elif "任务已完成" in txt or "等待开奖" in txt:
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
                shop_cta_rows.append(row)
            elif any(k in label for k in ("加入粉丝团", "点亮粉丝团",
                                           "点亮粉丝灯牌", "点亮灯牌")):
                # 点亮粉丝团（1钻石）与加入粉丝团（1钻石）是同一付费动作
                # (2026-12-26 Codex回放: 点亮未走付费分支会漏付), 同走严格1钻门。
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

    if _b3 is not None and "已达成" not in states["fan"]:
        # CALIBERS 3.4购物大按钮标注: 全标签+无同行状态标记+
        # (任务行下方>15px 或 居中底部|x-W/2|<=0.17W且y>=0.80H,
        # W/H=720/1560实测几何)才标bottom_cta; 同行碎片先合并。
        # 上方任务行(无并关注/并点亮后缀或带状态标记)永不标。
        for row in rows:
            if "加入购物粉丝团" not in row["text"]:
                continue
            _merged = "".join(
                s["text"].strip() for s in sorted(
                    (s for s in rows if abs(s["y"] - row["y"]) <= 15),
                    key=lambda s: s["x"]))
            if "并关注" not in _merged and "并点亮" not in _merged:
                continue
            if any(s["text"].strip() in ("已达成", "未达成")
                   and s["x"] > row["x"] and abs(s["y"] - row["y"]) <= 15
                   for s in rows):
                continue
            _below = bool(fan_pending_y) and row["y"] > max(fan_pending_y) + 15
            _centered_bottom = (abs(row["x"] - 360) <= 0.17 * 720
                                and row["y"] >= 0.80 * 1560)
            if not (_below or _centered_bottom):
                continue
            _cand = dict(row, text=_merged)
            if not any(abs(_cand["y"] - r["y"]) <= 15
                       for r in shop_cta_rows):
                shop_cta_rows.append(_cand)
    out = [b for b in buttons if states[btn_kind(b["text"])] == {"未达成"}
           or (btn_kind(b["text"]) == "other" and "待参与" in txt
               and not any(states.values()) and "达成" not in txt)]
    if shop_cta_rows:
        # 有底部购物粉丝团按钮时, 任务行不是按钮, 不许再点任务行
        # 冒充已点粉丝团(点完clicked_kinds=fan会把底部按钮一并去重)。
        _shop_y = min(r["y"] for r in shop_cta_rows)
        out = [b for b in out if not (btn_kind(b["text"]) == "fan" and b["y"] < _shop_y)]
    for row, _kind in [(r, "fan_paid") for r in fan_cta_rows] + \
                      [(r, "fan_shop") for r in shop_cta_rows]:
        # 避免同一行既以旧的精确JOIN_KEYS加入，又以CTA候选重复出现。
        replaced = False
        for i, existing in enumerate(out):
            if existing is row or (existing.get("x"), existing.get("y"), existing.get("text")) == \
                    (row.get("x"), row.get("y"), row.get("text")):
                out[i] = dict(row, _join_kind=_kind,
                              **({"area": "bottom_cta", "is_button": True}
                                 if _b3 is not None else {}))
                replaced = True
                break
        if not replaced:
            out.append(dict(row, _join_kind=_kind,
                            **({"area": "bottom_cta", "is_button": True}
                               if _b3 is not None else {})))
    if _b3 is not None:
        # Shopping fan-team: the upper task row is never a button,
        # with or without a bottom CTA (Codex 3.3 counterexample:
        # upper 加入购物粉丝团 + right 未达成, no bottom button).
        out = [b for b in out
               if b.get("_join_kind") == "fan_shop"
               or "加入购物粉丝团" not in b.get("text", "")]
        # 任务行标注area=task_row(购物判定只认bottom_cta标注);
        # 复制行不改OCR原dict。开关关返回形状与旧版相同。
        out = [b if b.get("_join_kind") else dict(b, area="task_row")
               for b in out]
    return out


def choose_join_btn(btn, clicked_kinds, secs=None):
    """选参加按钮(纯函数): 首次粉丝团优先; 之后只点没点过的任务种类,
    只剩已点过的粉丝团/评论按钮时返回None, 禁止重复点充当参加
    (2026-12-16陈伯23:04/旭旭宝宝23:32只点粉丝团、评论未完成)。"""
    if not btn: return None
    groups = {k: [l for l in btn if join_button_kind(l) == k]
              for k in ("fan", "fan_paid", "fan_shop", "comment", "other")}
    # 底部购物粉丝团按钮是评论的前置动作(0/2时无一键评论入口),
    # 没点过就先点它, 不受剩余<70秒先评论影响; 点过后下轮选评论。
    if groups["fan_shop"] and "fan_shop" not in clicked_kinds:
        return max(groups["fan_shop"], key=lambda l: l["y"])
    # 已点任务行fan但未点底部独立付费CTA时，必须先补这个不同动作；
    # CTA一旦点过，同时标记fan，防止核验后再点同一笔1钻。
    if "fan" in clicked_kinds and "fan_paid" not in clicked_kinds:
        order = ("fan_paid", "comment", "other")
    # 剩余<70秒先发评论(实际参加入口), 粉丝团后补。核验补点时底部
    # "加入粉丝团"CTA优先于任务行(2026-12-24用户定: 让加入粉丝团就加入),
    # 任务行点过不等于已加入, 不多绕一轮。
    elif clicked_kinds or (secs and secs < 70):
        order = ("comment", "fan_paid", "fan", "other")
    else:
        order = ("fan", "fan_paid", "comment", "other")
    for k in order:
        if groups[k] and k not in clicked_kinds:
            return max(groups[k], key=lambda l: l["y"])
    return None

def verify_retry_kinds(btn, clicked_kinds, secs):
    """核验后补做(纯函数): 面板明确显示任务未达成(task_buttons只留
    未达成按钮/底部CTA)且剩余足够时, 已点过的评论/粉丝团也允许
    补点再核验。2026-12-31 21:25旭旭宝宝: 点去发表评论后没读到
    发送、评论没发, 核验粉丝团已达成/评论未达成剩87秒, 旧逻辑
    因clicked_kinds含comment拒绝重点, 状态不明守到开奖真漏1轮。
    剩余<40秒不补(补点+发送+再核验约15秒, 太晚怕跨开奖);
    付费CTA仍在btn里说明已过付款预检(账本占用时预检已剔除),
    补点不绕过1钻门。面板读不清时btn为空, 不在此列不盲点。"""
    if not btn or not secs or secs < 40:
        return set()
    return {join_button_kind(b) for b in btn} & set(clicked_kinds or ())

def verify_task_area_empty(d):
    """核验任务区读空(纯函数): 无面板锚点行=任务区没读到。
    2026-12-31 23:14旭旭宝宝简化已参与页无任务区, 一次判未确认
    冻结; 读空不等于无待办, 须复读换帧/重开再判。"""
    return not task_area_lines(d)

def fan_paid_cta_decision(btn, paid_diamond=0, paid_coin=0):
    """底部粉丝团CTA专用门：只有明确1钻且本轮没有任何支付记录才可点。"""
    if join_button_kind(btn) != "fan_paid":
        return "not_applicable", None
    amount = diamond_fee(btn.get("text", ""))
    if amount is None:
        return "unknown", None
    if amount != 1 or payment_decision(amount, None, paid_diamond=paid_diamond,
                                      paid_coin=paid_coin) != "pay":
        return "stop", amount
    return "pay", amount

def fan_diamond_confirm(lines, txt):
    """粉丝团一键支付确认弹窗(2026-12-26 23:44陈伯/12-27 00:11旭旭宝宝实测):
    标题"确认支付", 正文"确认一键支付1钻石加入粉丝团吗"(陈伯/旭旭宝宝)
    或"确认一键支付1钻石点亮粉丝团吗"(2026-12-27 21:46陈泽实测), 按钮"确认并不再提醒/取消"。
    标题不是按钮; 金额只认绑在"一键支付N钻...(加入|点亮)粉丝团"句里的数,
    同屏余额/奖池等其他钻数不冒充应付。返回(金额, 唯一按钮或None);
    正文/按钮只读到一半返回(金额或None, None或按钮), 调用方停下不点标题。"""
    m = re.search(r"一键支付\s*(\d+)\s*钻\s*(?:石)?\s*(?:加入|点亮)\s*粉丝\s*团", txt or "")
    btns = [l for l in (lines or []) if l["text"].strip() == "确认并不再提醒"]
    if not m and not btns:
        return None, None
    return (int(m.group(1)) if m else None), (btns[0] if len(btns) == 1 else None)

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
    _fgk = globals().get("_foreground_popup_kind")
    if _fgk is not None and _fgk(d, room) in ("应用无响应", "优惠券"):
        return "other_popup"
    if is_live_list(d):
        return "list"
    txt, _ = panel(d)
    frame = " ".join(texts(d))
    bag = (("福袋奖品" in txt or "超级福袋" in txt) and any(
        k in txt for k in ("福袋奖品", "抽取奖品", "福袋任务", "参与抽奖", "等待开奖",
                           "参与条件", "去发表评论", "人已参加", "任务已完成"))
        # 2026-12-30陈伯00:17简化页: 价值9999元的苹果18Pro/1个福袋/
        # 343854人已参与/倒计时01:12/已参与, 无福袋奖品字样被判直播界面连点
        or ("已参与" in txt and "福袋" in txt and any(
            k in txt for k in ("人已参与", "人已参加", "倒计时"))))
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

def _verify_same_panel_positive(room, entry_prize, opened, expected,
                                elapsed):
    """核验过渡帧倒计时读坏(cd=None)时同面板正面证据补确认
    (2027-01-02 20:05彩虹: 首帧已成功参与, 重开面板奖品同为
    红米/Redmi14c且任务已完成等待开奖, 倒计时OCR读成0:1致
    find_cd=None被判未证实丢确认)。须同时: 目标面板+奖品与入口/
    认领一致+join_confirmed正面证据+无未达成+期望剩余仍在开奖
    前后合理窗(-10..3600)。跨房/邻轮/奖品不一致一律False。"""
    if not opened or expected is None:
        return False
    remain = expected - elapsed
    if remain < -10 or remain > 3600:
        return False
    if verification_view(opened, room) != "target_panel":
        return False
    txt, lines = panel(opened)
    if "未达成" in txt:
        return False
    _ep = prize_of(str(entry_prize or ""))
    _op = prize_of(txt)
    if not _ep or not _op or _ep != _op:
        return False
    return join_confirmed(txt, " ".join(texts(opened)),
                          [l.get("text", "") for l in lines], room)


def reopen_panel_verify(room, d):
    """参加后核验正向证明链(dot移植+Astra身份检查): 先证实当前是原主播
    目标面板, 关后正向证实回到直播界面, 只在原槽位重开, 重开倒计时与
    原轮差<45秒才算同一轮; 错页/读不清/缺原槽位不换槽碰运气、不拿旧
    读屏确认, 返回None交状态不明守房。中间帧OCR不明时只复读、不追加点击；
    最终仍必须正向证实目标面板且倒计时同轮。join_confirmed保留现行确认门。"""
    t0 = time.time()
    room_frame_verify(room, d)
    _cd0 = find_cd(d)
    if _cd0 is not None:
        _capture_actual_joined(room, d, time.time() + _cd0)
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
    _entry_prize = prize_of(panel(d)[0]) if _entry == "target_panel" else ""
    if not _entry_prize:
        _claim0 = (_ROUND.get() or {}).get("claim") or {}
        _entry_prize = str(_claim0.get("prize") or "")
    # 入口unknown多是键盘/面板动画没落稳(陈伯00:29键盘盖住图标判unknown
    # 直接不重开): 先等一等复读两次, 还认不出才放弃, 不追加点按。
    for _wait in (2.0, 2.5):
        if _entry not in ("unknown", "unreadable"):
            break
        time.sleep(_wait)
        _d = ocr_safe()
        if _d is None:
            break
        d = room_frame_after_comment_tap(room, _d)
        _entry = verification_view(d, room)
    if _entry == "other_popup" and popup_kind(" ".join(texts(d))):
        # 核验入口被优惠券/转盘等弹窗挡住(我是晴天2026-12-30): 先关
        # 弹窗再复读证实, 不直接放弃核验记状态不明。
        _kind0 = popup_kind(" ".join(texts(d)))
        d = room_frame_verify(room, close_popup(room, d, context="verify"))
        _entry = verification_view(d, room)
        alog(room, "确认", f"核验入口{_kind0}弹窗已处理, view={_entry}", t0)
    if not slot or _entry not in ("target_panel", "room_visible"):
        alog(room, "确认", f"核验未重开：入口未证实目标面板/直播界面 view={_entry}或缺原槽位，状态不明守房不记成功", t0)
        _verify_fail_record(room, f"entry_view={_entry}")
        return None

    def _read_until_classified(current, delays=(1.2, 1.8)):
        """动画/OCR过渡帧只复读；绝不把unknown升级成room_visible/target_panel。
        batch4: 复读共用一个逻辑读预算(总共2次请求, 外层不放大502)。"""
        view = verification_view(current, room)
        _b4m = globals().get("batch4_module")
        if _b4m is not None and _b4m() is not None:
            with _logical_read_scope("verify:%s:%d" % (room, int(t0))):
                for delay in delays:
                    if view not in ("unknown", "unreadable"):
                        break
                    time.sleep(delay)
                    _d = ocr_safe()
                    if _d is None:
                        break  # budget exhausted/502: unknown, no tap
                    current = room_frame_verify(room, _d)
                    view = verification_view(current, room)
            return current, view
        for delay in delays:
            if view not in ("unknown", "unreadable"):
                break
            time.sleep(delay)
            current = room_frame_verify(room, ocr_safe())
            view = verification_view(current, room)
        return current, view

    if _entry == "room_visible":
        # 点参加已关面板回到直播界面: 不用关, 直接原槽位重开
        d2 = d; view = "room_visible"
    for _close_try in range(2 if _entry == "target_panel" else 0):
        xs = [l for l in d.get("lines", []) if l["text"].strip() in ("X", "x", "×")
              and l["x"] > 550 and l["y"] > 300]
        x = max(xs, key=lambda l: l["y"]) if xs else None
        tap(x["x"], x["y"]) if x else tap(*slot)
        time.sleep(1.2 if _close_try == 0 else 2)
        d2 = room_frame_verify(room, ocr_safe())
        d2, view = _read_until_classified(d2)
        if view == "target_panel":
            d = d2
            continue
        break
    if view == "other_popup" and popup_kind(" ".join(texts(d2))):
        # 关面板后优惠券弹窗拦截(Astra保留): 关券后仍须正向证实回直播界面
        _kind = popup_kind(" ".join(texts(d2)))
        d2 = room_frame_verify(room, close_popup(room, d2, context="verify"))
        d2, view = _read_until_classified(d2)
        alog(room, "确认", f"再点开核验: 关面板后{_kind}弹窗已处理, view={view}", t0)
    if view != "room_visible":
        alog(room, "确认", f"核验未重开：关闭未正向证实回直播界面 view={view}，状态不明守房", t0)
        _verify_fail_record(room, f"close_view={view}")
        return None
    opened = None; view = None
    for _open_try in range(3):
        _gate = globals().get("_bag_tap_gate")
        if _gate is not None and not _gate(room, expected and
                                           time.time() + expected, phase="verify"):
            alog(room, "确认", "核验独立预算3次已满, 核验重开拒绝, "
                 "未确认守房不重参加不重付", t0)
            _verify_fail_record(room, "bag_tap_limit_6")
            return None
        # 2026-12-29 xuxu verify: stale slot(215,267) was an empty 3rd slot in
        # diag-verify-fail-220803 (only 2 icons on screen, bag center ~(135,235));
        # icons shift as redpacket icons expire. Re-pick from the CURRENT frame
        # by countdown closest to expected, tap graphic center (countdown y-37).
        # Independent verify budget (phase="verify", max 3) already in gate.
        _src = d2 if _open_try == 0 else opened
        _hits = []
        for _h in icon_hits(_src or {}):
            _m = re.fullmatch(r"(\d{1,2})[:：](\d{2})", str(_h.get("text","")).strip())
            if _m:
                _hits.append((int(_m.group(1))*60+int(_m.group(2)), _h))
        if _hits:
            _exp = expected - (time.time() - t0) if expected else None
            _best = min(_hits, key=lambda z: abs(z[0]-_exp)) if _exp else max(_hits, key=lambda z: z[0])
            _cx, _cy = int(_best[1]["x"]), int(_best[1]["y"]) - 37
        else:
            _cx, _cy = int(slot[0]) + 12, int(slot[1]) - 32
        _dx,_dy=((0,0),(0,-10),(-15,0))[_open_try]
        alog(room, "确认", f"核验重开第{_open_try+1}次点图标中心({_cx+_dx},{_cy+_dy}) 独立预算")
        if _open_try>=1:
            _action_req("/swipe", {"x1": _cx+_dx, "y1": _cy+_dy, "x2": _cx+_dx, "y2": _cy+_dy, "ms": 120})
        else:
            tap(_cx+_dx, _cy+_dy)
        # 2026-12-29小小101 23:18: 面板晚打开, 1.2秒读到直播界面就连点,
        # 后一 tap 可能把刚打开的面板关掉(toggle), 3次全判被吞, diag截图
        # 23:19:06面板其实已开任务已完成。等页面反应: 先等2.2秒再读,
        # 仍是直播界面再等2秒复读一次, 还没开才算被吞进下一次。
        time.sleep(2.2)
        opened = room_frame_verify(room, ocr_safe())
        view = verification_view(opened, room)
        if view == "room_visible":
            time.sleep(2.0)
            opened = room_frame_verify(room, ocr_safe())
            view = verification_view(opened, room)
        # unknown/unreadable只复读, 不能因瞬时OCR漏读立刻判失败/换槽点按。
        if view in ("unknown", "unreadable"):
            opened, view = _read_until_classified(opened, delays=(1.5, 2.0, 2.5))
        if view == "other_popup" and popup_kind(" ".join(texts(opened))):
            # 重开点到弹窗/券页: 关掉后回直播界面再重试原槽位,
            # 不把弹窗当核验失败直接放弃。
            _kind1 = popup_kind(" ".join(texts(opened)))
            opened = room_frame_verify(room, close_popup(room, opened, context="verify"))
            opened, view = _read_until_classified(opened, delays=(1.5, 2.0))
            if _capture_verify_result(room, opened) or any(
                    k[0] == room_key(room) and time.time() - v["ts"] < 120
                    for k, v in _VERIFY_RESULT.items()):
                alog(room, "确认", "核验阶段已读同轮开奖结果, 结束核验重试守房汇总, confirmed不提升", t0)
                _verify_fail_record(room, "verify_stage_result")
                return None
            alog(room, "确认", f"核验重开遇{_kind1}弹窗已关, view={view}, 继续重试", t0)
            if view == "room_visible":
                d2 = opened
                continue
            break
        if view == "target_panel" or view != "room_visible":
            break
        # 原槽位点按被吞: 按刚读到的图标位置复点(图标会移位/倒计时文本
        # 位置与图形位置不同), 只选与原槽位同侧最近的候选, 不换边碰运气
        _fresh = [c for c in icon_candidates(icon_hits(opened))
                  if abs(c[0] - slot[0]) < 80]
        if _fresh and _fresh[0] != tuple(slot):
            slot = _fresh[0]
            alog(room, "确认", f"核验重开点按被吞仍在直播界面, 按新读图标位置{slot}复点一次", t0)
        else:
            alog(room, "确认", "核验重开点按被吞仍在直播界面, 原槽位复点一次", t0)
    view = verification_view(opened, room)
    cd = find_cd(opened) if view == "target_panel" else None
    if view == "target_panel" and cd is None and expected is not None \
            and expected - (time.time() - t0) > 15:
        # 过渡帧倒计时读坏先复读一帧同面板重判, 不追加点按
        time.sleep(1.5)
        _re = room_frame_verify(room, ocr_safe())
        if _re is not None and verification_view(_re, room) == "target_panel":
            opened = _re; view = "target_panel"; cd = find_cd(opened)
            alog(room, "确认", f"核验过渡帧倒计时读坏复读一帧 cd={cd}", t0)
    if expected is not None and cd is not None and \
            abs(cd + (time.time() - t0) - expected) < 45:
        # 同轮校验通过后才采信actual证据(Codex复审)
        _capture_actual_joined(room, opened, time.time() + cd)
    if view == "target_panel" and cd is None and \
            _verify_same_panel_positive(room, _entry_prize, opened,
                                        expected, time.time() - t0):
        alog(room, "确认", "核验倒计时读坏同面板重判: 奖品一致+任务已完成"
             "正面证据补确认同一目标轮", t0)
        _capture_actual_joined(room, opened, t0 + expected)
        return opened
    if expected is None or cd is None or abs(cd + (time.time() - t0) - expected) >= 45:
        alog(room, "确认", f"重开未证实同一目标轮 view={view} cd={cd} expected={expected}，状态不明守房", t0)
        diag_shot(room, "verify-fail")
        _verify_fail_record(room, f"reopen_view={view} cd={cd}")
        return None
    alog(room, "确认", f"再点开核验：已证实同一目标面板 cd={cd} {panel(opened)[0][:200]}", t0)
    return opened

def join_confirmed(panel_txt, full_txt, line_texts, room=None):
    """参加确认门(纯函数可单测): 只看任务已完成/等待开奖/任务完成且无参与抽奖/去发表评论等待办。
    粉丝团按钮存在本身不再否决已完成状态: 2026-12-15 10:47彩虹夫妇/11:06潮爸老刘两轮
    页面已读到"任务已完成等待开奖"+"加入购物粉丝团 已达成", 旧门把FAN_KEYS当未完成标志误记未确认。
    参加流程里该点的加入粉丝团照常先点(上方attempt逻辑不变), 这里只改确认判定。
    陈泽/陈伯/旭旭宝宝(2026-12-24用户定): 必须参与粉丝团, 点完福袋再点开确认,
    让加入粉丝团就加入; 确认须评论与粉丝团两项都完整"已达成"且无"未达成",
    只读到评论已达成、粉丝团行没读到, 不算确认(旧门已达成>=1会误确认)。"""
    trio = bool(room) and any(x in str(room) for x in ("陈泽", "陈伯", "旭旭宝宝"))
    if trio and "已参与" in panel_txt and "未达成" not in panel_txt \
            and not panel_pending_tasks(panel_txt, line_texts):
        return True  # 平台简化页已参与即参加成功(陈伯2026-12-30 00:17实证)
    if trio:
        if "未达成" in panel_txt or panel_pending_tasks(panel_txt, line_texts):
            return False
        fan_done = bool(re.search(
            r"(?:点亮粉丝团|加入粉丝团|点亮粉丝灯牌|点亮灯牌|加入购物粉丝团)\s*已达成",
            panel_txt)) or any(k in panel_txt for k in
                               ("已加入粉丝团", "粉丝团任务已完成"))
        comment_done = bool(re.search(r"(?:发送评论|发表评论)[^未]{0,16}已达成", panel_txt))
        return fan_done and comment_done
    if ("已参与" in full_txt or _comment_success(full_txt)) and not panel_pending_tasks(panel_txt, line_texts):
        return True
    done = any(k in panel_txt for k in ("任务已完成", "等待开奖", "任务完成"))
    if done and not panel_pending_tasks(panel_txt, line_texts):
        return True
    # 会员面板形态: 参与条件 发送评论:点点关注 未达成/已达成 点亮粉丝团 未达成/已达成,
    # 没有任务已完成/等待开奖字样; 全部已达成且无未达成、无待办即参加成功
    if ("未达成" not in panel_txt and panel_txt.count("已达成") >= 1
            and ("参与条件" in panel_txt or "人已参加" in panel_txt)
            and not panel_pending_tasks(panel_txt, line_texts)):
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
    _ctx0 = globals().get("_ROUND")
    if _ctx0 is not None and _ctx0.get() is not None:
        _ctx0.get()["identity_phase"] = "joining"  # batch4 4.2 phase
    clicked_draw = None
    clicked_kinds = set()
    fan_payment_reserved = 0
    _pj = load_possibly_joined() or {}
    if _pj and _pj.get("round_id") != _ROUND.get()["round_id"]:
        raise RuntimeError("已有其他轮守房记录，停止新轮")
    paid_total = _pj.get("paid_total", 0)
    paid_coin = _pj.get("coin_paid_total", 0)
    _b3 = batch3_module()
    ledger = _payment_ledger(_b3, _pj, room,
                             time.time() + secs if secs else None) \
        if _b3 is not None else None
    pending_pay = None
    _cta_tap_state = [None]
    if _b3 is not None and ledger.get("round_id") and \
            _ctx0.get() is not None:
        _ctx0.get()["stable_round_id"] = ledger["round_id"]

    def _ledger_write(outcome, explicit=False):
        """Write the tap outcome to the independent store (and pj)
        before any next screen read; returns the ledger."""
        nonlocal ledger
        _trans = globals().get("_ledger_store_transition")
        if _trans is not None:
            _led, _ok = _trans(_b3, room, clicked_draw, outcome,
                               explicit_evidence=explicit)
            if _led is not None:
                ledger = _led
            if _ok:
                save_possibly_joined(room, prize, clicked_draw,
                                     paid_total=paid_total,
                                     coin_paid_total=paid_coin,
                                     payment_ledger=ledger)
                return ledger
        if outcome == "submitted":
            ledger, _ = _b3.ledger_mark_submitted(ledger)
        elif outcome == "unknown":
            ledger, _ = _b3.ledger_mark_unknown(ledger)
        elif outcome == "not_sent":
            ledger, _ = _b3.ledger_mark_not_sent(
                ledger, explicit_evidence=explicit)
        save_possibly_joined(room, prize, clicked_draw,
                             paid_total=paid_total,
                             coin_paid_total=paid_coin,
                             payment_ledger=ledger)
        return ledger

    def _payment_outcome_notify(state):
        _unit = "钻石" if ledger.get("currency") == "diamond" else "抖币"
        _amt = int(ledger.get("amount") or 1)
        if state == "submitted":
            _notify = (f"已提交支付：{room} {_amt}{_unit}"
                       f"（已提交待核）")
            _alert("payment_made", room=room, prize=prize,
                   amount=ledger.get("amount"),
                   currency=ledger.get("currency"),
                   payment_status="submitted_pending_verify",
                   notify_text=_notify)
        elif state == "unknown":
            _notify = (f"支付结果未知：{room} {_amt}{_unit}"
                       f"（点按已发出结果未知, 不重复付, 待通知定性）")
            _alert("payment_unknown", room=room, prize=prize,
                   amount=ledger.get("amount"),
                   currency=ledger.get("currency"),
                   payment_status="unknown_result",
                   notify_text=_notify)
        else:
            _notify = (f"支付未发出：{room} {_amt}{_unit}"
                       f"（点按明确未发出, 未提交）")
            _alert("payment_not_sent", room=room, prize=prize,
                   amount=ledger.get("amount"),
                   currency=ledger.get("currency"),
                   payment_status="not_sent", notify_text=_notify)
        alog(room, "参加", _notify + " 账本已回写")
        return _notify

    if _b3 is not None and ledger.get("state") == "reserved":
        # Reserved by a previous attempt/crash: the tap outcome is
        # unknown, never repay this round.
        clicked_draw = _pj.get("draw_epoch") or time.time() + secs
        _ledger_write("unknown")
        _payment_outcome_notify("unknown")
        clicked_draw = None

    def _stop_payment(alert_kind, detail, message):
        diag_shot(room, "payment-amount-unknown" if alert_kind == "payment_amount_unknown" else "payment-over-limit")
        _alert(alert_kind, room=room, prize=prize, **detail)
        alog(room, "参加", message)
        if clicked_draw:
            _post_join_record(room, False, True, clicked_draw)
            res = stay(room, clicked_draw, prize)
            _record_round(room, prize, clicked_draw, None, res, False)
        return False

    for attempt in range(3):  # 点参加->再点开核验->有待办补点->再核验; 状态不明冻结不盲重
        room_frame(room, d)
        alog(room, "参加决策", f"第{attempt+1}次 剩余{secs}秒 决策={join_decision(secs, CFG['join_at_s'], CFG['return_lead_s'])} join_at={CFG['join_at_s']} return_lead={CFG['return_lead_s']}", countdown_s=secs, prize=prize)
        if attempt > 0 and secs and secs > CFG["join_at_s"]:
            # 面板已翻到下一轮(剩余>180): 绝不再点, 否则未确认会锁房9分钟(08:20实测550秒)
            alog(room, "参加", f"面板已翻下一轮剩余{secs}秒>{CFG['join_at_s']}，停止点击记队列，不锁房")
            draw = time.time() + secs
            if not any(room_key(q.get("room","")) == room_key(room) and q.get("prize") == prize and abs(q["draw"] - draw) < 90 for q in queue):
                queue.append(_queue_entry(room, prize, draw))
                queue.sort(key=lambda q: q["draw"]); save_queue()
            if clicked_draw and clicked_draw > time.time():
                _post_join_record(room, False, True, clicked_draw)
                res = stay(room, clicked_draw, prize)
                _record_round(room, prize, clicked_draw, None, res, False)
            return False
        btn = task_buttons(d, room) if _b3 is not None else task_buttons(d)
        # 若同屏已识别到底部独立粉丝团付费CTA，先于任何任务行点击检查金额。
        # 否则金额看不清时可能先点免费条件行，再落入不可判断的付费入口。
        # 明确1钻允许继续；>1或不明一律零点击并告警。
        pending_pay = None
        if _b3 is not None:
            # batch3开(3-3): 点任何任务行前全文+按钮行一次
            # decide_payment判清; 充值/密码页绝不点, 同屏应付额
            # 判不清不点, 唯一1钻/1抖币对应按钮记待付。
            # Foreground transaction area only: task area + payment
            # dialog lines.  Prize 参考价值¥3799 / product prices /
            # chat never block a free task (118/154 fix).
            _fg0 = _foreground_lines(d)
            _full0 = " ".join(l.get("text", "") for l in _fg0)
            _dec0 = _b3.decide_payment(
                _full0, _annotate_payment_buttons(btn), ledger=ledger,
                room=room, lines=_fg0)
            _bound0 = bool(_b3.extract_bound_amounts(
                _full0, lines=_fg0)) or any(
                _b3.extract_bound_amounts(b.get("text", "")) for b in btn)
            if _dec0["action"] == "do_not_click_alert":
                return _stop_payment(
                    "payment_do_not_click",
                    {"reason": _dec0["reason"], "action": "precheck"},
                    f"充值/人民币/密码页绝不点, 已截图告警找用户: "
                    f"{room} {_dec0['reason']} {_full0[:120]}")
            if _dec0["action"] == "pay":
                pending_pay = _dec0
            elif _dec0["reason"].startswith("round_already"):
                # Already reserved/submitted/unknown this round:
                # never re-pay; drop the paid CTA and verify/guard.
                btn = [b for b in btn
                       if join_button_kind(b) != "fan_paid"]
                alog(room, "参加",
                     "本轮付款账已占用, 不重复付, 只核验守房")
            elif _bound0 or any(join_button_kind(b) == "fan_paid"
                                for b in btn):
                _kind0 = ("payment_over_limit"
                          if (_dec0.get("amount") or 0) > 1
                          else "payment_amount_unknown")
                return _stop_payment(
                    _kind0,
                    {"amount": _dec0.get("amount"),
                     "currency": _dec0.get("currency"),
                     "reason": _dec0["reason"], "action": "precheck"},
                    f"同屏应付金额/按钮判不清({_dec0['reason']}), "
                    f"点击任何任务行前已拦截, 不点不付: {_full0[:120]}")
        else:
            fan_paid_candidates = [b for b in btn if join_button_kind(b) == "fan_paid"]
            for _cta in fan_paid_candidates:
                _cta_decision, _cta_amount = fan_paid_cta_decision(_cta, paid_total, paid_coin)
                if _cta_decision in ("unknown", "stop"):
                    _alert_kind = "payment_amount_unknown" if _cta_decision == "unknown" else "payment_over_limit"
                    return _stop_payment(_alert_kind,
                                         {"diamond": _cta_amount, "action": "fan_team_join"},
                                         f"底部粉丝团付费按钮金额{_cta_amount if _cta_amount is not None else '不明'}，点击任何任务行前已拦截，不点不付：{_cta['text'][:100]}")
        if attempt > 0 and clicked_draw and not btn:
            alog(room, "参加", "首次已点状态不明, 冻结不盲重, 留房守到开奖")
            _post_join_record(room, False, True, clicked_draw)
            res = stay(room, clicked_draw, prize)
            _record_round(room, prize, clicked_draw, None, res, False)
            return False
        _txt0, _ = panel(d)
        if attempt == 0 and not clicked_kinds and secs and _join_confirmed_gate(room, d):
            # 进房面板已全部达成(此前已参加): 不再点任何任务, 直接确认守房截图
            draw_epoch = time.time() + secs
            save_possibly_joined(room, prize, draw_epoch, state="joined", paid_total=paid_total)
            stats["joined"] += 1; stats["join_remaining"].append(secs)
            alog(room, "确认", f"面板已全部达成, 参加成功 {prize}，真实开奖{iso(draw_epoch)}，守房到开奖",
                 countdown_s=secs, prize=prize, draw_at=iso(draw_epoch))
            _post_join_record(room, True, True, draw_epoch)
            res = stay(room, draw_epoch, prize, confirmed=True)
            _record_round(room, prize, draw_epoch, secs, res, True)
            return True
        # 粉丝团任务优先(2026-12-13 22:09用户定), 但每种任务只点一次:
        # 核验后只剩已点过的按钮就不重复点, 状态不明守房(choose_join_btn)
        if _b3 is not None and ledger.get("state") in (
                "submitted_pending_verify", "unknown_result",
                "notification_determined"):
            btn = [b for b in btn if join_button_kind(b) not in
                   ("fan_paid", "fan_shop")]
        if attempt > 0:
            _retry = verify_retry_kinds(btn, clicked_kinds, secs)
            if _retry:
                alog(room, "参加", f"核验明确未达成{sorted(_retry)}, 剩余{secs}秒足够, 补点再核验(不因已点过拒绝)")
                clicked_kinds -= _retry
                # fan_paid/fan_shop补点时fan标记一并清, 否则choose仍按已点fan绕开底部按钮
                if _retry & {"fan_paid", "fan_shop"}:
                    clicked_kinds.discard("fan")
        chosen = choose_join_btn(btn, clicked_kinds, secs)
        if btn and chosen is None:
            alog(room, "参加", f"核验后只剩已点过的{sorted(clicked_kinds)}按钮, 不重复点, 状态不明留房守到开奖")
            if clicked_draw:
                _post_join_record(room, False, True, clicked_draw)
                res = stay(room, clicked_draw, prize)
                _record_round(room, prize, clicked_draw, None, res, False)
            return False
        btn = [chosen] if chosen else []
        if not btn:
            if clicked_draw:
                alog(room, "参加", "已点参加未确认、面板无按钮，状态不明，留房守到开奖不退房")
                _post_join_record(room, False, True, clicked_draw)
                res = stay(room, clicked_draw, prize)
                _record_round(room, prize, clicked_draw, None, res, False)
                return False
            diag_shot(room, "join-no-button")
            _ntxt, _ = panel(d)
            if "会员红包" in _ntxt and "参与条件" not in _ntxt:
                _ROUND.get()["member_card_no_button"] = True
                alog(room, "参加", "会员红包浮卡无任务按钮, 关卡换槽位不退房")
                return False
            alog(room, "参加", "面板无参加按钮，状态不明"); return False
        txt, _ = panel(d)
        chosen_kind = join_button_kind(chosen)
        if _b3 is not None:
            # batch3开: chosen门已由预检一次decide_payment判清;
            # 底部付费CTA必须是待付的同一按钮, 购物大按钮只认标注。
            if chosen_kind == "fan_shop":
                _picked = _b3.decide_shopping_fan_click(btn)
                if _picked is None:
                    alog(room, "参加",
                         "购物粉丝团无标注底部大按钮, 不点任务行, "
                         "记未确认守房")
                    if clicked_draw:
                        _post_join_record(room, False, True, clicked_draw)
                        res = stay(room, clicked_draw, prize)
                        _record_round(room, prize, clicked_draw, None, res, False)
                    return False
                chosen = _picked; btn = [chosen]
            if chosen_kind == "fan_paid" and (
                    not pending_pay
                    or pending_pay.get("button") != chosen.get("text")):
                return _stop_payment(
                    "payment_amount_unknown",
                    {"action": "fan_team_join",
                     "reason": (pending_pay or {}).get("reason")},
                    f"底部粉丝团付费按钮与待付判定不对应, 不点不付: "
                    f"{chosen['text'][:100]}")
            cta_dm = pending_pay["amount"] if pending_pay else None
        else:
            # payment guard: 1钻石/1抖币内直接付, 超过停下找用户(2026-12-21用户定)
            txt, _ = panel(d)
            _coin = coin_fee(" ".join(texts(d)))
            dm = diamond_fee(txt)
            chosen_kind = join_button_kind(chosen)
            cta_decision, cta_dm = fan_paid_cta_decision(chosen, paid_total, paid_coin)
            if chosen_kind == "fan_paid" and cta_decision == "unknown":
                return _stop_payment("payment_amount_unknown", {"action": "fan_team_join"},
                                     f"底部粉丝团付费按钮金额看不清，不点不付，已截图告警找用户：{chosen['text'][:100]}")
            if "任务已完成" not in txt:
                _gate = payment_decision(dm, _coin, paid_diamond=paid_total, paid_coin=paid_coin)
                if _gate == "stop":
                    _over = ((dm is not None and dm > 1) or (_coin is not None and _coin > 1)
                             or paid_total > 0 or paid_coin > 0)
                    _kind = "payment_over_limit" if _over else "payment_amount_unknown"
                    return _stop_payment(_kind, {"diamond": dm, "coin": _coin},
                                         f"支付金额超过本轮一次≤1钻/1抖币门槛或币种不明确，停下不付已截图告警找用户：{txt[:150]}")
            if chosen_kind == "fan_paid":
                # 底部“加入粉丝团（N钻）”本身就是一次付费动作；只允许明确1钻，
                # 并在任何点击前把本轮额度持久化，崩溃/重启也不能再次扣款。
                if cta_decision != "pay":
                    _kind = "payment_over_limit" if cta_decision == "stop" else "payment_amount_unknown"
                    return _stop_payment(_kind, {"diamond": cta_dm, "action": "fan_team_join"},
                                         f"底部粉丝团按钮金额{cta_dm if cta_dm is not None else '不明'}，不满足单轮一次1钻门槛，不点不付：{chosen['text'][:100]}")
        t0 = time.time(); delay = random.uniform(2, 4); _patrol_sleep(delay)
        _sample_draw = clicked_draw or (_ROUND.get().get("claim") or {}).get("claim_draw") or (t0 + secs)
        if not clicked_kinds:
            _hold = first_action_prize_gate(room, prize, _sample_draw)
            if _hold:
                alog(room, "队列取舍", f"首次任务点击前复核拦截: {_hold}", countdown_s=secs, prize=prize)
                if _sample_draw > time.time() + 20:
                    _hit_q = next((q for q in queue if room_key(q.get("room", "")) == room_key(room)
                                   and abs(q.get("draw", 0) - _sample_draw) < 90), None)
                    if _hit_q is None:
                        _hit_q = _queue_entry(room, prize, _sample_draw)
                        queue.append(_hit_q)
                    _hit_q["_yielded_low_value"] = True  # dot142补修
                    queue.sort(key=lambda q: q["draw"]); save_queue()
                _ROUND.get()["deferred_prize"] = True
                return False
        _patrol_remaining()
        clicked_draw = clicked_draw or time.time() + secs
        if _b3 is not None:
            _bind = globals().get("_bag_tap_bind")
            if _bind is not None:
                _bind(room, clicked_draw)
        if not clicked_kinds and not save_possibly_joined(room, prize, clicked_draw):
            alog(room, "参加", "可能已参加状态落盘失败, 不点参加防崩溃丢状态")
            if _ROUND.get().get("protected"):
                stay(room, clicked_draw, prize)
            return False
        if clicked_kinds:
            if not save_possibly_joined(room, prize, clicked_draw):
                stay(room, clicked_draw, prize)
                return False
        if chosen_kind == "fan_paid" and _b3 is not None:
            # batch3: 独立账本原子预留先落盘再点 (账号+稳定轮次,
            # 钻石抖币共用额度), 预留失败不点。
            _reserve = globals().get("_ledger_store_reserve")
            if _reserve is not None:
                ledger, _ok = _reserve(
                    _b3, room, clicked_draw, pending_pay["amount"],
                    pending_pay["currency"])
                if ledger is None:
                    ledger = _payment_ledger(_b3, _pj, room, clicked_draw)
            else:
                ledger, _ok = _b3.ledger_reserve(
                    ledger, pending_pay["amount"],
                    pending_pay["currency"])
            if not _ok:
                return _stop_payment(
                    "payment_over_limit",
                    {"reason": "ledger_reserve_refused",
                     "action": "fan_team_join"},
                    "本轮账本已占用, 不重复付款, 不点底部付费按钮")
            if not save_possibly_joined(
                    room, prize, clicked_draw,
                    paid_total=paid_total + pending_pay["amount"],
                    coin_paid_total=paid_coin, payment_ledger=ledger):
                alog(room, "参加", "粉丝团账本预留落盘失败，不点底部付费按钮；已点参加则继续守房")
                if clicked_draw:
                    stay(room, clicked_draw, prize)
                return False
            paid_total += pending_pay["amount"]
            fan_payment_reserved = pending_pay["amount"]
        else:
            if chosen_kind == "fan_paid":
                if not save_possibly_joined(room, prize, clicked_draw, paid_total=paid_total + cta_dm,
                                            coin_paid_total=paid_coin):
                    alog(room, "参加", "粉丝团1钻额度预落盘失败，不点底部付费按钮；已点参加则继续守房")
                    if clicked_draw:
                        stay(room, clicked_draw, prize)
                    return False
                paid_total += cta_dm
                fan_payment_reserved = cta_dm
        click_secs = secs
        if not clicked_kinds:
            _PATROL_CUTOFF[0] = None  # 首次点击前清巡房截止, 已可能参加不被预算打断
        # Eligibility survives a failed dispatch. A transport timeout is
        # not evidence that a tap reached the bridge or that the UI joined.
        _event = globals().get("batch1_record") if CFG.get("batch1_events_enabled") is True else None
        _rid = "%s@%d" % (room, int(clicked_draw))
        if _event:
            _event("record_eligible", _rid, room, action=chosen_kind)
        _tap_res = tap(btn[0]["x"], btn[0]["y"])
        _sent = isinstance(_tap_res, dict) and (
                _tap_res.get("ok") is True or _tap_res.get("dispatched") is True
        ) and _tap_res.get("dispatched") is not False and _tap_res.get("err") != "gate_busy"
        if _event and _sent:
            _event("record_dispatched", _rid, room, action="join_tap", button=chosen_kind)
            if _ROUND.get().get("join_event") != (room, _rid):
                _event("record_should_verify", _rid, room)
                _ROUND.get()["join_event"] = (room, _rid)
        if _b3 is not None:
            _cta_tap_state[0] = _b3.tap_result_state(_tap_res)
            if _cta_tap_state[0] == "not_sent":
                # Explicitly not dispatched: never report submitted,
                # write the ledger before any next read, do not count
                # the task as clicked.
                if ledger.get("state") == "reserved":
                    _ledger_write("not_sent", explicit=True)
                    _payment_outcome_notify("not_sent")
                else:
                    alog(room, "参加",
                         f"点{btn[0]['text']}明确未发出(gate_busy), "
                         f"不记已点不报已提交")
                if clicked_kinds and clicked_draw:
                    _post_join_record(room, False, True, clicked_draw)
                    res = stay(room, clicked_draw, prize)
                    _record_round(room, prize, clicked_draw, None, res, False)
                return False
            if _cta_tap_state[0] == "unknown" and \
                    ledger.get("state") == "reserved":
                _ledger_write("unknown")
                _payment_outcome_notify("unknown")
                _post_join_record(room, False, True, clicked_draw)
                res = stay(room, clicked_draw, prize)
                _record_round(room, prize, clicked_draw, None, res, False)
                return False
        if _ctx0.get() is not None:
            _ctx0.get()["joined_identity"] = room
            if ledger is not None and ledger.get("state") in (
                    "reserved", "submitted_pending_verify",
                    "unknown_result"):
                _ctx0.get()["paid_identity"] = room
        clicked_kinds.add(chosen_kind)
        if chosen_kind in ("fan_paid", "fan_shop"):
            clicked_kinds.add("fan")
        alog(room, "参加", f"第{attempt+1}次延迟{delay:.1f}秒点{btn[0]['text']}({btn[0]['x']},{btn[0]['y']})参加时剩余约{secs}秒",
             t0, tap={"x": btn[0]["x"], "y": btn[0]["y"]}, countdown_s=secs, prize=prize)
        time.sleep(1.5); d = room_frame_after_comment_tap(room, ocr_safe()) if btn_kind(btn[0]["text"]) == "comment" else room_frame(room, ocr_safe())
        txt2, _ = panel(d)
        # 去发表评论形态(陈伯实测): 点按钮弹出评论框(预设"点点关注"), 还要点发送才算参加
        if _event and _sent:
            # A bridge acknowledgement alone says nothing about participation.
            _feedback = "unknown"
            if "参加失败" in txt2 or "参与失败" in txt2:
                _feedback = "failure"
            elif _comment_success(txt2):
                _feedback = "success"
            _event("record_feedback", _rid, room, feedback=_feedback)
        snd = [l for l in d.get("lines", []) if l["text"].strip() == "发送"]
        if not snd and _comment_success(txt2):
            alog(room, "参加", "首帧已读到成功参与提示, 不补读不报评论未发")
        elif not snd and btn_kind(btn[0]["text"]) == "comment":
            # 2026-12-31 21:25旭旭宝宝: 点去发表评论后首帧没读到发送,
            # 评论没发且无日志。补读一次再判, 仍无发送记下页面文字,
            # 交核验未达成补点, 不盲点固定位。
            time.sleep(1.5); d = room_frame_after_comment_tap(room, ocr_safe()); txt2, _ = panel(d)
            snd = [l for l in d.get("lines", []) if l["text"].strip() == "发送"]
            if not snd:
                alog(room, "参加", f"点评论按钮后补读仍没读到发送, 评论未发, 页面:{txt2[:160]}")
        if snd and btn_kind(btn[0]["text"]) == "comment":
            # 屏上两个发送: 评论框红按钮(y~794)与键盘绿按钮(y~1319)。
            # 2026-12-30陈伯23:04: OCR只读到键盘区发送(y~1318), 红按钮
            # 没读到, min(y)点到键盘退格区评论没发出去真漏1轮。
            # 只认y<1000的评论框发送; 只剩键盘候选且输入框在屏时,
            # 点红按钮固定位(636,794), 绝不点键盘区。
            _red = [l for l in snd if l.get("y", 9999) < 1000]
            if _red:
                _snd = min(_red, key=lambda l: l["y"])
                _sx, _sy = _snd["x"], _snd["y"]
            elif any(k in txt2 for k in ("点点关注", "点点关", "说点什么", "发表评论")):
                _sx, _sy = 636, 794
                alog(room, "参加", "评论发送只读到键盘区候选, 不点键盘, 点红发送固定位(636,794)")
            else:
                _sx = None
                alog(room, "参加", f"评论发送只有键盘区候选{[ (l['x'],l['y']) for l in snd]}且输入框未证实, 不盲点")
            if _sx is not None:
                tap(_sx, _sy); time.sleep(3); d = room_frame_after_comment_tap(room, ocr_safe()); txt2, _ = panel(d)
                alog(room, "参加", f"去发表评论后点发送({_sx},{_sy})")
        if _b3 is not None:
            # batch3开(3-4/3-5): 抖币/钻石/一键支付三处合并一次
            # decide_payment; 账本reserve->落盘->点对应按钮->
            # mark_submitted->回写+notify_text告诉用户房名金额;
            # 已reserve同一笔直接点确认不重复reserve; 无二次
            # 确认按钮则CTA点击即提交。旧confirmed记法删除。
            _fg2 = _foreground_lines(d)
            _full2 = " ".join(l.get("text", "") for l in _fg2)
            _pay_rows = [l for l in _fg2
                         if l["text"].strip() in (
                             "立即支付", "继续支付", "确认付款",
                             "确认并不再提醒", "确认", "支付",
                             "确认点亮", "点亮", "确认支付")]
            _real_rows = [l for l in _pay_rows
                          if l["text"].strip() != "确认支付"]
            _btn_rows = []
            for _l in _pay_rows:
                _row = dict(_l)
                if _l["text"].strip() != "确认支付":
                    _row["is_button"] = True  # 确认支付标题行不标按钮
                _btn_rows.append(_row)
            _bound2 = bool(_b3.extract_bound_amounts(_full2))
            if ledger.get("state") == "reserved":
                if _pay_rows and not _real_rows:
                    return _stop_payment(
                        "payment_amount_unknown",
                        {"action": "fan_team_confirm",
                         "reason": "confirm_dialog_title_only"},
                        f"粉丝团确认弹窗只读到标题无确认按钮, 不点标题"
                        f"不付已截图告警: {txt2[:150]}")
                if _real_rows:
                    _dec2 = _b3.decide_payment(
                        _full2, _btn_rows, ledger=None, room=room,
                        lines=_fg2)
                    if (_dec2["action"] != "pay"
                            or _dec2["amount"] != ledger.get("amount")
                            or _dec2["currency"] != ledger.get("currency")):
                        return _stop_payment(
                            "payment_do_not_click"
                            if _dec2["action"] == "do_not_click_alert"
                            else "payment_amount_unknown",
                            {"amount": _dec2.get("amount"),
                             "currency": _dec2.get("currency"),
                             "reason": _dec2["reason"],
                             "action": "fan_team_confirm"},
                            f"已预留同一笔但确认页判定不对应"
                            f"({_dec2['reason']}), 不点不付: {txt2[:150]}")
                    _target = next(
                        l for l in _pay_rows
                        if l["text"] == _dec2["button"])
                    _ctx0.get()["identity_phase"] = "paying"
                    try:
                        _tres = tap(_target["x"], _target["y"])
                    except Exception:
                        _ledger_write("unknown")
                        _payment_outcome_notify("unknown")
                        raise
                    _tstate = _b3.tap_result_state(_tres)
                    # Outcome to the store + user notice BEFORE the
                    # next screen read; not-sent/unknown never
                    # reported as submitted.
                    _ledger_write(_tstate, explicit=True)
                    _payment_outcome_notify(_tstate)
                    fan_payment_reserved = 0
                    if _tstate != "submitted":
                        _post_join_record(room, False, True,
                                          clicked_draw)
                        res = stay(room, clicked_draw, prize)
                        _record_round(room, prize, clicked_draw, None, res, False)
                        return False
                    time.sleep(3)
                    d = room_frame(room, ocr_safe()); txt2, _ = panel(d)
                else:
                    # 无二次确认按钮: CTA点击即提交 (tap result was
                    # checked at dispatch; submitted only here)
                    _ledger_write("submitted")
                    _payment_outcome_notify("submitted")
                    fan_payment_reserved = 0
            elif _pay_rows or any(k in _full2 for k in (
                    "充值", "购买抖币", "买抖币", "人民币", "微信支付",
                    "支付宝", "银行卡", "输入支付密码", "请输入密码",
                    "支付密码", "指纹支付", "面容支付", "刷脸支付")):
                # 面板仍显示底部CTA应付额但无支付按钮: 不是支付页,
                # 继续核验/下一attempt点CTA, 不在此误停。
                _dec2 = _b3.decide_payment(
                    _full2, _btn_rows, ledger=ledger, room=room,
                    lines=_fg2)
                if _dec2["action"] != "pay":
                    return _stop_payment(
                        "payment_do_not_click"
                        if _dec2["action"] == "do_not_click_alert"
                        else ("payment_over_limit"
                              if (_dec2.get("amount") or 0) > 1
                              else "payment_amount_unknown"),
                        {"amount": _dec2.get("amount"),
                         "currency": _dec2.get("currency"),
                         "reason": _dec2["reason"],
                         "action": "payment_screen"},
                        f"支付页判定不付({_dec2['reason']}), 不点不付"
                        f"已截图告警; 已点参加留房守到开奖: {txt2[:150]}")
                _reserve = globals().get("_ledger_store_reserve")
                if _reserve is not None:
                    ledger, _ok = _reserve(
                        _b3, room, clicked_draw, _dec2["amount"],
                        _dec2["currency"])
                    if ledger is None:
                        ledger = _payment_ledger(_b3, _pj, room,
                                                 clicked_draw)
                else:
                    ledger, _ok = _b3.ledger_reserve(
                        ledger, _dec2["amount"], _dec2["currency"])
                if not _ok:
                    return _stop_payment(
                        "payment_over_limit",
                        {"reason": "ledger_reserve_refused",
                         "action": "payment_screen"},
                        "本轮账本已占用, 不重复付款")
                _new_paid = paid_total + (
                    _dec2["amount"] if _dec2["currency"] == "diamond" else 0)
                _new_coin = paid_coin + (
                    _dec2["amount"] if _dec2["currency"] == "coin" else 0)
                if not save_possibly_joined(
                        room, prize, clicked_draw, paid_total=_new_paid,
                        coin_paid_total=_new_coin, payment_ledger=ledger):
                    alog(room, "参加", "账本预留落盘失败，不点支付；已点参加留房守到开奖")
                    stay(room, clicked_draw, prize)
                    return False
                paid_total, paid_coin = _new_paid, _new_coin
                _target = next(l for l in _pay_rows
                               if l["text"] == _dec2["button"])
                _ctx0.get()["identity_phase"] = "paying"
                try:
                    _tres = tap(_target["x"], _target["y"])
                except Exception:
                    _ledger_write("unknown")
                    _payment_outcome_notify("unknown")
                    raise
                _tstate = _b3.tap_result_state(_tres)
                _ledger_write(_tstate, explicit=True)
                _payment_outcome_notify(_tstate)
                if _tstate != "submitted":
                    _post_join_record(room, False, True, clicked_draw)
                    res = stay(room, clicked_draw, prize)
                    _record_round(room, prize, clicked_draw, None, res, False)
                    return False
                time.sleep(3)
                d = room_frame(room, ocr_safe()); txt2, _ = panel(d)
        else:
            # 粉丝团一键支付弹窗先认: 标题"确认支付"不是抖币按钮, 正文已读清
            # N钻加入粉丝团时走下面钻石确认, 不被抖币分支判金额看不清拦截
            # (2026-12-26 23:44陈伯/12-27 00:11旭旭宝宝两轮因此漏付)。
            _dm_bound, _fan_cbtn = fan_diamond_confirm(panel(d)[1], txt2)
            # 支付页抖币：金额必须明确、币种本轮只付一次；先落盘再点支付。
            _coin = coin_fee(" ".join(texts(d)))
            _pbtn_all = [l for l in d.get("lines", [])
                         if l["text"].strip() in ("立即支付", "确认支付", "继续支付")]
            # 同屏有立即/继续支付真按钮时, "确认支付"只当标题不点。
            _pbtn = [l for l in _pbtn_all if l["text"].strip() != "确认支付"] or _pbtn_all
            if _coin is not None and _dm_bound is not None and "任务已完成" not in txt2:
                return _stop_payment("payment_amount_unknown",
                                     {"coin": _coin, "diamond": _dm_bound},
                                     f"同屏抖币{_coin}与粉丝团{_dm_bound}钻两种金额, 扣款路径不明确, 不点不付：{txt2[:150]}")
            if _coin is not None and "任务已完成" not in txt2:
                _coin_gate = payment_decision(None, _coin, paid_diamond=paid_total, paid_coin=paid_coin)
                if _coin_gate == "stop":
                    _kind = "payment_over_limit" if _coin > 1 or paid_total > 0 or paid_coin > 0 else "payment_amount_unknown"
                    return _stop_payment(_kind, {"coin": _coin},
                                         f"支付页{_coin}抖币超过本轮一次≤1钻/1抖币门槛，停下不付已截图告警；已点参加留房守到开奖")
                if fan_payment_reserved:
                    return _stop_payment("payment_over_limit", {"coin": _coin, "diamond_reserved": fan_payment_reserved},
                                         f"粉丝团1钻已预留，本轮不再触发第二笔抖币支付：{txt2[:150]}")
                if len(_pbtn) == 1:
                    if not save_possibly_joined(room, prize, clicked_draw, paid_total=paid_total,
                                                coin_paid_total=paid_coin + _coin):
                        alog(room, "参加", "抖币额度落盘失败，不点支付；已点参加留房守到开奖")
                        stay(room, clicked_draw, prize)
                        return False
                    paid_coin += _coin
                    tap(_pbtn[0]["x"], _pbtn[0]["y"]); time.sleep(3)
                    d = room_frame(room, ocr_safe()); txt2, _ = panel(d)
                    _alert("payment_made", room=room, coin=_coin, prize=prize, payment_status="submitted")
                    alog(room, "参加", f"支付{_coin}抖币已提交(额度已先落盘), 本轮累计{paid_coin}抖币")
            elif _pbtn and _dm_bound is None and _fan_cbtn is None and "任务已完成" not in txt2:
                # 支付按钮明确存在但币种/金额OCR没有读清：绝不点击。
                # 粉丝团确认弹窗(正文或确认并不再提醒已读到)不走这里, 交钻石确认。
                return _stop_payment("payment_amount_unknown", {"action": "coin_payment"},
                                     f"识别到抖币支付按钮但金额看不清，不点不付已截图告警：{txt2[:150]}")

            # 钻石支付确认：无金额、金额>1、币种重复或按钮不唯一均冻结；
            # 粉丝团底部CTA已预留的同一笔1钻，可继续完成它弹出的唯一确认按钮。
            dm = _dm_bound if _dm_bound is not None else diamond_fee(txt2)
            if (_dm_bound is None) != (_fan_cbtn is None) and "任务已完成" not in txt2:
                # 正文金额与确认按钮只读到一半: 金额/按钮不明确, 不点标题不付。
                return _stop_payment("payment_amount_unknown",
                                     {"diamond": _dm_bound, "action": "fan_team_join"},
                                     f"粉丝团确认弹窗只读到一半(金额{_dm_bound}, 确认按钮{'有' if _fan_cbtn else '无'}), 不点不付已截图告警：{txt2[:150]}")
            cbtn = [_fan_cbtn] if _fan_cbtn else [l for l in panel(d)[1]
                    if join_button_kind(btn[0]) != "comment"
                    and l["text"].strip() in ("确认", "支付", "确认点亮", "点亮",
                                              "确认并不再提醒")]
            if cbtn and "任务已完成" not in txt2:
                if dm is None:
                    return _stop_payment("payment_amount_unknown", {"action": "diamond_payment"},
                                         f"钻石确认按钮存在但金额看不清，不点不付已截图告警：{txt2[:150]}")
                if len(cbtn) != 1:
                    return _stop_payment("payment_amount_unknown", {"diamond": dm, "confirm_buttons": len(cbtn)},
                                         f"钻石金额可读但确认按钮不唯一，不点不付已截图告警：{txt2[:150]}")
                if fan_payment_reserved:
                    if dm != fan_payment_reserved:
                        return _stop_payment("payment_over_limit" if dm > 1 else "payment_amount_unknown",
                                             {"diamond": dm, "diamond_reserved": fan_payment_reserved},
                                             f"底部粉丝团按钮已预留{fan_payment_reserved}钻，但确认页金额为{dm}，不继续点：{txt2[:150]}")
                    # 同一底部CTA弹出的确认，不重复占额度；此前已预落盘1钻。
                    tap(cbtn[0]["x"], cbtn[0]["y"]); time.sleep(3)
                    d = room_frame(room, ocr_safe()); txt2, _ = panel(d)
                    _alert("payment_made", room=room, diamond=dm, prize=prize, payment_status="confirmed")
                    alog(room, "参加", f"粉丝团支付{dm}钻石已确认(额度在CTA点击前已落盘), 房间={room}，本轮累计{paid_total}钻")
                    fan_payment_reserved = 0
                else:
                    _diamond_gate = payment_decision(dm, None, paid_diamond=paid_total, paid_coin=paid_coin)
                    if _diamond_gate != "pay":
                        _kind = "payment_over_limit" if dm > 1 or paid_total > 0 or paid_coin > 0 else "payment_amount_unknown"
                        return _stop_payment(_kind, {"diamond": dm},
                                             f"付费确认{dm}钻石超过本轮一次≤1钻/1抖币门槛，停下不付已截图告警：{txt2[:150]}")
                    # 额度先落盘再点确认，保存失败不付。三人房与普通房同一门槛。
                    if not save_possibly_joined(room, prize, clicked_draw, paid_total=paid_total + dm,
                                                coin_paid_total=paid_coin):
                        alog(room, "参加", "付费额度落盘失败，不点确认不付；已点参加可能已参加，留房守到开奖")
                        stay(room, clicked_draw, prize)
                        return False
                    paid_total += dm
                    tap(cbtn[0]["x"], cbtn[0]["y"]); time.sleep(3)
                    d = room_frame(room, ocr_safe()); txt2, _ = panel(d)
                    _alert("payment_made", room=room, diamond=dm, prize=prize, payment_status="confirmed")
                    alog(room, "参加", f"支付{dm}钻石已确认(额度已先落盘), 房间={room}，本轮累计{paid_total}钻")
            elif fan_payment_reserved:
                # 没有二次确认按钮：底部CTA点击就是提交动作。额度已先落盘，
                # 报告房间和金额，随后仍必须完成原槽位重开核验。
                _alert("payment_made", room=room, diamond=fan_payment_reserved, prize=prize,
                       payment_status="submitted_by_fan_cta")
                alog(room, "参加", f"底部粉丝团支付{fan_payment_reserved}钻石已提交，额度已在点击前落盘；房间={room}")
                fan_payment_reserved = 0
        # 每次点参加后必须再点开福袋核验(2026-12-17用户重申), 面板开着也要关掉重开
        d = reopen_panel_verify(room, d)
        if d is None and clicked_draw and clicked_draw - time.time() > 40 \
                and not _verify_result(room, clicked_draw):
            # 核验重开失败先重试一次再冻结(2026-12-18陈泽21:49三槽位未打开直接冻结, 评论未发)
            alog(room, "确认", "核验重开失败, 剩余充足重试一次再点福袋图标核验")
            time.sleep(3); _d = room_frame_verify(room, ocr_safe())
            if _d is not None and verification_view(_d, room) in ("target_panel", "room_visible"):
                d = reopen_panel_verify(room, _d)
        if d is None:
            alog(room, "确认", "核验重开失败, 状态不明冻结守房不确认成功")
            _post_join_record(room, False, False, clicked_draw)
            res = stay(room, clicked_draw, prize)
            _record_round(room, prize, clicked_draw, None, res, False)
            return False
        room_frame_verify(room, d)
        txt2, _ = panel(d)
        secs2 = find_cd(d)
        secs, cd_bad = anchored_secs(secs2, clicked_draw, time.time())
        if cd_bad:
            alog(room, "确认", f"确认重读倒计时{secs2}秒与参加时开奖时间{iso(clicked_draw)}差超过45秒, 判定误读, 按参加时倒计时剩余{secs}秒守房不提前退房", countdown_s=secs, prize=prize)
        full2 = " ".join(texts(d))  # 旧口径确认看全屏; batch3开只看任务区锚点行以下, full2只作日志
        if not _join_confirmed_gate(room, d) and verify_task_area_empty(d) \
                and secs and secs >= 40:
            # 任务区读空一次不冻结: 短间隔复读换帧2次, 仍空重开面板1次;
            # 复读到明确未达成/待办按钮交下一attempt补点, 仍读空才
            # 状态不明守房不盲重。剩余<40秒不折腾, 直接守房。
            for _vr in range(2):
                alog(room, "确认", f"核验任务区读空, 复读换帧第{_vr+1}次(剩余{secs}秒)")
                time.sleep(1.5)
                _d = room_frame_verify(room, ocr_safe())
                if _d is None:
                    break
                d = _d; txt2, _ = panel(d)
                secs, _ = anchored_secs(find_cd(d), clicked_draw, time.time())
                if _join_confirmed_gate(room, d) or not verify_task_area_empty(d):
                    break
            if not _join_confirmed_gate(room, d) and verify_task_area_empty(d) \
                    and secs and secs >= 40:
                alog(room, "确认", "核验任务区复读仍空, 重开面板再核验一次")
                _d = reopen_panel_verify(room, d)
                if _d is not None:
                    d = _d; txt2, _ = panel(d)
                    secs, _ = anchored_secs(find_cd(d), clicked_draw, time.time())
            full2 = " ".join(texts(d))
        if _join_confirmed_gate(room, d):
            draw_epoch = max(clicked_draw, time.time() + secs)
            save_possibly_joined(room, prize, draw_epoch, state="joined", paid_total=paid_total)
            stats["joined"] += 1; stats["join_remaining"].append(click_secs)  # 参加时剩余非核验时(Codex统计失真)
            alog(room, "确认", f"参加成功 {prize}，参加时剩余约{secs}秒，真实开奖{iso(draw_epoch)}，守房到开奖",
                 countdown_s=secs, prize=prize, draw_at=iso(draw_epoch))
            for q in list(queue):
                if q["draw"] < draw_epoch + 90 and abs(q["draw"] - draw_epoch) > 90:
                    _missed_terminal(q,"yielded","守房撞时间主动让位"); queue.remove(q)
                elif q.get("draw") == (_ROUND.get().get("claim") or {}).get("claim_draw") and canon_room(q.get("room","")) == canon_room(room):
                    queue.remove(q)  # 同房同批次重复队列(OCR变体), 不是错过; 他房同时间不删, 留给撞时间记错过
            save_queue()
            _post_join_record(room, True, True, draw_epoch)
            res = stay(room, draw_epoch, prize, confirmed=True)
            _record_round(room, prize, draw_epoch, click_secs, res, True)
            return True
        if _b3 is not None:
            _area = task_area_lines(d)
            _cdec = _b3.decide_join_confirmation(
                room, " ".join(l.get("text", "") for l in _area),
                task_area_lines=_area)
            alog(room, "确认",
                 f"第{attempt+1}次再点开核验未确认, 任务区判定"
                 f"reason={_cdec['reason']} 任务区:{task_area_text(d)[:300]}")
        else:
            alog(room, "确认", f"第{attempt+1}次再点开核验未确认, 待办{panel_pending_tasks(txt2, texts(d))}(全屏)：{full2[:300]}")
        if secs and secs < 20: break
    # 不再盲输固定评论；缺少同帧未完成证据时只守房。
    if clicked_draw:
        # 已点参加无法排除已参加: 绝不退房让位(四家P0), 守到开奖
        alog(room, "参加", "已点参加多次未确认，状态不明，留房守到开奖不退房")
        _post_join_record(room, False, True, clicked_draw)
        res = stay(room, clicked_draw, prize)
        _record_round(room, prize, clicked_draw, None, res, False)
        return False
    stats["missed"].append(room)
    return False

def prize_read_clear(kind, expected=None, room=None):
    """产品一定要读清(2026-12-31用户定): 参加/记参加/守房前奖品必须
    读清并判定目标。页面分类target算读清; 简化已参与页奖品段缺失时,
    队列里此前读清的目标奖品(非未知待核/非panel_fail_unknown)也算。
    未知/不确定/只读到倒计时一律不算, 只许记未知待核返房重试读清。"""
    if kind == "target":
        return True
    exp = expected or {}
    ep = str(exp.get("prize") or "")
    if ep and ep != "未知待核" and exp.get("page_kind") != "panel_fail_unknown":
        return bool(is_target_prize(ep, room, ep))
    return False

@_round_scope
def join_panel(room, d, secs, prize, prize_clear=False):
    """统一异常出口(2026-12-17收尾): 已点参加/可能已参加(点击前已落盘
    possibly_joined)之后任何通信异常(点参加/发送/付费确认tap抛错、核验关/重开
    tap抛错、读屏/ocr超时502、bridge/adb断、stay内异常)一律接到核验未知/
    状态不明守房: 守到开奖、零回列表、零退房、不补记成功、不重复点参加。
    未点参加(无未过期pj)异常保持原样上抛, 不误守。"""
    if not prize_clear:
        # 断言门: 调用方必须已把奖品读清判定目标才许进参加入口。
        alog(room, "跳过", f"产品未读清判定目标(奖品={prize}), 不参加不记参加不守房, 只重试读清")
        return False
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
        res = stay(room, draw, pj.get("prize", prize), confirmed=pj.get("state") == "joined", record_join=False)
        _record_round(room, pj.get("prize", prize), draw, None, res, pj.get("state") == "joined")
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
    if batch2_module() is not None:
        GUARD["cleanup_done"] = False
    if not save_possibly_joined(room, prize, 0, state="unknown",
                                cleanup_done=False):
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
            return stay(room, time.time() + secs, prize, record_join=False)
        txt = " ".join(texts(d))
        popup = popup_kind(txt) == "开奖结果" or any(
            l["y"] > 350 and l["text"].strip() in ("开奖结果", "中奖结果", "我知道了") for l in d["lines"])
        if popup and any(l["y"] > 350 and re.fullmatch(r"(很遗憾[，, ]*)?(本轮)?未中奖([，,]好运在路上)?[！!]?", l["text"].strip()) for l in d["lines"]):
            try: close_popup(room, d, context="stay_unknown")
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
    _b4 = batch4_module()
    if _b4 is not None:
        _idec = _LAST_IDENTITY_DECISION[0] or {}
        if _idec.get("target_room") not in (None, room):
            _idec = {}
        if _idec.get("action") == "continue_actual":
            # batch4 4.2串房: account by the actual host; the
            # original round is missed/refind and inherits no draw/
            # claim/join/pay.  A queued return round keeps its claim
            # for the original host (retry_queue); a patrol round
            # proceeds under the actual host and claims afresh.
            _actual = _idec.get("accounting_room")
            alog(room, "身份保护",
                 f"串房实际主播{_actual}, 按实际记账, 原轮"
                 f"{_idec.get('original_disposition')}, 不继承"
                 f"开奖/认领/参加/付款")
            if expected is not None:
                return "retry_queue"
            # Patrol switch to a confirmed followed host: brand-new
            # round context; claim/join/pay of the original round
            # are never carried over, original handled separately.
            _ctx = _ROUND.get() or {}
            _orig = room
            _ctx["round_id"] = uuid.uuid4().hex
            _ctx["claim"] = None
            for field in ("stable_round_id","join_event","guard_draw","cleanup_observed"):
                _ctx.pop(field,None)
            _ctx["protected"] = False
            _ctx["joined_identity"] = None
            _ctx["paid_identity"] = None
            _ctx["actual_host"] = _actual
            _ctx["queue_target"] = _actual
            _ctx["identity_phase"] = "patrol"
            stats["missed"].append(_orig)
            alog(_orig, "身份保护",
                 "原轮单独记错过/再找, 新轮次按实际主播重新认领")
            room = _actual
    if not is_followed(room):  # 参加函数入口守名单, 仿冒/未关注不进参加(Codex三轮)
        alog(room, "跳过", "本账号未关注, 只抽已关注, 面板不参加"); return "skip"
    t0 = time.time(); txt, _ = panel(d); secs = find_cd(d)
    if (globals().get("_SAME_ROOM_NEXT") or [False])[0]:
        prior = (globals().get("_AFTER_DRAW_NEXT") or [None])[0] or {}
        if prior.get("panel_frame") is d and prior.get("room")==room and prior.get("read_at") and secs:
            secs = max(0, int(prior["read_at"]+secs-t0))
    seg = ocr_fix(prize_segment(txt))
    _owner_mismatch = _panel_owner_mismatch(room, txt)
    if _owner_mismatch and "等待开奖" not in txt:
        alog(room, "身份保护",
             f"落点与记账不一致: 点{room}卡面板却是【{_owner_mismatch}专属】,"
             "不记跳过/冷却/队列, 按进错房重试")
        return "wrong_room"
    prize = prize_of(seg)
    _clean = clean_prize_name(seg)
    if _clean and ("平板" in _clean or explicit_non_target_product(seg)):
        prize = _clean
    drawt = iso(time.time() + secs) if secs else "未读到"
    alog(room, "读奖品倒计时", f"{txt[:150]}；倒计时约{secs}秒，真实开奖{drawt}，决策={join_decision(secs, CFG['join_at_s'], CFG['return_lead_s'])}", t0,
         countdown_s=secs, prize=prize, draw_at=drawt if secs else None,
         ocr_ms=d.get("ocr_ms"), shot_ms=d.get("shot_ms"))
    _b6m = globals().get("batch6_module")
    if _b6m is not None and _b6m() is not None:
        # batch6 6.2: trigger the moment the prize segment is read
        # clear (panel only, never list titles).  Discount and
        # uncertain pages are not prize readings and never trigger;
        # MacBook/other-phone/tablet trigger the hour stop too,
        # while their drawable rounds queue/return as before.
        _kind0 = classify_panel(txt, seg, room)
        _rk0, _st0 = _rstate(room)
        _st0["_last_secs"] = secs
        if _kind0 in ("target", "nontarget") and secs:
            _st0["last_draw_at"] = time.time() + secs
            _st0["last_prize_type"] = clean_prize_name(seg) or prize
            _st0["last_host"] = room
            _st0["last_prize_seen_at"] = time.time()
        if _kind0 in ("target", "nontarget"):
            _record_gate = globals().get("_record_non_iphone_gate")
            if _record_gate is not None:
                _record_gate(room, seg, clean_prize_name(seg) or prize,
                             draw_epoch=(time.time() + secs) if secs else None)
    # 已参加确认入口: batch3开走任务区确认门(单句/聊天/图标区不算,
    # panel_pending_tasks否决不叠加); 开关关旧单句口径原样。
    if batch3_module() is not None:
        _already = (_join_confirmed_gate(room, d)
                    and not find(d, ["参与抽奖", "一键发表评论", "去发表评论"]))
    else:
        _already = (("任务已完成" in txt or "等待开奖" in txt)
                    and not panel_pending_tasks(txt, texts(d))
                    and not find(d, ["参与抽奖", "一键发表评论", "去发表评论"]))
    observation = {"secs":secs,"at":t0,"prize":prize,
                   "switch":any(word in txt for word in ("新一轮福袋","上轮已结束","上一轮开奖"))}
    evidence = list((expected or {}).get("frames") or [])[-2:] + [observation]
    if expected and secs and abs(t0 + secs - expected["draw"]) > 5 and _already:
        # 另一轮已参加仍须守，但不能把旧认领转绑给它。
        _b5 = batch5_module()
        if _b5 is not None:
            _sdec = _b5.same_round_decision(
                expected["draw"], secs, t0, same_host=True,
                same_prize=_same_prize_for_round(expected, prize),
                expected_prize=expected.get("prize"), page_prize=prize,
                frames=evidence)
            alog(room, "返房",
                 f"已参加轮与队列开奖差{_sdec['diff_s']:.0f}秒 "
                 f"action={_sdec['action']}, 按页面倒计时守房, "
                 f"不继承已付/已参加资格")
        return handle_panel(room, d, _retry=1)
    if _already:
        _kind_already = classify_panel(txt, seg, room)
        if not prize_read_clear(_kind_already, expected, room):
            alog(room, "跳过",
                 f"已参与页但产品未读清(分类={_kind_already} 奖品={prize}), "
                 "不记参加不守房冒充, 返房重试读清, 读不清放弃记错过/未知")
            return "fail"
        if _kind_already != "target" and expected and expected.get("prize"):
            prize = expected["prize"]  # 队列此前读清的目标奖品记账
        if CFG.get("mode") == "live" and secs:
            _draw_already = time.time() + secs
            _post_join_record(room, True, True, _draw_already)
            res = stay(room, _draw_already, prize, confirmed=True)
            _record_round(room, prize, _draw_already, None, res, True)
            return "joined"
        if CFG.get("mode") == "live":
            res = stay_unknown(room, prize)
            _record_round(room, prize, None, None, res, False)
            return "joined"
        return "already"
    _kind = classify_panel(txt, seg, room)
    if _kind == "discount":
        alog(room, "跳过", "页面分类=折扣会员/满减页, 不参加不入队不点送礼/粉丝团, 不冷却")
        return "skip"
    if _kind == "nontarget" and is_diamond_bag(txt):
        alog(room, "跳过", "钻石福袋(总钻石奖品)不在抽奖范围, 不参加不入队不冷却")
        return "skip"
    if expected and secs and (canon_room(expected["room"]) != canon_room(room)
                              or abs(t0 + secs - expected["draw"]) > 5
                              or (batch5_module() is not None and (observation["switch"]
                                  or expected.get("frames") or _same_prize_for_round(expected,prize) is False))):
        _b5 = batch5_module()
        if _b5 is not None:
            # batch5 5.4差8秒: same host/prize, continuous countdown,
            # no explicit switch -> join by the page countdown (the
            # >5s one-cut deletion); never inherit paid/joined/claim,
            # re-claim for the page draw.  Explicit switch / other
            # host / other prize -> treat as a new round, re-evaluate
            # (original queue entry retained via retry_queue).
            _sdec = _b5.same_round_decision(
                expected["draw"], secs, t0,
                same_host=canon_room(expected["room"]) == canon_room(room),
                same_prize=_same_prize_for_round(expected, prize),
                expected_prize=expected.get("prize"), page_prize=prize,
                frames=evidence)
            alog(room, "返房",
                 f"面板与原队列开奖差{_sdec['diff_s']:.0f}秒 "
                 f"action={_sdec['action']} reason={_sdec.get('reason')}")
            if _sdec["action"] == "treat_as_new_round_reevaluate":
                # 2026-12-30陈伯01:18: 队列记平板01:18:21, 面板是苹果
                # 18Pro差1秒判换轮退房重进, 连退两次漏轮。用户早定
                # 同主播同奖品差几十秒同一轮以页面为准; 就算奖品读
                # 的不一样, 同主播且页面明摆目标奖品, 也原地按页面
                # 倒计时重新判定参加/入队, 不退房。不继承认领/资格,
                # 下方清claim/expected后走正常参加流程。异主播仍退。
                if canon_room(expected["room"]) != canon_room(room) or _kind != "target":
                    return "retry_queue"  # 明确换轮保留原队列条目
                alog(room, "返房",
                     f"同主播页面目标奖品{prize}剩余{secs}秒, 不退房, "
                     "原地按页面倒计时参加")
            if _sdec["action"] != "join_by_page_countdown":
                # 模糊不继承资格: 清认领/expected按新轮重新判定参加
                _ctx0 = _ROUND.get() or {}
                _ctx0["claim"] = None
                for key in ("stable_round_id","joined_identity","paid_identity","join_event"):
                    _ctx0.pop(key,None)
                expected = None
            _ctx = _ROUND.get() or {}
            if (_ctx.get("claim") or {}).get("claim_draw") != t0 + secs:
                _ctx["claim"] = None  # no claim inheritance
            expected = None
        else:
            alog(room, "返房", "面板与原队列开奖不符，不转用认领或点名资格")
            return "retry_queue"
    is_target = (_kind == "target")
    if afternoon_value_active() and not is_target:
        # 产品读清门: 分类不确定时价值字样可能来自背景/聊天, 不放行。
        _eligible, _val = ((None, None) if _kind == "uncertain"
                           else afternoon_value_eligible(txt, seg, prize))
        _min = float(CFG.get("afternoon_value_min") or 2000)
        if _eligible is None:
            _uw = record_uncertain_cooldown(room, secs)
            alog(room, "跳过", f"下午奖品价值读不到判不确定, 冷却{_uw//60}分钟到开奖后再巡, 不判未超过",
                 countdown_s=secs, prize=prize)
            return "uncertain"  # dot141: 独立暂缓继承uncertain_until
        if not _eligible:
            alog(room, "跳过", f"下午非原范围只抽超过{_min:.0f}元: 奖品{prize}价值{_val}未超过, 不参加",
                 countdown_s=secs, prize=prize)
            return "skip"
        is_target = True
        alog(room, "查房发现", f"下午超过{_min:.0f}元产品也抽: 奖品{prize}价值{_val}元放行",
             countdown_s=secs, prize=prize)
    if not is_target:
        _hv, _hv_val, _hv_n = high_value_eligible(txt, seg, prize, kind=_kind)
        if _hv:
            is_target = True
            alog(room, "查房发现",
                 f"新口径放行: 本小时iPhone房{_hv_n}间<5, 奖品{prize}明确价值{_hv_val}元>4000不限类型参加; 撞时间iPhone优先",
                 countdown_s=secs, prize=prize)
    if is_target:
        record_target_prize(room, prize)
    if not is_target:  # 产品读清门: all_prizes也不得放行未知/非目标参加或入队守房
        if False:  # 整房放行已删(Codex四轮): 会员红包只在is_target_prize认标记, 陈伯洗衣液等非目标照常跳过
            pass
        elif _kind == "uncertain":
            if expected or _is_trio_room(room):
                alog(room, "跳过", "页面分类=不确定(队列返房/三人房), 不参加不冷却保留重试"); return "fail"
            _uw = record_uncertain_cooldown(room, secs)
            alog(room, "跳过", f"页面分类=不确定(奖品未明确), 本轮只读一次, 冷却{_uw//60}分钟到开奖后再巡, 不整时段跳过"); return "uncertain"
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
                _b5 = batch5_module()
                _until = (_b5.next_clock_hour(time.time())
                          if _b5 is not None else time.time() + 3600)
                alog(room, "跳过", f"奖品明确变成{_product}(不抽的产品), 只取消当前时钟小时到{iso(_until)}, 双台共享, 整点后再看; 面板原文{prize}")
            else:
                alog(room, "跳过", f"非目标奖品{prize}，统一冷却{wait_s//60}分钟(连续{streak}批, 统一15/30/45)")
            return "skip"
    _b5 = batch5_module()
    if _b5 is not None and _b5.is_tablet_prize(prize):
        # batch5 5.2: tablet only when iPhone-bag rooms < 5 (dual
        # device deduped count from queue + peer shadow); >=5 skip
        # with reason, no whole-period cooldown.
        _seen_rooms = []
        _b6m = globals().get("batch6_module")
        if _b6m is not None and _b6m() is not None:
            # batch6 checklist seen rooms supply the iPhone-room
            # count too (dual-device dedup inside count_iphone_rooms)
            _seen_rooms = [{"room": _e.room, "prize": _e.prize,
                            "host": getattr(_e, "host", "") or _e.room,
                            "draw": getattr(_e, "draw", 0),
                            "prize_seen_at": getattr(_e, "prize_seen_at", 0)
                            or getattr(_e, "updated_at", 0)}
                           for _e in _patrol_checklist().entries
                           if _e.state == "seen" and _e.prize]
        # 以证明身份+有效期计当前iPhone房, 双台去重; 标题/无开奖/
        # 已过期不计(潮爸+日期标题不算两间)
        _iphone_rooms = _b5.count_iphone_rooms(
            list(queue) + list(COORD_SHADOW) + _seen_rooms,
            now=time.time())
        _tdec = _b5.tablet_decision(prize, _iphone_rooms)
        if not _tdec["allow"]:
            alog(room, "跳过",
                 f"平板奖品{prize}: 当前iPhone福袋房{_iphone_rooms}间"
                 f">=5, 跳过记原因({_tdec['reason']}), 不冷却整时段")
            return "skip"
    _watch_kw = {}
    _watch_lead_s = 0.0
    if _b5 is not None:
        # 观看任务(2026-12-30用户定, 例张白鸽看播3分钟): 不是进去
        # 就能参加。面板读到"观看直播N分钟"就记进队列, 返房提前量
        # 按N分钟+90秒操作余量算(effective_return_lead), 提前进房
        # 留房累计观看, 参加前核观看达成才点参加; 剩余不够看满的
        # 不点参加记跳过。只认观看任务自身进度, 评论等其他任务
        # "已达成"不填观看秒数; 进度读不到按已看0留房看满全程。
        _wtask = _b5.parse_watch_task(txt, texts(d))
        _required = _wtask["required_min"]
        if _required is not None and secs:
            _panel_watched = _wtask["watched_s"]
            _stay = (time.time() - _ENTERED_AT[room]
                     if _ENTERED_AT.get(room) else 0.0)
            _watched = max(float(_panel_watched or 0), _stay)
            _watch_kw = {"watch_required_min": _required,
                         "watch_watched_s": round(_watched, 1)}
            diag_shot(room, "watch-before")
            _watch_lead_s = _b5.watch_return_lead_s(
                _required, CFG.get("return_lead_s", 180))
            # 同轮已有队列条目/用户提醒票也补上观看要求, 返房时刻
            # 随之提前; 不补的话按普通提前量返房必然看不够。
            for _q in queue:
                if (room_key(_q.get("room", "")) == room_key(room)
                        and abs(float(_q.get("draw", 0) or 0)
                                - (time.time() + secs)) < 90):
                    _q.update(_watch_kw)
            if expected is not None:
                expected.update(_watch_kw)
            save_queue()
            _panel_achieved = (_panel_watched is not None
                               and _panel_watched >= _required * 60)
            _wdec = _b5.watch_join_decision(_required, _watched, secs)
            if _wdec["action"] == "skip":
                alog(room, "跳过",
                     f"观看任务要求看{_required}分钟, 已看"
                     f"{_watched:.0f}秒, 剩余{secs}秒不够看满+参加"
                     f"操作, 不点参加")
                return "skip"
            if not _panel_achieved and secs <= _watch_lead_s:
                # 已到观看返房窗口: 留在本房累计, 不离开不点参加,
                # 看满后重读面板核"已达成"再走参加。已留满但面板
                # 进度仍读不到时只多等10秒复读一次, 不无限等。
                _need = _wdec["need_watch_s"]
                if _need <= 0 and _retry >= 1:
                    alog(room, "观看任务",
                         f"已留房{_stay:.0f}秒满{_required}分钟, "
                         f"面板进度仍读不到, 按已看满参加")
                elif _retry < 3:
                    _wait = min(_need + 5 if _need > 0 else 10,
                                max(0.0, secs - 35))
                    alog(room, "观看任务",
                         f"要求看{_required}分钟, 已看{_watched:.0f}秒"
                         f"未达成, 留房累计{_wait:.0f}秒后再核, "
                         f"不提前点参加")
                    write_status(room, "观看累计",
                                 f"看{_required}分钟任务累计中")
                    diag_shot(room, "watch-during", force=True)
                    _patrol_sleep(_wait)
                    _d2 = ocr_safe()
                    if _d2 is not None and "超级福袋" in panel(_d2)[0]:
                        return handle_panel(room, _d2,
                                            _retry=_retry + 1,
                                            expected=expected)
                    if _d2 is not None and not is_live_list(_d2):
                        room_frame(room, _d2)
                        _hit = icon_hits(_d2)
                        if _hit:
                            _d3 = open_panel(room, _hit)
                            if _d3 is not None:
                                return handle_panel(
                                    room, _d3, _retry=_retry + 1,
                                    expected=expected)
                    alog(room, "观看任务", "累计后重读面板失败, 本轮不参加")
                    return "fail"
                elif _need > 0:
                    alog(room, "跳过",
                         f"观看任务重试用完仍未达成(还差{_need:.0f}秒), "
                         f"不点参加")
                    return "skip"
            elif not _panel_achieved:
                alog(room, "观看任务",
                     f"要求看{_required}分钟, 记队列开奖前"
                     f"{_watch_lead_s:.0f}秒提前返房留房累计, "
                     f"达成才参加")
    elif re.search(r"观看直播\s*\d+\s*分钟", txt) and "已达成" not in txt:
        alog(room, "跳过", "有观看时长要求"); return "skip"
    if secs is None:
        # 倒计时读不到不整轮放弃(2026-12-31 21:36旭旭宝宝真漏):
        # 队列轮奖品目标明确就用队列真实开奖时刻算剩余参加守房;
        # 巡房发现轮无队列时刻先短间隔复读面板2次, 仍读不到记
        # 60秒短复查, 不编开奖时间、不上长冷却拖过本轮。
        _fb_secs, _fb_src = queue_countdown_fallback(
            secs, expected, time.time())
        # 观看任务未达成不走兜底直参加(看播规则优先): 先复读拿
        # 页面倒计时走正常观看判定, 复读不到短复查。
        _watch_unmet = False
        if _b5 is not None:
            _wt = _b5.parse_watch_task(txt, texts(d))
            if _wt["required_min"] is not None and not (
                    _wt["watched_s"] is not None
                    and _wt["watched_s"] >= _wt["required_min"] * 60):
                _watch_unmet = True
        if _fb_src == "queue" and _fb_secs is not None \
                and not _watch_unmet:
            secs = _fb_secs
            drawt = iso(float(expected["draw"]))
            alog(room, "返房",
                 f"面板倒计时未读到, 奖品{prize}目标明确, 用队列"
                 f"真实开奖{drawt}算剩余{secs}秒参加守房, 不编时间",
                 countdown_s=secs, prize=prize, draw_at=drawt)
            if secs > CFG["return_lead_s"]:
                # 还没到返房窗口: 本轮已在队列, 不重复入队, 到点
                # 返房再判; 奖品名读法不同也不另记一条同开奖队列。
                alog(room, "查房发现",
                     f"{prize} 队列开奖{drawt}剩余{secs}秒>"
                     f"{CFG['return_lead_s']}, 已在队列不重复记",
                     countdown_s=secs, prize=prize, draw_at=drawt)
                return "queued"
        elif _retry < 2:
            alog(room, "查房发现",
                 f"奖品{prize}目标明确但倒计时未读到, 短间隔复读"
                 f"面板第{_retry + 1}次, 不直接放弃",
                 prize=prize)
            _patrol_sleep(2.5)
            _d2 = ocr_safe()
            if _d2 is not None and any(
                    k in panel(_d2)[0] for k in
                    ("超级福袋", "福袋奖品", "参与条件", "参与抽奖",
                     "人已参加", "人已参与")):
                return handle_panel(room, _d2, _retry=_retry + 1,
                                    expected=expected)
            _wait = record_countdown_unknown_recheck(room)
            alog(room, "跳过",
                 f"倒计时复读仍未读到且无队列开奖时刻, 记{_wait}秒"
                 f"短复查, 不编开奖时间")
            return "fail"
        else:
            _wait = record_countdown_unknown_recheck(room)
            alog(room, "跳过",
                 f"倒计时复读{_retry}次仍未读到且无队列开奖时刻, "
                 f"记{_wait}秒短复查, 不编开奖时间")
            return "fail"
    if secs < 15 and _retry == 0:
        # 2026-12-30用户批准: 剩余15秒以上面板已打开就试参加(琦儿剩22秒曾放弃); <15秒才等开奖后读下一轮
        alog(room, "跳过", f"剩余{secs}秒太紧不点参加，等开奖后读下一轮")
        _patrol_sleep(secs + 6); d2 = ocr_safe()
        room_frame(room, d2)
        if d2 is not None and "超级福袋" in panel(d2)[0]:
            return handle_panel(room, d2, _retry=1)
        return "fail"
    stats["discovered"] += 1
    _same_room_next = bool((globals().get("_SAME_ROOM_NEXT") or [False])[0]
                           and secs is not None
                           and secs <= 180)
    if secs > max(CFG["return_lead_s"], _watch_lead_s) and not _same_room_next:
        if any(room_key(q.get("room","")) == room_key(room) and q.get("prize") == prize and abs(q["draw"] - (time.time() + secs)) < 90 for q in queue):
            alog(room, "查房发现", f"{prize} 与队列同房同奖品同批次，去重")
            return "queued"
        queue.append(_queue_entry(room, prize, time.time() + secs, page_kind=_kind, observation=observation, **_watch_kw))
        queue.sort(key=lambda q: q["draw"]); save_queue()
        alog(room, "查房发现", f"{prize} 真实开奖{drawt}（剩余{secs}秒>{CFG['return_lead_s']}）记队列离开",
             countdown_s=secs, prize=prize, draw_at=drawt)
        return "queued"
    if CFG.get("mode") != "live":
        alog(room, "查房发现", f"[只读]{prize} 剩余{secs}秒真实开奖{drawt}，只读模式不参加",
             countdown_s=secs, prize=prize, draw_at=drawt)
        if not any(room_key(q.get("room","")) == room_key(room) and q.get("prize") == prize and abs(q["draw"] - (time.time() + secs)) < 90 for q in queue):
            queue.append(_queue_entry(room, prize, time.time() + secs, page_kind=_kind, observation=observation, **_watch_kw))
            queue.sort(key=lambda q: q["draw"]); save_queue()
        return "readonly"
    _low_block = xiaomi_low_gate_block(room, prize, secs)
    if _low_block:
        _draw = time.time() + secs
        _hit_q = next((q for q in queue if room_key(q.get("room","")) == room_key(room) and abs(q["draw"] - _draw) < 90), None)
        if _hit_q is None:
            _hit_q = _queue_entry(room, prize, _draw, page_kind=_kind, observation=observation)
            queue.append(_hit_q)
        _hit_q["_yielded_low_value"] = True  # dot142补修: 过期记yielded不记missed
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
                        queue.append(_queue_entry(room, prize, _draw, observation=observation, **_watch_kw))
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
        if not _ok and (_unified.claim_reason_action(_cd.get('reason'))!="participate" if _unified else any(k in str(_cd.get('reason')) for k in ("lock","timeout"))):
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
    if secs > CFG["join_at_s"] and not _same_room_next and not _watch_kw:
        # 未参加不房内干等(Codex P1 165秒空等): 记队列离开巡未覆盖, 临近返房
        # 同房下一轮<=180专用路径不走此入队分支(小米121/180留房)
        _draw = time.time() + secs
        if not any(room_key(q.get("room","")) == room_key(room) and abs(q["draw"] - _draw) < 90 for q in queue):
            queue.append(_queue_entry(room, prize, _draw, observation=observation, **_watch_kw))
            queue.sort(key=lambda q: q["draw"]); save_queue()
        alog(room, "查房发现", f"剩余{secs}秒>{CFG['join_at_s']}记队列离开巡房, 不房内干等")
        return "queued"
    _joined = join_panel(room, d, secs, prize, prize_clear=bool(is_target))
    if _joined:
        return "joined"
    if _ROUND.get().pop("member_card_no_button", None) and _retry == 0:
        # 旭旭会员浮卡: 关卡后按当前帧图标换槽重开真福袋面板, 只重试一次,
        # 点福袋总预算6次仍由open_panel计数管, 不新写点按路径。
        if _is_guarding():
            return "fail"
        key(4); _patrol_sleep(2)
        _d2 = ocr_safe()
        if _d2 is None or is_live_list(_d2):
            return "fail"
        room_frame(room, _d2)
        _hit2 = icon_hits(_d2)
        if not _hit2:
            _patrol_sleep(2); _d2 = ocr_safe()
            if _d2 is None or is_live_list(_d2):
                return "fail"
            room_frame(room, _d2); _hit2 = icon_hits(_d2)
        if not _hit2:
            return "fail"
        _d3 = open_panel(room, _hit2)
        if _d3 is None:
            return "fail"
        return handle_panel(room, _d3, _retry=1, expected=expected)
    return "low_gate_deferred" if _ROUND.get().get("deferred_prize") else "fail"

def icon_wait_for(room):
    # 2026-12-21用户定: 所有直播间等图标统一30秒, 取消30/32/42分档, 延长0。
    _b6m = globals().get("batch6_module")
    _b6 = _b6m() if _b6m is not None else None
    if _b6 is not None:
        return _b6.icon_wait_s()  # 30s, extension 0, every room
    return int(CFG.get("icon_wait_s", 30))

# 读清清零名单(2026-12-25华为12:14误触发教训): 记队列(queued)、
# 参加但核验没确认(fail)、已参加(already)、只读记队列(readonly)、
# 图标已见但福袋页打不开(panelfail)、列表能读清但房名对不上
# (ui_unresolved_list)都证明页面读得清, 必须清零。旧名单漏了
# queued/fail, 中间两次读清没清零, 加上房名对不上算读不到两次,
# 凑满3次误关抖音重开。skip_claimed/patrol_deadline/gap_pause
# 没进房没读屏, 中性不清零也不计数。
# dot142补修: uncertain=面板已读清只是奖品不确定(刘南希冷却样本),
# 同属读清清零, 不计连续读不到。
_READ_OK_RESULTS = {"nobag", "host_ended", "joined", "joined_unknown", "skip", "retry_queue",
                    "low_gate_deferred", "room_blocked", "queued", "fail",
                    "already", "readonly", "panelfail", "ui_unresolved_list",
                    "uncertain"}

def note_room_read_result(room, result, expected=None):
    """2026-12-24用户改定: 不等20分钟, 连续3次所有直播间读不到
    (ui_unresolved)就关闭抖音进程再开, 不清缓存不注销。任一读清/
    参加清零; 守房中绝不强停; 队列近轮先返房不拖过, 本次不清零。
    2026-12-27用户定: 进错房/标题卡(wrong_room)页面读得清, 不计
    连续读不到, 并打断原连续计数。"""
    if result == "wrong_room":
        ui_unresolved_streak[0] = 0
        _entry_fail_streak[0] = 0
        alog(room, "探活", "进错房/标题卡页面读得清, 不计连续读不到")
        return False
    _b2 = batch2_module()
    if _b2 is not None:
        # batch2开: 明确列表永不关不计数(E6, 旧列表3次强停/60秒/
        # 近轮延后/600秒限频全删); 真读不清3个独立失败才关(E7,
        # 剩30秒返房轮照关, 守房中不关); 计数用dec回写。
        if result == "ui_unresolved_list":
            _dec = _b2_decide(_b2, room=room, entry_point="list_entry_fail_3",
                              category="still_on_list",
                              unreadable_streak_before=ui_unresolved_streak[0])
            ui_unresolved_streak[0] = _dec["unreadable_streak"]
            _entry_fail_streak[0] = 0
            alog(room, "探活", "明确还在列表, 不关抖音不计数, 去下一间")
            return False
        if result in _READ_OK_RESULTS:
            ui_unresolved_streak[0] = 0
            _entry_fail_streak[0] = 0
            _last_business_progress[0] = time.time()
            _mark = globals().get("_probe_mark_progress")
            if _mark is not None:
                _mark()  # batch4 4.4: read-clear = business progress
            _last_unread = globals().get("_LAST_UNREADABLE_FRAME")
            if _last_unread is not None:
                _last_unread[0] = None
            return False
        if result != "ui_unresolved":
            return False
        # batch4 refinement of the batch2 leftover: an independent
        # failure is a different frame (request_id) than the one
        # already counted; a reread of the same frame, and a 502 at
        # the entry deadline (count_unreadable=0), do not count.
        _b4m = globals().get("batch4_module")
        _b4_on = _b4m is not None and _b4m() is not None
        _sup = globals().get("_SUPPRESS_UNREADABLE_COUNT")
        if _b4_on and _sup is not None and _sup[0]:
            _sup[0] = False
            alog(room, "读不到计数",
                 "本次为识图失败(502/超时)记未知, 不增真读不清计数")
            return False
        _frame = (globals().get("_LAST_OCR_FRAME") or [None])[0] or {}
        _frame_key = (room, _frame.get("request_id"))
        _last_unread = globals().get("_LAST_UNREADABLE_FRAME")
        _independent = True
        if _b4_on and _frame.get("request_id") and _last_unread is not None:
            _independent = _last_unread[0] != _frame_key
            if _independent:
                _last_unread[0] = _frame_key
        _defer_draw = (expected or {}).get("draw") or _queue_retry_draw()
        try:
            _defer = bool(_defer_draw) and float(_defer_draw) - time.time() > 18
        except (TypeError, ValueError):
            _defer = False
        if _defer:
            # 队列轮进房重试期间不强停打断本轮: 计数保留(封顶3),
            # 强停延后到本轮重试结束(剩余<=18秒)后按原规则判定;
            # 普通巡房expected=None且无队列重试时不走这里。
            if _independent:
                ui_unresolved_streak[0] = min(
                    3, ui_unresolved_streak[0] + 1)
            _LAST_FORCE_DECISION[0] = {
                "action": "record_only_no_close", "close_douyin": False,
                "category": "unreadable",
                "unreadable_streak": ui_unresolved_streak[0],
                "reason": "queue_entry_retry_defer_force_stop"}
            alog(room, "读不到计数",
                 f"真读不清计数{ui_unresolved_streak[0]}/3次 "
                 "队列轮进房重试中, 强停延后不打断本轮")
            return False
        _dec = _b2_decide(
            _b2, room=room, entry_point="unreadable_3",
            category="unreadable",
            unreadable_streak_before=ui_unresolved_streak[0],
            independent_failure=_independent,
            expected_draw=(expected or {}).get("draw"),
            queue_draws=tuple(q.get("draw", 0) for q in queue),
            is_return_round=expected is not None)
        ui_unresolved_streak[0] = _dec["unreadable_streak"]
        alog(room, "读不到计数",
             f"真读不清计数{ui_unresolved_streak[0]}/3次 "
             f"action={_dec['action']} reason={_dec['reason']}")
        if not _dec["close_douyin"]:
            return False
        alog(room, "通道断恢复",
             "真读不清满3个独立失败, 关闭抖音进程再开(不清缓存不注销)")
        _alert("UI_UNRESOLVED_3_RESTART", room=room)
        recover_app(room, decision=_dec)
        navigate_to_list()
        return True
    _b4m = globals().get("batch4_module")
    if (result == "ui_unresolved_list"
            and _b4m is not None and _b4m() is not None
            and (_LAST_ENTRY_DECISION[0] or {}).get("reason")
            == "blur_then_list_next"
            and (_LAST_ENTRY_DECISION[0] or {}).get("room") == room):
        alog(room, "探活", "首次模糊后明确回列表, 直接换下一间, 不计失败")
        return False
    if result == "ui_unresolved_list":
        # 点4次12秒仍在列表没进房: 列表读得清但进不去, 可能是无响应
        # 弹窗挡点按。连续3间进不去就探活: 先认弹窗关, 没有就强停重开。
        # 不再清零装没事(2026-12-26连错12次空转54分钟)。
        ui_unresolved_streak[0] = 0  # 列表读得清, 不算读不到(12-25口径保留)
        _entry_fail_streak[0] += 1
        alog(room, "探活", f"连续进房失败{_entry_fail_streak[0]}/3次(点4次仍在列表)")
        if _entry_fail_streak[0] < 3 or guarding_future():
            return False
        _now = time.time()
        if expected is not None and expected.get("draw", 0) - _now < 60:
            return False
        if expected is None and any(q.get("draw", 0) - _now < CFG.get("return_lead_s", 180) + 60
                                    for q in queue):
            alog(room, "探活", "连续进房失败但队列有近轮先返房, 探活重开延后")
            return False
        if _now - _last_probe_restart[0] < 600:
            alog(room, "探活", "10分钟内已探活重开过, 不连环强停")
            _entry_fail_streak[0] = 0
            return False
        _entry_fail_streak[0] = 0
        _last_probe_restart[0] = _now
        _last_business_progress[0] = _now
        d = ocr_safe()
        if d is not None and popup_kind(" ".join(texts(d))) == "应用无响应":
            alog(room, "探活", "认出抖音无响应弹窗, 点关闭应用重开")
            _alert("UNRESPONSIVE_POPUP_RESTART", room=room)
            close_popup(room, d, allow_back=True, context="probe_no_progress")
        else:
            alog(room, "探活", "连续3间进不去且没认出弹窗, 关闭抖音进程再开(不清缓存不注销)")
            _alert("ENTRY_FAIL_3_RESTART", room=room)
            recover_app(room)
        navigate_to_list()
        return True
    if result in _READ_OK_RESULTS:
        ui_unresolved_streak[0] = 0
        _entry_fail_streak[0] = 0
        _last_business_progress[0] = time.time()
        return False
    if result != "ui_unresolved":
        return False
    ui_unresolved_streak[0] += 1
    alog(room, "读不到计数", f"连续读不到{ui_unresolved_streak[0]}/3次")
    if ui_unresolved_streak[0] < 3:
        return False
    if guarding_future():
        alog(room, "通道断恢复", "连续3次读不到但正在守房, 不强停抖音")
        return False
    _now = time.time()
    if expected is not None and expected.get("draw", 0) - _now > 18:
        alog(room, "通道断恢复", "连续3次读不到但队列轮进房重试中, 强停延后不打断本轮")
        return False
    if expected is not None and expected.get("draw", 0) - _now < 60:
        alog(room, "通道断恢复", "连续3次读不到但本轮剩余不足60秒, 不强停拖过开奖")
        return False
    if expected is None and any(q.get("draw", 0) - _now < CFG.get("return_lead_s", 180) + 60
                                for q in queue):
        alog(room, "通道断恢复", "连续3次读不到但队列有近轮先返房, 强停延后")
        return False
    ui_unresolved_streak[0] = 0
    alog(room, "通道断恢复", "连续3次读不到, 关闭抖音进程再开(不清缓存不注销)")
    _alert("UI_UNRESOLVED_3_RESTART", room=room)
    recover_app(room)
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
    _b1_outcome = {"joined": "entered", "already": "entered",
                   "queued": "entered", "wrong_room": "identity_mismatch",
                   "ui_unresolved": "entry_failed",
                   "ui_unresolved_list": "entry_failed_list",
                   "room_blocked": "identity_unknown",
                   "panelfail": "panel_failed", "fail": "join_failed",
                   "skip": "skipped"}.get(result)
    if _b1_outcome and _B1_CTX.get("round_id"):
        batch1_record("record_entry", _B1_CTX["round_id"], room,
                      _b1_outcome, action="check_room")
    note_room_read_result(room, result, expected=expected)
    note_identity_result(room, result, expected=expected)
    if expected is None:
        _mark = globals().get("_patrol_mark_result")
        if _mark is not None:
            _mark(room, result)
    if (batch2_module() is not None and _LAST_REOPEN[0] is not None
            and _LAST_REOPEN_LOGGED[0] is not _LAST_REOPEN[0]):
        _LAST_REOPEN_LOGGED[0] = _LAST_REOPEN[0]
        alog(room, "强停重开结果",
             f"result={result} reopen={_LAST_REOPEN[0]}")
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


def _entry_frame_state(room, d, *, foreground_checked=False):
    """进房点按后这一帧算什么: entered=已进目标房(或已在房内待身份复读,
    停点交wait_icon身份保护), list=仍在直播列表可再点, wrong=抽屉/主页/
    锁屏/登录/别人直播间(停点不乱点), unknown=没读清/加载中(停点复读)。"""
    if not d or not d.get("lines"):
        return "unknown"
    _b2m = globals().get("batch2_module")
    if not foreground_checked and _b2m is not None and _b2m() is not None:
        _fgk = globals().get("_foreground_popup_kind")
        if _fgk is not None and _fgk(d, room) in ("应用无响应", "优惠券"):
            return "unknown"
    if is_live_list(d):
        return "list"
    if is_drawer(d) or is_lock_screen(d) or is_login_page(d):
        return "wrong"
    # 标题卡页面(2026-12-29郭小胖/潮爸老刘): 已在直播间(底部评论框
    # '说点什么'在屏)却被名牌区标题文字误判wrong_room。从关注直播中
    # 点入默认正确, 房内证据优先; 只有名牌明确同款/旗舰/店仿冒才wrong。
    if any(("说点" in l.get("text", "") or "福袋里有" in l.get("text", "")) and l.get("y", 0) > 200
           for l in d.get("lines", [])):
        _np = _host_nameplate(d) or ""
        if re.search(r"同款|旗舰|店$", _np) and room not in _np:
            return "wrong"
        return "entered"
    if page_stable(d):
        return "wrong" if host_state(room, d) == "other" else "entered"
    # dot140: 名片已认同房+直播界面标志(评论框/关注等)即已进房,
    # 帧行数少被判blur_dual_limit退房是误判; 图标没读到交wait_icon,
    # 只有真错页(list/drawer/他人名片, 上面已判)才退房。
    _tx0 = " ".join(texts(d))
    if host_state(room, d) == "same" and any(k in _tx0 for k in
            ("说点", "评论", "已关注", "关注", "粉丝", "直播中")):
        return "entered"
    tx = " ".join(texts(d))
    if any(k in tx for k in ("编辑主页", "编辑资料", "我的关注", "通知消息", "超级福袋助手")):
        return "wrong"
    _b4m = globals().get("batch4_module")
    _b4 = _b4m() if _b4m else None
    if _b4 is not None:
        # batch4 4.1 + CALIBERS 1.4: blur/loading states, judged only
        # after list/wrong/entered above (fixed precedence); blur =
        # status bar present + zero readable content lines (empty
        # frame is unknown, never blur); loading text alone is not
        # blur and a loading frame is never entered.
        if _b4.is_blur_loading_frame(d):
            return "blur"
        if any(k in tx for k in ("加载中", "正在加载", "网络异常", "点击重试")):
            return "loading"
    return "unknown"

def _try_enter_room_legacy(room, ax, ay):
    """用户2026-12-21 17:41定: 列表点直播间没进去不傻等12秒。
    0/3/6/9秒共点4次(卡片中心与房名落点交替, 每次用新一帧列表
    重新定位房名防列表重排点错房), 12秒仍在列表就走; 哪次进去了
    立刻停点; 进错页面/没读清不继续乱点。返回 (state, d):
    state=entered/list/wrong/unknown。"""
    t0 = time.time(); d = None; state = "unknown"
    cx = 180 if ax < 360 else 540; cy = max(300, ay - 150)
    name_hit = None
    for i, offset in enumerate((0, 3, 6, 9)):
        wait = t0 + offset - time.time()
        if wait > 0:
            _patrol_sleep(wait)
        if i == 0 or name_hit is None:
            x, y = cx, cy
        elif i % 2 == 1:
            x, y = name_hit["x"], name_hit["y"]  # 房名落点
        else:
            x, y = cx, max(300, name_hit["y"] - 150)  # 新位置的卡片中心
        tap(x, y)
        alog(room, "进房", f"点直播间第{i+1}/4次({x},{y}) t+{time.time()-t0:.1f}秒",
             t0, tap={"x": x, "y": y})
        # 等到下一个3秒格(第4次等到12秒)再读帧判定
        nxt = t0 + (offset + 3) - time.time()
        if nxt > 0:
            _patrol_sleep(nxt)
        d = ocr_safe()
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
        # unknown: 不盲点, 下一格先复读; 复读仍unknown则本格不点
        while state == "unknown" and i < 3:
            d = ocr_safe()
            state = _entry_frame_state(room, d)
            if state != "unknown":
                break
            # 已过下一格时刻仍读不清: 放弃后续点按, 交上层回列表
            if time.time() >= t0 + offset + 3:
                alog(room, "进房", "点按后页面连续没读清, 不盲点, 离开回列表", t0)
                return "unknown", d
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
        alog(room, "进房", f"点4次12秒仍在直播列表未进房, 离开去看别的", t0)
    return state, d


def _try_enter_room_b4(mod, room, ax, ay):
    """batch4 4.1: whole entry driven by entry.EntrySession.
    Taps at 0/3/6/9s, at most 4, emit-check right before each tap
    (nothing at/after 12s, missed slots never caught up); unknown/
    loading reread to 25s total; blur dual limit
    min(first_blur+10, t0+25) exits counting unreadable once;
    a result arriving after the reread deadline is stale and does
    not drive the old action.  Returns (state, d) as before, with
    count_unreadable in _LAST_ENTRY_COUNT for the caller."""
    t0 = time.time()
    session = mod.EntrySession(t0)
    _probe_mark_first_jump()
    cx = 180 if ax < 360 else 540
    cy = max(300, ay - 150)
    name_hit = None
    d = None
    state = "unknown"
    need_tap = True
    last_read_failed = False
    saw_valid_unreadable = False
    # One logical-read scope for the whole entry attempt: a failed
    # read (502/timeout x2 incl. first) is never rebuilt by the
    # outer loop; only a valid new frame starts a fresh budget.
    read_scope = _logical_read_scope(
        "entry:%s:%d" % (room, int(t0)),
        deadline=session.reread_deadline())
    _LAST_ENTRY_DEADLINE[0] = session.reread_deadline()

    def _finish(result_state, count):
        _LAST_ENTRY_COUNT[0] = count
        if result_state == "entered":
            _ENTERED_AT[room] = time.time()
        return result_state, d

    while True:
        if need_tap:
            dec = session.tap_decision(time.time())
            if dec["action"] == "wait":
                _patrol_sleep(dec["wait_s"])
                continue
            if dec["action"] == "missed_no_catchup":
                session.consume_slot(tapped=False)
                alog(room, "进房",
                     f"{dec['offset']}秒格已错过不补点, t+{dec['elapsed']:.1f}秒",
                     t0)
                continue
            if dec["action"] in ("stop_12s", "no_slots_left"):
                # 12s stop / slots exhausted: one final frame decides
                # list-next vs reread-to-25 vs entered, no more taps.
                need_tap = False
            else:  # tap
                i = session.taps_done
                if i == 0 or name_hit is None:
                    x, y = cx, cy
                elif i % 2 == 1:
                    x, y = name_hit["x"], name_hit["y"]
                else:
                    x, y = cx, max(300, name_hit["y"] - 150)
                if not session.can_emit_tap(time.time()):
                    continue  # emit-check: missed/stop handled above
                _tok = _DISPATCH_DEADLINE.set(t0 + 12) \
                    if "_DISPATCH_DEADLINE" in globals() else None
                try:
                    _tres = tap(x, y)
                finally:
                    if _tok is not None:
                        _DISPATCH_DEADLINE.reset(_tok)
                if isinstance(_tres, dict) and \
                        _tres.get("dispatched") is False:
                    session.consume_slot(tapped=False)
                    alog(room, "进房",
                         f"点按未发出({_tres.get('err')}), "
                         f"不计已点 t+{time.time() - t0:.1f}秒", t0)
                    need_tap = time.time() - t0 < 12
                    continue
                session.consume_slot(tapped=True)
                alog(room, "进房",
                     f"点直播间第{session.taps_done}/4次({x},{y}) "
                     f"t+{time.time() - t0:.1f}秒", t0,
                     tap={"x": x, "y": y})
                # read at the next 3s grid point (4th tap: at 12s),
                # never past the reread deadline
                nxt = min(t0 + dec["offset"] + 3,
                          session.reread_deadline()) - time.time()
                if nxt > 0:
                    _patrol_sleep(nxt)
                need_tap = False
                continue
        # --- read one frame under the shared budget + deadline
        read_scope.deadline = session.reread_deadline()
        with read_scope:
            d = ocr_safe()
        last_read_failed = d is None
        fg = globals().get("_foreground_popup_kind")
        if d and fg and time.time() < session.reread_deadline():
            kind = fg(d, room)
            if kind in ("应用无响应", "优惠券"):
                with read_scope:
                    d = close_popup(room, d, context="entry")
                if kind == "应用无响应" or not d or fg(d,room) in ("应用无响应","优惠券"):
                    return _finish("unknown", 0)
        now = time.time()
        state = _entry_frame_state(room, d)
        if d is not None and state in ("unknown", "blur", "loading"):
            saw_valid_unreadable = True
        _LAST_ENTRY_DEADLINE[0] = session.reread_deadline()
        card_present = True
        if state == "list" and d:
            hits = [l for l in d.get("lines", [])
                    if room_key(l["text"]) == room_key(room)
                    and l["y"] >= geo("room_min_y")]
            name_hit = hits[0] if hits else None
            card_present = name_hit is not None
        fdec = session.frame_decision(state, now,
                                      card_present=card_present)
        _LAST_ENTRY_DEADLINE[0] = session.reread_deadline()
        _LAST_ENTRY_DECISION[0] = dict(fdec, room=room)
        action = fdec["action"]
        if action == "continue_entered":
            alog(room, "进房",
                 f"已进房停点等图标 t+{now - t0:.1f}秒", t0)
            return _finish("entered", 0)
        if action == "exit_wrong":
            alog(room, "进房", "点按后不在列表也不在目标房, 停点不乱点", t0)
            return _finish("wrong", 0)
        if action == "exit_list_next":
            alog(room, "进房",
                 f"明确还在列表去下一间({fdec.get('reason')}), "
                 f"不计真读不清 t+{now - t0:.1f}秒", t0)
            return _finish("list", 0)
        if action == "exit_unreadable":
            count = fdec.get("count_unreadable", 1)
            if last_read_failed and not saw_valid_unreadable:
                # 502/timeout at the deadline: unknown, count delta 0
                count = 0
                alog(room, "进房",
                     "补读截止时识图失败(502/超时), 记未知不盲点, "
                     "不增真读不清计数", t0)
            else:
                alog(room, "进房",
                     f"补读到上限({fdec.get('reason')})记一次真读不清"
                     f"去下一间 t+{now - t0:.1f}秒", t0)
            return _finish("unknown", count)
        if action == "stale_no_action":
            # late result past the deadline must not drive the old
            # action; the dual limit already expired: count once.
            count = 0 if session.unreadable_recorded or (last_read_failed and not saw_valid_unreadable) else 1
            session.unreadable_recorded = True
            alog(room, "进房",
                 "迟到识图结果已过补读截止, 不驱动旧动作, "
                 "按上限记一次真读不清去下一间", t0)
            return _finish("unknown", count)
        if action == "reread":
            budget = session.remaining_budget(time.time())
            if budget <= 0:
                continue  # next frame decision exits at the deadline
            _patrol_sleep(min(1.2, budget))
            need_tap = False
            continue
        # list frame before 12s: tap/wait/missed/stop from tap rhythm
        if action in ("tap", "wait", "missed_no_catchup"):
            need_tap = True
            continue
        # stop_12s / no_slots_left on a list frame
        alog(room, "进房", "点4次12秒仍在直播列表未进房, 离开去看别的", t0)
        return _finish("list", 0)


def try_enter_room(room, ax, ay):
    """进房点按入口: batch4开走 EntrySession 整体驱动 (4.1),
    关走旧 0/3/6/9 手工循环原样。返回 (state, d)。"""
    _b4m = globals().get("batch4_module")
    _b4 = _b4m() if _b4m else None
    if _b4 is None:
        return _try_enter_room_legacy(room, ax, ay)
    token = _ENTRY_DEADLINE.set(time.time()+25) if "_ENTRY_DEADLINE" in globals() else None
    try:
        return _try_enter_room_b4(_b4, room, ax, ay)
    finally:
        if token is not None:
            _ENTRY_DEADLINE.reset(token)


def _check_room(room, ax, ay, claimed=False, expected=None):
    # batch1 record-only: one layer1 entry attempt + step context
    batch1_set_context(room=room, expected="entered_live_room",
                       round_id="entry:%s:%d" % (room, int(time.time())))
    batch1_record("record_entry", _B1_CTX["round_id"], room, "attempt")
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
        _b6m = globals().get("batch6_module")
        _within = 120 if (_b6m is not None and _b6m() is not None) else 300
        _ok, _cd = COORD.try_scan_claim(COORD_ID, room_key, room, _within, bypass_peer_guard=is_double_room(room) or any(q.get("shared_from") == "user" and room_key(q.get("room","")) == room_key(room) for q in queue))
        alog(room, "协同", f"claim_attempt scan result={_ok} reason={_cd.get('reason')} owner={_cd.get('owner')} peer_age={_cd.get('peer_age')} within_used={_cd.get('within_used')}")
        if not _ok and (_unified.claim_reason_action(_cd.get('reason'))!="participate" if _unified else any(k in str(_cd.get('reason')) for k in ("lock","timeout"))):
            return "skip_claimed"
        _b6m = globals().get("batch6_module")
        if _b6m is not None and _b6m() is not None and \
                hasattr(COORD, "mark_patrol_claimed"):
            # claim time published separately from seen-clear time
            try:
                COORD.mark_patrol_claimed(COORD_ID, room_key, room,
                                          now=time.time())
            except Exception:
                pass
    COORD_RECENT[room] = time.time(); coord_publish("查房认领", force=True)
    globals()["LAST_PANEL_SLOT"] = None; COUPON_SLOTS.clear()
    write_status(room, "进房查福袋", "见记录")
    # 进房点法(用户2026-12-21 17:41定): 0/3/6/9秒共点4次, 12秒仍在
    # 列表就走, 进去了立刻停点。主落点卡片中心(ax=65/405为列标记,
    # 中心180/540, 房名y-150为卡片中部), 与房名落点交替。
    t0 = time.time()
    _mark_jump = globals().get("_probe_mark_first_jump")
    if _mark_jump is not None:
        _mark_jump()  # batch4 4.4: probe anchor = first jump
    _estate, d = try_enter_room(room, ax, ay)
    _b4m = globals().get("batch4_module")
    if _estate == "entered" and _b4m is not None and _b4m() is not None:
        _idec = _LAST_IDENTITY_DECISION[0] or {}
        if _idec.get("action") == "continue_actual" and \
                _idec.get("target_room") == room:
            _actual = _idec.get("accounting_room")
            if expected is not None:
                _actx=_unified.actual_context(_actual,expected.get("prize"),expected.get("draw")) if _unified else None
                if _actx and _unified.actual_eligible(_actx):
                    alog(room,"身份保护",f"返房实际主播{_actual}符合守房,新建actual上下文继续,原目标保留队列")
                    room=_actual; expected=_actx
                else:
                    alog(room, "身份保护", f"返房实际主播{_actual}不符合守房,退房按原轮重试")
                    exit_room(room); return "retry_queue"
            _ctx = _ROUND.get() or {}
            _ctx["round_id"] = uuid.uuid4().hex
            _ctx["claim"] = None
            for field in ("stable_round_id","join_event","guard_draw","cleanup_observed"):
                _ctx.pop(field,None)
            _ctx["protected"] = False
            _ctx["joined_identity"] = None
            _ctx["paid_identity"] = None
            _ctx["actual_host"] = _actual
            _ctx["identity_phase"] = "patrol"
            stats["missed"].append(room)
            alog(room, "身份保护",
                 f"巡房串到已确认关注的{_actual}, 新建轮次, "
                 f"原轮单独记错过/再找")
            room = _actual
    if _estate == "entered":
        _entered_at = globals().get("_ENTERED_AT")
        if _entered_at is not None:
            _entered_at[room] = time.time()
        _iw, _iw_urgent = icon_wait_for(room), False
        if expected is not None:
            _iw, _iw_urgent = _queue_icon_wait(
                float(expected.get("draw") or 0) - time.time(), _iw)
        hit, d, wm = wait_icon(room, _iw, selected_return=expected is not None,
                               urgent_wait=_iw_urgent)
        # 队列轮临近开奖读屏盲区: 不退房放弃, 留房短间隔重试等图标
        # (2026-12-31 20:13黄子韬漏轮)。普通巡房expected=None口径不变。
        while (not hit and expected is not None
               and wm.get("reason") in ("read_gap_unknown", "read_timeout_unknown")):
            _rem = float(expected.get("draw") or 0) - time.time()
            _uw = _read_gap_urgent_wait(_rem)
            if _uw is None:
                if _rem <= 18:
                    diag_shot(room, "read-gap-urgent", force=True)
                    alog(room, "跳过",
                         f"队列轮读屏盲区留房重试到开奖前{max(0,int(_rem))}秒仍没看清图标, "
                         "不盲点, 截图留证记错过/状态不明")
                break
            alog(room, "等图标",
                 f"队列轮读屏盲区但开奖只剩{int(_rem)}秒, 不退房放弃, "
                 f"留房再等{int(_uw)}秒重试读屏/图标")
            hit, d, wm = wait_icon(room, _uw, selected_return=True,
                                   urgent_wait=True)
    elif _estate == "list":
        hit, wm = None, {"reason": "list_page", "complete": False, "ui_unresolved": True}
    else:
        diag_shot(room, "entry-wrong-page")
        alog(room, "进房", f"进房点按后页面状态={_estate}, 不计无图标, 回列表", t0)
        navigate_to_list()
        # wrong=已读清但进错房/标题卡/抽屉等, 不是页面读不到;
        # unknown=真没读清, 仍计连续读不到。batch4: EntrySession
        # count_unreadable=0 (502 at deadline) must not count once
        # more in note_room_read_result.
        if _estate != "wrong":
            _cnt = globals().get("_LAST_ENTRY_COUNT")
            _sup = globals().get("_SUPPRESS_UNREADABLE_COUNT")
            if _cnt is not None and _sup is not None and _cnt[0] == 0:
                _sup[0] = True
        return "wrong_room" if _estate == "wrong" else "ui_unresolved"
    if not hit and wm.get("reason") == "host_ended":
        alog(room, "跳过", "主播已结束直播(host_ended),不记无图标冷却不算程序漏轮")
        exit_room(room); return "host_ended"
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
    if not hit and d is None and not wm.get("complete"):
        # 等图标全程读屏失败(502/超时)没有帧,不是身份不明
        # (2026-12-30 01:18新版首巡同型room_blocked漏点)。
        # 完整观察无图标(wm.complete)不走这里: 末帧超时/空帧丢帧也不能
        # 把无图标误记ui_unresolved, 落到下面记nobag冷却不清真读不清计数
        # (2026-12-30 09:25完整观察无图标满3次误强停抖音)。
        return "ui_unresolved"
    if not hit and d is not None and not same_host(room, d):
        return "room_blocked"
    if not hit:
        # 2026-12-30我是晴天串进琦儿房: 等图标才读清实际主播,
        # 无图标不能记原房冷却(记了15分钟), 记错房再找原房。
        _idec2 = (_LAST_IDENTITY_DECISION[0] or {}) if "_LAST_IDENTITY_DECISION" in globals() else {}
        if _idec2.get("action") == "continue_actual" and _idec2.get("target_room") == room:
            alog(room, "身份保护", f"等图标实际串到{_idec2.get('accounting_room')}, 原房不记无图标冷却, 记错房再找")
            exit_room(room); return "wrong_room"
    if not hit and wm.get("reason") == "scheduled" and expected is None:
        wait_s, streak = record_no_icon(room, complete=True, reason="scheduled")
        alog(room, "跳过", f"预约直播无图标完整观察(连续{streak}次), {wait_s//60}分钟后再查不反复进房")
        exit_room(room); return "nobag"
    if not hit and wm.get("reason") in ("read_gap_unknown", "read_timeout_unknown"):
        if expected is not None:
            alog(room, "返房", "队列轮读屏盲区没看清, 不记冷却, 退房短间隔重试到开奖前")
            exit_room(room); return wm.get("reason")
        wait_s, _ = record_no_icon(room, complete=False, reason=wm.get("reason"))
        alog(room, "跳过", f"读屏盲区没看清, 不记无图标冷却不计强停, {wait_s}秒后复查")
        exit_room(room); return wm.get("reason")
    if not hit and wm.get("reason") == "patrol_deadline":
        exit_room(room); return "patrol_deadline"  # 不计无图标不冷却, 立刻返队列轮
    if not hit and expected is not None:
        # 队列轮返房无图标不冷却不放弃: 退房重进短间隔重试到开奖
        # 前18秒(return_to按_queue_entry_retry判定),冷却只适用巡房。
        _rem = float(expected.get("draw") or 0) - time.time()
        alog(room, "返房",
             f"队列轮等图标未见福袋图标(complete={wm.get('complete')}), "
             f"剩余{int(_rem)}秒, 不记无图标冷却, 退房重进重试")
        diag_shot(room, "queue-nobag")
        exit_room(room); return "nobag"
    if not hit:
        _b5m = globals().get("batch5_module")
        _b5 = _b5m() if _b5m else None
        if _b5 is not None:
            # batch5 5.5: complete 30s no-icon first exits/reenters
            # once (shared quota with return-retry, no cooldown, no
            # double seen-count); second time records cooldown.
            # Incomplete observation never counts.
            _key, _tracker = _no_icon_reentry(room, expected)
            _dec = _tracker.observe_no_icon(
                complete_30s=bool(wm.get("complete", True)))
            _save_no_icon_reentry(_key, _tracker)
            if False and _dec["action"] == "exit_reenter_once":  # unified:删立即重进,5分钟复看
                alog(room, "无图标",
                     "完整观察30秒无图标, 退房重找卡重进一次(与返房"
                     "重试共用额度), 不记冷却不提前清额度不复用旧坐标")
                exit_room(room)
                _find = globals().get("find_in_list")
                _fresh = _find(room, record=expected) if _find else None
                if not _fresh:
                    alog(room, "无图标",
                         "重找卡未找到, 不复用旧坐标, 额度已用保留")
                    return "ui_unresolved_list"
                return _check_room(room, _fresh[0], _fresh[1],
                                   claimed=True, expected=expected)
            if _dec["action"] == "record_cooldown":
                pass  # 第二次完整无图标记冷却后才清episode(下方)
        wait_s, streak = record_no_icon(room, complete=wm.get("complete", True), reason=wm.get("reason"))
        if not wm.get("complete", True):
            alog(room, "跳过", f"等图标原因={wm.get('reason','unknown')}, 不计无图标次数, 2分钟后复查")
            exit_room(room); return "ui_unresolved"
        kind = "琦儿每小时最多查1次" if wait_s >= 3600 else "无图标冷却"
        alog(room, "跳过", f"完整观察无福袋图标(连续{streak}次), {kind}, {wait_s//60}分钟后再查")
        if _b5 is not None:
            _clear_no_icon_episode(room, expected)  # 冷却已记才清额度
        exit_room(room); return "nobag"
    record_icon_found(room)
    _clear = globals().get("_clear_no_icon_episode")
    if _clear is not None:
        _clear(room, expected)
    d = open_panel(room, hit)
    if d is None and _LAST_PANEL_NO_FUDAI[0]:
        # 只有红包图标/右槽福袋图标未出现=当前无福袋轮, 不是面板
        # 打不开: 不记未知队列、不计panelfail streak/报警。巡房
        # 冷却120秒再访; 队列返房交return_to按nobag重试到开奖前
        # (奖品未读清不参加, 面板读清目标才参加)。
        _pf_wait = record_panelfail_cooldown(room)
        alog(room, "点图标",
             f"只有红包图标无福袋轮, 不记未知队列不报警, 巡查冷却{_pf_wait}秒")
        exit_room(room); return "nobag"
    if d is None:
        # 面板打不开但图标倒计时已读到(2026-12-31 20:42憨憨金14:05):
        # 记队列提醒返房再判奖品, 奖品标未知待核不编; 已有同房近开奖
        # 队列不重复记。返房面板读清后按页面奖品判定参加/跳过。
        _pf_secs = []
        for _h in (hit if isinstance(hit, list) else [hit]):
            # 三人房左槽是会员红包倒计时,不得记福袋队列(2026-12-31
            # 21:59旭旭宝宝队列未知待核疑把会员红包倒计时误记福袋
            # 轮,返房循环panelfail);只认x>=100槽位倒计时入队列。
            if is_redpacket(room) and (_h or {}).get("x", 0) < 100:
                continue
            # 已证实红包/满减槽的倒计时不是福袋轮(22:11旭旭141
            # 团粉红包倒计时误记22:15未知队列, 返房右槽始终不出现)
            if any(abs((_h or {}).get("x", 0) - _b) < 40
                   for _b in _LAST_PANEL_BAD_SLOTS):
                continue
            if not _icon_time_hit(_h or {}):
                continue
            _m = re.fullmatch(r"(\d{1,2})[:：](\d{2})", str((_h or {}).get("text", "")).strip())
            if _m:
                _pf_secs.append(int(_m.group(1)) * 60 + int(_m.group(2)))
        if _pf_secs and max(_pf_secs) > 60:
            _pf_draw = time.time() + max(_pf_secs)
            if not any(canon_room(q.get("room", "")) == canon_room(room)
                       and abs(float(q.get("draw") or 0) - _pf_draw) < 120
                       for q in queue):
                queue.append(_queue_entry(room, "未知待核", _pf_draw,
                                          page_kind="panel_fail_unknown"))
                queue.sort(key=lambda x: x["draw"]); save_queue()
                alog(room, "点图标",
                     f"面板打不开但图标倒计时{max(_pf_secs)}秒已读到, "
                     f"记队列{iso(_pf_draw)}开奖奖品未知待核, 返房再判不编奖品")
        diag_shot(room, "panel-fail")
        _pf_wait = record_panelfail_cooldown(room)
        alog(room, "点图标", f"面板打不开,同房巡查冷却{_pf_wait}秒不立刻重进,队列返房不受影响")
        panelfail_streak[0] += 1
        alog(room, "点图标", f"福袋页面连续打开失败{panelfail_streak[0]}次")
        _pf = globals().get("_record_panel_fail_b4")
        _pf_dec = _pf(room) if _pf is not None else None
        if panelfail_streak[0] >= 2 and _pf_dec is not None \
                and batch2_module() is None:
            # batch4 4.4 alone: panel fail x2 check+alert only,
            # never close Douyin (old force-stop segment not run).
            diag_shot(room, "panel-fail-2")
            _alert("PANEL_FAIL_2", room=room,
                   action=_pf_dec["action"], close_app=False)
            alog(room, "点图标",
                 "福袋页面连续打开失败, 只检查报警不关抖音, 退房巡房")
            exit_room(room); return "panelfail"
        if panelfail_streak[0] >= 2 and batch2_module() is not None:
            # batch2开(E8): 开袋失败永不强停, 只检查报警退房;
            # 计数不清零, 成功打开才清(下方panelfail_streak=0)。
            _dec = _b2_decide(batch2_module(), room=room, d=d,
                              entry_point="panel_fail_2",
                              panel_fail_streak=panelfail_streak[0])
            _alert("PANEL_FAIL_2", room=room, action=_dec["action"],
                   reason=_dec["reason"])
            alog(room, "点图标", "福袋页面连续打开失败, 强停判定只检查报警不关抖音, 退房巡房")
            exit_room(room); return "panelfail"
        if panelfail_streak[0] >= 2:
            # 房内点按连续失效强停一次; 10分钟内不重复强停(2026-12-21:
            # 强停重开落推荐页回不了列表, 连环强停比开不了袋损失更大)
            panelfail_streak[0] = 0
            if time.time() - _panel_last_force[0] >= 600:
                _panel_last_force[0] = time.time()
                recover_app(room); navigate_to_list(); return "panelfail"
            alog(room, "点图标", "福袋页面连续打开失败且10分钟内已强停过, 不再强停, 退房巡房")
        exit_room(room); return "panelfail"
    panelfail_streak[0] = 0
    r = handle_panel(room, d, expected=expected)
    if r == "room_blocked": return r
    coord_publish("守房变化" if r == "joined" else "查房结束", force=True)
    if r == "joined":
        _b5m = globals().get("batch5_module")
        _b5 = _b5m() if _b5m else None
        if _b5 is not None:
            # batch5 5.4: after-draw next round decided by
            # next_round_decision -- read within draw+10s (stay has
            # just consumed it; its final frame is the read), no
            # 240s queue restriction, no fresh 30s icon wait
            # (icon_wait_s("after_draw_next")=0), no extrapolation:
            # <=180s eligible stays to join, >180s queues and
            # leaves, unread/ineligible leaves at the deadline.
            # 下一轮已在原开奖..+10窗口内读清(stay内), 这里只按
            # 已存决策执行, 不重造开奖时刻不窗口外重读。
            _info = (globals().get("_AFTER_DRAW_NEXT") or [None])[0] or {}
            _dec = _info.get("decision") or {}
            if _info.get("room") != room or not _dec:
                alog(room, "查房发现",
                     "开奖后窗口内未读清下一轮, 按时离开不推算")
            elif _dec["action"] == "stay_join":
                # <=180同房专用路径: 小米121/180留房参加, 不被
                # return_lead/join_at入队分支打回队列
                globals().setdefault("_SAME_ROOM_NEXT", [False])[0] = True
                try:
                    _r2 = handle_panel(room, _info["panel_frame"])
                finally:
                    globals()["_SAME_ROOM_NEXT"][0] = False
                if _r2 == "room_blocked":
                    return _r2
                alog(room, "查房发现", f"同房下一轮专用路径结果{_r2}")
            elif _dec["action"] == "leave_queue_return" \
                    and _dec.get("record_queue"):
                # >180存队列普通返房(华为180/小米120提前量)
                _draw2 = _info["read_at"] + _info["secs"]
                if not any(room_key(q.get("room", "")) == room_key(room)
                           and abs(q["draw"] - _draw2) < 90
                           for q in queue):
                    queue.append(_queue_entry(room, _info["prize"], _draw2, observation=dict(at=_info["read_at"],secs=_info["secs"],prize=_info["prize"])))
                    queue.sort(key=lambda q: q["draw"]); save_queue()
                alog(room, "查房发现",
                     f"下一轮{_info['prize']}剩余{_info['secs']}秒>180"
                     "存队列普通返房, 停巡已记")
            else:
                if not _info.get("eligible"):
                    _product = explicit_non_target_product(
                        _info.get("seg") or "")
                    if _product:
                        record_non_target(room, _info.get("prize"),
                                          product=_product)
                alog(room, "查房发现",
                     f"开奖后下一轮未清/不参加 action={_dec.get('action')}"
                     " 按时离开")
            globals().setdefault("_AFTER_DRAW_NEXT", [None])[0] = None
            exit_room(room); return "joined"
        # 开奖后退房前读下一轮真实倒计时记队列(2026-12-17孙铱下一轮没记录教训):
        # 不推算, 读到才记; 队列有240秒内轮次则不耽误返房。最多连读2轮。
        for _next in range(2):
            if any(q["draw"] - time.time() < 240 for q in queue):
                break
            visited_at.pop(room_key(room), None)
            _patrol_sleep(3)
            hit2, _d2, _wm2 = wait_icon(room, icon_wait_for(room))
            if not hit2:
                if not same_host(room, _d2): return "room_blocked"
                alog(room, "查房发现", f"开奖后等{icon_wait_for(room)}秒未见下一轮图标, 不推算, 退房巡房")
                break
            d2 = open_panel(room, hit2)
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

def find_in_list(room, deadline=None, record=None):
    previous = _PATROL_CUTOFF[0]
    if deadline is not None:
        _PATROL_CUTOFF[0] = deadline if previous is None else min(previous, deadline)
    try:
        return _find_in_list_inner(room, deadline, record=record)
    except PatrolYield:
        return None
    except Exception as e:
        alog(room, "返房找卡", f"识图/通道异常按未找到处理不崩: {e}")
        return None
    finally:
        _PATROL_CUTOFF[0] = previous


def _card_partial_hit(name, room):
    """找卡部分命中(用户定读到一部分也算): 关注名与卡名共享连续片段
    >=2字且>=关注名一半; 单字不算; 小小101读小小不算(防误认);
    仿冒同款/旗舰/店不算。例: 彩虹夫好润 对 彩虹夫妇 共享彩虹夫3字命中。"""
    n = room_key(name); r = room_key(room)
    if not n or not r or len(r) < 2:
        return False
    if any(k in str(name) for k in ("同款", "旗舰")) or str(name).endswith("店"):
        return False
    if r == "小小101" and n == "小小":
        return False
    need = max(2, (len(r) + 1) // 2)
    for ln in range(len(r), need - 1, -1):
        for i in range(len(r) - ln + 1):
            if (i == 0 or i + ln == len(r)) and r[i:i+ln] in n:
                return True
    return False

def _find_in_list_inner(room, deadline=None, record=None):
    # 关注主播在列表顶部「直播中」区(2026-12-16小米实测), 下面是推荐服装店:
    # 先回顶部, 只在顶部2屏找, 没找到回顶部下拉刷新再找一遍, 不往下翻进推荐区。
    def past(): return deadline is not None and time.time() > deadline
    def match(rooms):
        _b4 = batch4_module()
        for name, ax, ay in rooms:
            if _b4 is not None:
                # batch4 4.2: card finding by exact host name or the
                # stored list-title alias (both complete-equal, no
                # simplification/substring; room_key fallback deleted
                # in this branch).  Identity still recognises the
                # host name on the nameplate after entry.
                _rec = record or {"room": room,
                                  "list_alias": _LAST_LIST_TITLE.get(room)}
                if _b4.return_card_matches(name, _rec) and \
                        (is_followed(name) or
                         _b4.exact_name_match(name, _rec.get("list_alias"))):
                    _LAST_LIST_TITLE[room] = name
                    return ax, ay
                if is_followed(room) and _card_partial_hit(name, room):
                    _LAST_LIST_TITLE[room] = name
                    return ax, ay
                continue
            # 列表实际候选严格匹配(Codex三轮): 国岳同款店在国岳前行也不点仿冒行
            if COORD is not None and hasattr(COORD, "same_room_strict"):
                if COORD.same_room_strict(name, room) and is_followed(name): return ax, ay
            elif room_key(name) == room_key(room): return ax, ay
        # 精确没找到再部分命中: 目标房本身已关注才点, 进房后身份再核
        if is_followed(room):
            for name, ax, ay in rooms:
                if _card_partial_hit(name, room):
                    _LAST_LIST_TITLE[room] = name
                    return ax, ay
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

def _user_reminder_probe(now=None):
    """未到期尝试找关注卡: 点名票600秒内、非守房、每120秒预找
    一次; 找房截止不用开奖-40秒; 找不到显式通知去重, 票保留
    到开奖, 不自搜不自关注; 过期显式通知去重。"""
    _b5 = batch5_module()
    if _b5 is None or GUARD:
        return None
    now = time.time() if now is None else now
    for q in list(queue):
        if q.get("shared_from") != "user":
            continue
        draw = q.get("draw", 0)
        if draw <= now:
            globals().get("_user_reminder_notify", lambda *a: alog(a[0], "用户提醒通知", a[3]))(q["room"], draw, "expired",
                                  f"用户提醒{q['room']}已过期没赶上")
            continue
        if draw - now > 600 or q.get("card_found_at"):
            continue
        if now - q.get("_card_probe_at", 0) < 120:
            continue
        q["_card_probe_at"] = now
        hit = find_in_list(q["room"],
                           deadline=_b5.find_card_deadline(draw, now),
                           record=q)
        if hit:
            q["card_found_at"] = now
            q["card_coords"] = list(hit) if isinstance(hit,(list,tuple)) else hit
            alog(q["room"], "用户提醒", "未到期已找到关注卡, 票保留到返房")
            save_queue()
            return q
        globals().get("_user_reminder_notify", lambda *a: alog(a[0], "用户提醒通知", a[3]))(
            q["room"], draw, "not_found",
            f"关注列表暂找不到{q['room']}的卡, 票保留到开奖, "
            "不自搜不自关注")
        save_queue()
        return q
    return None


@_round_scope
def return_to(q):
    room = q["room"]
    if in_gap_window() and not q.get("_recover_guard"):
        alog(room, "中间时段", "15:00-20:00不返房参加新轮, 队列轮次作废")
        return
    if not is_followed(room):
        _b4m = globals().get("batch4_module")
        if _b4m is not None and _b4m() is not None and \
                followed_status(room) is None:
            # batch4: eligibility unknown holds the round, it is
            # neither followed (proceed) nor unfollowed (missed)
            alog(room, "协同", "队列房关注资格未知, hold保留队列不记错过")
            return "retain"
        alog(room, "协同", "队列房本账号未关注, 不返房参加(只抽已关注名单, 2026-12-17用户)")
        stats["missed"].append(room); return
    if q.get("followed_known") is False:
        alog(room, "协同", "共享轮本账号未关注该主播, 列表找不到不返房找, 交已关注的对方守(2026-12-17孙铱/宜婴实测)")
        return
    if q["draw"] - time.time() > effective_return_lead(q, CFG["return_lead_s"]):
        return "retain"  # 未到返房时间不认领不空等, 主循环巡房(Codex二轮: 原先认领后retain, 重选时自拦丢轮)
    _b5m = globals().get("batch5_module")
    _b5_on = _b5m is not None and _b5m() is not None
    _b6m = globals().get("batch6_module")
    _b6_on = _b6m is not None and _b6m() is not None
    if _b6_on:
        # batch6 6.2: the hour stop only stops new patrol; an
        # already-queued round returns as planned and a joined
        # round guards to the finish, whatever the prize category.
        _gate_fn = globals().get("_non_iphone_gate")
        if _gate_fn is not None:
            _action = _gate_fn().queue_action(q, time.time())
            if _gate_stop_until(room, time.time()):
                alog(room, "返房",
                     f"本小时非iPhone停巡中, 已排队轮不作废照常返房"
                     f"(queue_action={_action})")
    # batch5 5.6/6.2: an already-queued round is never voided by the
    # clock-hour prize skip (only new patrol stops); switch off old.
    if not _b5_on and not _b6_on and q.get("shared_from") != "user" and not q.get("_recover_guard") and not _is_trio_room(room):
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
        if not _ok and (_unified.claim_reason_action(_cd.get('reason'))!="participate" if _unified else any(k in str(_cd.get('reason')) for k in ("lock","timeout"))):
            return "skip_claimed"
        coord_publish("返房认领", force=True)
    _ROUND.get()["user_round"] = q.get("shared_from") == "user"
    _ROUND.get()["identity_phase"] = "return"  # batch4 4.2 phase
    if q.get("list_alias"):
        _ROUND.get()["list_alias"] = q["list_alias"]
        if "_LAST_LIST_TITLE" in globals():
            _LAST_LIST_TITLE[room] = q["list_alias"]
    write_status(room, "返房参加", "队列到时")
    alog(room, "返房", f"开始找房，剩余{int(q['draw'] - time.time())}秒")
    if _PATROL_NEEDS_LIST[0]:
        if not _return_list_proven(q["draw"] - 40):
            alog(room, "返房", "巡房中断后未能在预算内证实回列表，保留队列条目重试")
            return "retain"
        _PATROL_NEEDS_LIST[0] = False
    # 找房总时限: 开奖前40秒还没找到就放弃本轮, 主循环立刻取队列下一轮,
    # 不许一轮找房拖死后面撞时间的轮次(2026-12-14 12:29两轮一起过期)
    _b4m = globals().get("batch4_module")
    _b5m2 = globals().get("batch5_module")
    _find_deadline = (_b5m2().find_card_deadline(q["draw"], time.time())
                      if _b5m2 is not None and _b5m2() is not None
                      else q["draw"] - 40)
    if q["draw"] - time.time() < 120:
        # 临近开奖找卡不许吃到开奖前5秒: 留进房+参加时间
        _find_deadline = min(_find_deadline,
                             max(time.time(), q["draw"] - 20))
    coords = (find_in_list(room, deadline=_find_deadline, record=q)
              if _b4m is not None and _b4m() is not None
              else find_in_list(room, deadline=_find_deadline))
    if not coords:
        # find_in_list只翻4屏约37秒就返回, 远未到deadline(开奖前40秒); 列表会重排/刷新,
        # 2026-12-15 19:17澳版阴购剩余252秒被记错过, 10秒后房间就出现在列表里。
        # 剩余>140秒且没重试过就保留队列再找一次(queue_return_done封顶重试1次, 防拖死撞时间轮次)。
        remaining = q["draw"] - time.time()
        if remaining > 140 and q.get("_return_retries", 0) < 1:
            alog(room, "返房", f"列表4屏未找到房间但剩余{int(remaining)}秒, 保留队列再找一次")
            return "retain"
        alog(room, "返房", "诊断: 列表未找到房间或找房超时, 终态见结构化错过记录"); _missed_terminal(q,"missed","列表未找到房间或找房超时")
        if q.get("shared_from") == "user" and _b5_on:
            globals().get("_user_reminder_notify", lambda *a: alog(a[0], "用户提醒通知", a[3]))(room, q["draw"], "not_found",
                                  f"返房找卡未找到{room}, 不自搜不自关注")
        return
    if q["draw"] - time.time() < 35:
        alog(room, "返房", f"剩余{int(q['draw']-time.time())}秒太紧，仍尝试进房")
    attempt = 0
    r = None
    _QUEUE_ENTRY_RETRY[0] = q["draw"]
    try:
        while True:
            r = check_room(room, coords[0], coords[1], claimed=True, expected=q)
            remaining = q["draw"] - time.time()
            if r == "low_gate_deferred":
                q["_yielded_low_value"] = True  # dot142补修: 过期记yielded不记missed
                q["_claim_retry_at"] = time.time() + 15
                return "defer_prize"
            if r == "host_ended":
                _missed_terminal(q,"host_ended","主播已结束直播(host_ended)不算程序漏轮")
                return
            if r == "room_blocked":
                alog(room, "返房", "诊断: 身份不明，停止旧房操作，按返房余量决定重试或终态")
                if remaining > 120 and not q.get("_return_retries"): return "retain"
                alog(room, "返房", "身份不明不再重试，参加情况待查")
                return
            if r not in ("nobag", "ui_unresolved", "ui_unresolved_list", "wrong_room", "retry_queue", "read_gap_unknown", "read_timeout_unknown"):
                # 读到别的批次被跳过/面板失败但队列目标轮还远: 保留条目重返一次, 不许吃掉
                if r in ("skip", "fail", "panelfail") and remaining > 120:
                    alog(room, "返房", f"本趟结果{r}但队列目标轮还剩{int(remaining)}秒, 保留队列重返一次")
                    return "retain"
                return
            # 队列轮进房读不清: 剩余>18秒就重试到开奖前15秒左右,
            # 不再被旧remaining>60+只重试一次夹死(2026-12-31 20:27
            # 黄子韬剩44秒被记错过)。其余情况保持旧口径: 页面异常/
            # 剩余很足才重进一次, 无图标不盲目重进。
            _urgent = _queue_entry_retry(remaining, r)
            if _urgent or (attempt == 0 and (r in ("ui_unresolved", "ui_unresolved_list", "wrong_room", "retry_queue", "read_gap_unknown", "read_timeout_unknown") and remaining > 60 or remaining > CFG["join_at_s"] + 60)):
                if not _urgent:
                    _use_retry = globals().get("_no_icon_use_return_retry")
                    if _use_retry is not None and not _use_retry(room, q):
                        # batch5 5.5: shared quota already used by no-icon
                        # reentry; no second retry on the same quota.
                        alog(room, "返房",
                             "无图标重进/返房重试共用额度已用完, 不再重试")
                        break
                alog(room, "返房", f"{'队列轮无图标退房重进重试' if r=='nobag' else '队列轮进房读不清短间隔重试' if _urgent else '页面异常' if r.startswith('ui_unresolved') else '进错房重新读列表定位' if r=='wrong_room' else '等更早批次后重读' if r=='retry_queue' else '剩余时间很足'}，退房重进（剩余{int(remaining)}秒, 第{attempt + 1}次）")
                _b4m = globals().get("batch4_module")
                c2 = None
                while True:
                    _fd2 = (_b5m2().find_card_deadline(q["draw"], time.time())
                            if _b5m2 is not None and _b5m2() is not None
                            else q["draw"] - 40)
                    if _urgent:
                        _fd2 = min(_fd2, max(time.time(), q["draw"] - 20))
                    c2 = (find_in_list(room, deadline=_fd2, record=q)
                          if _b4m is not None and _b4m() is not None
                          else find_in_list(room, deadline=_fd2))
                    remaining = q["draw"] - time.time()
                    if c2 or not _queue_entry_retry(remaining, r):
                        break
                    # 列表一时没找到卡但还够参加: 短间隔再找, 不记错过,
                    # 绝不沿用旧坐标盲点
                    alog(room, "返房", f"队列轮重试找卡未找到但剩余{int(remaining)}秒, 1.5秒后再找")
                    _patrol_sleep(min(1.5, max(0.1, remaining - 18)))
                _b2 = batch2_module()
                if _b2 is not None:
                    # batch2开(2-13): 重试前过decide_return_retry;
                    # 无新坐标绝不沿用旧coords点按(旧回落删除)。
                    _rdec = _b2.decide_return_retry(
                        True, force_stop_decision=_LAST_FORCE_DECISION[0],
                        reopen_result=_LAST_REOPEN[0], old_coord=coords,
                        fresh_coord=c2,
                        fresh_coord_from_post_reopen_frame=bool(c2))
                    alog(room, "返房",
                         f"返房重试判定 action={_rdec['action']} "
                         f"reason={_rdec['reason']} fresh={c2}")
                    if not c2:
                        if remaining > 120:
                            return "retain"
                        break
                    coords = c2
                    attempt += 1
                    continue
                if not c2:
                    break
                coords = c2
                attempt += 1
                continue
            break
    finally:
        _QUEUE_ENTRY_RETRY[0] = None
    if q["draw"] - time.time() > 120:
        alog(room, "返房", "本趟未参加但队列目标轮还远, 保留队列重返一次")
        return "retain"
    if r in _QUEUE_ENTRY_RETRY_RESULTS:
        diag_shot(room, "queue-entry-unreadable", force=True)
        alog(room, "返房", f"诊断: 队列轮进房读不清重试到开奖前{max(0, int(q['draw'] - time.time()))}秒仍没读清, 不盲点, 截图留证, 终态见结构化错过记录")
    else:
        alog(room, "返房", f"诊断: 图标未出现且不满足重进条件, 去下一间 prize={q.get('prize')} draw={iso(q['draw'])} category={'unknown_prize' if not q.get('prize') or '未知' in str(q.get('prize')) else 'target_missed'} 终态见结构化错过记录")
    _missed_terminal(q,"missed" if q.get('prize') and '未知' not in str(q.get('prize')) else "unknown","队列轮终态")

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

def _browse_one_inner(on_watched=None):
    """抽满1小时刷1个主页推荐短视频(2026-12-13 18:15用户定): 只看不点赞不评论, 偶尔看评论区; 守房中不调用, 开奖后由主循环执行"""
    t0 = time.time(); watched = False
    try:
        ensure_douyin_foreground("主页推荐")  # 停桌面/别的应用先拉起抖音, 不在桌面按返回空转(E批前台=None漏因)
        for attempt in range(6):  # 2026-12-15实测: 直播间->列表->关注->我 需3次返回才见首页, 3次不够
            d = ocr(); tx = texts(d); alltxt = " ".join(tx)
            if popup_kind(alltxt):
                d = close_popup("主页推荐", d, allow_back=True, context="browse") or d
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
                if on_watched is not None:
                    on_watched(1)  # 实际观看逐条落盘, 评论/导航前已保存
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

def _browse_gap_three_inner(count=None, deadline=None, on_watched=None):
    """中间时段华为每半小时刷3个主页推荐短视频, 每个打开评论看一下。
    只看不点赞不评论不关注; 小米不刷(母亲账号)。返回刷成个数。
    batch7开: count=本槽剩余只补剩余, deadline=槽截止(20:00停),
    夜窗/整理时段绝不开始。"""
    if not CFG.get("gap_browse"):
        return 0
    _target = 3 if count is None else max(0, int(count))
    t0 = time.time(); watched = 0
    try:
        ensure_douyin_foreground("主页推荐")
        for attempt in range(6):
            d = ocr(); tx = texts(d); alltxt = " ".join(tx)
            if popup_kind(alltxt):
                d = close_popup("主页推荐", d, allow_back=True, context="browse") or d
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
        while watched < _target and _attempt < max(6, _target * 2):
            _attempt += 1
            _b7m = globals().get("batch7_module")
            _b7 = _b7m() if _b7m is not None else None
            if _b7 is not None and _b7.period_mode(now_dt()) != "afternoon":
                alog("主页推荐", "刷视频", f"非下午刷视频时段({_b7.period_mode(now_dt())}), 本组刷了{watched}个停下", t0)
                break
            if deadline is not None and time.time() >= deadline:
                alog("主页推荐", "刷视频", f"本半小时槽已截止, 本组刷了{watched}个停下, 旧槽不堆积", t0)
                break
            if not in_gap_window():
                alog("主页推荐", "刷视频", f"中间时段已结束, 本组刷了{watched}个停下恢复抽奖", t0)
                break
            d = ocr_safe(); _ft = " ".join(texts(d)) if d is not None else ""
            if any(k in _ft for k in ("立即购买", "立即抢购", "不感兴趣", "上滑继续看视频", "更多团购")):
                alog("主页推荐", "刷视频", "中间时段遇广告/团购卡, 不点评论不购买, 上滑下一个")
                swipe(360, 1200, 360, 500); time.sleep(2); continue
            i = watched + 1
            dwell = random.uniform(12, 18)
            if deadline is not None and time.time() + dwell > deadline:
                alog("主页推荐", "刷视频", "本槽剩余不够完整观看一条, 不开始不跨槽记")
                break
            alog("主页推荐", "刷视频", f"中间时段第{i}个推荐短视频约{dwell:.0f}秒, 只看不点赞不评论")
            time.sleep(dwell)
            if deadline is not None and time.time() >= deadline:
                alog("主页推荐", "刷视频", "观看中本槽截止, 本条不跨槽记入新槽")
                break
            # 实际观看完成即逐条落盘(崩溃不重复), 评论只是偶尔只读
            watched += 1
            save_last_browse_at()
            if on_watched is not None:
                on_watched(watched)
            if (random.random() < 0.25 if _b7 is not None else i % 4 == 0) and (deadline is None or time.time() + 7 < deadline):
                tap(660, 905); time.sleep(random.uniform(4, 7))  # 评论图标只读看
                d2 = ocr_safe()
                _ct = " ".join(texts(d2)) if d2 is not None else ""
                _seen = any(k in _ct for k in ("评论", "说点什么", "全部评论", "条评论", "留下你的精彩评论"))
                alog("主页推荐", "刷视频", f"中间时段第{i}个偶尔只读评论{'已打开' if _seen else '未确认'}; 页面:{_ct[:80]}")
                if deadline is not None and time.time() >= deadline: break
                key(4); time.sleep(2)
                d3 = ocr_safe()
                if d3 is None or not is_douyin_page(d3):
                    alog("主页推荐", "刷视频", f"中间时段第{i}个看完评论复核不在抖音页, 本组停", t0)
                    break
            if watched < _target:
                if deadline is not None and time.time() >= deadline:
                    break
                swipe(360, 1200, 360, 500); time.sleep(2)
    except Exception as e:
        alog("主页推荐", "刷视频", f"中间时段刷视频异常 {e}, 已刷{watched}个", t0)
    alog("主页推荐", "刷视频", f"中间时段本组刷成{watched}/{_target}个短视频并看评论, 回待命", t0)
    return watched


def browse_one(on_watched=None):
    lock = None
    if batch7_module() is not None:
        if COORD is None or _is_guarding(): return False
        lock = COORD.acquire_browse(COORD_ID,time.time())
        if lock is None: return False
    try:
        _probe_legit_begin("browse")
        return _browse_one_inner(on_watched=on_watched)
    finally:
        if lock is not None: lock.close()
        _probe_legit_end()


def browse_gap_three(count=None, deadline=None, on_watched=None):
    lock = token = None
    mod = batch7_module()
    if mod is not None:
        if _brush_device() != "huawei" or mod.period_mode(now_dt())!="afternoon":
            return 0
        stop = mod.afternoon_slot_end_epoch(now_dt())
        deadline = min(stop,deadline) if deadline is not None else stop
        if COORD is None or time.time() >= deadline or _is_guarding():
            return 0
        lock=COORD.acquire_browse(COORD_ID,time.time())
        if lock is None:return 0
        token=_DISPATCH_DEADLINE.set(deadline)
    try:
        _probe_legit_begin("browse")
        return _browse_gap_three_inner(count=count, deadline=deadline,
                                       on_watched=on_watched)
    finally:
        if token is not None:_DISPATCH_DEADLINE.reset(token)
        if lock is not None:lock.close()
        _probe_legit_end()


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
            _b2 = batch2_module()
            if _b2 is not None:
                _rows = [pj]
                try:
                    _st = _load_status_snapshot() or {}
                    if isinstance(_st.get("guard"), dict) and _st["guard"]:
                        _rows.append(_st["guard"])
                except Exception:
                    pass
                _gdec = _b2.guard_recovery_decision(
                    _rows, cleanup_evidence=bool(pj.get("cleanup_evidence")))
                alog(room, "守房",
                     f"重启读回原轮开奖已过, 守房恢复判定 action={_gdec['action']} "
                     f"reason={_gdec['reason']}, 不提前解除守房")
                if _gdec["action"] == "cleanup":
                    _finish_guard(room, "draw_cleanup")
                    return
                if _gdec["action"] == "stay_unknown":
                    return stay_unknown(room, pj.get("prize", ""))
                return stay(room, pj["draw_epoch"], pj.get("prize", ""),
                            confirmed=pj.get("state") == "joined",
                            record_join=False)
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
        return stay(room, pj["draw_epoch"], pj.get("prize", ""), confirmed=pj.get("state") == "joined", record_join=False)
    finally:
        _ENTRY_FROM_FOLLOWED_LIST[0] = False
        _ROUND.reset(token)

def probe_no_progress(rooms, now=None, legit_wait=False, all_cooldown=False):
    """5分钟探活(2026-12-26用户定, 2026-12-27改定): 先查抖音
    无响应弹窗, 认出真弹窗才点关闭重开。合法扫列表/全冷却/排队
    等待(legit_wait)只检查不强停, 检查后5分钟内不重复读屏;
    不是合法等待且5分钟没真进房读清/参加才强停重开一次。
    守房/队列近轮不触发; 10分钟内不重复强停。"""
    now = now or time.time()
    # dot142补修: 读屏故障(连续读不到计数>0)不得all_cooldown豁免报警
    if (globals().get("ui_unresolved_streak") or [0])[0]:
        all_cooldown = False
    _b4m = globals().get("batch4_module")
    _b4 = _b4m() if _b4m else None
    if _b4 is not None:
        # batch4 4.4: ProbeTimer anchors at the first jump into a
        # live room (process-start anchor deleted), legitimate waits
        # (browse/queue/cooldown) are deducted, 5min no-progress is
        # a check event only; closing still needs the unresponsive
        # popup path (and batch2 guard/stop decision when batch2 on).
        _timer = _probe_timer()
        if now - _last_probe_check[0] < 300:
            return False
        _eff = _timer.effective_no_progress_s(now)
        if _eff is None or _eff < _b4.PROBE_INTERVAL_S:
            return False
        if rooms is not None and \
                not any(is_followed(n) for n, _x, _y in rooms):
            return False
        d = ocr_safe()
        _unresp = bool(d is not None and
                       popup_kind(" ".join(texts(d))) == "应用无响应")
        _guarding = _is_guarding()
        _pdec = _b4.probe_decision(
            _timer, now, unresponsive_popup=_unresp,
            guarding=_guarding,
            legit_wait_now=bool(legit_wait) or _timer.in_legit_wait(now))
        if _pdec["action"] == "close_app_unresponsive":
            _b2 = batch2_module()
            if _b2 is None:
                return False
            if _b2 is not None:
                _dec = _b2_decide(
                    _b2, room="列表页", d=d,
                    entry_point="probe_no_progress",
                    unreadable_streak_before=ui_unresolved_streak[0],
                    independent_failure=False, legit_wait=legit_wait)
                if not _dec["close_douyin"]:
                    _last_probe_check[0] = now
                    alog("列表页", "探活",
                         f"认出无响应弹窗但强停判定不关 "
                         f"action={_dec['action']} reason={_dec['reason']}")
                    return False
            _last_probe_restart[0] = now
            _timer.mark_progress(now)
            alog("列表页", "探活",
                 "5分钟无业务进展, 认出抖音无响应弹窗, 点关闭应用重开")
            _alert("UNRESPONSIVE_POPUP_RESTART", room="列表页")
            _d2 = close_popup("列表页", d, allow_back=True,
                              context="probe_no_progress")
            if _d2 is not None and \
                    popup_kind(" ".join(texts(_d2))) == "应用无响应":
                _last_probe_check[0] = now
                return False
            navigate_to_list()
            return True
        # 合法等待只免强停不免报警: 墙钟满10分钟零真进房/参加
        # 产出就报警(巡房停摆曾被合法等待掩盖近2小时)。只报警,
        # 不强停; 强停仍走上面的无响应弹窗判定。10分钟限频。
        _no_output_s = now - _last_business_progress[0]
        if not _guarding and not all_cooldown and _no_output_s >= 600 and \
                now - _BIZ_ALERTED.get("patrol_no_entry_output", 0) > 600:
            _BIZ_ALERTED["patrol_no_entry_output"] = now
            _alert("PATROL_NO_ENTRY_OUTPUT", room="列表页",
                   no_output_s=int(_no_output_s),
                   legit_wait=bool(_pdec["legit_wait"]),
                   message="满10分钟零真进房/参加产出, 合法等待不掩盖")
            alog("列表页", "探活",
                 f"产出报警 满{_no_output_s:.0f}秒零真进房/参加 "
                 f"legit_wait={_pdec['legit_wait']} 只报警不强停")
        _last_probe_check[0] = now
        alog("列表页", "探活",
             f"5分钟无进展只检查不强停 action={_pdec['action']} "
             f"effective={_eff:.0f}秒 legit_wait={_pdec['legit_wait']} "
             f"guarding={_guarding}")
        return False
    if now - max(_last_business_progress[0], _last_probe_check[0]) < 300:
        return False
    _b2 = batch2_module()
    if _b2 is not None:
        # batch2开(E9/E10): 5分钟只触发检查; 无响应弹窗走路径一关,
        # 无弹窗/合法等待/守房/停令只检查记录, 永不因5分钟本身强停;
        # 近轮不触发与600秒限频删除。
        if not any(is_followed(n) for n, _x, _y in rooms):
            return False
        d = ocr_safe()
        _dec = _b2_decide(_b2, room="列表页", d=d,
                          entry_point="probe_no_progress",
                          unreadable_streak_before=ui_unresolved_streak[0],
                          independent_failure=False, legit_wait=legit_wait)
        if _dec["close_douyin"]:
            _last_probe_restart[0] = now
            _last_business_progress[0] = now
            alog("列表页", "探活", "5分钟无业务进展, 认出抖音无响应弹窗, 点关闭应用重开")
            _alert("UNRESPONSIVE_POPUP_RESTART", room="列表页")
            _d2 = close_popup("列表页", d, allow_back=True,
                              context="probe_no_progress")
            if _d2 is not None and popup_kind(" ".join(texts(_d2))) == "应用无响应":
                _last_probe_check[0] = now
                return False
            navigate_to_list()
            return True
        _last_probe_check[0] = now
        alog("列表页", "探活",
             f"5分钟无新参加只检查不强停 action={_dec['action']} "
             f"reason={_dec['reason']} legit_wait={legit_wait}")
        return False
    if guarding_future() or load_possibly_joined():
        return False
    if any(q.get("draw", 0) - now < CFG.get("return_lead_s", 180) + 60 for q in queue):
        return False
    if not any(is_followed(n) for n, _x, _y in rooms):
        return False
    d = ocr_safe()
    if d is not None and popup_kind(" ".join(texts(d))) == "应用无响应":
        if now - _last_probe_restart[0] < 600:
            _last_probe_check[0] = now
            alog("列表页", "探活", "认出抖音无响应弹窗但10分钟内已探活重开过, 不连环强停")
            return False
        _last_probe_restart[0] = now
        _last_business_progress[0] = now
        _entry_fail_streak[0] = 0
        alog("列表页", "探活", "5分钟无业务进展, 认出抖音无响应弹窗, 点关闭应用重开")
        _alert("UNRESPONSIVE_POPUP_RESTART", room="列表页")
        close_popup("列表页", d, allow_back=True, context="probe_no_progress")
        navigate_to_list()
        return True
    if legit_wait:
        _no_output_s = now - _last_business_progress[0]
        if not all_cooldown and _no_output_s >= 600 and \
                now - _BIZ_ALERTED.get("patrol_no_entry_output", 0) > 600:
            _BIZ_ALERTED["patrol_no_entry_output"] = now
            _alert("PATROL_NO_ENTRY_OUTPUT", room="列表页",
                   no_output_s=int(_no_output_s), legit_wait=True,
                   message="满10分钟零真进房/参加产出, 合法等待不掩盖")
        _last_probe_check[0] = now
        alog("列表页", "探活", "5分钟无新参加但在合法扫列表/冷却/排队, 只检查无响应弹窗, 不强停")
        return False
    if now - _last_probe_restart[0] < 600:
        _last_probe_check[0] = now
        return False
    _last_probe_restart[0] = now
    _last_business_progress[0] = now
    _entry_fail_streak[0] = 0
    alog("列表页", "探活", "5分钟无业务进展且不是合法等待, 关闭抖音进程再开(不清缓存不注销)")
    _alert("NO_PROGRESS_5MIN_RESTART", room="列表页")
    recover_app("列表页")
    navigate_to_list()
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
    try:
        from config_check import write_process_status as _wps
        _wps(STATE_DIR, "runner",
             [os.path.abspath(__file__), "stopguard.py", "shadow.py",
              "events.py", "config_check.py", "batch012.py"],
             raw_config=CFG, started_at=_PROCESS_STARTED_AT)
        if COORD is not None and hasattr(COORD, "process_status"):
            COORD.process_status(STATE_DIR)
    except Exception:
        pass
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
    _b2 = batch2_module()
    if _b2 is not None:
        # batch2开: 双停令文件判定(用户停令优先, 损坏默认不启动)
        _stop = _stop_snapshot(_b2)
        if not _stop["can_launch"]:
            clog("runner_stopped",
                 f"停令生效 blocking={_stop['blocking_kind']} "
                 f"corrupt={_stop['corrupt']} reason={_stop['reason']}, "
                 f"runner不启动live")
            if _stop["corrupt"]:
                _alert("STOP_FILE_CORRUPT", blocking_kind=_stop["blocking_kind"],
                       reason=_stop["reason"])
            _cleanup_locks(lock)
            return
    elif any(os.path.exists(os.path.join(STATE_DIR, f))
             for f in ("stop", "stop_user.json", "stop_maintenance.json")):
        clog("runner_stopped", "stop文件存在(停抽/刷视频), runner不启动live")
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
    eff["qier_max_per_hour"] = 0 if batch6_module() is not None else 1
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
        # 强制发布停抽标记: 启动日志刚刷新过共享ts, 普通发布会被10秒
        # 节流吞掉, 对方会误判本机活着在巡(2026-12-30 09:09华为干等)。
        coord_publish("停抽离线", force=True)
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
        coord_publish("停抽离线", force=True)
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
    stop_file = os.path.join(STATE_DIR, "stop")
    _organize_waiting = False; _organize_browse_reset = False; _gap_waiting = False
    swipes = 0
    last_list_sig = None
    last_trio_scan = 0
    _last_browse = load_last_browse_at()
    next_browse_at = next_browse_time(_last_browse, time.time(), CFG.get("browse_interval_s", 3600))
    if batch7_module() is not None:
        # batch7: BrushState persisted across restarts; overdue
        # golden brush is decided by decide_brush, not wall timers
        _brush_tick()
        _bdec = _brush_decide(guarding=bool(GUARD))
        if _bdec and _bdec["action"] in ("brush_golden", "defer_guard"):
            alog("主页推荐", "刷视频", f"重启读回黄金刷视频待刷({_bdec['reason']}), 安全空档补刷1个(守房/临近队列不打断)")
    elif browse_due(_last_browse, time.time(), CFG.get("browse_interval_s", 3600)) and organize_gate(pj=load_possibly_joined()) != "organize_wait":
        alog("主页推荐", "刷视频", "重启读回上次刷视频已逾期, 安全空档补刷1个(守房/临近队列不打断)")
    _last_gate=0
    _exit_reason="crash_or_unknown"
    try:
        while time.time() < deadline and (
                batch2_module() is not None
                or not os.path.exists(stop_file)):
            if CFG.get("four_conditions") and _GATE_GUARD is not None:
                _gate_checkpoint()
            if DEVICE_LOCK is not None and DEVICE_LOCK.held:
                _check_ownership()
            CFG = load_config()
            if CFG.get("batch2_enabled") is not True and any(
                    os.path.exists(os.path.join(STATE_DIR, f))
                    for f in ("stop_user.json", "stop_maintenance.json")):
                _alert("ROLLBACK_STOP_MIGRATION_REQUIRED")
                _exit_reason = "deadline_or_stop_file"
                break
            if batch6_module() is not None:
                CFG.pop("a" + "_rooms", None)  # tier list deleted
            if batch7_module() is not None:
                _brush_tick()
            _b2 = batch2_module()
            if _b2 is not None:
                # batch2开: 每轮停令快照, can_launch为准(旧stop_file
                # exists条件在开路径删除); 损坏同样停并报警。
                _stop = _stop_snapshot(_b2)
                if not _stop["can_launch"]:
                    clog("runner_stopped",
                         f"停令生效 blocking={_stop['blocking_kind']} "
                         f"corrupt={_stop['corrupt']} "
                         f"reason={_stop['reason']}, 主循环退出")
                    if _stop["corrupt"]:
                        _alert("STOP_FILE_CORRUPT",
                               blocking_kind=_stop["blocking_kind"],
                               reason=_stop["reason"])
                    _exit_reason = "deadline_or_stop_file"
                    break
            if GUARD or load_possibly_joined():
                _patrol_interrupt_for_guard()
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
                if CFG.get("gap_browse") and batch7_module() is not None:
                    # batch7 7.1: decide_brush is the only afternoon/
                    # night decision -- 01:30/02:00/02:30 never brush,
                    # 15:00-20:00 Huawei 3 per half hour, fill only
                    # the remainder, 20:00 stops, state persisted.
                    _bdec = _brush_decide()
                    if _bdec["action"] == "brush_afternoon" and \
                            time.time() >= _BRUSH_FAIL_UNTIL[0]:
                        _slot_dt = now_dt()
                        _persisted = [0]
                        def _aft_each(_n2, _slot_dt=_slot_dt):
                            _brush_state().record_afternoon_done(_slot_dt, 1)
                            _persisted[0] += 1
                            _save_brush_state()
                        _n = browse_gap_three(
                            count=_bdec["count"],
                            deadline=batch7_module()
                            .afternoon_slot_end_epoch(_slot_dt),
                            on_watched=_aft_each)
                        _bst = _brush_state()
                        if _n > _persisted[0]:
                            _bst.record_afternoon_done(
                                _slot_dt, _n - _persisted[0])
                        if _n < _bdec["count"]:
                            _bst.record_afternoon_failure(_slot_dt)
                            _BRUSH_FAIL_UNTIL[0] = time.time() + 300
                            alog("主页推荐", "刷视频", f"下午槽{_bdec.get('slot')}只刷成{_n}/{_bdec['count']}, 已刷数落盘下次只补剩余, 旧槽不堆积")
                        _save_brush_state()
                    elif _bdec["mode"] == "night_standby":
                        _night_key = now_dt().strftime("%Y-%m-%d %H")
                        if _BRUSH_NIGHT_LOGGED[0] != _night_key:
                            _BRUSH_NIGHT_LOGGED[0] = _night_key
                            alog("主页推荐", "刷视频", "01:30-03:00待命不刷视频(01:30/02:00/02:30都不开始)")
                elif CFG.get("gap_browse") and gap_browse_due(load_gap_browse_state()):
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
                if batch7_module() is None:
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
                if batch7_module() is None and not _organize_browse_reset and next_browse_at <= time.time():
                    # 整理阶段不刷视频; 恢复后重新计抽满1小时再刷, 不一开抽先刷
                    # (batch7开: BrushState计时跨重启落盘, 不重置)
                    next_browse_at = time.time() + CFG.get("browse_interval_s", 3600)
                    _organize_browse_reset = True
                alog("整理阶段", "恢复抽奖", "整理阶段结束且两条标准满足, 已切抽奖配置恢复巡房参加")
            if CFG.get("mode") == "live" and stats["joined"] >= CFG.get("max_joins", 3):
                alog("汇总", "达到max_joins", f"已参加{stats['joined']}轮，停止验证")
                _exit_reason="max_joins"
                break
            import_user_queue()
            # batch5: +20s early-void deleted (draw>now kept)
            _keep_after = (time.time() if batch5_module() is not None
                           else time.time() + 20)
            # 撞轮/守房期间队列轮过期必须记错过(2026-12-30我是晴天+
            # 陈伯两轮静默过期, 账上看不出来), 不再静默删除。
            for _exp in [q for q in queue if q["draw"] <= _keep_after]:
                _ek = (room_key(_exp.get("room", "")), int(_exp.get("draw", 0)))
                if _ek not in _EXPIRED_QUEUE_SEEN:
                    _EXPIRED_QUEUE_SEEN.add(_ek)
                    _missed_terminal(_exp,_expired_disposition(_exp),"队列轮过期未参加")
            queue[:] = [q for q in queue if q["draw"] > _keep_after]
            save_queue()
            COORD_BROWSE_DUE[0] = (_brush_state().golden_due_at
                                   if batch7_module() is not None
                                   else next_browse_at)
            coord_sync(); coord_publish()
            _pick_now = time.time()
            if batch5_module() is not None and not GUARD:
                _user_reminder_probe()
            # 近轮上下文一并传入取舍: 未知轮180秒到期时, 尚未到
            # 120秒提前量的明确手机轮也要能挡住未知先出发;
            # 是否到期仍由pick内部按effective lead判, 不提前出发。
            _pick_queue = [x for x in queue
                           if x.get("draw", 0) - _pick_now <= max(
                               420, effective_return_lead(x, CFG["return_lead_s"]))
                           and (x.get("draw", 0) > _pick_now
                                or x.get("_recover_guard"))]
            if batch5_module() is not None:
                # eligible three-state + peer_claimed supply for
                # coord pick_divided / pick_queue (in place: the
                # picked object must stay the queue object)
                _known_rounds(_pick_queue, peer=COORD_PEER[0],
                              in_place=True)
            q = (COORD.pick_divided(room_key, _pick_queue, COORD_PEER[0], _pick_now, CFG["return_lead_s"], prio=lambda x: prize_priority(x.get("prize"), x.get("room")), double_rooms=DOUBLE_ROOMS) if COORD is not None and hasattr(COORD, "pick_divided") else pick_queue(_pick_queue, _pick_now, CFG["return_lead_s"]))
            if not q:
                _due_unknown = [x for x in _pick_queue
                                if x.get("draw", 0) - _pick_now <= effective_return_lead(x, CFG["return_lead_s"])
                                and (not x.get("prize") or "未知" in str(x.get("prize")))]
                _upcoming = [x for x in _pick_queue
                             if x.get("prize") and "未知" not in str(x.get("prize"))
                             and x.get("draw", 0) - _pick_now > effective_return_lead(x, CFG["return_lead_s"])]
                if _due_unknown and _upcoming:
                    _u, _e = _due_unknown[0], min(_upcoming, key=lambda x: x["draw"])
                    if abs(_u["draw"] - _e["draw"]) < 180 and time.time() - _BIZ_ALERTED.get(("unknown_yield", room_key(_u.get("room", ""))), 0) > 60:
                        _BIZ_ALERTED[("unknown_yield", room_key(_u.get("room", "")))] = time.time()
                        alog(_u["room"], "队列取舍",
                             f"未知奖品返房让明确手机轮: {_e['room']} {_e.get('prize')} {iso(_e['draw'])}开奖候选尚未到期, 未知尝试暂缓不抢前面")
            if q and CFG.get("low_value_gate") and not q.get("_recover_guard"):
                _low_block = xiaomi_low_gate_block(q.get("room"), q.get("prize"), int(q["draw"] - time.time()))
                if _low_block:
                    q["_yielded_low_value"] = True  # dot142补修: 过期记yielded不记missed
                    q["_claim_retry_at"] = time.time() + 15
                    if time.time() - _BIZ_ALERTED.get(("low_gate", room_key(q.get("room",""))), 0) > 60:
                        _BIZ_ALERTED[("low_gate", room_key(q.get("room","")))] = time.time()
                        alog(q["room"], "队列取舍", f"低价值门禁(iPhone优先)不返房: {_low_block}, 条目保留巡房找iPhone")
                    save_queue(); q = None
            if q and _division_defer_join(CFG, q, COORD_PEER[0], time.time()):
                # 小米多巡: 普通轮先让华为参加, 本机继续巡房找新轮;
                # 15秒后复核, 华为守房/离线或剩<=75秒时小米自己接。
                q["_claim_retry_at"] = time.time() + 15
                if time.time() - _BIZ_ALERTED.get(("division_defer", room_key(q.get("room", ""))), 0) > 120:
                    _BIZ_ALERTED[("division_defer", room_key(q.get("room", "")))] = time.time()
                    alog(q["room"], "分工", "小米多巡华为去抽: 本轮先让华为参加, 小米继续巡房")
                save_queue(); q = None
            if q:
                _patrol_interrupt_for_guard()
                if q is not queue[0]:
                    alog(q["room"], "队列取舍", f"撞时间优先(iPhone>MacBook>其他): 先返{q['room']} {q.get('prize')}, {queue[0]['room']} {queue[0].get('prize')}让位")
                # 2026-12-15 13:23/13:25实测: 先remove落盘再返房, 进程死在返房途中
                # 陈三废13:24:52与植然iPad13:27:01两轮从队列消失再也回不来。
                # 返房完成前保留队列条目(崩溃重启load_queue能读回重返), 完成后才删。
                _return_ok = True; _ret = None; _chan_err = False
                try:
                    _ret = return_to(q); _return_ok = _ret not in ("retain", "defer_prize")
                except Exception as e:
                    _return_ok = False
                    _chan_err = any(k in str(e) for k in ("502", "Bad Gateway", "URLError", "urlopen error", "Connection refused", "timed out"))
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
                    elif _chan_err and q["draw"] - time.time() > 45:
                        # 通道502/断连不吃返房重试次数、不删队列(2026-12-30
                        # 01:00陈伯:身份保留已用1次重试,随后502异常把队列删掉,
                        # 通道恢复时轮次已没)。10秒后再返,直到临开奖才放弃。
                        q["_claim_retry_at"] = time.time() + 10
                        alog(q["room"], "返房", "诊断: 通道异常保留队列条目,10秒后重返,不出终态")
                    elif queue_return_done(q, time.time(), _return_ok):
                        if q in queue:
                            queue.remove(q)
                            COORD_SEEN.add((room_key(q.get("room", "")), int(q.get("draw", 0))))  # 本轮已处理完, 影子轮不重复生成同批次
                    else:
                        q["_return_retries"] = q.get("_return_retries", 0) + 1
                        alog(q["room"], "返房", "返房异常保留队列条目, 下一轮重返一次不丢轮")
                    save_queue()
                continue
            if batch7_module() is not None:
                # batch7 7.1 golden brush: decide_brush + BrushState
                # persisted; guarding defers without interrupting,
                # queue-near defers, dual-device stagger is in the
                # due time, failure keeps the pending brush.
                _bdec = _brush_decide(guarding=bool(GUARD))
                if _bdec["action"] in ("defer_guard", "defer_peer"):
                    if time.time() - _BIZ_ALERTED.get("browse_defer", 0) > 600:
                        _BIZ_ALERTED["browse_defer"] = time.time()
                        alog("主页推荐", "刷视频", f"黄金刷视频延后({_bdec['reason']}), 守完/对方刷完再执行")
                elif _bdec["action"] == "brush_golden" and \
                        time.time() >= _BRUSH_FAIL_UNTIL[0]:
                    _due = _brush_state().golden_due_at or time.time()
                    if queue and min(x["draw"] for x in queue) - time.time() <= browse_queue_threshold(_due, time.time()):
                        if time.time() - _BIZ_ALERTED.get("browse_defer", 0) > 600:
                            _BIZ_ALERTED["browse_defer"] = time.time()
                            alog("主页推荐", "刷视频", f"补刷延后: 队列下一轮{min(x['draw'] for x in queue) - time.time():.0f}秒后开奖, 开奖后补刷不静默")
                    else:
                        _persisted = [0]
                        def _gold_each(_n2):
                            _brush_state().record_golden_done(time.time())
                            _persisted[0] += 1
                            _save_brush_state()
                        try:
                            _browsed = browse_one(on_watched=_gold_each)
                        except Exception as e:
                            _browsed = False
                            alog("主页推荐", "刷视频", f"刷视频执行异常 {e}，不崩溃，稍后补刷")
                        if _browsed and not _persisted[0]:
                            _brush_state().record_golden_done(time.time())
                            _save_brush_state()
                        else:
                            _BRUSH_FAIL_UNTIL[0] = time.time() + 600
                            alog("主页推荐", "刷视频", "本次没刷成, 待刷数落盘保留, 10分钟后安全空档再补")
                        continue
            elif time.time() >= next_browse_at and not GUARD and queue and min(x["draw"] for x in queue) - time.time() <= browse_queue_threshold(next_browse_at, time.time()):
                if time.time() - _BIZ_ALERTED.get("browse_defer", 0) > 600:
                    _BIZ_ALERTED["browse_defer"] = time.time()
                    alog("主页推荐", "刷视频", f"补刷延后: 队列下一轮{min(x['draw'] for x in queue) - time.time():.0f}秒后开奖<=门槛{browse_queue_threshold(next_browse_at, time.time())}秒, 开奖后补刷不静默")
            if batch7_module() is None and time.time() >= next_browse_at and not GUARD and (not queue or min(x["draw"] for x in queue) - time.time() > browse_queue_threshold(next_browse_at, time.time())):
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
            _div_wait = _join_primary_patrol_wait(
                CFG, queue, _patrol_peer, time.time(),
                _JOIN_PRIMARY_LAST_PATROL_AT[0])
            if _div_wait > 0:
                if time.time() - _BIZ_ALERTED.get("division_patrol_wait", 0) > 300:
                    _BIZ_ALERTED["division_patrol_wait"] = time.time()
                    alog("列表页", "分工", "小米多巡华为去抽: 华为等队列返房参加/巡房节流, 小米连续巡房")
                _division_wait(_div_wait)
                continue
            if CFG.get("patrol_role") == "join_primary":
                _JOIN_PRIMARY_LAST_PATROL_AT[0] = time.time()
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
                if batch6_module() is not None:
                    # batch6: nobody live is an empty-scan reason,
                    # no special evening flip-scan in this branch
                    alog("列表页", "巡房清单",
                         "无人在播 empty_reason=nobody_live "
                         f"{_patrol_counts_text(_patrol_checklist())} "
                         "等60秒刷新")
                    time.sleep(60); navigate_to_list(); continue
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
            if not is_live_list(d):
                if batch6_module() is not None:
                    alog("列表页", "巡房清单",
                         "列表没读清 empty_reason=not_read_clear "
                         f"{_patrol_counts_text(_patrol_checklist())}")
                alog("列表页", "查房", "未在列表页，回列表")
                if navigate_to_list() is None:
                    time.sleep(10)
                continue
            import_user_queue()
            _patrol_peer = refresh_patrol_peer()
            _iblocked, _inxt, _ito = patrol_deadline(
                queue, time.time(), CFG["return_lead_s"], peer=_patrol_peer)
            if _iblocked:
                _patrol_interrupt_for_guard()
                continue  # 新导入轮次只按统一有效提前量/低价值门禁/对方认领判断
            if batch6_module() is not None:
                # batch6 6.1/6.3: checklist selection replaces the
                # one-screen first-room filter, tier cooldowns and
                # the special evening flip-scan in this branch;
                # rooms below the fold are merged by flipping.
                rooms = [r for r in rooms if not is_pseudo_room(r[0])
                         and len(r[0]) >= 2 and "没有更多" not in r[0]]
                biz_alert_check()
                _patrol_main_b6(rooms, d)
                continue
            A = CFG["a_rooms"]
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
            cand = None
            biz_alert_check()
            for name, ax, ay in rooms:
                if any(room_key(name) == k and time.time() < v for (k, _dr), v in list(YIELD_SUPPRESS.items())):
                    continue  # 让位后抑制期不立即重选同房同轮
                # 小米关注少, 列表下方是推荐服装店(2026-12-16实测连进随机店浪费):
                # 巡房只进已关注/已知主播名单, 随机推荐房不进; 队列返房走find_in_list不受此限
                if not (is_followed(name) or any(a in name for a in A)): continue
                if any(s in name for s in skip_set) or "正在" in name: continue
                if not is_followed(name): continue  # 只抽已关注名单(2026-12-17用户)
                if room_next_scan(name) > time.time(): continue  # 无图标/非目标冷却期内不重复查
                if COORD is not None and hasattr(COORD, "peer_nobag_until") and COORD.peer_nobag_until(room_key, name, COORD_PEER[0], time.time()) > time.time():
                    continue  # 对方无图标退避共享期内不重复进房查(E批秦磊)
                if COORD is not None and hasattr(COORD, "peer_prize_skip_until") and COORD.peer_prize_skip_until(room_key, name, COORD_PEER[0], time.time()) > time.time():
                    continue  # 对方发现奖品变不抽产品, 本时段双台都不巡这间(2026-12-19用户)
                if COORD is not None and COORD.peer_recently_checked(room_key, name, COORD_PEER[0], time.time(), within=300):
                    continue  # 协同查房去重: 对方300秒内刚查过, 我去别的房
                if known_far_round(name, time.time()): continue  # 本机/对方共享已知远期同房不重复进(Codex五轮)
                cd = 420 if any(a in name for a in A) else 600
                if time.time() - visited_at.get(room_key(name), 0) < cd: continue
                if ay > 1380:
                    continue  # 底行点不到, 等列表滚动后下一轮再看
                cand = (name, ax, ay); break
            if not cand:
                # 本屏有关注房但无可进候选=冷却/排队/对方已查/已访问等
                # 合法等待: 探活只查无响应弹窗, 不强停(2026-12-27用户定)。
                # 真弹窗处理后回列表重扫; 只检查则继续下面翻屏/等待。
                if probe_no_progress(rooms, legit_wait=True):
                    swipes = 0; last_list_sig = None; continue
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

