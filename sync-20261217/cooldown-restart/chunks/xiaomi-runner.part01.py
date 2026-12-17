# xiaomi runner.py part 1/5 (redacted copy, concat in order = ../xiaomi/runner.py)
# -*- coding: utf-8 -*-
"""FudaiRunner v1 (2026-12-13): Windows-local execution loop.
Windows=server/executor, Muse=brain. All actions JSONL-logged on disk.
Modes: readonly (check rooms, never join) / live (join+stay). Config re-read each loop.
"""
import json, time, re, random, datetime, os, sys, hashlib, subprocess, urllib.request, traceback

ROOT = r"C:\fudai-xiaomi"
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

def load_config():
    cfg = {"mode": "readonly", "run_minutes": 10, "max_joins": 3,
           "device": "<LAN-IP-REDACTED>", "bridge": "http://127.0.0.1:8766",
           "return_lead_s": 300, "join_at_s": 180, "icon_wait_s": 30, "all_prizes": False,
           "icon_wait_ordinary_s": 30, "icon_wait_focus_s": 32, "icon_wait_trio_s": 42, "icon_wait_extend_s": 0,
           "a_rooms": ["刘媛媛", "遥发服装", "国岳", "潮爸老刘", "马帅归来", "野区灌注上", "Gik",
                       "陈伯", "旭旭宝宝", "陈泽", "四火姐姐", "孙坚", "富牛牛", "董先生",
                       "小小101", "贾乃亮", "巴图", "彩虹夫妇", "郭小胖", "陈三废", "朱瓜瓜",
                       "琦儿", "王一楠", "广东夫妇", "骆王宇", "罗拉", "秦磊", "张白鸽", "绽家囤货", "高芋芋"],
           "focus_rooms": ["彩虹夫妇", "琦儿", "陈三废", "高芋芋"],
           "skip_rooms": ["森觅美学"]}
    try:
        with open(os.path.join(RUNNER_DIR, "config.json"), encoding="utf-8-sig") as f:
            cfg.update(json.load(f))
    except Exception:
        pass
    return cfg
CFG = load_config()

def load_token():
    t = os.environ.get("BRIDGE_TOKEN")
    if t: return t
    p = os.path.join(RUNNER_DIR, "token.txt")
    if os.path.exists(p):
        return open(p, encoding="utf-8").read().strip()
    # parse from bridge start script (never logged)
    try:
        s = open(r"C:\fudai-xiaomi\bridge\start-bridge.ps1", encoding="utf-8", errors="ignore").read()
        m = re.search(r"BRIDGE_TOKEN\s*=\s*'([^']+)'", s) or re.search(r'BRIDGE_TOKEN\s*=\s*"([^"]+)"', s)
        if m: return m.group(1)
    except Exception:
        pass
    return ""
TOKEN = load_token()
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

def alog(room, action, result, t0=None, **kw):
    t1 = time.time()
    if t0 is None: t0 = t1
    obj = {"ts_start": iso(t0), "ts_end": iso(t1), "dur_ms": int((t1 - t0) * 1000),
           "room": room, "action": action, "result": result, "code_ver": CODE_VER,
           "mode": CFG.get("mode")}
    obj.update(kw)
    _append("actions", obj)
    print(obj["ts_start"], room, action, result, flush=True)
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
stats = {"discovered": 0, "joined": 0, "join_remaining": [], "stay_secs": [], "missed": [], "rounds": []}
visited_at = {}
_last_focus_scroll = {}  # 底行重点房上滑限频: 同房10分钟最多滑一次防打转
panelfail_streak = [0]
nobag_count = {}
nobag_until = {}
# --- 2026-12-15四家审查汇总落地 ---
# 设备唯一操作权: 同一时间只许一个程序操作手机(device_lock.py协议)
sys.path.insert(0, RUNNER_DIR)
try:
    from device_lock import DeviceLock, read_lock, pid_alive
except Exception:
    DeviceLock = None
    read_lock = None
    pid_alive = None
try:
    import display_profile
except Exception:
    display_profile = None
DEVICE_LOCK = DeviceLock("runner") if DeviceLock else None
# 双台协同(2026-12-16用户: 小米华为数据利用起来分工, 不各抽各的)
try:
    import coord as COORD
except Exception:
    COORD = None
COORD_ID = "xiaomi"
COORD_PEER = [None]
COORD_SEEN = set()  # peer batches already imported/handled this process; never re-import
COORD_RECENT = {}
COORD_SHADOW = []  # 对方队列只读影子, 不进可执行queue
COORD_BROWSE_DUE = [0]
_coord_pub_at = [0]
def coord_publish(doing="", force=False):
    if COORD is None or (not force and time.time() - _coord_pub_at[0] < 10):
        return
    _coord_pub_at[0] = time.time()
    try:
        COORD.publish(COORD_ID, queue, GUARD, COORD_RECENT, COORD_BROWSE_DUE[0], doing)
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
        imp = COORD.import_peer_queue(room_key, queue, peer, now, takeover=takeover, seen=COORD_SEEN, followed_rooms=CFG.get("followed_rooms"))
        for q in imp:
            queue.append(q)
            alog(q["room"], "协同", f"对方离线接管 {q.get('prize')} {iso(q['draw'])}开奖记队列 本账号关注={'是' if q.get('followed_known') else '否, 不返房找交对方' if q.get('followed_known') is False else '未知'}")
        # 影子到期未认领生成执行条目(认领在return_to原子判定, 双台生成也只一台返)
        if not takeover:
            for q in COORD_SHADOW:
                if q["draw"] - now > CFG.get("return_lead_s", 180) or q["draw"] - now <= 20:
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
# 重点房双轨退避/非目标冷却状态跨重启持久化(原子写+备份恢复)
ROOM_STATE_PATH = os.path.join(STATE_DIR, "room_state.json")
PRODUCTIVE_FOCUS = {"陈泽", "陈伯", "旭旭宝宝", "彩虹夫妇", "陈三废", "高芋芋", "秦磊", "国岳", "潮爸老刘", "刘媛媛", "孙铱"}  # 有目标产出记录
ZERO_FOCUS = {"琦儿"}  # 零产出/入口未验证: 78次进房0参加, 直接每小时最多查1次
FOCUS_BACKOFF_PRODUCTIVE = [300, 600, 1200, 1800]   # 有产出: 5/10/20/30分钟
FOCUS_BACKOFF_ZERO = [600, 1800, 3600]               # 零产出: 10/30/60分钟
NON_TARGET_COOLDOWN = [900, 1800, 2700]              # 非目标统一: 15/30/45分钟
room_state = {}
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
                  "last_visit", "last_target_at"):
            try:
                cur[f] = max(cur.get(f) or 0, st.get(f) or 0)
            except Exception:
                pass
        if st.get("zero_output"):
            cur["zero_output"] = True
    return merged
def load_room_state():
    global room_state
    for path in (ROOM_STATE_PATH, ROOM_STATE_PATH + ".bak"):
        try:
            room_state = _merge_room_state(json.load(open(path, encoding="utf-8"))); break
        except Exception:
            room_state = {}
    # 琦儿直接60分钟隔离不重新计数: 无历史状态时首次检查也排在1小时后
    for name in ZERO_FOCUS:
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
def _rstate(room):
    rk = room_key(room)
    st = room_state.setdefault(rk, {"name": room, "consecutive_no_icon": 0,
                                    "non_target_streak": 0, "next_scan_at": 0})
    st["name"] = room
    return rk, st
def is_productive_focus(room, st=None):
    if any(a in room for a in ZERO_FOCUS): return False
    if any(a in room for a in PRODUCTIVE_FOCUS): return True
    st = st or room_state.get(room_key(room), {})
    return bool(st.get("last_target_at") and time.time() - st["last_target_at"] < 7 * 86400)
def focus_backoff_s(room, consecutive, st=None):
    """重点房无图标退避纯函数: 有产出5/10/20/30分钟, 零产出10/30/60分钟。"""
    ladder = FOCUS_BACKOFF_PRODUCTIVE if is_productive_focus(room, st) else FOCUS_BACKOFF_ZERO
    return ladder[min(max(consecutive, 1), len(ladder)) - 1]
def non_target_cooldown_s(streak):
    return NON_TARGET_COOLDOWN[min(max(streak, 1), len(NON_TARGET_COOLDOWN)) - 1]
def room_next_scan(room):
    return room_state.get(room_key(room), {}).get("next_scan_at", 0)
def record_no_icon(room, complete=True):
    """完整观察无图标才计数退避; 页面未加载完整(ui_unresolved)不计数, 只2分钟后复查。"""
    rk, st = _rstate(room); now = time.time()
    st["last_visit"] = now
    if not complete:
        st["next_scan_at"] = now + 120
        nobag_until[rk] = st["next_scan_at"]; save_room_state()
        return 120, st.get("consecutive_no_icon", 0)
    st["consecutive_no_icon"] = st.get("consecutive_no_icon", 0) + 1
    nobag_count[rk] = st["consecutive_no_icon"]
    if is_focus(room):
        wait_s = focus_backoff_s(room, st["consecutive_no_icon"], st)
    elif st["consecutive_no_icon"] >= 2:
        wait_s = 900
    else:
        wait_s = 480
    st["next_scan_at"] = now + wait_s
    nobag_until[rk] = st["next_scan_at"]; save_room_state()
    return wait_s, st["consecutive_no_icon"]
def record_icon_found(room):
    rk, st = _rstate(room)
    st["consecutive_no_icon"] = 0; nobag_count[rk] = 0
    st["last_visit"] = time.time(); save_room_state()
def record_target_prize(room, prize):
    """读到目标奖品: 清无图标/非目标计数, 记有产出。"""
    rk, st = _rstate(room)
    st["consecutive_no_icon"] = 0; st["non_target_streak"] = 0
    st["last_target_at"] = time.time(); st["last_prize_type"] = prize
    if st.get("next_scan_at", 0) <= time.time():
        st["next_scan_at"] = 0; nobag_until.pop(rk, None)
    save_room_state()
def record_non_target(room, prize):
    """明确读到非目标奖品: 普通/重点共用15/30/45分钟冷却, 重点房不得绕过。"""
    rk, st = _rstate(room); now = time.time()
    st["non_target_streak"] = st.get("non_target_streak", 0) + 1
    wait_s = non_target_cooldown_s(st["non_target_streak"])
    st["next_scan_at"] = now + wait_s; st["last_prize_type"] = prize
    nobag_until[rk] = st["next_scan_at"]; save_room_state()
    return wait_s, st["non_target_streak"]
# 可能已参加状态持久化: 点击参加前先落盘, 崩溃重启不丢, 绝不因状态不明自动退房
POSSIBLY_JOINED_PATH = os.path.join(STATE_DIR, "possibly_joined.json")
def save_possibly_joined(room, prize, draw_epoch, state="possibly_joined", paid_total=None):
    """落盘并读回核对; 失败返回False, 点击前调用方必须据此不点(Codex P0)。"""
    try:
        if paid_total is None:  # 保留本轮已付/可能已付额度, 重启续守不重复付费(Codex三轮)
            _old = load_possibly_joined() or {}
            paid_total = _old.get("paid_total", 0) if abs(float(_old.get("draw_epoch") or 0) - float(draw_epoch)) < 90 else 0
        _atomic_json(POSSIBLY_JOINED_PATH,
                     {"room": room, "prize": prize, "draw_epoch": draw_epoch,
                      "state": state, "saved_at": time.time(), "paid_total": paid_total})
        v=json.load(open(POSSIBLY_JOINED_PATH, encoding="utf-8"))
        return (v.get("room")==room and abs(float(v.get("draw_epoch") or 0)-float(draw_epoch))<2
                and v.get("paid_total", 0)==paid_total)  # 读回核额度(Codex四轮)
    except Exception:
        return False
def clear_possibly_joined():
    for path in (POSSIBLY_JOINED_PATH, POSSIBLY_JOINED_PATH + ".bak"):
        try: os.remove(path)
        except Exception: pass
def load_possibly_joined():
    for path in (POSSIBLY_JOINED_PATH, POSSIBLY_JOINED_PATH + ".bak"):
        try: return json.load(open(path, encoding="utf-8"))
        except Exception: continue
    return None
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
              "白鸽搬新家了": "张白鸽", "陈三废": "陈三废姐弟"}
# 标题后缀截断变体: 前缀命中即归到同一房(遥发服装降温来.../怡丽丝尔面霜居..等)
ROOM_PREFIX_ALIAS = (("高眭眭", "高芋芋"), ("遥发服装", "遥发服装"), ("怡丽丝尔", "怡丽丝尔"),
                     ("佰澳朗德", "佰澳朗德儿童"), ("百澳朗德", "佰澳朗德儿童"),
                     ("植然方适", "植然方适"), ("宜婴红山茶花", "孙铱"), ("孙铱", "孙铱"), ("国岳", "国岳"), ("刘媛媛", "刘媛媛"), ("琦儿", "琦儿"), ("孙坚", "孙坚"), ("巴图", "巴图"))
def room_key(name):
    # OCR房名变体归一做冷却/去重键: 同房不同读法必须同键, 否则别名绕冷却重复进房。
    # 2026-12-15实测拆键: 1215潮爸老刘/潮爸老刘、遥发服装降温来2万/4万/遥发服装、
    # ELIXI/ELIXIL/ELIXIR、佰澳朗德儿童D/百澳朗德儿童DH、植然方适霸气回归1万。
    k = ocr_fix(str(name)).strip()
    k = re.sub(r"^\d{1,2}月\d{1,2}日?", "", k)          # 日期前缀 12月15日潮爸老刘
    k = re.sub(r"\d{1,2}月\d{1,2}.*$", "", k)           # 日期后缀 琦儿12月15.
    k = re.sub(r"^(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])(?=[\u4e00-\u9fff])", "", k)  # 1215潮爸老刘
    k = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", k)     # 去标点/省略号/括号
    k = k.lower()                                          # 拉丁大小写变体同键
    k = re.sub(r"\d+(?:\.\d+)?万$", "", k)              # 观看人数尾巴 ..2万/4万/1万
    k = re.sub(r"\d{1,2}号$", "", k)                      # 孙铱15号 -> 孙铱
    k = re.sub(r"(?<=[\u4e00-\u9fff])\d+$", "", k)      # 宜婴红山茶花1512/高矮胖瘦1 数字尾巴
    k = re.sub(r"(?<=[\u4e00-\u9fff])[a-z]{1,2}$", "", k)  # 佰澳朗德儿童D/DH 截断拉丁尾巴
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
def is_focus(name):
    # 重点房(2026-12-14 11:03用户定: 彩虹/琦儿/陈三废/高芋芋都有iPhone): 查房优先, 不吃无袋冷却
    rk=room_key(name); return any(rk == room_key(f) for f in CFG.get("focus_rooms", []))  # 精确归一匹配
def is_pseudo_room(name):
    # 观看人数/标题碎片被误读成房名, 点进去其实是旁边真房间且绕过真房冷却重复进房。
    # 2026-12-15实测伪房名: 4万/4048/12月15日/12月151/直插时间：/直损时间：/早8点/阔蓄；双12.年终
    n = str(name).strip()
    return bool(re.fullmatch(r"\d+(\.\d+)?万?", n) or re.fullmatch(r"[xX][cC]\.*", n)
                or re.fullmatch(r"\d{1,2}月\d{1,2}日?\d*", n)
                or re.fullmatch(r"直[播插损]时间[:：]?", n)
                or re.fullmatch(r"(?:早|晚|明早|今晚)?\d{1,2}点(?:开播)?", n)
                or re.search(r"双1[12]|年终大促|年终收官", n))

def save_queue():
    # 与room_state/browse_state共用_atomic_json(重试+直写兜底+不抛异常),
    # 不再自带一份无保护replace(2026-12-15 15:29崩溃根因)
    _atomic_json(os.path.join(STATE_DIR, "queue.json"), queue)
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
def prize_priority(prize):
    # 撞时间优先 iPhone/MacBook(用户规则; 2026-12-14 11:29守红米撞掉彩虹iPhone17)
    _p = _ACCESSORY_RE.sub("", ocr_fix(prize)) if "_ACCESSORY_RE" in globals() else ocr_fix(prize)
    return 0 if re.search(r"iPhone|MacBook|苹果\s*(?:1[678]|Duo)", _p, re.I) else 1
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
def is_target_prize(seg, room=None, txt=""):
    """奖品段是否手机/iPad/MacBook(Codex四轮): 配件段先剥掉再判
    (iPhone17手机壳/华为耳机曾进参加); 陈泽/旭旭宝宝会员红包=iPhone
    只认会员红包标记, 不整房放行(陈伯房洗衣液曾进参加)。"""
    clean = _ACCESSORY_RE.sub("", seg or "")
    if re.search(r"iPhone|iPad|平板|MacBook|苹果\s*(?:1[678]|Duo)|红米|Redmi|(?:小米|华为|荣耀|OPPO|vivo|三星|Samsung|一加|OnePlus|真我|realme)\s*\d|手机(?!壳)", clean, re.I):  # 品牌不能单独当手机(Codex五轮)
        return True
    if room and any(x in str(room) for x in ("陈泽", "旭旭宝宝")) \
       and "会员红包" in (txt or seg or "") \
       and not re.search(r"手机壳|保护壳|保护套|耳机|手环|洗衣液|洗衣凝珠|拍立得", seg or ""):
        return True
    return False
def pick_queue(qs, now, lead=300):
    """队列取舍纯函数: 到返房时间的轮次里, 与最早轮开奖差<180秒的iPhone/MacBook优先"""
    due = [q for q in qs if q["draw"] - now <= lead and q.get("_claim_retry_at", 0) <= now and q.get("followed_known") is not False]
    if not due: return None
    rec = [q for q in due if q.get("_recover_guard")]
    if rec: return min(rec, key=lambda q: q["draw"])  # 重启续守优先(Codex三轮)
    def _pr(q):
        try: return prize_priority(q.get("prize"), q.get("room"))
        except TypeError: return prize_priority(q.get("prize"))
    due = [q for q in due if _pr(q) == 0 or not any(o is not q and _pr(o) == 0 and abs(o["draw"] - q["draw"]) < 180 and o.get("followed_known") is not False for o in qs)]  # 本机接不了的轮不挡(Codex四轮)
    if not due: return None  # 出发前决定撞时间, 不进房后才拦(Codex三轮)
    earliest = min(due, key=lambda q: q["draw"])
    # 只在已到期轮里撞时间取舍(Codex二轮: 未到期iPhone轮不抢175秒普通轮)
    cands = [q for q in due if abs(q["draw"] - earliest["draw"]) < 180]
    return min(cands, key=lambda q: (prize_priority(q.get("prize")), q["draw"]))
def conflict_top(qs, draw_epoch, prize, room=None, peer=None):
    """本机自己队列撞时间iPhone/MacBook轮才让位(Codex四轮): 对方已守/
    已认领或本机未关注接不了的队列轮不挡本机可参加轮。"""
    if prize_priority(prize) == 0: return None
    for q in qs:
        if q.get("followed_known") is False: continue
        if peer is not None and COORD is not None and hasattr(COORD, "peer_claimed") \
           and COORD.peer_claimed(room_key, q.get("room"), q["draw"], peer, time.time()): continue
        if prize_priority(q.get("prize")) == 0 and abs(q["draw"] - draw_epoch) < 180:
            return q
    return None
def known_far_round(name, now):
    """已知同房远期轮(本机队列或对方在线共享影子队列)普通巡房跳过(Codex五轮:
    华为17:00记陈三废17:13:54, 小米17:01又进同房读17:13:53)。与本机队列
    同规则: draw-now>return_lead才跳, 到180秒仍正常竞争接管, 不设整房长冷却。"""
    lead = CFG.get("return_lead_s", 180)
    return any(room_key(q.get("room", "")) == room_key(name) and q.get("draw", 0) - now > lead
               for q in list(queue) + list(COORD_SHADOW))
def queue_str():
    if not queue: return "队列无已知真实开奖"
    q = queue[0]
    return f"{q['room']} {datetime.datetime.fromtimestamp(q['draw']).strftime('%H:%M:%S')}开奖"
def write_status(room, doing, last):
    coord_publish(doing)
    if DEVICE_LOCK is not None and DEVICE_LOCK.held:
        DEVICE_LOCK.heartbeat(guard_state=GUARD)
    try:
        with open(os.path.join(STATE_DIR, "status-now.json"), "w", encoding="utf-8") as f:
            json.dump({"ts": iso(), "room": room, "doing": doing, "last": last, "guard": GUARD,
                       "queue_next": queue_str(), "queue": queue, "shadow_queue": COORD_SHADOW, "stats": stats,
                       "mode": CFG.get("mode"), "code_ver": CODE_VER}, f, ensure_ascii=False, indent=1)
    except Exception:
        pass

def _req(path, data=None, timeout=15):
    # 单步超时上限15秒(2026-12-14 12:25停更): 读屏正常3-8秒, 点按/滑动<2秒;
    # 旧40秒让单步卡住最长拖40秒、读屏重试拖124秒, 队列轮次直接过期
    r = urllib.request.Request(BASE + path,
        data=json.dumps(data).encode() if data else None,
        headers={"X-Token": TOKEN, "Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=timeout) as f:
        b = f.read()
        return json.loads(b) if b[:1] == b"{" else b

def ocr():
    t0 = time.time(); last = None
    for i in range(3):
        try:
            d = _req("/ocr")
            _ocr_seq[0] += 1
            _append("ocr-raw", {"seq": _ocr_seq[0], "ts": iso(), "dur_ms": int((time.time()-t0)*1000),
                                "lines": d.get("lines", []),
                                "shot_ms": d.get("shot_ms"), "ocr_ms": d.get("ocr_ms")})