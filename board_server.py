#!/usr/bin/env python3
# 手机抽奖看板（Windows 本地版）：只读本地福袋记录，起一个小网页服务，
# 用户手机经 Tailscale 访问。云端看板保留兜底，两边同口径：
# 双台卡 + 右侧共享「发现未参加」+ 底部今日记录，停更超 3 分钟红字，
# 每台数据时间分开标，奖品清洗只留奖品名、读不清直说「奖品没读清」。
# 只读：不操作手机、不改抽奖程序和配置。
import copy, datetime, hashlib, json, os, re, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 8770
TZ = datetime.timezone(datetime.timedelta(hours=8))
DEVICES = [("huawei", "华为", r"C:\fudai"), ("xiaomi", "小米", r"C:\fudai-xiaomi"),
           ("iphone", "iPhone", r"C:\fudai-iphone")]
LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "board.log")
_ACTIONS_CACHE = {}
_ACTIONS_LOCK = threading.Lock()
# 参加成功核验截图：同台+同房间+开奖前300秒至开奖后30秒匹配，每图只贴一轮；
# 核验未确认/状态不明不贴成功图，匹配不上显示暂无截图，不拿别轮/别台图冒充。
_SHOT_REGISTRY = {}
_SHOT_ID_RE = re.compile(r"^(huawei|xiaomi|iphone)-\d{8}-\d{6}-[0-9a-f]{8}$")
# 核验确认的唯一原始证据：action=确认 且 result 以「参加成功 …真实开奖<iso>，」开头
# （与预处理/云端同口径）。轮次汇总不带 confirmed，不能凭汇总当确认，
# 对不上确认行的汇总轮记状态不明、不贴成功图。
_SUCCESS_RE = re.compile(r"^参加成功 .*真实开奖(\S+?)，")

# --- batch7 (7.2 看板少记与数字同源): 开关与 runner 同名同读法 ---
# 每次调用现读同目录 config.json 的 batch7_enabled(FUDAI_BOARD_CONFIG
# 可指另一份供离线测试); 读失败/无文件=关=旧行为。brushboard.py
# 部署时放看板同目录(或上一级); 开关开但 import 失败也回旧行为。
HERE = os.path.dirname(os.path.abspath(__file__))
OVERRIDES_PATH = os.path.join(HERE, "result_overrides.json")
_B7_MOD = None
def _batch7_enabled():
    try:
        path = os.environ.get("FUDAI_BOARD_CONFIG") or os.path.join(HERE, "config.json")
        with open(path, encoding="utf-8-sig") as f:
            v = json.load(f).get("batch7_enabled")
            return v is True
    except Exception:
        return False

def _brushboard():
    global _B7_MOD
    if not _batch7_enabled():
        return None
    if _B7_MOD is None:
        for d in (HERE, os.path.dirname(HERE)):
            if d not in sys.path:
                sys.path.insert(0, d)
        try:
            import brushboard as _m
            _B7_MOD = _m
        except Exception as exc:
            raise RuntimeError("batch7 brushboard unavailable") from exc
    return _B7_MOD

def _overrides_union(mod):
    """展示进程只读: 本地+incoming内存并集本地优先, 绝不写回;
    读/校验失败抛错, 不拿空列表覆盖。唯一写者
    brushboard.sync_overrides_file。"""
    def _read(path, required=False):
        if not os.path.exists(path):
            if required:
                raise ValueError("overrides_missing")
            return []
        with open(path, "rb") as f:
            data = json.loads(f.read().decode("utf-8-sig"))
        return mod.validate_overrides(data, path)
    local = _read(OVERRIDES_PATH, required=True)
    incoming = _read(OVERRIDES_PATH + ".incoming")
    if not incoming:
        return local
    merged, _conflicts = mod.protect_overrides_detailed(local, incoming)
    return merged

def _prize_category(prize):
    t = str(prize or "")
    if re.search(r"iPhone|苹果\s*(?:1[678]|Duo|Air|手机)", t, re.I):
        return "iPhone"
    if re.search(r"MacBook", t, re.I):
        return "MacBook"
    if re.search(r"iPad|平板", t, re.I):
        return "平板"
    if re.search(r"红米|Redmi|小米|华为|荣耀|OPPO|vivo|三星|一加|真我|realme|手机(?!壳)", t, re.I):
        return "其他手机"
    return t.strip() or None

def parse_shot(o, key, root):
    ts_dt = parse_iso(o.get("ts_start"))
    if not ts_dt or not o.get("room"):
        return None
    m = re.match(r"^(C:\\.+?\.png)\s+\d+字节 有效PNG$", str(o.get("result") or ""))
    if not m:
        return None
    path = m.group(1)
    prefix = root + r"\shots" + "\\"
    if not path.lower().startswith(prefix.lower()):
        return None
    rest = path[len(prefix):]
    if not rest or "\\" in rest or "/" in rest or rest in (".", ".."):
        return None
    digest = hashlib.sha1(path.encode("utf-8")).hexdigest()[:8]
    return {"id": "%s-%s-%s" % (key, ts_dt.strftime("%Y%m%d-%H%M%S"), digest),
            "room": o.get("room"), "ts": o.get("ts_start"), "ts_dt": ts_dt,
            "path": path}

_SHOT_ROOM_ALIASES = {"刘媛媛媛之有物": "刘媛媛", "刘媛媛媛": "刘媛媛",
                      "陈伯全能王": "陈伯", "陈三废": "陈三废姐弟"}
def _shot_room_key(room):
    # 与 brushboard.canonical_room 同口径: 轮次房名经 merge_rounds 归一
    # (国岳30号草./彩虹夫妇.../刘媛媛·媛.. -> 去标点尾巴), 截图房名是
    # 原始 OCR 变体; 精确相等会漏绑一半确认轮 (2026-12-30 实测)。
    t = re.sub(r"^\d{1,2}月\d{1,2}日?", "", str(room or "").strip())
    t = re.sub(r"\d{1,2}月\d{1,2}.*$", "", t)
    t = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", t)
    t = re.sub(r"\d{1,2}号$", "", t)
    return _SHOT_ROOM_ALIASES.get(t, t)

def match_shot(shots, room, draw_dt, used):
    if not room or not draw_dt:
        return None
    room_key = _shot_room_key(room)
    best = None
    for s in shots or []:
        if _shot_room_key(s["room"]) != room_key or s["id"] in used:
            continue
        delta = (draw_dt - s["ts_dt"]).total_seconds()
        if -30 <= delta <= 300 and (best is None or s["ts_dt"] > best["ts_dt"]):
            best = s
    return best

def public_shot(s):
    if not s:
        return None
    _SHOT_REGISTRY[s["id"]] = s["path"]
    return {"id": s["id"], "ts": s["ts"],
            "tsHms": s["ts_dt"].strftime("%H:%M:%S")}

def log(msg):
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(datetime.datetime.now(TZ).isoformat(timespec="seconds") + " " + msg + "\n")
    except Exception:
        pass

# ---- 清洗口径：与云端看板 server/src/actions.ts 一致 ----
RAW_MARKERS = ["mode=", "轮次[", "[{", "{'", '{"', "[", "]",
               "'room'", "'prize'", "'draw_at'", "True", "False", "None"]
NON_ROOM = {"汇总", "列表页", "直播列表", "直播列表页", "首页", "关注页",
            "推荐页", "桌面", "未知", "无"}
PRIZE_RAW = ["福袋奖品", "成功参与", "后开奖", "免费购", "【"]

def plain_head(text):
    cut = len(text)
    for m in RAW_MARKERS:
        i = text.find(m)
        if 0 <= i < cut:
            cut = i
    return re.sub(r"[\s,，、:：;；'\"]+$", "", text[:cut]).strip()

INTERNAL_STATUS_MARKERS = (
    "资格表", "已关注直播间检查", "关注=", "日志节流", "claim_attempt",
    "claim_release", "effective_config", "巡房清单", "列表房间[",
    "触发检查", "通道断恢复", "runner启动", "协同",
)
def _is_internal_status_text(text):
    t = str(text or "")
    return any(m in t for m in INTERNAL_STATUS_MARKERS)

def clean_note(text):
    if not text or _is_internal_status_text(text):
        return None
    head = plain_head(str(text).strip())
    return head if len(head) >= 2 else None

def clean_doing(text):
    if not text:
        return None
    t = str(text).strip()
    if not t:
        return None
    if _is_internal_status_text(t):
        return "巡房"
    if re.search(r"runner", t, re.I):
        return "抽奖程序已结束" if "结束" in t else None
    head = plain_head(t)
    if head:
        return head
    return "抽奖程序已结束" if "结束" in t else None

def strip_unclosed_paren(name):
    cut = re.sub(r"[（(][^）)]*$", "", name).strip()
    return cut or name

def clean_room(room):
    if not room:
        return None
    t = str(room).strip()
    if not t or t in NON_ROOM:
        return None
    if any(m in t for m in RAW_MARKERS):
        return None
    return strip_unclosed_paren(t)

def clean_round_room(room):
    t = strip_unclosed_paren(re.sub(r"(?:\.{2,}|…+)\s*$", "", str(room).strip()).strip())
    if not t:
        return str(room).strip()
    if any(m in t for m in RAW_MARKERS):
        return plain_head(t) or t
    return t

def clean_prize(prize):
    t = str(prize).strip()
    if not any(m in t for m in PRIZE_RAW):
        return t
    rest = t.replace("福袋奖品", " ")
    rest = re.sub(r"[（(][^（）()]*[）)]", " ", rest)
    rest = re.sub(r"[\d.]+\s*万?人[^／/]*?成功参与", " ", rest)
    rest = re.sub(r"\d{1,2}\s*[:：]\s*\d{2}\s*后开奖", " ", rest)
    rest = re.sub(r"【[^】]*】", " ", rest)
    rest = re.sub(r"【[^】]*$", " ", rest)
    rest = rest.replace("官方正品", " ").replace("／", " ").replace("/", " ")
    rest = re.sub(r"\s+", " ", rest).strip()
    rest = re.sub(r"^[\s·,，、:：;；\-）)】]+|[\s·,，、:：;；\-（(【]+$", "", rest)
    return rest if rest else "奖品没读清"

def bare_result(result):
    if not result:
        return None
    i = str(result).rfind("结果:")
    return str(result)[i + 3:].strip() if i >= 0 else str(result)

def result_text(result, confirmed=True):
    """白名单：只认 runner 明确确认格式；否定/不确定/空/未知一律结果待查。

    实测确认格式：未中奖（弹窗读到）。中奖确认同构：中奖（弹窗读到）/
    已中奖（弹窗读到）/中奖了（弹窗读到）。含中奖字样的任意句不算中奖。
    """
    text = str(result or "").strip()
    if re.fullmatch(r"未中奖[（(]弹窗读到[）)]", text):
        return "未中奖"
    if re.fullmatch(r"(已)?中奖了?[（(]弹窗读到[）)]", text):
        return "中奖了"
    return "结果待查"

def is_iphone_prize(prize):
    """默认 iPhone 口径：iPhone/苹果+型号入选，iPad/手机壳等配件排除。"""
    t = re.sub(r"\s+", "", str(prize or "")).lower()
    if any(x in t for x in ("ipad", "手机壳", "保护壳", "保护套", "耳机", "手环", "macbook")):
        return False
    if "iphone" in t:
        return True
    return bool(re.search(r"苹果\d", t) or re.search(r"苹果(duo|air|pro|max)", t))

def marker_text(v):
    return v.strip() if isinstance(v, str) and v.strip() else None

def claim_of(q):
    for k in ("claimed_by", "claim_by", "claim_device", "assigned_to", "assignee", "owner"):
        m = marker_text(q.get(k))
        if m:
            return m
    return None

def hms_of_ms(ms):
    return datetime.datetime.fromtimestamp(ms / 1000, TZ).strftime("%H:%M:%S")

def parse_iso(s):
    try:
        return datetime.datetime.fromisoformat(str(s))
    except Exception:
        return None

def xiaomi_run_state(root):
    """小米运行状态（与云端同口径）：只读 state/display_profile.json。

    四条件满足开抽 desired_profile=draw；拔电/有人用/停抽归还恢复
    original，reason 写明原因、updated_at 是转换（停抽）时刻。reason
    括号里的 WiFi 名/前台包名去掉；读不到返回 None，页面写状态未知，
    不编。没有这份证据时才说「是否拔电没有证据」。"""
    try:
        with open(os.path.join(root, "state", "display_profile.json"), "rb") as f:
            data = json.loads(f.read().decode("utf-8", "replace"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    reason = re.sub(r"\([^)]*\)", "", str(data.get("reason") or "")).strip(" :：")
    return {"profile": data.get("profile") if data.get("profile") in ("draw", "original") else None,
            "desiredProfile": data.get("desired_profile")
            if data.get("desired_profile") in ("draw", "original") else None,
            "pending": bool(data.get("pending")),
            "reason": reason[:80] or None,
            "updatedAt": data.get("updated_at") if parse_iso(data.get("updated_at")) else None}

def _today_rounds_b7(mod, key, rounds, stats, confirmed_rounds, overrides,
                     today):
    """batch7 今日原始记录重算: 汇总/守房/确认/stats 按(设备,房名,
    开奖时间)合并去重; 参加/确认/守房/开奖分开, 守房不算确认,
    单独确认轮不丢, 未知奖品单列, 人工定性只写 manualLabel。"""
    records, results = [], {}
    def add(room, draw_at, kind, prize="", result=""):
        if not room or not draw_at:
            return
        d = parse_iso(draw_at)
        if not d or d.strftime("%Y%m%d") != today:
            return
        records.append({"device": key, "room": room, "draw_at": draw_at,
                        "kind": kind, "prize": prize,
                        "result": result,
                        "won": result_text(bare_result(result)) == "中奖了"})
        if result:
            results[(room, draw_at)] = result
    for r in rounds or []:
        # 汇总=参加+开奖, 守房重建=守房; 确认只认确认记录/stats
        kind = "guard" if r.get("_src") == "guard" else "joined"
        add(r["rawRoom"], r["drawAt"], kind, r.get("prize") or "",
            r.get("resultText") or "")
        if kind == "joined":
            add(r["rawRoom"], r["drawAt"], "draw", r.get("prize") or "",
                r.get("resultText") or "")
    for cr in confirmed_rounds or []:
        add(cr["room"], cr["draw_at"], "confirmed", cr.get("prize") or "")
    for sr in stats.get("rounds") or []:
        if not isinstance(sr, dict):
            continue
        add(sr.get("room"), sr.get("draw_at"),
            "confirmed" if sr.get("confirmed") is True else "joined",
            sr.get("prize") or "", sr.get("result") or "")
        if sr.get("confirmed") is False:
            add(sr.get("room"), sr.get("draw_at"), "guard",
                sr.get("prize") or "", sr.get("result") or "")
    out = []
    _merged = list(mod.merge_rounds(records))
    # 卡面分钟与开奖分钟可差1分钟: 每条定性只贴120秒内最近的一轮
    _ov_for = {}
    for o in overrides or []:
        if o.get("device") != key:
            continue
        _odt = parse_iso(str(o.get("draw_minute") or "") + ":00+08:00")
        if _odt is None:
            continue
        _cand = None
        for _i, _rd in enumerate(_merged):
            if str(o.get("room_contains") or "") not in str(_rd["room"]):
                continue
            _rdt = parse_iso(_rd["draw_at"])
            if _rdt is None:
                continue
            _delta = abs((_rdt - _odt).total_seconds())
            if _delta <= 120 and (_cand is None or _delta < _cand[0]):
                _cand = (_delta, _i)
        if _cand is not None:
            _ov_for.setdefault(_cand[1], []).append((_cand[0], o))
    for _ri, rd in enumerate(_merged):
        d = parse_iso(rd["draw_at"])
        if not d:
            continue
        raw_result = results.get((rd["room"], rd["draw_at"])) or rd["result"]
        item = {"room": clean_round_room(rd["room"]), "rawRoom": rd["room"],
                "drawAt": rd["draw_at"], "prize": clean_prize(rd["prize"] or ""),
                "prizeDisplay": ("未知" if rd["unknown_prize"]
                                 else clean_prize(rd["prize"] or "")
                                 if clean_prize(rd["prize"] or "") != "奖品没读清"
                                 else mod.prize_display(rd["prize"])),
                "drawHms": d.strftime("%H:%M:%S"),
                "confirmed": bool(rd["program_confirmed"]),
                "joined": bool(rd["joined"]), "guard": bool(rd["guard"]),
                "drawDone": bool(rd["draw_done"]),
                "excluded": bool(rd["excluded"]),
                "manualLabel": None, "unknownPrize": bool(rd["unknown_prize"]),
                "shot": None, "unconfirmedShot": None,
                "resultText": raw_result if raw_result in
                    ("未中奖", "中奖了", "结果待查")
                    else result_text(bare_result(raw_result))}
        _hits = sorted(_ov_for.get(_ri) or [], key=lambda x: x[0])
        if _hits:
            o = _hits[0][1]
            item["manualLabel"] = o.get("action")
            if o.get("action") == "exclude":
                item["excluded"] = True
            elif o.get("action") == "lost":
                item["manualResult"] = "未中奖（通知确认）"
        # 今日记录标签与 pending 同源(2026-12-30): 人工定性 lost 才标
        # 未中奖、exclude 标未参加; 状态不明守房轮(守房但没确认参加、
        # 人工未定性)标结果待查, 不标未中奖, 与 score.pending 一致。
        if item["excluded"] or item["manualLabel"] in ("exclude", "excluded"):
            item["resultText"] = "未参加"
        elif item["manualLabel"] == "lost":
            item["resultText"] = "未中奖"
        elif item["manualLabel"] == "won":
            item["resultText"] = "中奖了"
        elif not item["confirmed"] and (item["joined"] or item["guard"]):
            item["resultText"] = "结果待查"
        elif not item["joined"]:
            item["resultText"] = "未参加"
        out.append(item)
    out.sort(key=lambda r: r["drawHms"])
    return out

# ---- 读一台手机的本地记录 ----
def device_board(key, label, root, now):
    dev = {"key": key, "label": label, "hasData": False, "sourceTs": None,
           "sourceHms": None, "fetchedAt": None, "room": None, "doing": None,
           "last": None, "guarding": False, "guard": None, "mode": None,
           "queue": [], "todayRounds": [], "todayDiscovered": 0, "guardShot": None,
           "todayJoined": 0, "todayJoinedIphone": 0, "todayMissed": 0,
           "todaySource": "actions", "pollError": None, "alive": None,
           "statusAgeSecs": None, "runnerEnded": None,
           "stoppedEvidence": None, "todayComplete": False,
           "actionsError": None, "actionsFetchedAt": None,
           **({"batch7Enabled": True, "numbers": None, "nextRounds": None,
               "staleness": None} if _brushboard() is not None else {}),
           "todayDiscoveredIsLowerBound": True, "noRecord": False,
           "runState": xiaomi_run_state(root) if key == "xiaomi" else None}
    spath = os.path.join(root, "state", "status-now.json")
    try:
        with open(spath, "rb") as f:
            status = json.loads(f.read().decode("utf-8", "replace"))
    except FileNotFoundError:
        dev["pollError"] = "%s暂无记录/未开始" % label
        dev["noRecord"] = True
        status = {}
    except Exception:
        dev["pollError"] = "%s的状态记录读不懂，当前状态未知" % label
        status = {}

    ts = status.get("ts")
    ts_dt = parse_iso(ts) if ts else None
    age = int((now - ts_dt).total_seconds()) if ts_dt else None
    dev["hasData"] = bool(status)
    dev["sourceTs"] = ts
    dev["sourceHms"] = ts_dt.strftime("%H:%M:%S") if ts_dt else None
    # fetchedAt 是这次读到的时刻；停更判断只用 sourceTs 现算年龄。
    dev["fetchedAt"] = now.isoformat(timespec="seconds")
    dev["statusAgeSecs"] = age
    dev["alive"] = (-180 <= age <= 180) if age is not None else None
    doing_raw = str(status.get("doing") or "")
    if "runner结束" in doing_raw or "抽奖程序已结束" in doing_raw or "程序结束" in doing_raw:
        dev["runnerEnded"] = True
        dev["stoppedEvidence"] = "状态记录写明抽奖程序已结束"
    if age is None:
        if not dev["noRecord"]:
            dev["pollError"] = "没有读到%s的记录时间，当前状态未知" % label
    elif age < -180:
        dev["pollError"] = "%s记录时间比现在晚 %d 秒，时钟可能不一致" % (label, -age)
    elif age > 180:
        rs = dev.get("runState") or {}
        if rs and rs.get("desiredProfile") != "draw" and rs.get("profile") != "draw":
            # 有 display_profile 证据：直说暂停原因与停抽时间，不再说没证据。
            reason = rs.get("reason") or ""
            base = ("未充电已暂停" if "未充电" in reason else
                    "有人在用已归还" if "有人在用" in reason else
                    "不在家里WiFi已暂停" if "不在家里WiFi" in reason else
                    "已停抽" if "stop" in reason else "已暂停")
            at_dt = parse_iso(rs.get("updatedAt"))
            at = at_dt.strftime("%H:%M") if at_dt else None
            dev["pollError"] = "%s%s%s；记录停在 %d 秒前" % (
                label, base, ("，%s停抽" % at) if at else "", age)
        else:
            dev["pollError"] = (
                "%s记录停在 %d 秒前，状态写明抽奖程序已结束；是否拔电没有证据" % (label, age)
                if dev["runnerEnded"] else
                "%s记录已停更 %d 秒，原因未知；不能据此断定停抽或拔电" % (label, age))
    dev["room"] = clean_room(status.get("room"))
    dev["doing"] = clean_doing(status.get("doing"))
    dev["last"] = clean_note(status.get("last"))
    dev["mode"] = status.get("mode")

    guard_raw = status.get("guard")
    guard = None
    if isinstance(guard_raw, dict) and guard_raw.get("room") and guard_raw.get("prize") \
            and isinstance(guard_raw.get("draw_epoch"), (int, float)):
        ms = round(guard_raw["draw_epoch"] * 1000)
        if ms > int(now.timestamp() * 1000):
            guard = {"room": clean_round_room(guard_raw["room"]),
                     "prize": clean_prize(guard_raw["prize"]),
                     "drawAtMs": ms, "drawHms": hms_of_ms(ms),
                     "confirmed": guard_raw.get("confirmed")}
    dev["guarding"] = guard is not None
    dev["guard"] = guard

    seen = set()
    queue = []
    for q in status.get("queue") or []:
        if not isinstance(q, dict) or not q.get("room") or not q.get("prize") \
                or not isinstance(q.get("draw"), (int, float)):
            continue
        k = "%s|%s|%s" % (q["room"], q["prize"], q["draw"])
        if k in seen:
            continue
        seen.add(k)
        ms = round(q["draw"] * 1000)
        if ms <= int(now.timestamp() * 1000):
            continue
        if guard is not None and q["room"] == status.get("room"):
            st = "joined_waiting"
        elif status.get("room") and q["room"] == status.get("room"):
            st = "current_room"
        else:
            st = "not_joined"
        queue.append({"room": clean_round_room(q["room"]),
                      "prize": clean_prize(q["prize"]),
                      "drawAtMs": ms, "drawHms": hms_of_ms(ms),
                      "foundAt": q.get("found_at"), "status": st,
                      "sharedFrom": marker_text(q.get("shared_from")),
                      "claimBy": claim_of(q)})
    queue.sort(key=lambda r: r["drawAtMs"])
    if guard:
        dup = any(r["room"] == guard["room"] and r["prize"] == guard["prize"]
                  and r["drawAtMs"] == guard["drawAtMs"] for r in queue)
        if not dup:
            queue.append({"room": guard["room"], "prize": guard["prize"],
                          "drawAtMs": guard["drawAtMs"], "drawHms": guard["drawHms"],
                          "foundAt": None, "status": "joined_waiting",
                          "sharedFrom": None, "claimBy": None})
            queue.sort(key=lambda r: r["drawAtMs"])
    if dev["alive"] is not True or dev["runnerEnded"]:
        # 已暂停/结束：未来队列保留并标注待恢复，已过开奖的才清掉。
        now_ms = int(time.time() * 1000)
        dev["queue"] = [dict(r, status="paused_pending") for r in queue
                        if r.get("drawAtMs", 0) > now_ms]
        dev["queuePaused"] = bool(dev["queue"])
        dev["guard"] = None
        dev["guarding"] = False
    else:
        dev["queue"] = queue
        dev["queuePaused"] = False

    # 今日记录：读今天的 actions，全部奖品。按文件大小/修改时间缓存解析结果，
    # 页面每 15 秒刷新时不重复读完整天日志；文件变了才重读。
    today = now.strftime("%Y%m%d")
    apath = os.path.join(root, "logs", "actions-%s.jsonl" % today)
    rounds, missed, shots, ushshots, confirmed_rounds = [], 0, [], [], []
    mod = _brushboard()
    overrides = _overrides_union(mod) if mod is not None else []
    _adj_paths = []
    if mod is not None:
        _base = datetime.datetime.strptime(today, "%Y%m%d")
        _adj_paths = [os.path.join(
            root, "logs", "actions-%s.jsonl" %
            (_base + datetime.timedelta(days=_d)).strftime("%Y%m%d"))
            for _d in (-1, 0, 1)]
    try:
        st = os.stat(apath)
        _adj_sig = []
        for _ap in _adj_paths:
            try:
                _ast = os.stat(_ap)
                _adj_sig += [_ast.st_mtime_ns, _ast.st_size]
            except Exception:
                _adj_sig += [0, 0]
        # batch7: 缓存键含相邻日志+人工修订摘要+开关
        cache_key = (apath, st.st_mtime_ns, st.st_size,
                     mod.overrides_digest(overrides) if mod else "",
                     bool(mod), tuple(_adj_sig))
        with _ACTIONS_LOCK:
            cached = _ACTIONS_CACHE.get(root)
        if cached and cached[0] == cache_key:
            rounds = copy.deepcopy(cached[1])
            missed, shots = cached[2], cached[5]
            ushshots = cached[6] if len(cached) > 6 else []
            confirmed_rounds = cached[7] if len(cached) > 7 else []
            dev["todayComplete"] = True
            dev["actionsFetchedAt"] = cached[4]
        else:
            if mod is not None:
                # 跨日拼相邻日志, 按开奖日归日(确认前日/守房次日)
                _parts = []
                for _ap in _adj_paths:
                    try:
                        with open(_ap, "rb") as f:
                            _parts.append(f.read().decode("utf-8", "ignore"))
                    except Exception:
                        continue
                raw = "\n".join(_parts)
            else:
                with open(apath, "rb") as f:
                    raw = f.read().decode("utf-8", "ignore")
            seen_round, seen_missed, seen_shot, seen_us, seen_g, confirmed_keys = set(), set(), set(), set(), set(), set()
            for line in raw.splitlines():
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                if o.get("action") == "错过":
                    if mod is not None and str(
                            o.get("draw_at") or o.get("ts_start") or "")[:10].replace("-", "") != today:
                        continue
                    k = (o.get("room"), o.get("prize"),
                         o.get("draw_at") or o.get("ts_start"), o.get("result"))
                    if k in seen_missed:
                        continue
                    seen_missed.add(k)
                    missed += 1
                elif o.get("action") == "轮次汇总" and o.get("draw_at") and o.get("room"):
                    k = (o.get("room"), o.get("prize"), o.get("draw_at"))
                    if k in seen_round:
                        continue
                    seen_round.add(k)
                    d = parse_iso(o["draw_at"])
                    if not d or d.strftime("%Y%m%d") != today:
                        continue
                    rounds.append({"room": clean_round_room(o["room"]),
                                   "rawRoom": o["room"], "drawAt": o["draw_at"],
                                   "prize": clean_prize(o.get("prize") or ""),
                                   "drawHms": d.strftime("%H:%M:%S"),
                                   "confirmed": None, "shot": None, "_src": "summary",
                                   "resultText": result_text(bare_result(o.get("result")))})
                elif o.get("action") == "参加成功截图":
                    s = parse_shot(o, key, root)
                    if s and s["id"] not in seen_shot:
                        seen_shot.add(s["id"]); shots.append(s)
                elif o.get("action") == "守房截图未确认":
                    s = parse_shot(o, key, root)
                    if s and s["id"] not in seen_us:
                        seen_us.add(s["id"]); ushshots.append(s)
                elif o.get("action") == "守房/开奖" and o.get("draw_at") and o.get("room"):
                    k = (o["room"], o["draw_at"])
                    d = parse_iso(o["draw_at"])
                    if k not in seen_g and d and d.strftime("%Y%m%d") == today:
                        seen_g.add(k)
                        rounds.append({"room": clean_round_room(o["room"]),
                                       "rawRoom": o["room"], "drawAt": o["draw_at"],
                                       "prize": clean_prize(o.get("prize") or ""),
                                       "drawHms": d.strftime("%H:%M:%S"),
                                       "confirmed": False, "shot": None,
                                       "_src": "guard",
                                       "unconfirmedShot": None,
                                       "resultText": result_text(bare_result(o.get("result")))})
                elif o.get("action") == "确认":
                    m = _SUCCESS_RE.match(str(o.get("result") or ""))
                    if m and o.get("room") and (mod is None or
                            m.group(1)[:10].replace("-", "") == today):
                        confirmed_keys.add((o["room"], m.group(1)))
                        pm = re.match(r"^参加成功\s*(.*?)\s*[，,]",
                                      str(o.get("result") or ""))
                        confirmed_rounds.append(
                            {"room": o["room"], "draw_at": m.group(1),
                             "prize": pm.group(1) if pm else ""})
            for r in rounds:
                if (r["rawRoom"], r["drawAt"]) in confirmed_keys:
                    r["confirmed"] = True
                elif r.get("confirmed") is None:
                    r["confirmed"] = False
            rounds.sort(key=lambda r: r["drawHms"])
            shots.sort(key=lambda s: s["ts_dt"])
            ushshots.sort(key=lambda s: s["ts_dt"])
            with _ACTIONS_LOCK:
                _ACTIONS_CACHE[root] = (cache_key, copy.deepcopy(rounds),
                                        missed, today,
                                        now.isoformat(timespec="seconds"),
                                        shots, ushshots, confirmed_rounds)
            dev["todayComplete"] = True
    except Exception:
        # 读日志失败用同日缓存并标不完整；跨日缓存绝不贴今日标签。
        with _ACTIONS_LOCK:
            cached = _ACTIONS_CACHE.get(root)
        if cached and len(cached) >= 6 and cached[3] == today:
            rounds = copy.deepcopy(cached[1])
            missed, shots = cached[2], cached[5]
            ushshots = cached[6] if len(cached) > 6 else []
            confirmed_rounds = cached[7] if len(cached) > 7 else []
            dev["actionsFetchedAt"] = cached[4]
            dev["actionsError"] = "今日记录这次没读到，下面是上次读到的"
        elif cached and len(cached) >= 6:
            dev["actionsFetchedAt"] = cached[4]
            dev["actionsError"] = "今日记录还没读到；旧统计是 %s 读到的，不是今天的" % cached[4]
        else:
            dev["actionsError"] = "今日记录这次没读到，今日数不完整"
    stats = status.get("stats") or {}
    if mod is not None:
        rounds = _today_rounds_b7(mod, key, rounds, stats, confirmed_rounds,
                                  overrides, today)
        used_shots, used_us = set(), set()
        for r in rounds:
            r["shot"] = None
            r["unconfirmedShot"] = None
            draw_dt = parse_iso(r["drawAt"])
            if r.get("confirmed") is True:
                shot = match_shot(shots, r["rawRoom"], draw_dt, used_shots)
                if shot:
                    used_shots.add(shot["id"]); r["shot"] = public_shot(shot)
                r["shotLabel"] = "参与成功"  # 与开奖结果分开标
            else:
                # 未确认不放成功图; 守房图单独字段明确非成功证据
                cands = [x for x in ushshots if _shot_room_key(x["room"]) == _shot_room_key(r["rawRoom"])
                         and x["id"] not in used_us and draw_dt
                         and -120 <= (draw_dt - x["ts_dt"]).total_seconds() <= 300]
                shot = min(cands, key=lambda x: abs(
                    (draw_dt - x["ts_dt"]).total_seconds())) if cands else None
                if shot:
                    used_us.add(shot["id"])
                    r["unconfirmedShot"] = public_shot(shot)
        if dev.get("guard") and dev["guard"].get("confirmed") is True:
            g = dev["guard"]
            draw_dt = datetime.datetime.fromtimestamp(g["drawAtMs"] / 1000, TZ)
            gshots = [dict(x, room=clean_round_room(x["room"])) for x in shots]
            dev["guardShot"] = public_shot(
                match_shot(gshots, g["room"], draw_dt, set()))
        dev["todayRounds"] = rounds
        browns = [{"device": key, "room": r["rawRoom"],
                   "draw_at": r["drawAt"],
                   "joined": bool(r.get("joined")),
                   "draw_done": bool(r.get("drawDone")),
                   "program_confirmed": r.get("confirmed") is True,
                   "guard": bool(r.get("guard")),
                   "won": r.get("resultText") == "中奖了",
                   "excluded": bool(r.get("excluded")),
                   "prize_display": r.get("prizeDisplay") or "未知",
                   "unknown_prize": bool(r.get("unknownPrize")),
                   "manual_label": r.get("manualLabel")} for r in rounds]
        dev["numbers"] = mod.three_number_sets(browns)
        dev["todayJoined"] = dev["numbers"]["total"]["joined"]
        dev["todayJoinedIphone"] = sum(
            1 for r in rounds if not r.get("excluded")
            and is_iphone_prize(r["prize"]))
        dev["todayMissed"] = missed
        dev["todayDiscovered"] = len(rounds) + missed
        queue_items = [{"room": q["room"], "prize": q["prize"],
                        "draw_at": q["drawAtMs"] / 1000,
                        "drawHms": q["drawHms"]}
                       for q in dev.get("queue") or []]
        dev["nextRounds"] = mod.next_rounds(
            queue_items, n=max(4, len(queue_items)))
        dev["staleness"] = mod.staleness(
            {key: ts_dt.timestamp() if ts_dt else None},
            now.timestamp())[key]
        if dev["todayComplete"] and not dev["actionsFetchedAt"]:
            dev["actionsFetchedAt"] = now.isoformat(timespec="seconds")
        return dev
    # stats 轮次带 confirmed：未确认轮补进今日记录并标状态不明、不贴成功图；
    # 已有汇总轮次以 stats 的 confirmed 为准。
    by_key = {(r["rawRoom"], r["drawAt"]): r for r in rounds}
    for sr in stats.get("rounds") or []:
        if not isinstance(sr, dict) or not sr.get("room") or not sr.get("draw_at"):
            continue
        d = parse_iso(sr["draw_at"])
        if not d or d.strftime("%Y%m%d") != today:
            continue
        k = (sr["room"], sr["draw_at"])
        if k in by_key:
            # 任一有确认证据即确认，不让 stats 的未确认盖掉确认行证据。
            if sr.get("confirmed") is True:
                by_key[k]["confirmed"] = True
            elif by_key[k].get("confirmed") is None and sr.get("confirmed") is not None:
                by_key[k]["confirmed"] = sr["confirmed"]
            continue
        r = {"room": clean_round_room(sr["room"]), "rawRoom": sr["room"],
             "drawAt": sr["draw_at"], "prize": clean_prize(sr.get("prize") or ""),
             "drawHms": d.strftime("%H:%M:%S"), "confirmed": sr.get("confirmed"),
             "shot": None,
             "resultText": result_text(bare_result(sr.get("result")),
                                       confirmed=sr.get("confirmed") is not False)}
        rounds.append(r); by_key[k] = r
    rounds.sort(key=lambda r: r["drawHms"])
    # 同房同开奖重复条目（轮次汇总+守房重建）去重：确认优先。
    dedup = {}
    for r in rounds:
        k = (r["rawRoom"], r["drawAt"])
        if k not in dedup or (r.get("confirmed") is True and dedup[k].get("confirmed") is not True):
            dedup[k] = r
    rounds = sorted(dedup.values(), key=lambda r: r["drawHms"])
    used_shots, used_us = set(), set()
    for r in rounds:
        r["shot"] = None
        r["unconfirmedShot"] = None
        if r.get("confirmed") is False:
            draw_dt = parse_iso(r["drawAt"])
            cands = [x for x in ushshots if _shot_room_key(x["room"]) == _shot_room_key(r["rawRoom"])
                     and x["id"] not in used_us and draw_dt
                     and -120 <= (draw_dt - x["ts_dt"]).total_seconds() <= 300]
            s = min(cands, key=lambda x: abs((draw_dt - x["ts_dt"]).total_seconds())) if cands else None
            if s:
                used_us.add(s["id"]); r["unconfirmedShot"] = public_shot(s)
            continue
        s = match_shot(shots, r["rawRoom"], parse_iso(r["drawAt"]), used_shots)
        if s:
            used_shots.add(s["id"]); r["shot"] = public_shot(s)
    if dev.get("guard") and dev["guard"].get("confirmed") is not False:
        g = dev["guard"]
        draw_dt = datetime.datetime.fromtimestamp(g["drawAtMs"] / 1000, TZ)
        # 守房房间名已清洗，按清洗后房名与截图原房名清洗后比对
        gshots = [dict(s, room=clean_round_room(s["room"])) for s in shots]
        dev["guardShot"] = public_shot(match_shot(gshots, g["room"], draw_dt, set()))
    for r in rounds:
        r.pop("_src", None)
    dev["todayRounds"] = rounds
    dev["todayJoined"] = len(rounds)
    dev["todayJoinedIphone"] = sum(1 for r in rounds if is_iphone_prize(r["prize"]))
    dev["todayMissed"] = missed
    # stats 是程序重启就清零的会话计数，不能当全天口径；发现数只给下限。
    dev["todayDiscovered"] = len(rounds) + missed
    if dev["todayComplete"] and not dev["actionsFetchedAt"]:
        dev["actionsFetchedAt"] = now.isoformat(timespec="seconds")
    return dev

# 福袋情况(2026-12-19用户): 本时段巡房发现的奖品变化, 位置在手机状态与今日记录之间。
# 时段边界与 runner 一致: 08-15/15-20/20-次日01:30/01:30-03:00/03-08整理。
def prize_period(now_dt):
    mins = now_dt.hour * 60 + now_dt.minute
    base = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    if mins < 90:
        return base - datetime.timedelta(hours=4), base + datetime.timedelta(minutes=90), "20:00–次日01:30"
    for lo, hi, label in [(480, 900, "08:00–15:00"), (900, 1200, "15:00–20:00"),
                          (1200, 1530, "20:00–次日01:30"), (90, 180, "01:30–03:00"),
                          (180, 480, "03:00–08:00整理")]:
        if lo <= mins < hi:
            return (base + datetime.timedelta(minutes=lo),
                    base + datetime.timedelta(minutes=hi), label)
    return base, base + datetime.timedelta(days=1), "全天"

def prize_situation(now_dt, clean_room_fn):
    """读双台 room_state 的 prize_change, 只留本时段发现, 每间取最新一条。
    没有就空列表(页面如实写本时段还没发现), 不拿旧时段数据充数。"""
    p_start, p_end, p_label = prize_period(now_dt)
    latest = {}
    for key, label, root in DEVICES:
        if key == "iphone":
            continue
        try:
            with open(os.path.join(root, "state", "room_state.json"), encoding="utf-8") as f:
                rooms = json.load(f)
        except Exception:
            continue
        if not isinstance(rooms, dict):
            continue
        for st in rooms.values():
            if not isinstance(st, dict):
                continue
            ev = st.get("prize_change") if isinstance(st.get("prize_change"), dict) else None
            if not ev:
                # 只有本时段跳过记录没有变化事件时, 只写当前产品不编旧奖品
                skip_to = st.get("period_skip_until") or 0
                if st.get("period_skip_product") and skip_to > now_dt.timestamp():
                    at = st.get("period_skip_at") or now_dt.timestamp()
                    ev = {"room": st.get("name"), "old_prize": None,
                          "new_prize": st.get("period_skip_product"),
                          "ts": datetime.datetime.fromtimestamp(at, TZ).isoformat(timespec="seconds"),
                          "skip_until": datetime.datetime.fromtimestamp(skip_to, TZ).isoformat(timespec="seconds")}
                else:
                    continue
            ts_dt = parse_iso(ev.get("ts"))
            if not ts_dt or not (p_start <= ts_dt < p_end):
                continue
            room_disp = clean_room_fn(ev.get("room")) or str(ev.get("room") or "房间没读清")
            room_disp = re.sub(r"(月\d{1,2}日.*|\d{1,2}日.*|（\d.*)$", "", re.sub(r"^@", "", room_disp)) or room_disp
            item = {"ts": ev.get("ts"), "room": ev.get("room"), "room_display": room_disp,
                    "old_prize": ev.get("old_prize"), "new_prize": ev.get("new_prize"),
                    "device": key, "device_label": label,
                    "skip_until": ev.get("skip_until")}
            if _brushboard() is not None:
                cat = (st.get("non_iphone_category")
                       or _prize_category(ev.get("new_prize")))
                until = (st.get("non_iphone_until") or ev.get("skip_until")
                         or (datetime.datetime.fromtimestamp(
                             st["period_skip_until"], TZ).isoformat(
                                 timespec="seconds")
                             if st.get("period_skip_until") else None))
                if cat and cat != "iPhone" and until:
                    item["non_iphone_category"] = cat
                    item["non_iphone_until"] = until
                    item["non_iphone_note"] = (
                        "本小时奖品%s，停巡到%s" % (cat, str(until)[11:16]))
            cur = latest.get(room_disp)
            if cur is None or item["ts"] > cur["ts"]:
                latest[room_disp] = item
    items = sorted(latest.values(), key=lambda x: x["ts"], reverse=True)
    if _brushboard() is None:
        items = items[:10]  # batch7 开: 福袋情况全列不截断
    return {"available": True, "period_label": p_label,
            "period_start": p_start.isoformat(timespec="seconds"),
            "period_end": p_end.isoformat(timespec="seconds"),
            "generated_at": now_dt.isoformat(timespec="seconds"), "items": items}

# 现在能抽的直播间(2026-12-19用户): 上一轮巡房到现在确认还在播、奖品在抽的
# 范围(手机/iPad/平板/MacBook)、不在本时段跳过名单。只列最近30分钟确认过
# 的, 超过30分钟没再确认不列, 不假装还可用; 不抽产品/无图标/没读清不列。
_VALID_PRIZE_RE = re.compile(
    r"iPhone|苹果\s*(?:\d|Duo|Air)|MacBook|iPad|平板|红米|Redmi|"
    r"(?:小米|华为|荣耀|OPPO|vivo|三星|Samsung|一加|OnePlus|真我|realme)\s*[A-Za-z0-9]|"
    r"会员红包|手机(?!壳)", re.I)
_VALID_NON_TARGET_RE = re.compile(
    r"电动自行车|电瓶车|自行车|Osmo|大疆|相机|拍立得|洗衣|手机壳|保护壳|耳机|手环|手表", re.I)

def _valid_room_disp(clean_room_fn, room):
    raw = re.sub(r"（.*$", "", str(room or ""))
    disp = clean_room_fn(raw) or str(room or "房间没读清")
    disp = re.sub(r"(\d{1,2}月\d{1,2}日?.*|\d{1,2}日.*|（.*|\(\d.*|\d{1,2}号.*)$", "",
                  re.sub(r"^@", "", str(disp))).strip(" .。·）)（(")
    return disp or str(room or "房间没读清")

def _valid_prize_ok(prize):
    t = str(prize or "").strip()
    if not t or _VALID_NON_TARGET_RE.search(t):
        return False
    return bool(_VALID_PRIZE_RE.search(t))

def valid_rooms(now_dt, clean_room_fn, clean_prize_fn=None):
    """双台 room_state + queue 合并去重。证据取最新一条定奖品与最后看到;
    队列里有未来开奖才写下一轮, 没有不推算。本时段跳过房整间排除。"""
    now_ts = now_dt.timestamp()
    window = 30 * 60
    rooms = {}
    skip_rooms = set()
    read_any = False

    def note(disp, raw_room, prize, seen_ts, key, label, draw_ts=None):
        # 队列未来开奖轮是已知能抽, 发现超30分钟也保留但最后看到如实写 found_at
        if not disp or not seen_ts or seen_ts > now_ts + 120:
            return
        if seen_ts < now_ts - window and not (draw_ts and draw_ts > now_ts):
            return
        cur = rooms.setdefault(disp, {"room": raw_room, "room_display": disp,
                                      "prize": None, "seen_ts": 0,
                                      "devices": {}, "next_draw_ts": None,
                                      "draw_prize": None})
        cur["devices"][key] = label
        if seen_ts >= cur["seen_ts"]:
            cur["seen_ts"] = seen_ts
            cur["room"] = raw_room
            cur["prize"] = prize
        if draw_ts and draw_ts > now_ts - 30:
            if cur["next_draw_ts"] is None or draw_ts < cur["next_draw_ts"]:
                cur["next_draw_ts"] = draw_ts
                cur["draw_prize"] = prize

    for key, label, root in DEVICES:
        if key == "iphone":
            continue
        try:
            with open(os.path.join(root, "state", "room_state.json"), encoding="utf-8") as f:
                states = json.load(f)
        except Exception:
            states = None
        if isinstance(states, dict):
            read_any = True
            for st in states.values():
                if not isinstance(st, dict):
                    continue
                disp = _valid_room_disp(clean_room_fn, st.get("name"))
                if (st.get("period_skip_until") or 0) > now_ts:
                    skip_rooms.add(disp)
                    continue
                prize = st.get("last_prize_type")
                if not _valid_prize_ok(prize):
                    continue
                seen = st.get("prize_seen_at") or st.get("last_target_at")
                if not seen and not st.get("consecutive_no_icon"):
                    seen = st.get("last_visit")
                note(disp, st.get("name"), str(prize).strip(), seen, key, label)
        try:
            with open(os.path.join(root, "state", "queue.json"), encoding="utf-8") as f:
                queue = json.load(f)
        except Exception:
            queue = None
        if isinstance(queue, list):
            read_any = True
            for q in queue:
                if not isinstance(q, dict) or not _valid_prize_ok(q.get("prize")):
                    continue
                if q.get("followed_known") is False:
                    continue
                draw_ts = q.get("draw")
                found = parse_iso(q.get("found_at"))
                seen = found.timestamp() if found else None
                disp = _valid_room_disp(clean_room_fn, q.get("room"))
                note(disp, q.get("room"), str(q.get("prize")).strip(),
                     seen, key, label, draw_ts=draw_ts)
    items = []
    for disp, cur in rooms.items():
        if disp in skip_rooms or not _valid_prize_ok(cur["prize"]):
            continue
        prize_disp = clean_prize_fn(cur["prize"]) if clean_prize_fn else cur["prize"]
        if not prize_disp or prize_disp == "奖品没读清" or \
                prize_disp.replace(" ", "") == cur["prize"].replace(" ", ""):
            prize_disp = cur["prize"]
        items.append({
            "room": cur["room"], "room_display": disp,
            "prize": cur["prize"], "prize_display": prize_disp,
            "last_seen_at": datetime.datetime.fromtimestamp(
                cur["seen_ts"], TZ).isoformat(timespec="seconds"),
            "devices": sorted(cur["devices"].keys()),
            "device_labels": [cur["devices"][k] for k in sorted(cur["devices"].keys())],
            "next_draw_at": (datetime.datetime.fromtimestamp(
                cur["next_draw_ts"], TZ).isoformat(timespec="seconds")
                if cur["next_draw_ts"] else None),
        })
    items.sort(key=lambda x: (0, x["next_draw_at"]) if x["next_draw_at"]
               else (1, ""))
    # 无开奖时间的按最后看到新旧排在有开奖的之后
    with_draw = [x for x in items if x["next_draw_at"]]
    without = sorted([x for x in items if not x["next_draw_at"]],
                     key=lambda x: x["last_seen_at"], reverse=True)
    items = with_draw + without
    if _brushboard() is None:
        items = items[:12]  # batch7 开: 能抽的直播间全列不截断
    return {"available": read_any, "window_minutes": 30,
            "generated_at": now_dt.isoformat(timespec="seconds"),
            "items": items}

def history_calendar(now):
    """历史战绩日历汇总由 board_preprocess 生成在 board-data.json
    (只统计已确认参加); 读不到/过期如实 available=False, 不编造。"""
    try:
        with open(r"C:\fudai-board\board-data.json", encoding="utf-8") as f:
            data = json.load(f)
        hc = data.get("history_calendar")
        gen = parse_iso((hc or {}).get("generated_at"))
        if isinstance(hc, dict) and hc.get("available") and gen \
                and abs((now - gen).total_seconds()) <= 180:
            return hc
    except Exception:
        pass
    return {"available": False, "days": {}}

def board_data():
    now = datetime.datetime.now(TZ)
    devices = [device_board(k, label, root, now) for k, label, root in DEVICES]
    # 只加字段不删不改名：改版前已打开的旧页面继续读 /api/board 也能用。
    return {"devices": devices, "fromCache": False, "schemaVersion": 2, "apiVersion": 2,
            **({"batch7Enabled": True} if _brushboard() is not None else {}),
            "boardTask": "看板1217",
            "prizeSituation": prize_situation(now, clean_round_room),
            "validRooms": valid_rooms(now, clean_round_room, clean_prize),
            "historyCalendar": history_calendar(now),
            "servedAt": now.isoformat(timespec="seconds")}

PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>手机抽奖</title>
<style>
:root{color-scheme:light dark;--bg:#f3f5f8;--surface:#fff;--text:#17212f;--dim:#667085;--faint:#98a2b3;--border:#e6eaf0;--accent:#2563eb;--on-accent:#fff;--track:#e8ecf2;--wait:#1d4ed8;--wait-soft:#eff6ff;--amber:#b45309;--amber-soft:#fffbeb;--good:#027a48;--good-soft:#ecfdf3;--bad:#b42318;--bad-soft:#fef3f2;--gray-soft:#f2f4f7}
@media(prefers-color-scheme:dark){:root{--bg:#0d1219;--surface:#151d28;--text:#e8eef6;--dim:#9aa8bc;--faint:#6e7d92;--border:#243041;--accent:#3b82f6;--track:#1c2635;--wait:#60a5fa;--wait-soft:rgba(59,130,246,.14);--amber:#f5b04c;--amber-soft:rgba(245,176,76,.13);--good:#32d583;--good-soft:rgba(50,213,131,.13);--bad:#f97066;--bad-soft:rgba(249,112,102,.13);--gray-soft:#1c2635}}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--text);font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;min-height:100dvh;overflow-y:auto;-webkit-overflow-scrolling:touch}
#app{max-width:64rem;margin:0 auto;min-height:100dvh;display:flex;flex-direction:column;padding:0 12px}
.card{border-radius:12px;border:1px solid var(--border);background:var(--surface);box-shadow:0 1px 3px rgba(16,24,40,.05)}
.seg{display:flex;flex-shrink:0;border-radius:10px;background:var(--track);padding:3px}
.seg button{height:32px;white-space:nowrap;border:0;border-radius:8px;padding:0 10px;font-size:12px;font-weight:600;background:transparent;color:var(--dim);cursor:pointer}
.seg button.on{background:var(--accent);color:var(--on-accent);box-shadow:0 1px 2px rgba(16,24,40,.18)}
.pill{display:inline-block;border-radius:999px;padding:2px 8px;font-size:11.5px;font-weight:600}
.trunc{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.cd{font-weight:700;line-height:1;letter-spacing:-.02em;font-variant-numeric:tabular-nums}
ul{list-style:none}
.cols{display:grid;grid-template-columns:57fr 43fr;gap:8px;align-items:start}
@media(max-width:720px){.cols{grid-template-columns:1fr}}
li+li{border-top:1px solid var(--border)}
</style></head><body>
<div id="app"><p style="padding-top:24px;font-size:14px;color:var(--dim)">正在读记录…</p></div>
<script>
"use strict";
var STALE_MS=3*60*1000;
var NORMAL_MS=15000,BACKOFF_MS=[5000,10000,20000,30000],FETCH_TIMEOUT_MS=8000;
var state={view:"overview",scope:"iphone",histView:false,histMode:"count",histMonth:0,data:null,error:false,refreshing:false,fetchSeq:0,lastFetchOkAt:null,serverOffsetMs:0,failCount:0,nextFetchAt:null,timerId:null,fallbackShown:false};
function pad(n){return String(n).padStart(2,"0")}
function countdownText(ms){var s=Math.max(0,Math.floor(ms/1000)),h=Math.floor(s/3600),m=Math.floor(s%3600/60);return h>0?h+":"+pad(m)+":"+pad(s%60):pad(m)+":"+pad(s%60)}
function ageText(ms){var s=Math.max(0,Math.floor(ms/1000));if(s<10)return"不到 10 秒";if(s<60)return s+" 秒";var m=Math.floor(s/60);if(m<60)return m+" 分钟";return Math.floor(m/60)+" 小时 "+(m%60)+" 分钟"}
function esc(s){return String(s==null?"":s).replace(/[&<>"']/g,function(c){return{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]})}
function hmsLocal(ms){return new Date(ms).toLocaleTimeString("zh-CN",{timeZone:"Asia/Shanghai",hour12:false})}
function retryText(){
  var secs=state.nextFetchAt?Math.max(0,Math.ceil((state.nextFetchAt-Date.now())/1000)):null;
  return "正在自动重试"+(state.failCount?"（已失败 "+state.failCount+" 次":"")
    +(secs!=null?(state.failCount?"，":"（")+"下一次约 "+secs+" 秒后":"")
    +(state.failCount||secs!=null?"）":"");
}
function lastOkText(){
  if(!state.lastFetchOkAt)return "还没有成功读到过数据";
  return "上次成功读到是 "+hmsLocal(state.lastFetchOkAt)+"，已停更 "+ageText(Date.now()-state.lastFetchOkAt);
}
function oldDataText(){
  var served=state.data&&state.data.servedAt?hmsOfIso(state.data.servedAt):null;
  return (served?"这份旧数据是 "+served+" 的，":"")+lastOkText();
}
function normalizeData(d){
  if(!d||!Array.isArray(d.devices))return null;
  d.devices.forEach(function(dev){
    if(!Array.isArray(dev.queue))dev.queue=[];
    if(!Array.isArray(dev.todayRounds))dev.todayRounds=[];
    ["todayJoined","todayJoinedIphone","todayMissed"].forEach(function(k){if(typeof dev[k]!=="number")dev[k]=0});
  });
  return d;
}
function isIphone(p){var t=String(p||"").replace(/\s+/g,"").toLowerCase();if(/ipad|手机壳|保护壳|保护套|耳机|手环|macbook/.test(t))return false;return t.indexOf("iphone")>=0||/苹果\d/.test(t)||/苹果(duo|air|pro|max)/.test(t)}
function inScope(p){return state.scope==="all"||isIphone(p)}
function B7(){return !!(state.data&&state.data.batch7Enabled)}
function joinedCount(d){return state.scope==="all"?d.todayJoined:d.todayJoinedIphone}
var DOING_PLAIN={"通道断恢复":"恢复连接","查房发现":"查房找福袋","返房":"回直播间","轮次汇总":"记录开奖结果","点图标":"点福袋图标","进房":"进直播间","关弹窗":"关弹窗"};
function doingPhrase(x){var p=DOING_PLAIN[x]||x;return p.indexOf("已结束")>=0?p:"正在"+p}
var NON_ROOM={"通道":1,"汇总":1,"列表页":1,"列表房间":1,"直播列表":1};
function displayRoom(r){return r&&!NON_ROOM[r.trim()]?r:null}
function cleanLast(last){
  var m=last.match(/^(\S+)\s*开奖\d{4}-\d{2}-\d{2}T[\d:]+[^ ]*\s*(?:参加时剩余\d+秒\s*)?结果[:：](.+)$/);
  if(m)return m[1]+" 已开奖，"+m[2].replace(/[（(].*$/,"").trim();
  if(last.indexOf("发表评论")>=0)return"发表评论参加了";
  if(last.indexOf("点头像")>=0)return"点了头像进直播间";
  if(last.indexOf("参加成功")>=0)return"参加成功";
  if(last.length<=16&&/中奖/.test(last))return last.replace(/[(（].*$/,"").trim();
  return null;
}
function hmsOfIso(iso){return iso&&iso.length>=19?iso.slice(11,19):null}
function urgency(ms,base){return ms<=10000?"var(--bad)":ms<=30000?"var(--amber)":base}
function cdHtml(ms,base,size,longSize){
  var t=countdownText(ms),fs=t.length>5?longSize:size;
  return '<p class="cd" style="font-size:'+fs+'px;color:'+urgency(ms,base)+'">'+t+"</p>";
}
function normPrize(p){return p.toLowerCase().replace(/\s+/g,"")}
function normRoom(r){return r.trim().toLowerCase().replace(/[（(].*$/,"").replace(/(?:\.{2,}|…+)\s*$/,"").replace(/\d+\s*月\s*\d*\s*[日号]?\s*$/,"").replace(/\d+\s*$/,"").replace(/[\s·.\-—_]+$/,"").trim()}
function roomsCompat(a,b){var na=normRoom(a),nb=normRoom(b);if(!na||!nb)return false;if(na===nb)return true;var s=na.length<=nb.length?na:nb,l=na.length<=nb.length?nb:na;return s.length>=2&&l.indexOf(s)===0}
function sameRound(a,b){if(normPrize(a.prize)!==normPrize(b.prize))return false;if(!roomsCompat(a.room,b.room))return false;return Math.abs(a.drawAtMs-b.drawAtMs)<=2000}
function resolveMarker(marker,self,devices){
  if(!marker)return[];
  if(marker==="user")return["用户提醒"];
  if(marker==="peer")return devices.filter(function(d){return d.key!==self.key}).map(function(d){return d.label});
  var hit=devices.filter(function(d){return d.key===marker||d.label===marker})[0];
  return hit?[hit.label]:[];
}
function sharedDiscovered(devices,now){
  var groups=[];
  devices.forEach(function(d){
    if(freshness(d,now).alert||d.runnerEnded)return;
    d.queue.forEach(function(r){
      if(r.drawAtMs<=now||!inScope(r.prize))return;
      var g=groups.filter(function(g){
        return normPrize(g.prizes[0]||"")===normPrize(r.prize)
          &&g.rooms.some(function(room){return roomsCompat(room,r.room)})
          &&g.draws.some(function(x){return Math.abs(x.drawAtMs-r.drawAtMs)<=2000});
      })[0];
      if(!g){g={rooms:[],prizes:[],draws:[],foundAt:null,discoveredBy:{},claimedBy:{},unjoinedBy:{}};groups.push(g)}
      if(g.rooms.indexOf(r.room)<0)g.rooms.push(r.room);
      g.prizes.push(r.prize);g.draws.push({drawAtMs:r.drawAtMs,drawHms:r.drawHms});
      if(r.foundAt&&(!g.foundAt||r.foundAt<g.foundAt))g.foundAt=r.foundAt;
      var disc=r.sharedFrom?resolveMarker(r.sharedFrom,d,devices):[d.label];
      disc.forEach(function(l){g.discoveredBy[l]=1});
      resolveMarker(r.claimBy,d,devices).forEach(function(l){g.claimedBy[l]=1});
      var ownGuard=d.guard&&sameRound(r,d.guard);
      if(!ownGuard)g.unjoinedBy[d.label]=1;
    });
  });
  var rounds=[];
  groups.forEach(function(g){
    if(!Object.keys(g.unjoinedBy).length)return;
    var score=function(room){return room.length-(/\d$/.test(room)?3:0)};
    var room=g.rooms.slice().sort(function(a,b){return score(b)-score(a)})[0]||"";
    var aliases=g.rooms.filter(function(r){return r!==room&&!roomsCompat(r,room)});
    var counts={};g.prizes.forEach(function(p){counts[p]=(counts[p]||0)+1});
    var prize=Object.keys(counts).sort(function(a,b){return counts[b]-counts[a]||b.length-a.length})[0]||"";
    var first=g.draws.slice().sort(function(a,b){return a.drawAtMs-b.drawAtMs})[0];
    if(!first)return;
    var joinedBy=[],presentBy=[];
    devices.forEach(function(d){
      if(freshness(d,now).alert||d.runnerEnded)return;
      if(d.guard&&d.guard.drawAtMs>now&&sameRound(d.guard,{room:room,prize:prize,drawAtMs:first.drawAtMs}))joinedBy.push(d.label);
      else if(d.room&&g.rooms.some(function(r){return roomsCompat(r,d.room)}))presentBy.push(d.label);
    });
    rounds.push({key:normPrize(prize)+"|"+first.drawAtMs+"|"+normRoom(room),room:room,aliases:aliases,prize:prize,drawAtMs:first.drawAtMs,drawHms:first.drawHms,foundAt:g.foundAt,discoveredBy:Object.keys(g.discoveredBy),claimedBy:Object.keys(g.claimedBy),joinedBy:joinedBy,presentBy:presentBy});
  });
  return rounds.sort(function(a,b){return a.drawAtMs-b.drawAtMs});
}
function freshness(d,now){
  var iso=d.sourceTs,ms=iso?new Date(iso).getTime():null;
  var valid=ms!=null&&isFinite(ms);
  var age=valid?now-ms:null;
  var unknown=!valid||age<-STALE_MS;
  var stale=valid&&age>STALE_MS,stopped=d.alive===false;
  return{ageMs:age,stale:stale,stopped:stopped,unknown:unknown,alert:stale||stopped||unknown||!d.hasData};
}
// 小米运行状态标（与云端同口径）：display_profile 证据为准，未充电/
// 有人在用/不在家里WiFi 已暂停或已归还+停抽时间；读不到返回 null。
function runStateLabel(d){
  if(d.key!=="xiaomi"||!d.runState)return null;
  var rs=d.runState;
  if(rs.desiredProfile==="draw"||rs.profile==="draw")return{text:"充电中 · 抽奖中",paused:false};
  var reason=rs.reason||"";
  var base=reason.indexOf("未充电")>=0?"未充电已暂停"
    :reason.indexOf("有人在用")>=0?"有人在用已归还"
    :reason.indexOf("不在家里WiFi")>=0?"不在家里WiFi已暂停"
    :reason.indexOf("stop")>=0?"已停抽":"已暂停";
  var at=rs.updatedAt?hmsOfIso(rs.updatedAt):null;
  return{text:base+(at?" · "+at.slice(0,5)+"停抽":""),paused:true};
}
function staleText(d,now){
  var f=freshness(d,now);
  if(!d.hasData)return d.label+"还没有读到记录，当前状态未知";
  if(f.unknown)return d.label+"记录时间读不懂或明显在未来，当前状态未知";
  var run=runStateLabel(d);
  if(run&&run.paused)return d.label+run.text+"；记录停在 "+(d.sourceHms||"—")+"，已 "+ageText(f.ageMs||0)+"没更新";
  var base=d.label+"记录停在 "+(d.sourceHms||"—")+"，已 "+ageText(f.ageMs||0)+"没更新";
  return base+(d.runnerEnded?"；状态写明抽奖程序已结束，是否拔电没有证据":"；原因未知，不能断定停抽或拔电");
}
function livePill(d,now){
  var f=freshness(d,now);
  var run=runStateLabel(d);
  if(run&&run.paused)return '<span class="pill" style="background:var(--amber-soft);color:var(--amber);flex-shrink:0">'+esc(run.text)+"</span>";
  if(d.runnerEnded||f.stopped||f.stale||f.unknown){
    var t=d.runnerEnded?"程序已结束":f.unknown?"记录时间未知":(f.ageMs!=null?Math.max(0,Math.floor(f.ageMs/60000))+" 分钟没更新":"没在更新");
    return '<span class="pill" style="background:var(--bad-soft);color:var(--bad);flex-shrink:0">'+t+"</span>";
  }
  if(d.alive===true)return '<span style="display:flex;align-items:center;gap:4px;font-size:11.5px;color:var(--dim);flex-shrink:0"><span style="width:6px;height:6px;border-radius:50%;background:var(--good)"></span>正在更新</span>';
  return"";
}
function sharedSection(rounds,now){
  var cap=sharedCap,visible=B7()?rounds.length:(rounds.length<=cap?rounds.length:Math.max(1,cap-1)),hidden=rounds.length-visible;
  var h='<section class="card" style="display:flex;flex-direction:column;padding:10px 8px">';
  h+='<div style="display:flex;align-items:center;gap:6px"><h2 class="trunc" style="font-size:14px;font-weight:600">发现未参加</h2>';
  if(rounds.length)h+='<span class="pill" style="background:var(--amber-soft);color:var(--amber);padding:1px 6px">'+rounds.length+"</span>";
  h+="</div>";
  h+='<p class="trunc" style="margin-top:2px;font-size:11.5px;color:var(--faint)">三台共享'+(state.scope==="iphone"?" · 只看 iPhone 奖品":"")+"</p>";
  h+='<div id="sharedList" style="margin-top:4px'+(B7()?';max-height:420px;overflow-y:auto':'')+'">';
  if(rounds.length){
    h+="<ul>";
    rounds.slice(0,visible).forEach(function(r){
      var claimants=r.claimedBy.filter(function(l){return r.joinedBy.indexOf(l)<0});
      var claimText=claimants.length?claimants.join("、")+"认领":(r.joinedBy.length?"等开奖":"未认领");
      var discText=r.discoveredBy.indexOf("用户提醒")>=0?"用户提醒":r.discoveredBy.length>1?"多台都发现":r.discoveredBy.length===1?r.discoveredBy[0]+"发现":"发现来源没记录";
      h+='<li style="height:80px;display:flex;flex-direction:column;justify-content:center;overflow:hidden">';
      h+='<p class="trunc" style="font-size:14px;font-weight:600">'+esc(r.room)+"</p>";
      h+='<div style="display:flex;align-items:center;justify-content:space-between;gap:6px">';
      h+=cdHtml(r.drawAtMs-now,r.joinedBy.length?"var(--wait)":"var(--amber)",20,17);
      h+=r.joinedBy.length
        ?'<span class="pill" style="background:var(--good-soft);color:var(--good);padding:1px 6px;font-weight:500;flex-shrink:0">'+esc(r.joinedBy.join("、"))+"已参加</span>"
        :'<span class="pill" style="background:var(--gray-soft);color:var(--dim);padding:1px 6px;font-weight:500;flex-shrink:0">还没参加</span>';
      h+="</div>";
      h+='<p class="trunc" style="font-size:11.5px;color:var(--dim)">'+esc(r.prize)+"·"+r.drawHms.slice(0,5)+"开奖</p>";
      h+='<p class="trunc" style="font-size:11.5px;color:var(--faint)">'+esc(discText)+"·"+esc(claimText)
        +(r.presentBy.length?"·"+esc(r.presentBy.join("、"))+"在房":"")
        +(r.aliases.length?"·也叫「"+esc(r.aliases.join("」「"))+"」":"")+"</p>";
      h+="</li>";
    });
    h+="</ul>";
    if(hidden>0)h+='<p style="height:20px;display:flex;align-items:center;font-size:11.5px;color:var(--faint)">还有 '+hidden+" 条</p>";
  }else{
    h+='<div style="padding-top:8px"><p style="font-size:12px;line-height:1.6;color:var(--dim)">现在没有发现了还没参加的轮次。</p>'
      +'<p style="margin-top:4px;font-size:11.5px;line-height:1.6;color:var(--faint)">发现了会列在这里，不推算下一轮。</p></div>';
  }
  return h+"</div></section>";
}
function deviceCard(d,now,single,sharedCount,nextShared){
  var f=freshness(d,now);
  var guard=d.guard&&d.guard.drawAtMs>now&&inScope(d.guard.prize)?d.guard:null;
  var outGuard=d.guard&&d.guard.drawAtMs>now&&!inScope(d.guard.prize)?d.guard:null;
  var staleMin=f.ageMs!=null?Math.floor(f.ageMs/60000):0;
  var lastText=d.last?cleanLast(d.last):null;
  var h='<section class="card" style="display:flex;flex-direction:column;gap:6px;padding:8px 10px">';
  h+="<div>";
  h+='<div style="display:flex;align-items:center;justify-content:space-between;gap:8px"><h2 style="font-size:14px;font-weight:700">'+esc(d.label)+"</h2>"+livePill(d,now)+"</div>";
  if(!d.hasData){
    h+='<div style="padding-top:12px"><p style="font-size:14px;font-weight:600;line-height:1.4">还没有读到'+esc(d.label)+'的记录</p>'
      +'<p style="margin-top:4px;font-size:12px;line-height:1.6;color:var(--dim)">'+esc(d.label)+'这边暂时没有数据，点下面的「重新读取」再读一次。</p>';
    if(d.pollError)h+='<p style="margin-top:4px;font-size:12px;font-weight:500;line-height:1.6;color:var(--bad)">读取失败原因：'+esc(d.pollError)+"</p>";
    h+="</div>";
  }else{
    if(f.alert){
      h+='<p role="alert" style="margin-top:6px;border-radius:8px;background:var(--bad-soft);padding:4px 8px;font-size:12px;font-weight:600;line-height:1.4;color:var(--bad)">'
        +esc(staleText(d,now))
        +'<span style="font-weight:400">。下面是最后读到的记录</span></p>';
    }
    h+='<div style="padding-top:'+(single?12:6)+'px">';
    h+=guard
      ?'<span class="pill" style="background:var(--wait-soft);color:var(--wait)">已参加 · 等开奖</span>'
      :'<span class="pill" style="background:var(--gray-soft);color:var(--dim);font-weight:500">没有参加中的轮次</span>';
    h+='<div style="margin-top:4px">';
    h+=guard?cdHtml(guard.drawAtMs-now,"var(--wait)",single?52:42,single?42:34)
      :'<p class="cd" style="font-size:'+(single?52:42)+'px;color:var(--faint)">--:--</p>';
    h+="</div>";
    if(guard){
      h+='<p class="trunc" style="margin-top:6px;font-size:14px;font-weight:600">'+esc(guard.room)+"</p>";
      h+='<p class="trunc" style="margin-top:2px;font-size:12px;color:var(--dim)">'+esc(guard.prize)+" · "+guard.drawHms+" 开奖</p>";
      h+='<p style="margin-top:4px;font-size:11.5px;color:var(--dim)">'+(d.guardShot?shotHtml(d.guardShot,guard.confirmed,64)+' 参与成功截图 '+(d.guardShot.tsHms||""):shotHtml(null,guard.confirmed,20))+"</p>";
    }else{
      var msg=outGuard?"参加中的是「"+outGuard.room+"」的"+outGuard.prize+"，不在当前显示范围，点「全部奖品」能看到。"
        :sharedCount>0?"三台共享发现了还没参加的 "+sharedCount+" 条，在右边列着。"
        :"参加上了会在这里显示倒计时；发现了还没参加的在右边列着。";
      h+='<p style="margin-top:6px;font-size:12px;line-height:1.6;color:var(--dim)">'+esc(msg)+"</p>";
    }
    h+="</div>";
  }
  h+="</div>";
  if(d.hasData){
    if(single){
      var lastRound=d.todayRounds.filter(function(r){return inScope(r.prize)}).sort(function(a,b){return a.drawHms<b.drawHms?1:-1})[0];
      h+='<div style="border-top:1px solid var(--border);padding-top:8px">';
      if(lastRound){
        h+='<p class="trunc" style="font-size:11.5px;color:var(--faint)">最近参加 · '+lastRound.drawHms.slice(0,5)+" · "+esc(lastRound.resultText)+"</p>";
        h+='<p class="trunc" style="margin-top:2px;font-size:12px;color:var(--dim)">'+esc(lastRound.room)+" "+esc(lastRound.prize)+"</p>";
      }
      if(nextShared){
        h+='<p class="trunc" style="margin-top:8px;font-size:11.5px;color:var(--faint)">发现未参加最近一轮 · <span style="font-weight:600;color:var(--amber)">'+countdownText(nextShared.drawAtMs-now)+"</span> 后开奖</p>";
        h+='<p class="trunc" style="margin-top:2px;font-size:12px;color:var(--dim)">'+esc(nextShared.room)+" "+esc(nextShared.prize)+"</p>";
      }else{
        h+='<p class="trunc" style="margin-top:8px;font-size:12px;color:var(--dim)">现在没有发现了还没参加的轮次</p>';
      }
      h+="</div>";
    }
    h+='<div style="border-top:1px solid var(--border);padding-top:6px">';
    var room=displayRoom(d.room);
    h+='<p style="font-size:12px;line-height:1.6">'
      +(f.alert
        ?(room?'最后记录在<span style="font-weight:600">「'+esc(room)+"」</span>直播间":"最后记录不在任何直播间")
        :(room?'现在在<span style="font-weight:600">「'+esc(room)+"」</span>直播间":"现在不在任何直播间"))
      +(d.doing?"，"+esc(doingPhrase(d.doing)):"")+"</p>";
    if(d.guarding&&!d.guard)h+='<p style="margin-top:2px;font-size:12px;font-weight:500;color:var(--wait)">已参加，留在房间等开奖</p>';
    if(lastText&&!f.alert)h+='<p class="trunc" style="margin-top:2px;font-size:11.5px;color:var(--faint)">刚才：'+esc(lastText)+"</p>";
    if(single&&d.sourceHms)h+='<p style="margin-top:2px;font-size:11.5px;color:var(--faint)">这份记录是 '+d.sourceHms+" 的</p>";
    if(d.pollError&&!f.alert)h+='<p style="margin-top:2px;font-size:11.5px;font-weight:500;color:var(--bad)">最近一次读取没成功：'+esc(d.pollError)+"</p>";
    h+="</div>";
    if(B7()&&d.sourceHms){
      var staleB7=d.staleness?d.staleness.stale:(f.ageMs!=null&&f.ageMs>180000);
      h+='<p class="trunc" style="margin-top:2px;font-size:11.5px;line-height:15px;'+(staleB7?"font-weight:700;color:var(--bad)":"color:var(--faint)")+'">'
        +esc(d.label)+'数据 '+d.sourceHms+(f.ageMs!=null?" · 距今"+ageText(f.ageMs):"")+(staleB7?" · 停更超3分钟":"")+"</p>";
    }
    if(single){
      h+="<div>";
      var dUnknown=d.todayRounds.filter(function(r){return inScope(r.prize)&&r.resultText.indexOf("待查")>=0}).length;
      h+='<p class="trunc" style="font-size:11.5px;line-height:15px;color:var(--faint)">'
        +"今日参加记录 "+joinedCount(d)+(dUnknown?" · 结果待查 "+dUnknown:"")
        +" · 错过 "+d.todayMissed+(state.scope==="iphone"?"（全部奖品）":"")
        +(d.todayComplete?"":" · 今日数不完整")+"</p>";
      if(d.sourceHms)h+='<p class="trunc" style="margin-top:2px;font-size:11.5px;line-height:15px;'+(f.alert?"font-weight:600;color:var(--bad)":"color:var(--faint)")+'">数据 '+d.sourceHms+(f.ageMs!=null?" · 距今"+ageText(f.ageMs):"")+"</p>";
      h+="</div>";
    }else{
      h+='<p class="trunc" style="font-size:11.5px;line-height:15px;'+(f.alert?"font-weight:600;color:var(--bad)":"color:var(--faint)")+'">'
        +(f.alert?"数据 "+(d.sourceHms||"—")+" · "+staleMin+" 分钟没更新"
                 :"今日参加 "+joinedCount(d)+" · 数据 "+(d.sourceHms||"—"))+"</p>";
    }
  }
  return h+"</section>";
}
function shotHtml(shot,confirmed,h){
  if(B7()&&confirmed!==true)return '<span style="flex-shrink:0;font-size:11px;color:var(--faint)">未确认不放图</span>';
  if(shot)return '<a href="/shot?id='+encodeURIComponent(shot.id)+'" target="_blank" rel="noopener" title="参与成功截图 '+esc(shot.tsHms||"")+'"><img src="/shot?id='+encodeURIComponent(shot.id)+'" alt="参与成功截图" style="height:'+h+'px;width:auto;border-radius:4px;border:1px solid var(--border);vertical-align:middle"></a>';
  return '<span style="flex-shrink:0;font-size:11px;color:var(--faint)">'+(confirmed===false?"暂无成功截图":"暂无截图")+'</span>';
}
function validSection(now){
  var vr=state.data&&state.data.validRooms;
  var items=(vr&&vr.items)||[];
  var h='<section class="card" style="flex-shrink:0;padding:6px 10px;'+(B7()?'max-height:260px;overflow-y:auto':'max-height:132px;overflow:hidden')+'">';
  h+='<div style="display:flex;height:20px;align-items:baseline;justify-content:space-between;gap:8px"><h2 style="flex-shrink:0;font-size:13px;font-weight:600">现在能抽的直播间'+(vr&&vr.available?(" · "+items.length+"间"):"")+'</h2>'
    +'<p class="trunc" style="font-size:11px;color:var(--faint)">最近30分钟确认'+(items.length>4?" · 另有"+(items.length-4)+"间":"")+'</p></div>';
  if(!vr||!vr.available){
    h+='<p style="padding:1px 0 2px;font-size:11.5px;color:var(--dim)">现在能抽的直播间暂时读不到</p>';
  }else if(!items.length){
    h+='<p style="padding:1px 0 2px;font-size:11.5px;color:var(--dim)">最近半小时还没确认到能抽的直播间</p>';
  }else{
    h+="<ul>";
    (B7()?items:items.slice(0,4)).forEach(function(it){
      var seen=it.last_seen_at?String(it.last_seen_at).slice(11,16):"";
      var draw="";
      if(it.next_draw_at){
        var ms=new Date(it.next_draw_at).getTime()-now;
        draw=ms>0?(String(it.next_draw_at).slice(11,16)+"开奖"):"刚开奖";
      }
      h+='<li style="display:flex;height:21px;align-items:center;gap:6px;font-size:11.5px;padding:0">';
      h+='<span class="trunc" style="flex:1;min-width:0;font-weight:500">'+esc(it.room_display||it.room||"")+"</span>";
      h+='<span class="trunc" style="flex-shrink:0;color:var(--dim)">'+esc(it.prize_display||it.prize||"")+"</span>";
      if(draw)h+='<span class="trunc" style="flex-shrink:0;font-weight:600;color:var(--wait)">'+esc(draw)+"</span>";
      h+='<span class="trunc" style="flex-shrink:0;color:var(--faint)">'+esc(seen)+"·"+esc((it.device_labels||[]).join("/"))+"</span>";
      h+="</li>";
    });
    h+="</ul>";
  }
  return h+"</section>";
}

function prizeSection(){
  var ps=state.data&&state.data.prizeSituation;
  var h='<section class="card" style="flex-shrink:0;padding:8px 10px">';
  h+='<div style="display:flex;height:24px;align-items:baseline;justify-content:space-between;gap:8px"><h2 style="flex-shrink:0;font-size:14px;font-weight:600">福袋情况</h2>'
    +'<p class="trunc" style="font-size:11.5px;color:var(--faint)">'+esc(ps&&ps.period_label?("本时段 "+ps.period_label+" · 巡房发现的奖品变化"):"巡房发现的奖品变化")+"</p></div>";
  if(!ps||!ps.available){
    h+='<p style="padding:2px 0 4px;font-size:12px;color:var(--dim)">福袋情况暂时读不到</p>';
  }else if(!ps.items||!ps.items.length){
    h+='<p style="padding:2px 0 4px;font-size:12px;color:var(--dim)">本时段还没发现奖品变化</p>';
  }else{
    h+="<ul>";
    (B7()?ps.items:ps.items.slice(0,4)).forEach(function(it){
      var hm=it.ts?String(it.ts).slice(11,16):"";
      h+='<li style="display:flex;min-height:24px;align-items:center;gap:8px;font-size:12px;padding:2px 0">';
      h+='<span style="width:38px;flex-shrink:0;font-variant-numeric:tabular-nums;color:var(--faint)">'+esc(hm)+"</span>";
      h+='<span class="trunc" style="flex:1;min-width:0;font-weight:500">'+esc(it.room_display||it.room||"")+"</span>";
      h+='<span class="trunc" style="flex-shrink:0;color:var(--dim)">'
        +(it.old_prize?esc(it.old_prize)+" → ":"")+esc(it.new_prize||"")+"</span>";
      if(B7()&&it.non_iphone_note)h+='<span class="pill" style="background:var(--amber-soft);color:var(--amber);padding:1px 6px;flex-shrink:0">'+esc(it.non_iphone_note)+'</span>';
      else if(it.skip_until)h+='<span class="pill" style="background:var(--amber-soft);color:var(--amber);padding:1px 6px;flex-shrink:0">本时段跳过巡房</span>';
      h+="</li>";
    });
    h+="</ul>";
    if(!B7()&&ps.items.length>4)h+='<p style="font-size:11px;color:var(--faint)">另有 '+(ps.items.length-4)+' 间</p>';
  }
  return h+"</section>";
}

function histTodayKey(){
  var hc=state.data&&state.data.historyCalendar;
  if(hc&&hc.today)return hc.today;
  var d=new Date(Date.now()+state.serverOffsetMs);
  return d.getFullYear()+"-"+pad(d.getMonth()+1)+"-"+pad(d.getDate());
}
window.setHistView=function(v){state.histView=!!v;render()};
window.setHistMode=function(v){state.histMode=v;render()};
window.shiftHistMonth=function(n){state.histMonth+=n;render()};
function prizePills(prizes,cap){
  var ks=Object.keys(prizes||{}).sort(function(a,b){return prizes[b]-prizes[a]});
  var h=ks.slice(0,cap).map(function(k){
    return '<span class="pill" style="background:var(--wait-soft);color:var(--wait);padding:1px 6px;margin:1px 2px 1px 0">'+esc(k)+' ×'+prizes[k]+'</span>';
  }).join("");
  if(ks.length>cap)h+='<span style="font-size:10.5px;color:var(--faint)">另有'+(ks.length-cap)+'种</span>';
  return h;
}
function scoreSection(){
  var hc=state.data&&state.data.historyCalendar;
  var today=histTodayKey();
  var day=(hc&&hc.days&&hc.days[today])||null;
  var h='<section class="card" style="flex-shrink:0;padding:8px 10px">';
  if(!state.histView){
    h+='<div style="display:flex;height:24px;align-items:baseline;justify-content:space-between;gap:8px"><h2 style="font-size:14px;font-weight:600">今日战绩</h2>'
      +'<button type="button" onclick="setHistView(true)" style="border:0;background:transparent;color:var(--accent);font-size:12px;font-weight:600;cursor:pointer">历史</button></div>';
    if(!hc||!hc.available||!day){
      h+='<p style="padding:2px 0 4px;font-size:12px;color:var(--dim)">今日战绩暂时读不到</p>';
    }else{
      h+='<p style="font-size:12px;line-height:1.7">确认参加 <b>'+day.confirmed+'</b>'
        +(day.devices&&day.devices.huawei!=null?' · 华为 '+day.devices.huawei:'')
        +(day.devices&&day.devices.xiaomi!=null?' · 小米 '+day.devices.xiaomi:'')+'</p>';
      if(B7()&&day.detail){
        h+='<p style="font-size:12px;line-height:1.7">参加 '+day.detail.joined+' · 确认 '+day.confirmed
          +' · 守房 '+day.detail.guard+' · 中奖 '+day.detail.won
          +' · 排除 '+day.detail.excluded+' · 未知奖品 '+day.detail.unknown_prize
          +(day.detail.manual_lost?' · 人工定性未中 '+day.detail.manual_lost:'')+'</p>';
      }
      h+='<p style="line-height:1.9">'+prizePills(day.prizes,B7()?99:6)+'</p>';
      h+='<p style="font-size:11px;color:var(--faint)">'+(B7()?'参加/确认/守房/中奖/排除同源分开，人工定性不改程序确认':'仅已确认参加，不含状态不明')+'</p>';
    }
    return h+"</section>";
  }
  // 历史战绩日历: 只统计已确认参加; 无原始数据的日期空着, 未来日期空着。
  var base=new Date(today.slice(0,4)+"-"+today.slice(4,6)+"-01T00:00:00+08:00");
  base.setMonth(base.getMonth()+state.histMonth);
  var y=base.getFullYear(),mo=base.getMonth();
  var firstDow=(new Date(y,mo,1).getDay()+6)%7; // 周一=0
  var dim=new Date(y,mo+1,0).getDate();
  h+='<div style="display:flex;align-items:center;justify-content:space-between;gap:8px"><h2 style="font-size:14px;font-weight:600">历史战绩</h2>'
    +segHtml([{value:"count",label:"按次数"},{value:"prize",label:"按奖品"}],state.histMode,"setHistMode")
    +'<button type="button" onclick="setHistView(false)" style="border:0;background:transparent;color:var(--accent);font-size:12px;font-weight:600;cursor:pointer;white-space:nowrap">返回今日</button></div>';
  h+='<div style="display:flex;align-items:center;justify-content:center;gap:14px;padding:6px 0">'
    +'<button type="button" onclick="shiftHistMonth(-1)" style="border:0;background:transparent;color:var(--dim);font-size:16px;cursor:pointer">‹</button>'
    +'<span style="font-size:13px;font-weight:600">'+y+'年'+(mo+1)+'月</span>'
    +'<button type="button" onclick="shiftHistMonth(1)" style="border:0;background:transparent;color:var(--dim);font-size:16px;cursor:pointer">›</button></div>';
  if(!hc||!hc.available){
    h+='<p style="padding:2px 0 4px;font-size:12px;color:var(--dim)">历史战绩暂时读不到</p></section>';
    return h;
  }
  h+='<div style="display:grid;grid-template-columns:repeat(7,1fr);gap:4px;text-align:center;font-size:11px;color:var(--faint)">'
    +["一","二","三","四","五","六","日"].map(function(w){return '<div>'+w+'</div>'}).join("")+'</div>';
  h+='<div style="display:grid;grid-template-columns:repeat(7,1fr);gap:4px;margin-top:4px">';
  for(var i=0;i<firstDow;i++)h+='<div></div>';
  for(var dnum=1;dnum<=dim;dnum++){
    var key=y+"-"+pad(mo+1)+"-"+pad(dnum);
    var dd=hc.days?hc.days[key]:null;
    var isToday=key===today;
    h+='<div style="min-height:52px;border-radius:8px;padding:3px 4px;background:var(--gray-soft);'
      +(isToday?'outline:2px solid var(--accent);outline-offset:-2px;':'')
      +'font-size:11px;line-height:1.45;overflow:hidden">';
    h+='<div style="font-weight:600;color:'+(dd?'var(--text)':'var(--faint)')+'">'+dnum+'</div>';
    if(dd){
      if(state.histMode==="count"){
        h+='<div style="font-weight:700">确认 '+dd.confirmed+'</div>';
        if(dd.devices&&dd.devices.huawei!=null)h+='<div style="color:var(--dim)"><span style="color:var(--good)">●</span> 华为 '+dd.devices.huawei+'</div>';
        if(dd.devices&&dd.devices.xiaomi!=null)h+='<div style="color:var(--dim)"><span style="color:var(--amber)">●</span> 小米 '+dd.devices.xiaomi+'</div>';
      }else{
        h+='<div style="line-height:1.7">'+prizePills(dd.prizes,3)+'</div>';
        h+='<div style="color:var(--faint)">华 '+(dd.devices&&dd.devices.huawei!=null?dd.devices.huawei:"—")+' · 小 '+(dd.devices&&dd.devices.xiaomi!=null?dd.devices.xiaomi:"—")+'</div>';
      }
    }
    h+='</div>';
  }
  h+='</div>';
  h+='<p style="margin-top:6px;font-size:11px;color:var(--faint)">'
    +(state.histMode==="count"?"仅已确认参加，不含状态不明":"按当日已确认参加的奖品汇总，不含状态不明")
    +' · 无记录的日期空着</p>';
  return h+"</section>";
}


function todaySection(devices,multi){
  if(state.oldDay)devices=[];
  var rows=[];
  devices.forEach(function(d){d.todayRounds.filter(function(r){return inScope(r.prize)}).forEach(function(r){rows.push({drawHms:r.drawHms,room:r.room,prize:r.prize,resultText:r.resultText,deviceLabel:d.label,shot:r.shot||null,confirmed:r.confirmed,manualLabel:r.manualLabel||null,excluded:!!r.excluded,unknownPrize:!!r.unknownPrize,guard:!!r.guard})})});
  rows.sort(function(a,b){return a.drawHms<b.drawHms?1:a.drawHms>b.drawHms?-1:0});
  var cap=todayCap,visible=B7()?rows.length:Math.min(rows.length,cap),hidden=rows.length-visible;
  var joined=devices.reduce(function(s,d){return s+joinedCount(d)},0);
  var missed=devices.reduce(function(s,d){return s+d.todayMissed},0);
  var unknown=rows.filter(function(r){return r.resultText.indexOf("待查")>=0}).length;
  var h='<section class="card" style="flex-shrink:0;display:flex;flex-direction:column;padding:8px 10px">';
  h+='<div style="display:flex;height:24px;align-items:baseline;justify-content:space-between;gap:8px"><h2 style="flex-shrink:0;font-size:14px;font-weight:600">'+(state.oldDay?'昨日旧记录':'今日记录')+'</h2>'
    +'<p class="trunc" style="font-size:11.5px;color:var(--faint)">'
    +"参加记录 "+joined+(multi?"台次":"")+(unknown?" · 结果待查 "+unknown:"")
    +" · 错过 "+missed+(state.scope==="iphone"?"（全部奖品，未分奖品）":"")
    +(hidden>0?" · 另有 "+hidden+" 条":"")+(devices.some(function(d){return !d.todayComplete})?" · 今日数不完整":"")+"</p></div>";
  if(B7()){
    var nb=devices.reduce(function(a,d){var t=d.numbers&&d.numbers.total;if(t){a.joined+=t.joined;a.confirmed+=t.confirmed;a.guard+=t.guard;a.won+=t.won;a.excluded+=t.excluded;a.unknown_prize+=t.unknown_prize;a.manual_lost+=t.manual_lost}return a},
      {joined:0,confirmed:0,guard:0,won:0,excluded:0,unknown_prize:0,manual_lost:0});
    h+='<p style="font-size:11.5px;color:var(--dim)">参加 '+nb.joined+' · 确认 '+nb.confirmed+' · 守房 '+nb.guard
      +' · 中奖 '+nb.won+' · 排除 '+nb.excluded+' · 未知奖品 '+nb.unknown_prize
      +(nb.manual_lost?' · 人工定性未中 '+nb.manual_lost:'')+'（三套数字同源）</p>';
  }
  h+='<div id="todayList"'+(B7()?' style="max-height:480px;overflow-y:auto"':'')+'>';
  if(rows.length){
    h+="<ul>";
    rows.slice(0,visible).forEach(function(r){
      h+='<li style="display:flex;height:24px;align-items:center;gap:8px;font-size:12px">';
      h+='<span style="width:38px;flex-shrink:0;font-variant-numeric:tabular-nums;color:var(--faint)">'+r.drawHms.slice(0,5)+"</span>";
      if(multi)h+='<span style="width:28px;flex-shrink:0;color:var(--dim)">'+esc(r.deviceLabel)+"</span>";
      h+='<span class="trunc" style="flex:1;min-width:0;font-weight:500">'+esc(r.room)+"</span>";
      h+='<span class="trunc" style="max-width:76px;flex-shrink:0;color:var(--dim)">'+esc(r.prize)+"</span>";
      // 截图是开奖前拍的参与成功图，标注参与成功；未中奖是开奖结果，两件事分开，
      // 不把参与成功等开奖的截图挂在未中奖结果上（2026-12-25 用户纠正）。
      if(r.shot&&(!B7()||r.confirmed===true))h+='<span style="flex-shrink:0;display:inline-flex;align-items:center;gap:3px">'+shotHtml(r.shot,r.confirmed,20)
        +'<span style="font-size:11px;color:var(--wait)">参与成功</span></span>';
      else h+=shotHtml(null,r.confirmed,20);
      if(B7()&&r.manualLabel)h+='<span class="pill" style="background:var(--gray-soft);color:var(--dim);padding:1px 6px;flex-shrink:0">人工定性:'+(r.manualLabel==="lost"?"未中":r.manualLabel==="exclude"?"排除":esc(r.manualLabel))+'</span>';
      if(B7()&&r.unknownPrize)h+='<span class="pill" style="background:var(--amber-soft);color:var(--amber);padding:1px 6px;flex-shrink:0">奖品未知</span>';
      h+=r.resultText==="中奖了"
        ?'<span class="pill" style="background:var(--good-soft);color:var(--good);padding:1px 6px;flex-shrink:0">中奖了</span>'
        :'<span style="flex-shrink:0;font-weight:500;color:'+(r.resultText.indexOf("等")>=0?"var(--wait)":"var(--dim)")+'">'+esc(r.resultText)+"</span>";
      h+="</li>";
    });
    h+="</ul>";
  }else{
    h+='<p style="padding-top:4px;font-size:12px;color:var(--dim)">'+(state.scope==="iphone"?"今天还没有参加过 iPhone 福袋。":"今天还没有参加过福袋。")+"</p>";
  }
  return h+"</div></section>";
}
function nextSection(devices,now){
  if(!B7())return"";
  var items=[];
  devices.forEach(function(d){var nr=d.nextRounds;if(nr&&nr.items)nr.items.forEach(function(it){items.push({room:it.room,prize:it.prize,drawHms:it.drawHms,deviceLabel:d.label,drawAt:it.draw_at})})});
  items.sort(function(a,b){return (a.drawAt||0)-(b.drawAt||0)});
  var h='<section class="card" style="flex-shrink:0;display:flex;flex-direction:column;padding:8px 10px">';
  h+='<div style="display:flex;height:24px;align-items:baseline;justify-content:space-between;gap:8px"><h2 style="font-size:14px;font-weight:600">接下来轮次</h2>'
    +'<p class="trunc" style="font-size:11.5px;color:var(--faint)">'+(items.length<4?("不足4轮，现有"+items.length+"轮，不编造"):("共"+items.length+"轮"))+'</p></div>';
  if(items.length){
    h+='<div style="max-height:240px;overflow-y:auto"><ul>';
    items.forEach(function(it){
      h+='<li style="display:flex;height:24px;align-items:center;gap:8px;font-size:12px">'
        +'<span style="width:38px;flex-shrink:0;font-variant-numeric:tabular-nums;color:var(--faint)">'+esc(String(it.drawHms||"").slice(0,5))+'</span>'
        +'<span style="width:28px;flex-shrink:0;color:var(--dim)">'+esc(it.deviceLabel)+'</span>'
        +'<span class="trunc" style="flex:1;min-width:0;font-weight:500">'+esc(it.room||"")+'</span>'
        +'<span class="trunc" style="flex-shrink:0;color:var(--dim)">'+esc(it.prize||"")+'</span></li>';
    });
    h+='</ul></div>';
  }else{
    h+='<p style="padding-top:4px;font-size:12px;color:var(--dim)">接下来没有已知轮次，不推算。</p>';
  }
  return h+'</section>';
}
var sharedCap=4,todayCap=4;
function segHtml(options,value,fn){
  var h='<div class="seg" role="tablist">';
  options.forEach(function(o){
    h+='<button type="button" role="tab" class="'+(value===o.value?"on":"")+'" onclick="'+fn+"('"+o.value+"')\">"+esc(o.label)+"</button>";
  });
  return h+"</div>";
}
window.setView=function(v){state.view=v;render()};
window.setScope=function(v){state.scope=v;render()};
window.refreshNow=function(){fetchBoard()};
function render(){
  try{renderInner();state.fallbackShown=false}
  catch(e){
    state.error=true;
    var app=document.getElementById("app");
    var msg="页面显示出了问题，"+oldDataText()+"，"+retryText()+"。下面不显示旧记录冒充实时，恢复后会自动显示新数据。";
    if(state.fallbackShown){var el=document.getElementById("fallbackMsg");if(el)el.textContent=msg;return}
    state.fallbackShown=true;
    app.innerHTML='<p id="fallbackMsg" role="alert" style="padding-top:24px;font-size:14px;font-weight:500;line-height:1.6;color:var(--bad)">'+esc(msg)+"</p>"
      +'<button type="button" onclick="refreshNow()" style="margin-top:12px;height:32px;border:0;border-radius:999px;background:var(--accent);padding:0 16px;font-size:12px;font-weight:600;color:var(--on-accent);cursor:pointer">重新读取</button>';
  }
}
function renderInner(){
  window.__boardScrollY=window.scrollY||0;
  var app=document.getElementById("app"),now=Date.now()+state.serverOffsetMs;
  var data=state.data;
  if(state.error&&!data){
    app.innerHTML='<p role="alert" style="padding-top:24px;font-size:14px;font-weight:500;line-height:1.6;color:var(--bad)">看板数据没读出来，'
      +esc(lastOkText())+"，"+esc(retryText())+"，不用一直点，恢复后会自动显示。</p>"
      +'<button type="button" onclick="refreshNow()" style="margin-top:12px;height:32px;border:0;border-radius:999px;background:var(--accent);padding:0 16px;font-size:12px;font-weight:600;color:var(--on-accent);cursor:pointer">'
      +(state.refreshing?"正在读…":"重新读取")+"</button>";
    return;
  }
  if(!data)return;
  var devices=data.devices||[],multi=devices.length>1;
  var selected=devices.filter(function(d){return d.key===state.view})[0]||null;
  var activeView=!multi?(devices[0]?devices[0].key:"overview"):selected?state.view:"overview";
  var activeDevice=activeView==="overview"?null:(devices.filter(function(d){return d.key===activeView})[0]||devices[0]||null);
  var shared=sharedDiscovered(devices,now);
  var todayDevices=activeDevice?[activeDevice]:devices;
  var h="";
  if(devices.every(function(d){return !d.hasData})){
    h+='<section style="padding-top:24px;flex:1"><p style="font-size:14px;font-weight:600">还没有读到记录</p>'
      +'<p style="margin-top:4px;font-size:12px;color:var(--dim)">点下面的「重新读取」读一次 Windows 上的福袋记录。</p>';
    devices.forEach(function(d){if(d.pollError)h+='<p style="margin-top:4px;font-size:12px;font-weight:500;color:var(--bad)">'+esc(d.label)+"读取失败原因："+esc(d.pollError)+"</p>"});
    h+="</section>";
  }else{
    h+='<div style="display:flex;align-items:center;gap:8px;padding-top:10px">';
    if(multi)h+=segHtml([{value:"overview",label:"总览"}].concat(devices.map(function(d){return{value:d.key,label:d.label}})),activeView,"setView");
    h+=segHtml([{value:"iphone",label:"只看 iPhone 奖品"},{value:"all",label:"全部奖品"}],state.scope,"setScope");
    h+="</div>";
    var alerts=devices.filter(function(d){return freshness(d,now).alert});
    var servedDay=data.servedAt?new Date(data.servedAt).toDateString():null;
    state.oldDay=!!(servedDay&&servedDay!==new Date(now).toDateString());
    if(state.error||alerts.length||state.oldDay){
      h+='<p role="alert" style="margin-top:8px;border-radius:8px;background:var(--bad-soft);padding:6px 8px;font-size:12px;font-weight:600;line-height:1.5;color:var(--bad)">';
      if(state.oldDay)h+="已经换日，下面是昨天的旧记录，不是今天的。";
      if(state.error)h+="页面没读到新数据，"+esc(oldDataText())+"，"+esc(retryText())+"，下面是旧记录，不是实时。";
      h+=alerts.map(function(d){return esc(staleText(d,now))}).join("；");
      h+="</p>";
    }
    h+='<div style="padding:8px 0"><div style="display:flex;flex-direction:column;gap:8px">';
    h+='<div class="cols">';
    h+='<div style="display:flex;min-width:0;flex-direction:column;gap:8px">';
    if(activeView==="overview")devices.forEach(function(d){h+=deviceCard(d,now,false,shared.length,null)});
    else if(activeDevice)h+=deviceCard(activeDevice,now,true,shared.length,shared[0]||null);
    h+=validSection(now);
    h+="</div>";
    h+='<div style="display:flex;min-width:0;flex-direction:column;gap:8px">'+sharedSection(shared,now)+scoreSection()+"</div>";
    h+="</div>";
    h+=prizeSection();
    h+=nextSection(todayDevices,now);
    h+=todaySection(todayDevices,multi);
    h+="</div></div>";
  }
  h+='<footer style="border-top:1px solid var(--border);padding:8px 0"><div style="display:flex;align-items:center;gap:12px">'
    +'<button type="button" onclick="refreshNow()" style="height:32px;flex-shrink:0;border:0;border-radius:999px;background:var(--accent);padding:0 16px;font-size:12px;font-weight:600;color:var(--on-accent);cursor:pointer">'
    +(state.refreshing?"正在读…":"重新读取")+"</button>"
    +(state.error
      ?'<p class="trunc" style="font-size:11.5px;font-weight:500;color:var(--bad)">没读到新记录 · '+esc(lastOkText())+" · "+esc(retryText())+"</p>"
      :'<p style="font-size:11.5px;color:var(--faint)">页面每 15 秒自动更新一次，读不到会自动重试 · 家里电脑直读</p>')
    +"</div></footer>";
  app.innerHTML=h;
  if(window.__boardScrollY)window.scrollTo(0,window.__boardScrollY);
}
function scheduleFetch(delay){
  if(state.timerId)clearTimeout(state.timerId);
  state.nextFetchAt=Date.now()+delay;
  state.timerId=setTimeout(function(){state.timerId=null;state.nextFetchAt=null;fetchBoard()},delay);
}
function fetchBoard(){
  if(state.refreshing)return;
  if(state.timerId){clearTimeout(state.timerId);state.timerId=null;state.nextFetchAt=null}
  state.refreshing=true;
  var seq=++state.fetchSeq;
  var ctrl=("AbortController" in window)?new AbortController():null;
  var timer=ctrl?setTimeout(function(){ctrl.abort()},FETCH_TIMEOUT_MS):null;
  var req=fetch("/api/board",{cache:"no-store",signal:ctrl?ctrl.signal:undefined}).then(function(r){
    if(!r.ok)throw new Error(r.status);
    return r.json();
  });
  // 没有 AbortController 的旧浏览器也要超时放行，不能让 refreshing 永远卡住、后续重试全被挡。
  var timed=new Promise(function(resolve,reject){
    setTimeout(function(){reject(new Error("timeout"))},FETCH_TIMEOUT_MS+2000);
    req.then(resolve,reject);
  });
  timed.then(function(d){
    if(seq!==state.fetchSeq)return;
    d=normalizeData(d);
    if(!d)throw new Error("bad-data");
    if(d.servedAt)state.serverOffsetMs=new Date(d.servedAt).getTime()-Date.now();
    state.data=d;state.error=false;state.failCount=0;state.refreshing=false;state.lastFetchOkAt=Date.now();
    scheduleFetch(NORMAL_MS);render();
  }).catch(function(){
    if(seq!==state.fetchSeq)return;
    state.error=true;state.failCount+=1;state.refreshing=false;
    scheduleFetch(BACKOFF_MS[Math.min(state.failCount-1,BACKOFF_MS.length-1)]);
    render();
  }).then(function(){if(timer)clearTimeout(timer)});
}
function fetchIfDue(){
  if(state.refreshing)return;
  if(state.error||!state.lastFetchOkAt||Date.now()-state.lastFetchOkAt>=NORMAL_MS)fetchBoard();
}
fetchBoard();
setInterval(render,1000);
window.addEventListener("online",fetchIfDue);
document.addEventListener("visibilitychange",function(){if(!document.hidden)fetchIfDue()});
</script></body></html>
"""

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        # 旧页面请求兼容：/api/board 带任何查询参数（?v=旧版本号等）都返回同一份数据；
        # /api/board.json 是同一接口的别名。路径判断只看路径部分，不被参数干扰。
        from urllib.parse import urlparse
        req_path = urlparse(self.path).path
        if req_path.startswith("/api/board"):
            try:
                body = json.dumps(board_data(), ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as e:
                log("api error: %r" % (e,))
                self.send_error(500)
        elif req_path.startswith("/shot"):
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query)
            sid = (q.get("id") or [""])[0]
            path = _SHOT_REGISTRY.get(sid) if _SHOT_ID_RE.match(sid or "") else None
            roots = [r + r"\shots" + "\\" for _k, _l, r in DEVICES]
            if not path or not any(path.lower().startswith(x.lower()) for x in roots) \
                    or not os.path.isfile(path):
                self.send_error(404); return
            with open(path, "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Cache-Control", "private, max-age=300")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif req_path.startswith("/healthz"):
            body = ("ok " + datetime.datetime.now(TZ).isoformat(timespec="seconds")).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif req_path == "/":
            body = PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_error(404)

    def log_message(self, fmt, *args):
        pass


def _write_board_process_status(name):
    """Batch0: 回报实际加载路径/摘要/启动时间/有效开关(失败不阻断展示)。"""
    try:
        for _d in (HERE, os.path.dirname(HERE)):
            if _d not in sys.path:
                sys.path.insert(0, _d)
        import config_check as _cc
        _cfg = {}
        try:
            with open(os.environ.get("FUDAI_BOARD_CONFIG") or
                      os.path.join(HERE, "config.json"),
                      encoding="utf-8-sig") as _f:
                _cfg = json.load(_f)
        except Exception:
            _cfg = {}
        _cc.write_process_status(
            os.path.join(HERE, "state"), name,
            module_files=[os.path.join(HERE, "board_preprocess.py"),
                          os.path.join(HERE, "board_server.py"),
                          os.path.join(HERE, "brushboard.py")],
            raw_config=_cfg if isinstance(_cfg, dict) else {},
            entry_file=os.path.abspath(__file__))
    except Exception:
        pass

if __name__ == "__main__":
    _write_board_process_status("board-server")
    log("board server starting on port %d (pid %d)" % (PORT, os.getpid()))
    # 绑全部网卡，靠 Windows 防火墙只放行 Tailscale 网段 100.64.0.0/10
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
