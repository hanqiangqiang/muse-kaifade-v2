# -*- coding: utf-8 -*-
"""iPhoneRunner v2 合并版 (2026-12-18 总协调裁决): 以B套runner/iphone_runner.py为底
(实测坐标/180/180/等图标30/32/42/看板格式/协同认领), 合并A套单操作者锁/
插拔watchdog/亮度最低, 并按御四家速度结论补P0: 毫秒计时、两级守房锁
(进候选房锁+已参加/状态不明不可逆锁)、截图frame/hash过期不点。
A套根目录runner.py已退役为拒绝桩(代码在git a4060e0), 只许本文件操作iPhone。
Windows本地状态机, 复用华为runner项目逻辑。
路线: 关注页顶部直播中寻访(只抽已关注) -> 进房等图标 -> 点福袋读奖品/真实倒计时
 -> >180记队列巡房 / <=180参加(评论自己发送,粉丝团补齐,三人要钻石付)
 -> 房内关面板再点福袋核验 -> 成功截图 -> 守房到开奖绝不退房。
判断全在Windows本地(截图+RapidOCR), 不靠慢传图编坐标。
记录: C:\\fudai-iphone\\logs\\actions-YYYYMMDD.jsonl + state\\status-now.json + shots\\
      与华为同格式供看板(board_preprocess)读取。
护栏: 参加尝试即落盘 possibly_joined; guard期间禁止session重建/home/back/滑动退出/导航tap。
      单会话复用(waitForQuiescence=False); 会话只在非guard且失效时重建。
"""
import base64, hashlib, io, json, os, re, sys, time, datetime, urllib.request, traceback, ctypes

ROOT = r"C:\fudai-iphone"
LOG_DIR = os.path.join(ROOT, "logs"); STATE_DIR = os.path.join(ROOT, "state")
SHOT_DIR = os.path.join(ROOT, "shots"); RUNNER_DIR = os.path.join(ROOT, "runner")
for d in (LOG_DIR, STATE_DIR, SHOT_DIR, RUNNER_DIR):
    os.makedirs(d, exist_ok=True)
WDA = "http://127.0.0.1:8100"
DOUYIN = "com.ss.iphone.ugc.Aweme"
TRIO = ("陈泽", "陈伯", "旭旭宝宝")
FOCUS_ORDER = ["陈泽", "陈伯", "旭旭宝宝", "彩虹夫妇", "琦儿", "陈三废姐弟", "高芋芋",
               "秦磊", "国岳", "潮爸老刘", "刘媛媛", "贾乃亮", "孙坚", "巴图"]
FOLLOWED = FOCUS_ORDER + ["孙铱", "四火姐姐", "董先生", "小小101", "遥发服装", "马帅归来",
                          "富牛牛", "郭小胖", "朱瓜瓜", "王一楠", "广东夫妇", "骆王宇",
                          "罗拉密码", "张白鸽", "绽家囤货", "明道18号", "你的闪嫂"]
CFG = {"mode": "live", "return_lead_s": 180, "join_at_s": 180, "all_prizes": False,
       "icon_wait_ordinary_s": 30, "icon_wait_focus_s": 32, "icon_wait_trio_s": 42, "icon_wait_extend_s": 0,
       "organize_start": "03:00", "organize_end": "08:00",
       "skip_rooms": ["森觅美学"], "focus_rooms": FOCUS_ORDER, "followed_rooms": FOLLOWED,
       "run_minutes": 10080}
for _cfgp in (os.path.join(ROOT, "config.json"), os.path.join(RUNNER_DIR, "config.json")):
    try:
        CFG.update(json.load(open(_cfgp, encoding="utf-8-sig"))); break
    except Exception:
        continue
sys.path.insert(0, r"C:\fudai\runner")
try:
    import coord as COORD
except Exception:
    COORD = None

def now_dt(): return datetime.datetime.now().astimezone()
def iso(t=None):
    return datetime.datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds") if t else now_dt().isoformat(timespec="seconds")
def day(): return now_dt().strftime("%Y%m%d")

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
    organize_wait=整理阶段不巡房/不参加新轮/不返房, 待命到organize_end自动恢复。"""
    if not in_organize_window(dt, cfg):
        return "allow"
    now_epoch = time.time() if now_epoch is None else now_epoch
    for st in (guard, pj):
        try:
            if st and float(st.get("draw_epoch") or 0) > now_epoch:
                return "guard_finish"
        except Exception:
            pass
    return "organize_wait"
CODE_VER = hashlib.sha256(open(os.path.abspath(__file__), "rb").read()).hexdigest()[:8]

queue = []
GUARD = None
stats = {"discovered": 0, "joined": 0, "join_remaining": [], "stay_secs": [], "missed": [], "rounds": []}
visited_at = {}
nobag_until = {}
LAST_PANEL_SLOT = None
CANDIDATE = None   # 一级锁: 已进候选房未参加, 禁回主屏/切应用/重启巡房/watchdog接管
FRAME = {"id": 0, "hash": "", "ts": 0.0}  # 截图帧: 过期不点

# ---------- 记录(同华为格式) ----------
def _append(name, obj):
    line = json.dumps(obj, ensure_ascii=False, default=str) + "\n"
    path = os.path.join(LOG_DIR, f"{name}-{day()}.jsonl")
    for delay in (0, 0.1, 0.3, 0.8):
        if delay: time.sleep(delay)
        try:
            with open(path, "a", encoding="utf-8") as f: f.write(line)
            return True
        except OSError:
            continue
    print("LOG_WRITE_FAILED", name, line.strip(), flush=True)
    return False

def alog(room, action, result, t0=None, **kw):
    t1 = time.time()
    if t0 is None: t0 = t1
    obj = {"ts_start": iso(t0), "ts_end": iso(t1), "dur_ms": int((t1 - t0) * 1000),
           "room": room, "action": action, "result": result, "code_ver": CODE_VER,
           "mode": CFG.get("mode"), "device": "iphone"}
    obj.update(kw)
    _append("actions", obj)
    print(obj["ts_start"], room, action, result, flush=True)
    write_status(room, action, result)
    return obj

def queue_str():
    if not queue: return "队列无已知真实开奖"
    q = queue[0]
    return f"{q['room']} {datetime.datetime.fromtimestamp(q['draw']).strftime('%H:%M:%S')}开奖"

_pub_at = [0]
def write_status(room, doing, last):
    try:
        with open(os.path.join(STATE_DIR, "status-now.json"), "w", encoding="utf-8") as f:
            json.dump({"ts": iso(), "room": room, "doing": doing, "last": last, "guard": GUARD,
                       "queue_next": queue_str(), "queue": queue, "shadow_queue": [],
                       "stats": stats, "mode": CFG.get("mode"), "code_ver": CODE_VER},
                      f, ensure_ascii=False, indent=1)
    except Exception:
        pass
    if COORD is not None and time.time() - _pub_at[0] >= 10:
        _pub_at[0] = time.time()
        try:
            COORD.publish("iphone", queue, GUARD, visited_at, 0, doing, nobag=dict(nobag_until))
        except Exception:
            pass

def _atomic_json(path, obj):
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f: json.dump(obj, f, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass

def save_queue(): _atomic_json(os.path.join(STATE_DIR, "queue.json"), queue)
def load_queue():
    global queue
    try:
        q = json.load(open(os.path.join(STATE_DIR, "queue.json"), encoding="utf-8"))
        queue = [x for x in q if x.get("draw", 0) > time.time() + 20]
    except Exception:
        queue = []

PJ_PATH = os.path.join(STATE_DIR, "possibly_joined.json")
def save_pj(room, prize, draw_epoch, state="possibly_joined", paid_total=None):
    _atomic_json(PJ_PATH, {"room": room, "prize": prize, "draw_epoch": draw_epoch,
                           "state": state, "paid_total": paid_total, "ts": iso()})
def clear_pj():
    try: os.remove(PJ_PATH)
    except Exception: pass
def load_pj():
    try: return json.load(open(PJ_PATH, encoding="utf-8"))
    except Exception: return None

# ---------- 单操作者锁 + 两级守房锁 ----------
OP_LOCK = os.path.join(STATE_DIR, "operator-lock.json")
def _pid_alive(pid):
    try:
        pid = int(pid)
        if pid <= 0: return False
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED
        if h:
            ctypes.windll.kernel32.CloseHandle(h); return True
        return False
    except Exception:
        return False
def acquire_operator_lock():
    try:
        old = json.load(open(OP_LOCK, encoding="utf-8"))
    except Exception:
        old = {}
    if old.get("pid") and int(old["pid"]) != os.getpid() and _pid_alive(old["pid"]):
        print(f"REFUSE second operator: lock held by pid={old.get('pid')} owner={old.get('owner')} since={old.get('since')}", flush=True)
        return False
    _atomic_json(OP_LOCK, {"pid": os.getpid(), "owner": "merged-single-operator",
                           "session": "b358a3ca-d117-4760-a223-16db5db69493",
                           "since": iso(), "note": "single operator; other windows read-only"})
    return True
def release_operator_lock():
    try:
        old = json.load(open(OP_LOCK, encoding="utf-8"))
        if int(old.get("pid") or 0) == os.getpid():
            os.remove(OP_LOCK)
    except Exception:
        pass
def irreversible_lock_active():
    """二级锁: 已参加/状态不明且未开奖(pj落盘), 覆盖一切导航/接管。"""
    pj = load_pj()
    return bool(pj and pj.get("draw_epoch", 0) > time.time())
def nav_forbidden():
    return GUARD is not None or irreversible_lock_active()

# ---------- 纯逻辑(复用华为runner, 坐标无关部分) ----------
def ocr_fix(txt):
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

ROOM_ALIAS = {"陈三废": "陈三废姐弟", "陈伯全能王": "陈伯", "罗拉": "罗拉密码"}
ROOM_PREFIX_ALIAS = (("高眭眭", "高芋芋"), ("遥发服装", "遥发服装"), ("孙铱", "孙铱"),
                     ("国岳", "国岳"), ("刘媛媛", "刘媛媛"), ("琦儿", "琦儿"), ("孙坚", "孙坚"),
                     ("巴图", "巴图"), ("贾乃亮", "贾乃亮"), ("彩虹夫妇", "彩虹夫妇"),
                     ("旭旭宝宝", "旭旭宝宝"), ("陈泽", "陈泽"), ("陈伯", "陈伯"),
                     ("小小101", "小小101"), ("秦磊", "秦磊"), ("潮爸老刘", "潮爸老刘"))
def room_key(name):
    k = ocr_fix(str(name)).strip()
    k = re.sub(r"^\d{1,2}月\d{1,2}日?", "", k)
    k = re.sub(r"\d{1,2}月\d{1,2}.*$", "", k)
    k = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", k).lower()
    k = re.sub(r"\d+(?:\.\d+)?万$", "", k)
    k = re.sub(r"\d{1,2}号$", "", k)
    k = re.sub(r"(?<=[\u4e00-\u9fff])\d+$", "", k)
    if k in ROOM_ALIAS: return ROOM_ALIAS[k]
    for prefix, canon in ROOM_PREFIX_ALIAS:
        if k.startswith(prefix.lower()): return canon
    return k or str(name)

def canon(name):
    k = room_key(name)
    for f in CFG["followed_rooms"]:
        if room_key(f) == k: return f
    return name
def is_followed(name):
    return any(room_key(name) == room_key(f) for f in CFG["followed_rooms"])
def is_focus(name):
    return any(room_key(name) == room_key(f) for f in CFG["focus_rooms"])
def is_trio(name): return canon(name) in TRIO
def focus_rank(name):
    c = canon(name)
    return FOCUS_ORDER.index(c) if c in FOCUS_ORDER else 99

_ACCESSORY_RE = re.compile(r"(?:iPhone|iPad|MacBook|华为|小米|苹果|红米|Redmi|OPPO|vivo|三星|Samsung|荣耀|一加|OnePlus|真我|realme)[^，。；]{0,24}?(?:手机壳|保护壳|保护套|耳机|手环|充电器|数据线|钢化膜|支架|表带)", re.I)
def normalize_prize_text(txt):
    t = ocr_fix(txt or "")
    t = re.sub(r"苹果\s*\d{1,2}[:：]\d{2}\s*(1[678]|Duo|Pro)", r"苹果\1", t, flags=re.I)
    t = re.sub(r"(iPhone)\s*\d{1,2}[:：]\d{2}\s*(1[678])", r"\1\2", t, flags=re.I)
    return t
def is_target_prize(seg, room=None, txt=""):
    clean = _ACCESSORY_RE.sub("", normalize_prize_text(seg or ""))
    if re.search(r"iPhone|iPad|平板|MacBook|苹果\s*(?:1[678]|Duo|Air|Pro|Max)|红米|Redmi|(?:小米|华为|荣耀|OPPO|vivo|三星|Samsung|一加|OnePlus|真我|realme)\s*\d|手机(?!壳)", clean, re.I):
        return True
    if room and is_trio(room) and "会员红包" in (txt or seg or "") \
       and not re.search(r"手机壳|保护壳|耳机|手环|洗衣液|洗衣凝珠|拍立得", seg or ""):
        return True  # 三人会员红包=iPhone(用户定)
    return False
def classify_panel(txt, seg="", room=None):
    t = normalize_prize_text(txt or ""); sg = normalize_prize_text(seg or "")
    has_bag = any(k in t for k in ("福袋奖品", "超级福袋", "人已参加", "参与条件", "一键发表评论", "去发表评论", "福袋"))
    discount = bool(re.search(r"满\s*\d+\s*钻\s*减\s*\d+\s*钻", t)
                    or ("会员红包" in t and re.search(r"[Vv]?满\s*\d+|减\s*\d+\s*钻", t)))
    if discount and not has_bag: return "discount"
    if is_target_prize(sg, room, t): return "target"
    if has_bag and sg.strip() and re.search(r"手机壳|保护壳|耳机|洗衣|拍立得|凝珠", sg, re.I):
        return "nontarget"
    return "uncertain"
def prize_priority(prize, room=None):
    if room and is_trio(room): return 0
    p = _ACCESSORY_RE.sub("", ocr_fix(prize or ""))
    return 0 if re.search(r"iPhone|MacBook|苹果\s*(?:1[678]|Duo)", p, re.I) else 1
def prize_of(txt):
    txt = normalize_prize_text(txt)
    m = re.search(r"(iPhone\s*\d*\s*(?:Pro\s*Max|Pro|Max)?|iPad[^\s]*|MacBook[^\s]*|苹果\s*(?:Duo|1[678])\s*(?:pro\s*max|pro|max)?[^\s]*|红米[^\s，。]*)", txt, re.I)
    return m.group(1).strip() if m else txt[:40]
def diamond_fee(txt):
    t = re.sub(r"总\s*\d+\s*钻(?:石)?", "", txt or "")
    t = re.sub(r"满\s*\d+\s*钻\s*减\s*\d+\s*钻", "", t)
    ms = [int(x) for x in re.findall(r"(\d+)\s*钻(?:石)?", t)]
    return max(ms) if ms else None
def pick_queue(qs, now, lead=180):
    due = [q for q in qs if q["draw"] - now <= lead and q.get("_claim_retry_at", 0) <= now]
    if not due: return None
    earliest = min(due, key=lambda q: q["draw"])
    cands = [q for q in due if abs(q["draw"] - earliest["draw"]) < 180]
    return min(cands, key=lambda q: (prize_priority(q.get("prize"), q.get("room")), q["draw"]))

FAN_KEYS = ["加入粉丝团", "点亮粉丝团", "点亮粉丝灯牌", "点亮灯牌", "加入购物粉丝团"]
COMMENT_KEYS = ["一键发表评论", "去发表评论", "发送评论", "发表评论"]
def btn_kind(text):
    if any(k in text for k in FAN_KEYS): return "fan"
    if any(k in text for k in COMMENT_KEYS): return "comment"
    return "other"
def panel_pending_tasks(panel_txt, line_texts):
    txt = panel_txt or ""; tasks = []
    if any(any(k in t for k in FAN_KEYS) and "已达成" not in t for t in line_texts): tasks.append("fan")
    if any(any(k in t for k in COMMENT_KEYS) and "已达成" not in t for t in line_texts): tasks.append("comment")
    if "fan" in tasks and re.search(r"(?:点亮粉丝团|加入粉丝团|点亮粉丝灯牌|点亮灯牌|加入购物粉丝团)\s*已达成", txt):
        tasks.remove("fan")
    if "comment" in tasks and re.search(r"(?:发送评论|发表评论)[^未]{0,12}已达成", txt):
        tasks.remove("comment")
    if tasks and "未达成" not in txt and txt.count("已达成") >= len(tasks):
        tasks = []
    if any("参与抽奖" in t for t in line_texts): tasks.append("other")
    return tasks
def join_confirmed(panel_txt, full_txt, line_texts):
    if ("已参与" in full_txt or "参与成功" in full_txt) and not panel_pending_tasks(panel_txt, line_texts):
        return True
    if any(k in panel_txt for k in ("任务已完成", "等待开奖", "任务完成")) \
       and not panel_pending_tasks(panel_txt, line_texts):
        return True
    if ("未达成" not in panel_txt and panel_txt.count("已达成") >= 1
            and ("参与条件" in panel_txt or "人已参加" in panel_txt)
            and not panel_pending_tasks(panel_txt, line_texts)):
        return True
    return False

# ---------- WDA适配层 ----------
class WDAClient:
    def __init__(self):
        self.sid = None  # 不复用旧会话文件: 可能绑在设置等别的App(22:48实测点按落设置)
    def call(self, method, path, body=None, timeout=20):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(WDA + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    def status(self):
        try:
            return self.call("GET", "/status", timeout=8).get("value", {}).get("ready") is True
        except Exception:
            return False
    def ensure_session(self, allow_create=True, bundle=None):
        if self.sid:
            return self.sid  # 会话与前台App无关, 切App走launch不重建(重建易挂)  # 本进程内复用; 启动时已新建绑抖音会话(activeAppInfo旧版WDA 404不用)
        if not allow_create:
            return None
        if nav_forbidden():
            raise RuntimeError("守房锁期间禁止新建session(会拉前台退房)")
        if CANDIDATE is not None and (bundle or DOUYIN) != DOUYIN:
            raise RuntimeError("候选房锁期间禁止切应用")
        # 先绑设置建会话(实测2.5s)+关waitForQuiescence, 再launch目标App;
        # 直接绑抖音建会话等静止频繁挂死(抖音视频/闪退弹窗), appium:前缀被旧WDA忽略。
        target = bundle or DOUYIN
        s = self.call("POST", "/session", {"capabilities": {"alwaysMatch": {
            "bundleId": "com.apple.Preferences", "shouldTerminateApp": False,
            "waitForQuiescence": False}}}, timeout=45)
        self.sid = s.get("sessionId") or s.get("value", {}).get("sessionId")
        try:
            self.call("POST", f"/session/{self.sid}/appium/settings",
                      {"settings": {"waitForIdleTimeout": 0, "animationCoolOffTimeout": 0}}, timeout=10)
        except Exception:
            pass
        self.bundle = None
        if target != "com.apple.Preferences":
            try:
                self.call("POST", f"/session/{self.sid}/wda/apps/launch",
                          {"bundleId": target}, timeout=45)
            except Exception:
                # sid保留(绑设置会话本身有效), bundle未知; 上层等ready后用同一sid重试launch,
                # 不弃sid重建(在途请求未完重建必堵)。残留状态=bundle None可查。
                raise
            time.sleep(2)
        self.bundle = target
        try: open(r"C:\iphone-wda\session.txt", "w").write(self.sid or "")
        except Exception: pass
        return self.sid
    def screenshot_png(self):
        # 读屏切tidevice开发者截图(不依赖WDA会话, 23:25实测1.28s);
        # WDA截图5分钟成功率50%周期挂死, 只作兜底。WDA只管点按。
        import subprocess
        out = os.path.join(SHOT_DIR, "tidevice-shot.png")
        try:
            r = subprocess.run([os.path.join(ROOT, "venv", "Scripts", "python.exe"),
                                "-m", "tidevice", "screenshot", out],
                               capture_output=True, timeout=15)
            data = open(out, "rb").read()
            if r.returncode == 0 and len(data) > 10000:
                return data
            raise RuntimeError("tidevice screenshot rc=%s size=%s" % (r.returncode, len(data)))
        except Exception:
            d = self.call("GET", "/screenshot", timeout=6)
            return base64.b64decode(d["value"])
    def wait_ready(self, secs=60):
        """超时后等WDA把在途请求做完(status恢复)才许弃会话/发新请求;
        在途未完就弃sid重建=新请求全堵死(07:56/08:06实测挂死循环)。"""
        end = time.time() + secs
        while time.time() < end:
            if self.status():
                return True
            time.sleep(3)
        return False
    def launch(self, bundle=DOUYIN):
        """闪退回主屏后拉起抖音(非guard/非候选房才可)。"""
        if nav_forbidden() or CANDIDATE is not None:
            raise RuntimeError("守房/候选房锁期间禁止拉起应用")
        sid = self.ensure_session()
        r = self.call("POST", f"/session/{sid}/wda/apps/launch",
                      {"bundleId": bundle}, timeout=45)
        self.bundle = bundle
        return r
    def tap(self, x, y, dur=80):
        # 2026-12-19实测: 抖音内touchAndHold要约21s才返回并成功跳转(07:56关注tab),
        # 设置页0.7s。旧timeout=20客户端先放弃+弃sid重建会话, WDA仍忙于点按,
        # 新请求全堵死(status也超时)形成挂死循环。改timeout=45等它完成;
        # 超时不弃会话不重试, 等status恢复再由上层读屏确认落点。
        sid = self.ensure_session(allow_create=not nav_forbidden())
        try:
            return self.call("POST", f"/session/{sid}/wda/touchAndHold",
                             {"x": int(x), "y": int(y),
                              "duration": max(0.05, dur / 1000.0)}, timeout=45)
        except Exception:
            for _ in range(6):
                if self.status():
                    break
                time.sleep(5)
            raise
    def swipe(self, x1, y1, x2, y2, dur=300):
        if nav_forbidden():
            raise RuntimeError("守房锁期间禁止滑动退出")
        sid = self.ensure_session()
        try:
            return self.call("POST", f"/session/{sid}/wda/dragfromtoforduration",
                             {"fromX": int(x1), "fromY": int(y1),
                              "toX": int(x2), "toY": int(y2),
                              "duration": max(0.3, dur / 1000.0)}, timeout=45)
        except Exception as e:
            if isinstance(e, (TimeoutError,)) or "timed out" in str(e).lower():
                # drag在途未完: 立刻发actions兜底=弃在途请求同tap旧bug, 等ready后抛给上层读屏确认
                self.wait_ready(60)
                raise
            steps = [{"type": "pointerMove", "duration": 0, "x": int(x1), "y": int(y1)},
                     {"type": "pointerDown", "button": 0},
                     {"type": "pause", "duration": 120}]
            for i in range(1, 7):
                steps.append({"type": "pointerMove", "duration": max(40, dur // 6),
                              "x": int(x1 + (x2 - x1) * i / 6),
                              "y": int(y1 + (y2 - y1) * i / 6)})
            steps.append({"type": "pointerUp", "button": 0})
            return self.call("POST", f"/session/{sid}/actions", {"actions": [{
                "type": "pointer", "id": "f1", "parameters": {"pointerType": "touch"},
                "actions": steps}]}, timeout=15)
    def keys(self, text):
        sid = self.ensure_session(allow_create=not nav_forbidden())
        return self.call("POST", f"/session/{sid}/wda/keys", {"value": [text]}, timeout=15)

wda = WDAClient()
_ocr = None
def ocr_engine():
    global _ocr
    if _ocr is None:
        from rapidocr_onnxruntime import RapidOCR
        _ocr = RapidOCR()
    return _ocr

def read_screen(save_name=None):
    """截图+本地识图, 坐标为逻辑414x896。返回dict(lines,txt,png,ts)。"""
    t0 = time.time()
    png = wda.screenshot_png()
    from PIL import Image
    im = Image.open(io.BytesIO(png)).convert("RGB")
    if im.width != 414:
        im = im.resize((414, 896))
    buf = io.BytesIO(); im.save(buf, format="JPEG", quality=88)
    result, _ = ocr_engine()(buf.getvalue())
    lines = [{"text": t, "score": round(float(s), 3),
              "x": int(sum(p[0] for p in box) / 4), "y": int(sum(p[1] for p in box) / 4)}
             for box, t, s in (result or [])]
    if save_name:
        try: im.save(os.path.join(SHOT_DIR, save_name), quality=85)
        except Exception: pass
    FRAME["id"] += 1
    FRAME["hash"] = hashlib.sha256(png).hexdigest()[:16]
    FRAME["ts"] = t0
    return {"lines": lines, "txt": " ".join(l["text"] for l in lines),
            "png": png, "ts": t0, "dur_ms": int((time.time() - t0) * 1000),
            "frame_id": FRAME["id"], "frame_hash": FRAME["hash"]}
def read_safe(save_name=None):
    try: return read_screen(save_name)
    except Exception as e:
        alog("通道", "读屏失败", f"{type(e).__name__}: {e}")
        return None
def texts(d): return [l["text"] for l in d["lines"]] if d else []
def frame_fresh(d, max_age_s=5.0):
    """截图过期不点: 帧龄超限或非最新帧拒绝据此点按。"""
    if not d: return False
    return (time.time() - d.get("ts", 0) <= max_age_s
            and d.get("frame_id") == FRAME["id"])
def dismiss_crash_popup(d, room="列表页"):
    """闪退异常提示: 点取消(不自动点优化程序, 御四家结论/裁决)。返回True已处理。"""
    if not d:
        return False
    if "电量" in d["txt"] and ("不足" in d["txt"] or "仅剩" in d["txt"]):
        hit = [l for l in d["lines"] if l["text"].strip() == "关闭"]
        if hit and frame_fresh(d):
            alog(room, "低电量弹窗", "点关闭")
            wda.tap(hit[0]["x"], hit[0]["y"]); time.sleep(1.5)
            return True
        return False
    if "异常提示" not in d["txt"]:
        return False
    hit = [l for l in d["lines"] if l["text"].strip() == "优化程序"] or \
          [l for l in d["lines"] if l["text"].strip() == "取消"]
    if hit and frame_fresh(d):
        alog(room, "闪退弹窗", f"点{hit[0]['text'].strip()}(用户22:19授权优化) frame={d.get('frame_id')} hash={d.get('frame_hash')}")
        wda.tap(hit[0]["x"], hit[0]["y"]); time.sleep(2)
        return True
    alog(room, "闪退弹窗", f"未找到取消/帧过期, 不乱点 文字={d['txt'][:120]}")
    return False
def find(d, keys, ymin=0, ymax=9999):
    return [l for l in (d["lines"] if d else [])
            if ymin <= l["y"] <= ymax and any(k in l["text"] for k in keys)]

# ---------- 页面判断(iPhone 414x896实测布局) ----------
def page_kind(d):
    if not d: return "unknown"
    tx = d["txt"]
    if "福袋" in tx and ("人已参加" in tx or "参与条件" in tx or "去发表评论" in tx
                         or "一键发表评论" in tx or "任务已完成" in tx):
        return "panel"
    if "我的关注" in tx and "已关注" in tx:
        return "follow_list"
    # 设置页(07:07实测卡死: 判unknown无入口循环): Apple ID/飞行模式等设置项
    if ("Apple" in tx and ("iCloud" in tx or "媒体与购买" in tx)) or \
       ("飞行模式" in tx and "无线局域网" in tx) or \
       ("设置" in tx and "通知" in tx and "勿扰模式" in tx):
        return "settings"
    # 主屏: 一堆App图标名且无抖音底栏
    if sum(k in tx for k in ("美团", "淘宝", "钉钉", "企业微信", "高德地图", "微博")) >= 3 \
       and not any(l["text"] == "首页" and l["y"] > 800 for l in d["lines"]):
        return "home_screen"
    top_tabs = any(k in tx for k in ("直播", "关注", "推荐")) and \
        any(l["y"] < 100 for l in d["lines"])
    bottom = any(l["text"] in ("首页", "朋友", "消息", "我") and l["y"] > 800 for l in d["lines"])
    avatars = [l for l in d["lines"] if 140 < l["y"] < 200]
    if top_tabs and bottom and len(avatars) >= 3 and ("直播中" in tx or "狂欢季" in tx):
        return "follow_feed"
    if any(k in tx for k in ("说点什么", "购物", "粉丝团")) or \
       (find(d, ["福袋"], 80, 220) and not bottom):
        return "room"
    if bottom:
        return "feed"
    return "unknown"

def panel_text(d):
    lines = [l for l in d["lines"] if l["y"] > 480]
    return " ".join(l["text"] for l in lines), lines

def find_cd(d):
    """倒计时只认面板区MM:SS(+倒计时/后开奖语义), 复用华为口径适配y>480。"""
    txt, _ = panel_text(d)
    m = re.search(r"(\d{1,2})\s*分\s*(\d{1,2})\s*秒\s*后\s*开奖", txt)
    if m:
        v = int(m.group(1)) * 60 + int(m.group(2))
        if 0 < v <= 1200: return v
    m = re.search(r"(?<![\d:：])(\d{1,2})\s*[:：]\s*(\d{2})[\s）)]{0,3}(?:后开奖|倒计时)", txt)
    if m:
        v = int(m.group(1)) * 60 + int(m.group(2))
        if 0 < v <= 1200: return v
    if "倒计时" in txt or "人已参加" in txt:
        # iPhone面板: 左侧大字00:07 + 下方倒计时; 取面板区第一个MM:SS
        for l in sorted(d["lines"], key=lambda x: x["y"]):
            if l["y"] <= 480: continue
            m = re.fullmatch(r"(\d{1,2})[:：](\d{2})", l["text"].strip())
            if m:
                v = int(m.group(1)) * 60 + int(m.group(2))
                if 0 < v <= 1200: return v
    return None

def icon_hits(d):
    """左上角福袋图标: 倒计时/待参与文字在y90-200,x<180(iPhone实测图标约(60,120))。"""
    return [l for l in d["lines"] if 85 < l["y"] < 210 and l["x"] < 200 and
            ("待参与" in l["text"] or "已参与" in l["text"] or
             re.fullmatch(r"\d{1,2}[:：]\d{2}", l["text"].strip()))]

# ---------- 导航 ----------
def goto_follow_feed():
    """到关注页顶部直播中一排。guard期间绝不调用。"""
    if nav_forbidden() or CANDIDATE is not None: return None
    # 07:07根因: sid已存在时ensure_session直接返回不拉抖音, 手机停设置/主屏循环unknown。
    # 进导航先明确launch抖音; launch失败则弃旧会话重建(绑设置建会话+launch抖音)。
    _goto_deadline = time.time() + 240  # 状态机总出口: 8次x(launch45+tap45)无上限曾挂6分钟
    try:
        wda.launch(); time.sleep(3)
    except Exception as e:
        alog("列表页", "回关注页", f"拉起抖音失败 {e}, 等ready后重建会话")
        if not wda.wait_ready(60):
            alog("列表页", "回关注页", "等ready60秒未恢复, 本轮导航退出不弃在途会话")
            return None
        wda.sid = None
        try:
            wda.ensure_session(); time.sleep(2)
        except Exception as e2:
            alog("列表页", "回关注页", f"重建会话失败 {e2}")
            if recover_wda():
                wda.sid = None
                try: wda.ensure_session(); time.sleep(2)
                except Exception as e3: alog("列表页", "回关注页", f"恢复后建会话仍失败 {e3}")
    fails = 0
    for attempt in range(8):
        if time.time() > _goto_deadline:
            alog("列表页", "回关注页", "导航总时限240秒到, 退出本轮巡房")
            return None
        d = read_safe()
        if d is None:
            fails += 1
            if fails >= 2 and not wda.status():
                recover_wda(); fails = 0
                try: wda.ensure_session(); time.sleep(2)
                except Exception: pass
            time.sleep(2); continue
        if dismiss_crash_popup(d):
            try: wda.launch(); time.sleep(3)
            except Exception: pass
            continue
        kind = page_kind(d)
        alog("列表页", "回关注页", f"attempt{attempt} 页面{kind} 文字={d['txt'][:100]}")
        if kind == "follow_feed":
            # 确认在关注tab: 头像排存在即可; 点关注tab坐标237,72仅当不在关注时
            return d
        if kind == "room" or kind == "panel":
            wda.tap(392, 62); time.sleep(1.5); continue  # 房内X退房(未参加才走这里)
        if kind == "follow_list":
            home = [l for l in d["lines"] if l["text"] == "首页" and l["y"] > 800]
            if home:
                wda.tap(home[0]["x"], home[0]["y"])
            else:
                wda.tap(24, 62)   # 返回
            time.sleep(1.5); continue
        # feed/unknown: 先点首页再点关注tab(OCR定位优先, 固定坐标兜底)
        hit = [l for l in d["lines"] if l["text"] == "关注" and l["y"] < 100]
        if hit:
            wda.tap(hit[0]["x"], hit[0]["y"]); time.sleep(1.5); continue
        if any("关注" in l["text"] and "推荐" in l["text"] and l["y"] < 100 for l in d["lines"]):
            wda.tap(237, 72); time.sleep(1.5); continue  # 顶部tab被OCR合并成一行, 关注tab实测坐标
        hit = [l for l in d["lines"] if l["text"] == "首页" and l["y"] > 800]
        if hit:
            wda.tap(hit[0]["x"], hit[0]["y"]); time.sleep(1.5); continue
        # settings/home_screen/unknown: 不在抖音内, 拉起抖音; 连败2次弃旧会话重建
        alog("列表页", "回关注页", f"页面{kind}不在抖音, 拉起抖音重试 文字={d['txt'][:120]}")
        try:
            wda.launch(); time.sleep(3)
        except Exception as e:
            alog("列表页", "回关注页", f"拉起抖音异常 {e}, 等ready后重建会话")
            if not wda.wait_ready(60):
                alog("列表页", "回关注页", "等ready未恢复, 导航退出不弃在途会话")
                return None
            wda.sid = None
            try: wda.ensure_session(); time.sleep(2)
            except Exception: time.sleep(2)
        else:
            if attempt >= 3 and kind in ("settings", "home_screen"):
                # launch报成功但页面没变(旧会话失效假成功): 重建会话再拉
                wda.sid = None
                try: wda.ensure_session(); time.sleep(2)
                except Exception: pass
    return None

def list_live_rooms(d):
    """关注页顶部头像排: 名字y165-200, 上方直播中/狂欢季标签。返回[(name,x)]按重点顺序。"""
    rooms = []
    for l in d["lines"]:
        if 165 < l["y"] < 205 and 2 <= len(l["text"]) <= 12:
            name = l["text"].strip(" .。·❤")
            if name in ("直播中", "狂欢季") or "粉丝团" in name: continue
            rooms.append((canon(name), l["x"], name))
    seen = {}
    for name, x, raw in rooms:
        if name not in seen: seen[name] = (name, x, raw)
    out = list(seen.values())
    out.sort(key=lambda r: (focus_rank(r[0]), r[1]))
    return out

def enter_room(name, x, frame=None):
    global CANDIDATE
    if frame is not None and not frame_fresh(frame):
        alog(name, "进房", f"截图帧过期(frame={frame.get('frame_id')} 龄{round(time.time()-frame.get('ts',0),1)}s)不点, 重新巡房")
        return None
    t0 = time.time()
    CANDIDATE = {"room": name, "since": iso()}  # 一级锁: 进候选房起禁回主屏/切应用/重启巡房
    try:
        wda.tap(x, 135)  # 头像中心
    except Exception as e:
        CANDIDATE = None  # 点按异常未确认进房: 解一级锁防残留锁死后续导航
        alog(name, "进房", f"点头像异常 {e}, 未确认进房解候选锁")
        return None
    for i in range(6):
        time.sleep(1.2)
        d = read_safe()
        if d is None: continue
        if dismiss_crash_popup(d, name):
            CANDIDATE = None
            alog(name, "进房", "进房触发抖音闪退弹窗已点取消", t0)
            return None
        kind = page_kind(d)
        if kind in ("room", "panel"):
            alog(name, "进房", f"点头像({x},135)进房成功 页面{kind} 耗时{int((time.time()-t0)*1000)}ms", t0)
            return d
        if kind == "follow_feed":
            continue
    CANDIDATE = None
    alog(name, "进房", "点头像后未确认进房(疑闪退回主屏)", t0)
    return None

def exit_room(room):
    global CANDIDATE
    if nav_forbidden(): return None
    wda.tap(392, 62); time.sleep(1.5)
    CANDIDATE = None  # 确认未参加退房后才解一级锁
    d = read_safe()
    if d and page_kind(d) == "follow_feed":
        alog(room, "退房", "点X回关注页")
        return d
    return goto_follow_feed()

# ---------- 福袋面板 ----------
def wait_icon(room, wait_s):
    t0 = time.time(); deadline = t0 + wait_s; last = None
    while time.time() < deadline:
        d = read_safe()
        if d is None:
            time.sleep(1); continue
        last = d
        if dismiss_crash_popup(d, room):
            return None, d
        if page_kind(d) == "panel":
            return [], d
        hits = icon_hits(d)
        if hits:
            alog(room, "等图标", f"发现{[(h['text'], h['x'], h['y']) for h in hits]} 首次可见{round(time.time()-t0,1)}秒(窗口{wait_s}秒)", t0)
            return hits, d
        if page_kind(d) == "follow_feed":
            alog(room, "等图标", "已不在直播间(回关注页), 不计无图标", t0)
            return None, d
        time.sleep(0.8)
    alog(room, "等图标", f"等{wait_s}秒无福袋图标", t0)
    return None, last

def open_panel(room, hits, d):
    global LAST_PANEL_SLOT
    if page_kind(d) == "panel":
        return d
    cands = []
    for h in sorted(hits or [], key=lambda h: -h["x"]):
        c = (h["x"], max(95, h["y"] - 28))
        if all(abs(c[0] - u[0]) >= 35 for u in cands): cands.append(c)
    for c in ((60, 118), (105, 118)):
        if all(abs(c[0] - u[0]) >= 35 for u in cands): cands.append(c)
    for cx, cy in cands[:3]:
        if not frame_fresh(d, 8.0):
            d = read_safe() or d
            if page_kind(d) == "panel":
                return d
        t0 = time.time()
        wda.tap(cx, cy); time.sleep(1.4)
        d2 = read_safe()
        if d2 is None: continue
        if page_kind(d2) == "panel":
            LAST_PANEL_SLOT = (cx, cy)
            alog(room, "点图标", f"({cx},{cy})福袋页面打开", t0, tap={"x": cx, "y": cy})
            return d2
        if page_kind(d2) == "follow_feed":
            alog(room, "点图标", f"({cx},{cy})后回关注页, 停止防进错房", t0)
            return None
        # 优惠券/会员页: 点空白上方关掉再换候选, 不点领取
        if any(k in d2["txt"] for k in ("优惠券", "满减券", "立即使用", "开心收下")):
            alog(room, "点图标", f"({cx},{cy})误开优惠券, 点上方空白关闭换边", t0)
            wda.tap(207, 300); time.sleep(1.0); continue
        alog(room, "点图标", f"({cx},{cy})页面未打开 kind={page_kind(d2)}", t0)
    return None

def close_panel(room, d):
    xs = [l for l in d["lines"] if l["text"].strip() in ("X", "x", "×") and l["y"] > 480]
    if xs:
        x = max(xs, key=lambda l: l["x"]); wda.tap(x["x"], x["y"])
    elif LAST_PANEL_SLOT:
        wda.tap(*LAST_PANEL_SLOT)
    else:
        wda.tap(207, 300)
    time.sleep(1.2)
    return read_safe()

def reopen_verify(room, d):
    d2 = close_panel(room, d)
    if d2 is None:
        alog(room, "确认", "关面板后读屏失败, 核验未知守房不记成功")
        return None
    if page_kind(d2) == "panel":
        d2 = close_panel(room, d2)
        if d2 is None or page_kind(d2) == "panel":
            alog(room, "确认", "面板关不掉, 用当前面板核验(记明未重开)")
            return d2
    hits = icon_hits(d2)
    d3 = open_panel(room, hits, d2)
    if d3 is None:
        alog(room, "确认", "再点开核验失败, 核验未知守房不记成功")
    return d3

LAST_SHOT = [None]
def shot_success(room, confirmed=True, draw_epoch=None, prize=None):
    safe = re.sub(r'[<>:\"/\\|?*]', "_", room)
    fn = os.path.join(SHOT_DIR, f"{safe}-{now_dt().strftime('%H%M%S')}.png")
    try:
        png = wda.screenshot_png()
        if len(png) > 50000 and png[:4] == b"\x89PNG":
            open(fn, "wb").write(png)
            LAST_SHOT[0] = fn
            alog(room, "参加成功截图" if confirmed else "守房截图未确认",
                 f"{fn} {len(png)}字节 有效PNG", shot=fn, prize=prize,
                 draw_at=iso(draw_epoch) if draw_epoch else None, confirmed=confirmed)
            return fn
    except Exception as e:
        alog(room, "参加成功截图", f"失败 {e}")
    return None

def stay(room, draw_epoch, prize, confirmed):
    global GUARD, CANDIDATE
    CANDIDATE = None  # 二级锁接管
    t0 = time.time()
    GUARD = {"room": room, "draw_epoch": draw_epoch, "prize": prize,
             "state": "joined" if confirmed else "unconfirmed", "confirmed": confirmed}
    write_status(room, "守房等开奖", "参加成功" if confirmed else "已点参加未确认守房")
    LAST_SHOT[0] = None
    if confirmed:
        shot_success(room, True, draw_epoch, prize)
    end = draw_epoch + 8
    while time.time() < end:
        write_status(room, "守房等开奖", "参加成功" if confirmed else "已点参加未确认守房")
        time.sleep(min(15, max(1, end - time.time())))
    d = read_safe(); txt = d["txt"] if d else ""
    for _ in range(4):
        if "中奖" in txt: break
        time.sleep(5); d = read_safe(); txt = d["txt"] if d else ""
    if "未中奖" in txt:
        res = "未中奖（弹窗读到）"
    elif "恭喜" in txt and "中奖" in txt:
        res = f"弹窗含恭喜中奖需核实：{txt[:160]}"
    elif "中奖" in txt:
        res = f"弹窗含中奖字样需核实：{txt[:160]}"
    else:
        res = "开奖弹窗未读到结果，记待查"
    GUARD = None; clear_pj()
    stats["stay_secs"].append(int(time.time() - t0))
    alog(room, "守房/开奖", res, t0, prize=prize, draw_at=iso(draw_epoch))
    return res

def join_panel(room, d, secs, prize):
    """参加+核验+守房。参加尝试即落盘锁; 返回结果字符串。"""
    global GUARD
    draw_epoch = time.time() + secs
    # 协同认领(进房前已发布scan, 这里原子认领; 对方已守同轮且无其他轮时decide放行双守)
    if COORD is not None:
        try:
            _pid, peer = COORD.peer_of(COORD.read_state(), "iphone")
            act, detail, _t = COORD.decide(room_key, room, prize, draw_epoch, queue, peer,
                                           time.time(), can_join=is_followed,
                                           double_room=(room == "贾乃亮"))
            alog(room, "协同", f"decide={act} {detail}")
            if act in ("skip_other", "yield_peer_iphone", "redirect_near"):
                return f"协同{act}未参加"
            ok, cd = COORD.try_join_claim("iphone", room_key, room, draw_epoch,
                                          account="iphone",
                                          allow_double=(act == "join" and "双账号" in detail))
            alog(room, "协同", f"claim_attempt result={ok} reason={cd.get('reason')} owner={cd.get('owner')}")
            if not ok:
                return "协同认领被拒未参加"
        except Exception as e:
            alog(room, "协同", f"协同判定异常, 独立参加: {e}")
    clicked_kinds = set(); paid = 0; confirmed = False
    for attempt in range(3):
        txt, plines = panel_text(d)
        if join_confirmed(txt, d["txt"], texts(d)):
            confirmed = True; break
        btns = [l for l in d["lines"] if l["y"] > 480 and
                any(k in l["text"] for k in COMMENT_KEYS + FAN_KEYS + ["参与抽奖", "立即参与", "一键参与"])]
        # 选按钮: 剩余<70先评论, 否则粉丝团优先; 每种只点一次(复用华为choose_join_btn口径)
        order = ("comment", "fan", "other") if (clicked_kinds or secs < 70) else ("fan", "comment", "other")
        btn = None
        for k in order:
            g = [l for l in btns if btn_kind(l["text"]) == k and k not in clicked_kinds]
            if g:
                btn = max(g, key=lambda l: l["y"]); break
        if btn is None:
            alog(room, "参加", f"第{attempt+1}次无可点参加按钮(已点{clicked_kinds}) 面板={txt[:140]}")
            break
        kind = btn_kind(btn["text"])
        fee = diamond_fee(txt)
        if fee and fee > 1 and not is_trio(room):
            alog(room, "参加", f"付费{fee}钻超1钻且非三人房, 停下不付", prize=prize)
            return f"付费{fee}钻超限未参加"
        if not frame_fresh(d, 8.0):
            alog(room, "参加", "面板帧过期, 重读后再点")
            d = read_safe() or d
            continue
        # 参加尝试即锁: 落盘+GUARD, 此后绝不退房
        save_pj(room, prize, draw_epoch, paid_total=paid)
        GUARD = {"room": room, "draw_epoch": draw_epoch, "prize": prize,
                 "state": "maybe_joined", "confirmed": False}
        write_status(room, "参加中", f"点{btn['text']}")
        t0 = time.time()
        wda.tap(btn["x"], btn["y"])
        clicked_kinds.add(kind)
        alog(room, "参加", f"第{attempt+1}次点[{btn['text']}] kind={kind} 剩余约{secs}秒 付费钻={fee}", t0, prize=prize)
        time.sleep(1.8)
        d2 = read_safe()
        if d2 is None:
            break
        # 评论输入框: 自己点发送(预填口令时点发送; 空框则按面板口令输入)
        if any(k in d2["txt"] for k in ("发送", "说点什么")) and page_kind(d2) != "panel":
            send = [l for l in d2["lines"] if l["text"].strip() == "发送"]
            if send:
                wda.tap(send[0]["x"], send[0]["y"]); time.sleep(1.5)
                alog(room, "参加", "评论输入框已点发送")
                d2 = read_safe() or d2
        # 付费确认弹窗: 三人要钻石就付; 一般<=1钻付; 超限停(已锁守房)
        if any(k in d2["txt"] for k in ("确认支付", "立即支付", "支付钻石", "需支付")):
            fee2 = diamond_fee(d2["txt"]) or fee or 0
            if is_trio(room) or fee2 <= 1:
                pay = find(d2, ["确认支付", "立即支付", "支付"])
                if pay:
                    wda.tap(pay[-1]["x"], pay[-1]["y"]); paid += fee2; time.sleep(1.5)
                    alog(room, "参加", f"已支付{fee2}钻石 累计{paid}")
                    save_pj(room, prize, draw_epoch, paid_total=paid)
                    d2 = read_safe() or d2
            else:
                alog(room, "参加", f"支付弹窗{fee2}钻超限, 不付守房待查")
        if page_kind(d2) != "panel":
            # 可能面板已关/在房内: 点福袋图标重开核验
            d3 = open_panel(room, icon_hits(d2), d2)
            if d3 is None:
                alog(room, "确认", "参加后重开面板失败, 状态不明守房")
                break
            d = d3
        else:
            d = reopen_verify(room, d2)
            if d is None:
                break
        txt, _ = panel_text(d)
        secs2 = find_cd(d)
        if secs2:
            secs = secs2; draw_epoch = time.time() + secs2
            GUARD["draw_epoch"] = draw_epoch
            save_pj(room, prize, draw_epoch, paid_total=paid)
        alog(room, "确认", f"核验面板={txt[:160]} 待办={panel_pending_tasks(txt, texts(d))}")
        if join_confirmed(txt, d["txt"], texts(d)):
            confirmed = True; break
        if secs and secs < 20:
            break
    stats["joined"] += 1
    stats["join_remaining"].append(secs)
    res = stay(room, draw_epoch, prize, confirmed)
    stats["rounds"].append({"room": room, "prize": prize, "draw_at": iso(draw_epoch),
                            "join_remaining": secs, "result": res, "confirmed": confirmed,
                            "paid_diamonds": paid, "shot": LAST_SHOT[0] if confirmed else None})
    alog(room, "轮次汇总", f"{prize} 开奖{iso(draw_epoch)} 参加时剩余{secs}秒 结果:{res}",
         prize=prize, draw_at=iso(draw_epoch), confirmed=confirmed)
    return res

def handle_room(room, d):
    """已在房: 等图标->开面板->读奖品倒计时->队列/参加/跳过。返回后调用方退房或已守完。"""
    wait_s = CFG["icon_wait_trio_s"] if is_trio(room) else \
        CFG["icon_wait_focus_s"] if is_focus(room) else CFG["icon_wait_ordinary_s"]
    if page_kind(d) != "panel":
        hits, d = wait_icon(room, wait_s)
        if hits is None and (d is None or page_kind(d) != "panel"):
            nobag_until[room_key(room)] = time.time() + (600 if is_focus(room) else 300)
            return "无图标"
        d = open_panel(room, hits, d)
        if d is None:
            return "面板打不开"
    txt, _ = panel_text(d)
    secs = find_cd(d)
    prize = prize_of(txt)
    kind = classify_panel(txt, txt, room)
    alog(room, "福袋页面", f"奖品={prize} 倒计时={secs} 分类={kind} 面板={txt[:180]}",
         prize=prize, countdown_s=secs)
    if kind == "discount":
        return "折扣页跳过"
    if kind != "target" and not CFG.get("all_prizes"):
        if kind == "nontarget":
            nobag_until[room_key(room)] = time.time() + 900
        return f"非目标奖品跳过({kind})"
    if join_confirmed(txt, d["txt"], texts(d)):
        alog(room, "参加决策", "面板已显示已参加, 上不可逆锁守房(不退房)")
        return join_panel(room, d, secs or 300, prize)
    if secs is None:
        return "倒计时未读到"
    draw = time.time() + secs
    if secs > CFG["join_at_s"]:
        if not any(room_key(q["room"]) == room_key(room) and abs(q["draw"] - draw) < 90 for q in queue):
            queue.append({"room": room, "prize": prize, "draw": draw, "found_at": iso()})
            queue.sort(key=lambda q: q["draw"]); save_queue()
            stats["discovered"] += 1
        alog(room, "记队列", f"{prize} {iso(draw)}开奖 剩余{secs}秒>{CFG['join_at_s']}记队列巡房", prize=prize, draw_at=iso(draw))
        return "记队列"
    if secs < 20:
        alog(room, "错过", f"{prize} 剩余{secs}秒太紧来不及参加", prize=prize, draw_at=iso(draw))
        stats["missed"].append(room)
        return "太紧错过"
    # 撞时间: 本机队列有差<180的iPhone/MacBook轮且本轮非优先 -> 让位记队列
    if prize_priority(prize, room) == 1:
        for q in queue:
            if prize_priority(q.get("prize"), q.get("room")) == 0 and abs(q["draw"] - draw) < 180 \
               and room_key(q["room"]) != room_key(room):
                alog(room, "参加决策", f"撞{q['room']} iPhone/MacBook轮, 本轮让位")
                return "撞时间让位"
    return join_panel(room, d, secs, prize)

def return_to(q):
    room = q["room"]
    if not is_followed(room):
        alog(room, "返房", "本账号未关注, 不返房")
        return "skip"
    d = goto_follow_feed()
    if d is None: return "retain"
    rooms = list_live_rooms(d)
    hit = [r for r in rooms if room_key(r[0]) == room_key(room)]
    if not hit:
        alog(room, "返房", f"关注直播中未找到 列表={[r[0] for r in rooms]} 剩余{int(q['draw']-time.time())}秒")
        return "retain" if q["draw"] - time.time() > 140 else "skip"
    d = enter_room(room, hit[0][1], d)
    if d is None: return "retain"
    res = handle_room(room, d)
    if GUARD is None:
        exit_room(room)
    return "done"

def recover_wda():
    """WDA挂死自恢复(非guard才可): 杀tidevice进程树后重跑MuseWdaProxy任务等ready。"""
    if nav_forbidden() or CANDIDATE is not None:
        alog("通道", "WDA恢复", "守房/候选房锁期间禁止重启WDA接管")
        return False
    import subprocess
    alog("通道", "WDA恢复", "status不通, 重启MuseWdaProxy")
    try:
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                        "-File", r"C:\iphone-wda\wdarestart.ps1"],
                       capture_output=True, timeout=90)
    except Exception as e:
        alog("通道", "WDA恢复", f"重启脚本异常 {e}")
    wda.sid = None
    ok = wda.status()
    alog("通道", "WDA恢复", f"重启后ready={ok}")
    return ok

def patrol_once():
    d = goto_follow_feed()
    if d is None:
        if not wda.status():
            recover_wda()
        alog("列表页", "巡房", "回不了关注页, 等待")
        time.sleep(5); return
    rooms = list_live_rooms(d)
    alog("列表页", "查房发现", f"关注直播中{[r[0] for r in rooms]}")
    now = time.time()
    cands = []
    for name, x, raw in rooms:
        if name in CFG["skip_rooms"] or room_key(name) in [room_key(s) for s in CFG["skip_rooms"]]:
            continue
        if not is_followed(name):
            alog(name, "巡房跳过", "未关注名单内不进房")
            continue
        if nobag_until.get(room_key(name), 0) > now:
            continue
        if any(room_key(q["room"]) == room_key(name) and q["draw"] - now > CFG["return_lead_s"] for q in queue):
            continue  # 已知远期轮不重复进
        if now - visited_at.get(room_key(name), 0) < 120 and not is_trio(name):
            continue
        cands.append((name, x))
    if not cands:
        # 头像排左滑露出更多直播中主播
        try:
            wda.swipe(350, 135, 80, 135, 300); time.sleep(1.2)
            d2 = read_safe()
            if d2 and page_kind(d2) == "follow_feed":
                more = [r for r in list_live_rooms(d2) if r[0] not in [x[0] for x in rooms]]
                alog("列表页", "查房发现", f"左滑后新见{[r[0] for r in more]}")
                for name, x, raw in more:
                    if is_followed(name) and nobag_until.get(room_key(name), 0) <= now:
                        cands.append((name, x))
                cands.sort(key=lambda r: focus_rank(r[0]))
                if cands:
                    name, x = cands[0]
                    visited_at[room_key(name)] = time.time()
                    d3 = enter_room(name, x, d2)
                    if d3 is not None:
                        res = handle_room(name, d3)
                        alog(name, "巡房结果", str(res))
                        if GUARD is None: exit_room(name)
                    return
        except Exception as e:
            alog("列表页", "巡房", f"左滑异常 {e}")
        alog("列表页", "巡房", "无可查房, 等15秒")
        time.sleep(15); return
    name, x = cands[0]
    # 查房认领去重(120秒, 三人除外)
    if COORD is not None and not is_trio(name):
        try:
            ok, cd = COORD.try_scan_claim("iphone", room_key, name, 120)
            if not ok:
                alog(name, "协同", f"查房认领被拒 {cd.get('reason')} owner={cd.get('owner')}, 跳过")
                visited_at[room_key(name)] = time.time()
                return
        except Exception:
            pass
    visited_at[room_key(name)] = time.time()
    d = enter_room(name, x, d)
    if d is None:
        return
    res = handle_room(name, d)
    alog(name, "巡房结果", str(res))
    if GUARD is None:
        exit_room(name)

def recover_guard():
    pj = load_pj()
    if pj and pj.get("draw_epoch", 0) > time.time() + 5:
        alog(pj["room"], "重启续守", f"possibly_joined未开奖 {iso(pj['draw_epoch'])}开奖, 只截图观察守到开奖不导航")
        # 不导航: 当前画面若在房就守; 不在房也不乱点, 记录状态不明守到开奖时刻
        stay(pj["room"], pj["draw_epoch"], pj.get("prize", ""), False)
        return True
    if pj:
        clear_pj()
    return False

def _toggle_on(png, y):
    """开关状态: 右侧开关区绿色占比判开(iOS开关绿=开)。"""
    from PIL import Image
    im = Image.open(io.BytesIO(png)).convert("RGB")
    if im.width != 414:
        im = im.resize((414, 896))
    green = total = 0
    for yy in range(max(0, y - 12), min(896, y + 13), 3):
        for xx in range(335, 390, 3):
            r, g, b = im.getpixel((xx, yy)); total += 1
            if g > 150 and g > r + 40 and g > b + 40: green += 1
    return green / max(total, 1)

def ensure_brightness():
    """亮度滑杆最左 + 关自动亮度(辅助功能>显示与文字大小), 截图验证。非锁定期才可。"""
    if nav_forbidden() or CANDIDATE is not None:
        alog("", "亮度", "锁定期拒绝切设置"); return False
    SETTINGS = "com.apple.Preferences"
    ok = False
    try:
        wda.ensure_session(); wda.launch(SETTINGS); time.sleep(2.5)
        # 设置首页长列表: 向下滚动找(可能停在Apple ID页顶部); 子页则先返回
        hit = None; d = None
        for _ in range(6):
            d = read_safe()
            hit = find(d, ["显示与亮度"]) if d else None
            if hit: break
            if d and ("已登录" in d["txt"] or "此iPhone" in d["txt"]) and "显示与亮度" not in d["txt"]:
                wda.tap(38, 62); time.sleep(1.5)  # Apple ID子页左上返回设置首页
            elif d and any(k in d["txt"] for k in ("通用", "墙纸", "辅助功能", "隐私", "电池")):
                wda.swipe(207, 700, 207, 320, 300); time.sleep(1.2)
            else:
                back = [l for l in (d["lines"] if d else []) if l["y"] < 120 and l["x"] < 140]
                if back: wda.tap(back[0]["x"], back[0]["y"]); time.sleep(1.5)
                else: wda.swipe(207, 700, 207, 320, 300); time.sleep(1.2)
        if not hit:
            alog("", "亮度", f"设置页没找到显示与亮度 文字={d['txt'][:150] if d else None}")
            return False
        wda.tap(hit[0]["x"], hit[0]["y"]); time.sleep(2)
        d = read_safe("brightness-before.jpg")
        lab = [l for l in (d["lines"] if d else []) if l["text"].strip() == "亮度" and l["y"] > 250]
        y = (lab[0]["y"] + 45) if lab else 430
        for x_from in (350, 140):
            sid = wda.ensure_session()
            wda.call("POST", f"/session/{sid}/actions", {"actions": [{
                "type": "pointer", "id": "f1", "parameters": {"pointerType": "touch"},
                "actions": [{"type": "pointerMove", "duration": 0, "x": x_from, "y": int(y)},
                            {"type": "pointerDown", "button": 0},
                            {"type": "pointerMove", "duration": 600, "x": 52, "y": int(y)},
                            {"type": "pointerUp", "button": 0}]}]}, timeout=15)
            time.sleep(1)
        d = read_safe("brightness-after.jpg")
        alog("", "亮度调最低", f"滑杆拖到最左 y={y} 证据 shots/brightness-after.jpg 自动锁定页文字={d['txt'][:160] if d else None}")
        # 返回设置首页 -> 辅助功能 -> 显示与文字大小 -> 自动亮度关
        wda.tap(38, 62); time.sleep(1.5)
        hit = None; d = None
        for _ in range(5):
            d = read_safe(); hit = find(d, ["辅助功能"]) if d else None
            if hit: break
            wda.swipe(207, 700, 207, 400, 400); time.sleep(1.2)
        if not hit:
            alog("", "自动亮度", "没找到辅助功能入口"); return False
        wda.tap(hit[0]["x"], hit[0]["y"]); time.sleep(2)
        hit = None
        for _ in range(4):
            d = read_safe(); hit = find(d, ["显示与文字大小"]) if d else None
            if hit: break
            wda.swipe(207, 700, 207, 350, 300); time.sleep(1.2)
        if not hit:
            alog("", "自动亮度", f"没找到显示与文字大小 文字={d['txt'][:150] if d else None}"); return False
        wda.tap(hit[0]["x"], hit[0]["y"]); time.sleep(2)
        hit = None
        for _ in range(4):
            d = read_safe(); hit = find(d, ["自动亮度"]) if d else None
            if hit: break
            wda.swipe(207, 700, 207, 350, 300); time.sleep(1.2)
        if not hit:
            alog("", "自动亮度", f"没找到自动亮度开关 文字={d['txt'][:200] if d else None}"); return False
        y = hit[0]["y"]; ratio = _toggle_on(d["png"], y)
        alog("", "自动亮度", f"开关绿色占比={ratio:.2f} y={y} 状态={'开' if ratio > 0.15 else '关'}")
        if ratio > 0.15:
            wda.tap(362, y); time.sleep(1.5)
            d = read_safe("auto-brightness-after.jpg")
            hit2 = find(d, ["自动亮度"]) if d else None
            ratio2 = _toggle_on(d["png"], hit2[0]["y"]) if hit2 else -1
            alog("", "自动亮度", f"已点关 绿色占比={ratio2:.2f} 证据 shots/auto-brightness-after.jpg")
            ok = 0 <= ratio2 <= 0.15
        else:
            read_safe("auto-brightness-after.jpg")
            alog("", "自动亮度", "原本已关, 证据 shots/auto-brightness-after.jpg")
            ok = True
        if ok:
            _atomic_json(os.path.join(STATE_DIR, "brightness-done.json"),
                         {"ts": iso(), "brightness": "min", "auto_brightness": "off"})
        return ok
    except Exception as e:
        alog("", "亮度", f"异常 {type(e).__name__}: {e}")
        return False
    finally:
        try:
            wda.launch(DOUYIN); time.sleep(2)
        except Exception:
            pass

def main():
    if not acquire_operator_lock():
        sys.exit(3)
    load_queue()
    alog("iPhone", "启动", f"iPhoneRunner v1 code={CODE_VER} mode={CFG['mode']} "
         f"return/join={CFG['return_lead_s']}/{CFG['join_at_s']} 等图标30/32/42 WDAready={wda.status()}")
    if "--brightness" in sys.argv:
        print("brightness_ok", ensure_brightness()); return
    if "--once-patrol" in sys.argv:
        if organize_gate(guard=GUARD, pj=load_pj()) == "organize_wait":
            alog("整理阶段", "停抽待命", "整理阶段不巡房, --once-patrol拒绝执行, 恢复时间后自动恢复"); return
        patrol_once(); return
    if "--test-loop" in sys.argv:
        # 用户2026-12-19 07:28解除暂停明确要求整理阶段真机测试一轮:
        # 仅手动测试入口绕organize时段, 不绕stop/守房锁/关注/奖品/付费规则;
        # 参加一轮并守到开奖后退出, 或到--test-until时刻退出交08:00正式runner。
        mins = 25
        for a in sys.argv:
            if a.startswith("--test-minutes="):
                try: mins = max(1, min(120, int(a.split("=", 1)[1])))
                except Exception: pass
        alog("iPhone", "手动测试启动", f"整理阶段真机测试{mins}分钟, 目标参加一轮核验守到开奖后退出")
        recover_guard()
        deadline = time.time() + mins * 60
        while time.time() < deadline and stats["joined"] < 1:
            if os.path.exists(os.path.join(STATE_DIR, "stop")):
                alog("iPhone", "停止", "stop文件存在, 测试退出"); return
            try:
                now = time.time()
                queue[:] = [q for q in queue if q["draw"] > now + 15]
                q = pick_queue(queue, now, CFG["return_lead_s"])
                if q is not None:
                    res = return_to(q)
                    if res in ("done", "skip") or q["draw"] - time.time() <= 60:
                        queue.remove(q); save_queue()
                    else:
                        q["_claim_retry_at"] = time.time() + 20; save_queue()
                    continue
                # 队列有远期轮且巡房无候选时会等15秒; 临近返房时刻不巡远房
                patrol_once()
            except Exception as e:
                alog("iPhone", "测试异常", f"{type(e).__name__}: {e}\n{traceback.format_exc()[-600:]}")
                if GUARD is not None:
                    time.sleep(min(20, max(1, GUARD["draw_epoch"] - time.time())))
                else:
                    globals()["CANDIDATE"] = None; time.sleep(5)
        alog("iPhone", "手动测试结束", f"joined={stats['joined']} discovered={stats['discovered']} rounds={stats['rounds']}")
        return
    if "--readonly" in sys.argv:
        d = read_safe("readonly.jpg")
        alog("iPhone", "只读验证", f"页面={page_kind(d)} 文字={d['txt'][:200] if d else None}")
        return
    recover_guard()
    deadline = time.time() + CFG["run_minutes"] * 60
    _organize_waiting = False
    while time.time() < deadline:
        try:
            if os.path.exists(os.path.join(STATE_DIR, "stop")):
                alog("iPhone", "停止", "stop文件存在, 退出")
                return
            _og = organize_gate(guard=GUARD, pj=load_pj())
            if _og == "organize_wait":
                if not _organize_waiting:
                    _organize_waiting = True
                    alog("整理阶段", "停抽待命", f"{CFG.get('organize_start', '03:00')}-{CFG.get('organize_end', '08:00')}不巡房/不参加新轮/不返房, 已参加守房收尾不受影响, {CFG.get('organize_end', '08:00')}自动恢复")
                queue[:] = [q for q in queue if q["draw"] > time.time() + 15]
                save_queue(); time.sleep(30); continue
            if _organize_waiting:
                _organize_waiting = False
                alog("整理阶段", "恢复抽奖", "整理阶段结束, 恢复巡房参加")
            now = time.time()
            queue[:] = [q for q in queue if q["draw"] > now + 15]
            q = pick_queue(queue, now, CFG["return_lead_s"])
            if q is not None:
                res = return_to(q)
                if res == "done" or q["draw"] - time.time() <= 60:
                    queue.remove(q); save_queue()
                elif res == "skip":
                    queue.remove(q); save_queue()
                else:
                    q["_claim_retry_at"] = time.time() + 20; save_queue()
                continue
            patrol_once()
        except Exception as e:
            alog("iPhone", "执行异常", f"{type(e).__name__}: {e}\n{traceback.format_exc()[-600:]}")
            if CANDIDATE is not None and not nav_forbidden():
                globals()["CANDIDATE"] = None  # 未参加异常解一级锁, 二级锁不解
            if GUARD is not None:
                # guard中异常只等待到开奖, 绝不导航
                time.sleep(min(20, max(1, GUARD["draw_epoch"] - time.time())))
                if time.time() > GUARD["draw_epoch"] + 10:
                    globals()["GUARD"] = None; clear_pj()
            else:
                time.sleep(5)

if __name__ == "__main__":
    main()
