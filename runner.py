# -*- coding: utf-8 -*-
"""iPhone 11 抖音福袋执行器 v1 (2026-12-18)
路线: USB + WebDriverAgent(127.0.0.1:8100) 点按/截图, 本地 RapidOCR 识图.
规矩(用户定): 只抽关注主播(寻访只走 关注->直播中), 手机/iPad/MacBook,
重点房陈泽/陈伯/旭旭宝宝最前, 真实倒计时队列(不推算下一轮),
参加后房内再点开核验并守到开奖(已参加/可能已参加禁止退房锁),
付费<=1钻直接付, 三人(陈泽/陈伯/旭旭宝宝)要钻也付, 充抖币报用户(记录+停),
参加成功截图+记录供看板. 亮度最低. 插上自动跑由 watchdog.py 负责.
"""
import base64, io, json, os, re, sys, time, urllib.request, urllib.error
from datetime import datetime, timezone, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
WDA = "http://127.0.0.1:8100"
DOUYIN = "com.ss.iphone.ugc.Aweme"
SETTINGS = "com.apple.Preferences"
TZ = timezone(timedelta(hours=8))
STATE_F = os.path.join(BASE, "state", "runner-state.json")
STATUS_F = os.path.join(BASE, "state", "status-now.json")
CFG_F = os.path.join(BASE, "config.json")
CODE_VER = "iphone-v1-20261218"

DEFAULT_CFG = {
    "focus_rooms": ["陈泽", "陈伯", "旭旭宝宝", "彩虹夫妇", "琦儿", "陈三废",
                    "高芋芋", "秦磊", "国岳", "潮爸老刘", "刘媛媛", "贾乃亮",
                    "孙坚", "巴图", "四火姐姐", "董先生", "小小101", "孙铱"],
    "skip_rooms": ["森觅美学"],
    "pay_any_rooms": ["陈泽", "陈伯", "旭旭宝宝"],
    "join_at_s": 300,          # 剩余<=300s 直接参加并守房
    "return_lead_s": 240,      # 队列轮提前240s返房
    "icon_wait_s": 28,         # 进房等福袋图标
    "cooldown_no_icon_s": 600,
    "cooldown_non_target_s": 900,
    "patrol_pause_s": 20,
}

def now():
    return datetime.now(TZ)

def ts():
    return now().isoformat(timespec="seconds")

def load_json(p, default):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default

def save_json(p, obj):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)

CFG = {**DEFAULT_CFG, **load_json(CFG_F, {})}

# ---------- 记录 ----------
def log_action(room, action, result, **kw):
    rec = {"ts_start": ts(), "ts_end": ts(), "room": room, "action": action,
           "result": result, "code_ver": CODE_VER, "mode": "live", "device": "iphone11"}
    rec.update(kw)
    d = os.path.join(BASE, "logs"); os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "actions-%s.jsonl" % now().strftime("%Y%m%d")),
              "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(ts(), room, action, result, flush=True)
    return rec

def write_status(doing, room="", guard=None, queue=None, last=""):
    st = load_state()
    save_json(STATUS_F, {
        "ts": ts(), "device": "iphone11", "room": room, "doing": doing,
        "last": last, "guard": guard, "queue": queue if queue is not None else st.get("queue", []),
        "state": st.get("state", "idle"), "mode": "live", "code_ver": CODE_VER,
        "stats": st.get("stats", {"joined": 0, "rounds": []}),
    })

# ---------- 状态与禁退锁 ----------
def load_state():
    return load_json(STATE_F, {"state": "idle", "queue": [], "cooldowns": {},
                               "stats": {"joined": 0, "rounds": []}})

def save_state(st):
    save_json(STATE_F, st)

def locked(st=None):
    """已参加/可能已参加且未开奖 -> 禁止一切退房/导航动作."""
    st = st or load_state()
    if st.get("state") in ("joined", "maybe_joined", "guard"):
        if time.time() < float(st.get("draw_at") or 0) + 10:
            return True
    return False

class LockedError(Exception):
    pass

def assert_unlocked(what):
    if locked():
        raise LockedError("禁退锁生效, 拒绝 %s (state=%s room=%s)" %
                          (what, load_state().get("state"), load_state().get("room")))

# ---------- WDA ----------
_sid = None
def wda(method, path, body=None, timeout=25):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(WDA + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")[:400]
        raise urllib.error.HTTPError(e.url, e.code, body, e.headers, None)

def wda_ready():
    try:
        return bool(wda("GET", "/status", timeout=6).get("value", {}).get("ready"))
    except Exception:
        return False

def session(bundle=DOUYIN):
    """切 app 属导航动作: 锁定期只允许抖音会话(不终止)."""
    global _sid
    if bundle != DOUYIN:
        assert_unlocked("session:" + bundle)
    if _sid:
        try:
            wda("DELETE", f"/session/{_sid}", timeout=8)
        except Exception:
            pass
        _sid = None
    r = None
    for attempt in range(4):  # WDA 建会话偶发连接重置, 重试
        try:
            r = wda("POST", "/session", {"capabilities": {"alwaysMatch": {
                "bundleId": bundle, "shouldTerminateApp": False,
                "waitForQuiescence": False}}}, timeout=30)
            break
        except Exception:
            if attempt == 3:
                raise
            time.sleep(4)
    _sid = r.get("sessionId") or r.get("value", {}).get("sessionId")
    globals()["_bundle"] = bundle
    return _sid

_bundle = DOUYIN
def ensure_session():
    global _sid
    if not _sid:
        session(_bundle)
    return _sid

def actions_with_retry(acts):
    global _sid
    for attempt in range(2):
        sid = ensure_session()
        try:
            return wda("POST", f"/session/{sid}/actions", {"actions": acts})
        except urllib.error.HTTPError as e:
            if e.code == 404 and attempt == 0:
                _sid = None; session(_bundle); continue
            raise

def tap(x, y, dur=80, nav=False):
    if nav:
        assert_unlocked("tap-nav")
    sid = ensure_session()
    return actions_with_retry([{
        "type": "pointer", "id": "f1", "parameters": {"pointerType": "touch"},
        "actions": [{"type": "pointerMove", "duration": 0, "x": int(x), "y": int(y)},
                    {"type": "pointerDown", "button": 0},
                    {"type": "pause", "duration": dur},
                    {"type": "pointerUp", "button": 0}]}])

def swipe(x1, y1, x2, y2, dur=320):
    assert_unlocked("swipe")
    sid = ensure_session()
    return actions_with_retry([{
        "type": "pointer", "id": "f1", "parameters": {"pointerType": "touch"},
        "actions": [{"type": "pointerMove", "duration": 0, "x": int(x1), "y": int(y1)},
                    {"type": "pointerDown", "button": 0},
                    {"type": "pointerMove", "duration": dur, "x": int(x2), "y": int(y2)},
                    {"type": "pointerUp", "button": 0}]}])

def screenshot_png():
    r = wda("GET", "/screenshot", timeout=20)
    return base64.b64decode(r["value"])

def save_shot(name, png=None):
    png = png or screenshot_png()
    d = os.path.join(BASE, "shots"); os.makedirs(d, exist_ok=True)
    p = os.path.join(d, name)
    with open(p, "wb") as f:
        f.write(png)
    return p

# ---------- OCR ----------
_ocr = None
def ocr_lines(png=None):
    """返回 [{text,x,y}] 逻辑坐标(414x896)."""
    global _ocr
    if _ocr is None:
        from rapidocr import RapidOCR
        _ocr = RapidOCR(params={"Global.log_level": "warning"})
    png = png or screenshot_png()
    from PIL import Image
    im = Image.open(io.BytesIO(png))
    scale = 414.0 / im.width
    if im.width > 828:
        im = im.resize((828, int(im.height * 828 / im.width)))
        scale = 414.0 / 828
    buf = io.BytesIO(); im.convert("RGB").save(buf, format="PNG")
    out = _ocr(buf.getvalue())
    lines = []
    items = []
    if out is not None and getattr(out, "boxes", None) is not None:
        items = list(zip(out.boxes, out.txts, out.scores))
    elif out and isinstance(out, (list, tuple)) and out[0]:
        items = out[0]
    if items:
        for box, text, score in items:
            xs = [p[0] for p in box]; ys = [p[1] for p in box]
            lines.append({"text": text.strip(),
                          "x": int(sum(xs) / len(xs) * scale),
                          "y": int(sum(ys) / len(ys) * scale),
                          "x0": int(min(xs) * scale), "y0": int(min(ys) * scale),
                          "x1": int(max(xs) * scale), "y1": int(max(ys) * scale),
                          "score": float(score)})
    return lines, png

def find(lines, *keys, y_min=0, y_max=9999):
    for ln in lines:
        if y_min <= ln["y"] <= y_max and any(k in ln["text"] for k in keys):
            return ln
    return None

def all_text(lines):
    return " ".join(l["text"] for l in lines)

# ---------- 奖品/倒计时解析 ----------
TARGET_RE = re.compile(r"iphone|苹果\s*\d|ipad|平板|macbook|红米|redmi|小米\s*\d|华为|荣耀|oppo|vivo|三星|一加|真我|iqoo|手机", re.I)
EXCLUDE_RE = re.compile(r"手机壳|壳|膜|支架|充电|耳机|拍立得|洗衣|凝珠|纸巾|零食|福袋奖品$|专属福袋$")
IPHONE_RE = re.compile(r"iphone|苹果\s*\d|macbook", re.I)

def prize_of(text):
    t = text.replace(" ", "")
    if EXCLUDE_RE.search(t) and not re.search(r"iphone|苹果|ipad|macbook|红米", t, re.I):
        return None
    m = re.search(r"(iPhone\s*\d+\s*(?:Pro|Max|Plus)?|苹果\s*\d+\s*(?:Pro|Max)?|iPad[^\s，。]{0,6}|MacBook[^\s，。]{0,6}|红米[^\s，。]{0,8}|Redmi[^\s，。]{0,8}|华为[^\s，。]{0,6}|荣耀[^\s，。]{0,6}|OPPO[^\s，。]{0,6}|vivo[^\s，。]{0,6}|平板[^\s，。]{0,4})", text, re.I)
    if m:
        return m.group(1).strip()
    if TARGET_RE.search(t):
        return "手机(型号没读清)"
    return None

def countdown_s(text):
    """真实倒计时: mm:ss / hh:mm:ss / X分X秒. 只认页面读到的, 不推算."""
    m = re.search(r"(\d{1,2}):(\d{2}):(\d{2})", text)
    if m:
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
    m = re.search(r"(?<!\d)(\d{1,2}):(\d{2})(?!\d)", text)
    if m and int(m.group(2)) < 60:
        return int(m.group(1)) * 60 + int(m.group(2))
    m = re.search(r"(\d+)\s*分\s*(\d+)\s*秒", text)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2))
    m = re.search(r"(\d+)\s*秒后开奖", text)
    if m:
        return int(m.group(1))
    return None

def room_key(name):
    for f in CFG["focus_rooms"]:
        if f in name or name in f:
            return f
    return name.strip()

def focus_rank(name):
    k = room_key(name)
    return CFG["focus_rooms"].index(k) if k in CFG["focus_rooms"] else 99

# ---------- 页面识别与导航(锁定期全部拒绝) ----------
def page_kind(lines):
    t = all_text(lines)
    if "我的关注" in t or ("直播中" in t and "已关注" in t):
        return "follow_list"
    if any(k in t for k in ("超级福袋", "参与抽奖", "一键参与", "等待开奖", "已参与", "开奖时间")):
        return "panel"
    if "说点什么" in t or "进入直播间" in t:
        return "live_room"
    if "编辑主页" in t or ("获赞" in t and "粉丝" in t):
        return "me"
    if "首页" in t and "推荐" in t:
        return "home"
    if "显示与亮度" in t or "通用" in t and "设置" in t:
        return "settings"
    return "unknown"

def goto_follow_live():
    """我 -> 关注数 -> 直播中卡. 只走关注正在直播, 不进推荐/广场."""
    assert_unlocked("goto_follow_live")
    for step in range(6):
        lines, _ = ocr_lines()
        kind = page_kind(lines)
        if kind == "follow_list":
            card = find(lines, "直播中", y_max=320)
            if card:
                tap(card["x"], card["y"], nav=True); time.sleep(2.5)
                return True
            return False
        if kind == "me":
            ln = find(lines, "关注", y_min=280, y_max=360)
            tap(ln["x"] if ln else 200, 315, nav=True); time.sleep(2.5); continue
        if kind in ("home", "live_room", "unknown", "panel"):
            if kind == "panel":
                close_panel(); continue
            me = find(lines, "我", y_min=800)
            if me and me["x"] > 320:
                tap(me["x"], me["y"], nav=True)
            else:
                tap(372, 852, nav=True)  # 底栏 我(OCR确认不到时的固定位, 仅导航)
            time.sleep(2.5); continue
        time.sleep(1.5)
    return False

def close_panel():
    assert_unlocked("close_panel")
    lines, _ = ocr_lines()
    x = find(lines, "关闭", "×", "✕")
    if x:
        tap(x["x"], x["y"], nav=True)
    else:
        tap(207, 180, nav=True)  # 面板外上方空白
    time.sleep(1.2)

def exit_room():
    assert_unlocked("exit_room")
    lines, _ = ocr_lines()
    if page_kind(lines) == "panel":
        close_panel(); lines, _ = ocr_lines()
    x = [l for l in lines if l["text"] in ("×", "✕", "X") and l["y"] < 140 and l["x"] > 330]
    if x:
        tap(x[0]["x"], x[0]["y"], nav=True)
    else:
        swipe(6, 450, 220, 450, 260)  # 左缘右滑返回(已确认未参加才走到这)
    time.sleep(2)

def live_rooms_from_list():
    """关注-直播中列表页: 读主播名(行), 按重点顺序排. 返回 [(name,x,y)]"""
    rooms, seen = [], set()
    for page in range(3):
        lines, _ = ocr_lines()
        for ln in lines:
            name = ln["text"].strip()
            if ln["y"] < 150 or ln["y"] > 820 or ln["x"] > 300:
                continue
            if any(k in name for k in ("正在直播", "进橱窗", "已关注", "直播中", "我的关注",
                                        "综合排序", "搜索", "互关", "粉丝", "朋友", "关注",
                                        "有更新", "有上新", "批量", "全部", "店铺", "最近收到")):
                continue
            if len(name) < 2 or name in seen:
                continue
            if any(s in name for s in CFG["skip_rooms"]):
                continue
            seen.add(name)
            rooms.append((name, ln["x"], ln["y"]))
        if page < 2:
            before = len(rooms)
            swipe(207, 700, 207, 320, 350); time.sleep(1.8)
            lines2, _ = ocr_lines()
            if len([l for l in lines2 if l["y"] > 150]) == 0:
                break
            if page == 1 and len(rooms) == before:
                break
    rooms.sort(key=lambda r: (focus_rank(r[0]), r[2]))
    return rooms

# ---------- 进房/福袋面板 ----------
def enter_room(name):
    """在直播列表页点主播名进房; 点后核实进房, 闪退/没进去如实返回."""
    assert_unlocked("enter_room")
    lines, _ = ocr_lines()
    target = None
    for ln in lines:
        if room_key(ln["text"]) == room_key(name) or name in ln["text"]:
            target = ln; break
    if not target:
        return False, "列表页没找到该主播行"
    tap(min(target["x"], 200), target["y"], nav=True)
    for i in range(6):
        time.sleep(2)
        lines, _ = ocr_lines()
        kind = page_kind(lines)
        if kind in ("live_room", "panel"):
            return True, kind
        ln = find(lines, "点击进入直播间", "进入直播间")
        if ln:
            tap(ln["x"], ln["y"], nav=True)
    return False, "进房未确认 page=" + page_kind(lines)

def find_badge(lines):
    """福袋图标: 左侧 福袋 字样或倒计时徽章."""
    for ln in lines:
        if "福袋" in ln["text"] and ln["x"] < 200 and 150 < ln["y"] < 760:
            return ln
    for ln in lines:
        if ln["x"] < 130 and 300 < ln["y"] < 760 and countdown_s(ln["text"]) is not None:
            return ln
    return None

def open_panel(room):
    deadline = time.time() + CFG["icon_wait_s"]
    while time.time() < deadline:
        lines, _ = ocr_lines()
        if page_kind(lines) == "panel":
            return lines
        badge = find_badge(lines)
        if badge:
            tap(badge["x"], badge["y"])  # 福袋核验点, 非导航
            time.sleep(2.2)
            lines, _ = ocr_lines()
            if page_kind(lines) == "panel":
                return lines
        time.sleep(2)
    return None

JOINED_KEYS = ("已参与", "参与成功", "已参加", "等待开奖", "开奖后", "已报名")
def parse_panel(lines):
    t = all_text(lines)
    prize = None
    for ln in lines:
        p = prize_of(ln["text"])
        if p:
            prize = p; break
    cd = None
    for ln in lines:
        c = countdown_s(ln["text"])
        if c is not None and 0 < c < 7200:
            cd = c; break
    cost = None
    m = re.search(r"(\d+)\s*钻石", t)
    if m:
        cost = int(m.group(1))
    return {"prize": prize, "countdown": cd, "cost": cost,
            "joined": any(k in t for k in JOINED_KEYS), "text": t[:600]}

def join_and_verify(room, panel):
    """参加 -> 立刻上锁 -> 房内再点开核验 -> 成功截图. 返回 (confirmed, info)"""
    st = load_state()
    draw_at = time.time() + (panel["countdown"] or 0)
    # 先落 maybe_joined 锁再点参加, 点完绝不退房
    st.update({"state": "maybe_joined", "room": room, "prize": panel["prize"],
               "draw_at": draw_at, "joined_at": ts()})
    save_state(st)
    lines, _ = ocr_lines()
    clicked = []
    for keys in (("加入粉丝团", "粉丝团"), ("一键参与", "立即参与", "参与抽奖", "去参与", "参与")):
        ln = find(lines, *keys, y_min=300)
        if ln and not any(k in ln["text"] for k in JOINED_KEYS):
            tap(ln["x"], ln["y"]); clicked.append(ln["text"]); time.sleep(2.2)
            lines, _ = ocr_lines()
            # 付费确认
            t = all_text(lines)
            m = re.search(r"(\d+)\s*钻石", t)
            cost = int(m.group(1)) if m else panel["cost"]
            pay = find(lines, "确认支付", "立即支付", "支付", "确认参与", "确定")
            if pay and ("钻石" in t or "支付" in t):
                if cost is not None and cost > 1 and room_key(room) not in CFG["pay_any_rooms"]:
                    log_action(room, "付费超限停手", "需%s钻>1且非三人, 未支付, 留房守到开奖待用户处理" % cost,
                               prize=panel["prize"], countdown_s=panel["countdown"])
                    return False, "pay_over_limit_%s" % cost
                if any(k in t for k in ("余额不足", "抖币不足", "充值")):
                    log_action(room, "需充抖币报用户", "钻石/抖币不足, 未支付, 留房守到开奖",
                               prize=panel["prize"])
                    return False, "need_topup"
                tap(pay["x"], pay["y"]); clicked.append("pay:%s钻" % cost); time.sleep(2.2)
                lines, _ = ocr_lines()
            # 评论发送(非一键时自己点发送)
            send = find(lines, "发送", y_min=600)
            if send and ("评论" in all_text(lines) or "说点什么" in all_text(lines)):
                tap(send["x"], send["y"]); clicked.append("发送评论"); time.sleep(2.2)
                lines, _ = ocr_lines()
    # 核验: 关面板再点开
    time.sleep(1)
    lines, _ = ocr_lines()
    if page_kind(lines) == "panel":
        # 面板内直接看已参与; 再关再开复核一次
        tap(207, 150); time.sleep(1.5)
    lines2 = open_panel(room)
    confirmed = False
    if lines2:
        p2 = parse_panel(lines2)
        confirmed = p2["joined"]
        if p2["countdown"]:
            draw_at = time.time() + p2["countdown"]
    st = load_state()
    st.update({"state": "joined" if confirmed else "maybe_joined",
               "room": room, "prize": panel["prize"], "draw_at": draw_at})
    save_state(st)
    shot_path = ""
    if confirmed:
        shot_path = save_shot("%s-%s.png" % (room_key(room), now().strftime("%H%M%S")))
    log_action(room, "参加核验", "clicked=%s confirmed=%s shot=%s" % (clicked, confirmed, shot_path),
               prize=panel["prize"], countdown_s=panel["countdown"],
               draw_at=datetime.fromtimestamp(draw_at, TZ).isoformat(timespec="seconds"),
               shot=shot_path)
    return confirmed, shot_path

def guard_until_draw(room, prize, draw_at):
    """守房到开奖: 只截图/核验, 不导航. 开奖后记录并解锁."""
    write_status("守房等开奖", room=room,
                 guard={"room": room, "prize": prize, "draw_epoch": draw_at,
                        "state": load_state().get("state")})
    while time.time() < draw_at + 12:
        time.sleep(min(20, max(1, draw_at + 12 - time.time())))
        write_status("守房等开奖", room=room,
                     guard={"room": room, "prize": prize, "draw_epoch": draw_at,
                            "state": load_state().get("state")})
    st = load_state()
    stats = st.get("stats", {"joined": 0, "rounds": []})
    stats["joined"] = stats.get("joined", 0) + 1
    stats["rounds"].append({"room": room, "prize": prize,
                            "draw_at": datetime.fromtimestamp(draw_at, TZ).isoformat(timespec="seconds"),
                            "state": st.get("state"), "result": "待查通知"})
    st.update({"state": "idle", "room": "", "draw_at": 0, "stats": stats})
    save_state(st)
    log_action(room, "开奖守房结束", "已守到开奖, 结果待查通知", prize=prize)
    write_status("开奖结束", room=room, last="守房结束待查")

# ---------- 巡访一轮 ----------
def visit_room(name):
    """返回: joined / queued / skip / no_icon / not_target / fail"""
    st = load_state()
    cd_until = st.get("cooldowns", {}).get(room_key(name), 0)
    if time.time() < cd_until:
        return "cooldown"
    ok, info = enter_room(name)
    if not ok:
        log_action(name, "进房失败", info)
        return "fail"
    write_status("进房查福袋", room=name)
    lines = open_panel(name)
    if lines is None:
        log_action(name, "无福袋图标", "等%s秒未见图标/面板" % CFG["icon_wait_s"])
        st = load_state(); st.setdefault("cooldowns", {})[room_key(name)] = time.time() + CFG["cooldown_no_icon_s"]
        save_state(st)
        exit_room(); return "no_icon"
    panel = parse_panel(lines)
    log_action(name, "福袋面板", "prize=%s cd=%s cost=%s joined=%s" %
               (panel["prize"], panel["countdown"], panel["cost"], panel["joined"]),
               prize=panel["prize"], countdown_s=panel["countdown"])
    if panel["joined"]:
        # 已参加(可能是用户手动参加): 上锁守到开奖, 绝不退房
        draw_at = time.time() + (panel["countdown"] or 300)
        st = load_state(); st.update({"state": "joined", "room": name,
                                      "prize": panel["prize"], "draw_at": draw_at})
        save_state(st)
        shot = save_shot("%s-%s.png" % (room_key(name), now().strftime("%H%M%S")))
        log_action(name, "发现已参加上锁守房", "shot=" + shot, prize=panel["prize"],
                   countdown_s=panel["countdown"], shot=shot)
        guard_until_draw(name, panel["prize"], draw_at)
        return "joined"
    if not panel["prize"]:
        st = load_state(); st.setdefault("cooldowns", {})[room_key(name)] = time.time() + CFG["cooldown_non_target_s"]
        save_state(st)
        log_action(name, "非目标奖品跳过", panel["text"][:200])
        exit_room(); return "not_target"
    if panel["countdown"] is None:
        log_action(name, "倒计时没读到", panel["text"][:200], prize=panel["prize"])
        exit_room(); return "fail"
    if panel["countdown"] > CFG["join_at_s"]:
        draw_at = time.time() + panel["countdown"]
        st = load_state()
        q = [x for x in st.get("queue", []) if room_key(x["room"]) != room_key(name)]
        q.append({"room": name, "prize": panel["prize"], "draw": draw_at,
                  "found_at": ts(), "page_kind": "target"})
        q.sort(key=lambda x: x["draw"])
        st["queue"] = q; save_state(st)
        log_action(name, "入队列", "剩余%s秒>%s, %s开奖" % (panel["countdown"], CFG["join_at_s"],
                   datetime.fromtimestamp(draw_at, TZ).strftime("%H:%M:%S")),
                   prize=panel["prize"], countdown_s=panel["countdown"])
        exit_room(); return "queued"
    confirmed, info = join_and_verify(name, panel)
    draw_at = load_state().get("draw_at") or time.time() + panel["countdown"]
    guard_until_draw(name, panel["prize"], draw_at)
    return "joined" if confirmed else "maybe_joined"

def patrol_once():
    if locked():
        st = load_state()
        log_action(st.get("room", ""), "锁定期恢复守房", "state=%s" % st.get("state"))
        guard_until_draw(st.get("room", ""), st.get("prize"), float(st.get("draw_at") or 0))
        return "guarded"
    # 队列到点优先返房(真实倒计时)
    st = load_state()
    q = [x for x in st.get("queue", []) if x["draw"] > time.time() + 30]
    st["queue"] = q; save_state(st)
    due = [x for x in q if x["draw"] - time.time() <= CFG["return_lead_s"]]
    if due:
        due.sort(key=lambda x: (0 if IPHONE_RE.search(x.get("prize") or "") else 1, x["draw"]))
        target = due[0]
        if goto_follow_live():
            return visit_room(target["room"])
    if not goto_follow_live():
        log_action("", "巡访失败", "没走到关注-直播中列表")
        write_status("巡访失败", last="没走到关注直播中")
        return "fail"
    rooms = live_rooms_from_list()
    log_action("", "关注直播中名单", ",".join(r[0] for r in rooms))
    write_status("巡访关注直播中", last="直播中%d人" % len(rooms))
    if not rooms:
        return "no_supply"
    for name, x, y in rooms:
        # 回列表页再进下一间(visit 后可能在房内/列表)
        if not goto_follow_live():
            break
        # 列表位置会变: visit_room 内按名重新找行; 找不到先下滑找
        r = visit_room(name)
        if r in ("joined", "maybe_joined"):
            return r
    return "patrolled"

# ---------- 亮度最低 ----------
def ensure_brightness_min():
    assert_unlocked("brightness")
    session(SETTINGS); time.sleep(2.5)
    lines, _ = ocr_lines()
    ln = find(lines, "显示与亮度")
    if not ln:
        swipe(207, 650, 207, 300, 350); time.sleep(1.5)
        lines, _ = ocr_lines(); ln = find(lines, "显示与亮度")
    if not ln:
        log_action("", "亮度设置失败", "设置页没找到显示与亮度: " + all_text(lines)[:200])
        session(DOUYIN); return False
    tap(ln["x"], ln["y"], nav=True); time.sleep(2)
    lines, png = ocr_lines()
    save_shot("brightness-before.png", png)
    # 亮度滑杆: OCR 亮度 标签下方横滑杆, 从右端拖到最左
    lab = find(lines, "亮度")
    y = (lab["y"] + 45) if lab else 300
    for x_from in (350, 120):  # 两段拖到最左, 防第一段没抓到滑块
        actions_with_retry([{
            "type": "pointer", "id": "f1", "parameters": {"pointerType": "touch"},
            "actions": [{"type": "pointerMove", "duration": 0, "x": x_from, "y": int(y)},
                        {"type": "pointerDown", "button": 0},
                        {"type": "pointerMove", "duration": 600, "x": 52, "y": int(y)},
                        {"type": "pointerUp", "button": 0}]}])
        time.sleep(1)
    time.sleep(0.5)
    lines, png = ocr_lines()
    p = save_shot("brightness-after.png", png)
    log_action("", "亮度调最低", "滑杆拖到最左, 证据 " + p)
    session(DOUYIN); time.sleep(2)
    return True

# ---------- 主循环 ----------
def run_loop():
    log_action("", "执行器启动", CODE_VER)
    while True:
        if not wda_ready():
            write_status("WDA未连接等待", last="手机未插/小助手未起")
            time.sleep(15); continue
        try:
            ensure_session()
            r = patrol_once()
            write_status("巡访间歇", last=str(r))
        except LockedError as e:
            log_action("", "禁退锁拦截", str(e))
            st = load_state()
            if st.get("draw_at"):
                guard_until_draw(st.get("room", ""), st.get("prize"), float(st["draw_at"]))
        except Exception as e:
            log_action("", "异常", repr(e)[:300])
            save_shot("error-%s.png" % now().strftime("%H%M%S"))
            time.sleep(10)
        time.sleep(CFG["patrol_pause_s"])

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "shot-ocr":
        lines, png = ocr_lines()
        p = save_shot("debug-%s.png" % now().strftime("%H%M%S"), png)
        print("page", page_kind(lines), "shot", p)
        for l in lines:
            print(l["x"], l["y"], l["text"])
    elif cmd == "brightness":
        print(ensure_brightness_min())
    elif cmd == "patrol-once":
        ensure_session(); print(patrol_once())
    elif cmd == "status":
        print(json.dumps({"wda": wda_ready(), "state": load_state()}, ensure_ascii=False))
    else:
        run_loop()
