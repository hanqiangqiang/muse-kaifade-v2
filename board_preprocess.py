#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Windows 本地看板数据预处理（只读，不改抽奖程序、不操作手机）。

用户 2026-12-18 要求：Windows 记录先整理好，看板采集调用已处理数据。
本脚本周期读双台 status-now.json / actions-YYYYMMDD.jsonl /
小米 display_profile.json，做：
- 今日轮次解析去重、错过计数；
- 截图匹配（同台+同房间+开奖前300秒至开奖后30秒、每张只贴一轮、
  核验未确认/状态不明轮不贴成功截图 shot=None，匹配不上 shot=None 不冒充）；
- 守房截图匹配；小米运行状态清洗；
- 房间/奖品显示名规则清洗（room_display/prize_display）；
- 今日轮次与 stats 轮次合并去重 + 战绩聚合（程序算，不用模型算）；
原子写 C:\\fudai-board\\board-data.json。
本地千问只做文字归一建议（qwen_suggestions.json，由独立低频任务生成），
本脚本只在建议通过程序校验（落在已知主播/奖品词表内）时才采用，
校验不过用规则结果兜底。千问不算数字、不看图、不进实时回路。
失败只写日志、不影响抽奖；云端采集读不到/过期自动回退直读。
回滚：停计划任务 FudaiBoardPreprocess 并删 board-data.json，云端自动回退。
"""
import datetime, glob, hashlib, json, os, re, sys, time
try:
    from board_guard import validate_board
except Exception:
    validate_board = None

TZ = datetime.timezone(datetime.timedelta(hours=8))
DEVICES = [("huawei", "华为", r"C:\fudai"), ("xiaomi", "小米", r"C:\fudai-xiaomi"),
           ("iphone", "iPhone", r"C:\fudai-iphone")]
OUT = r"C:\fudai-board\board-data.json"
LOG = r"C:\fudai-board\preprocess.log"
SUGGEST = r"C:\fudai-board\qwen_suggestions.json"
OVERRIDES = r"C:\fudai-board\result_overrides.json"
SHOT_BEFORE, SHOT_AFTER = 300, 30
INTERVAL = 20

KNOWN_HOSTS = ["陈泽", "陈伯", "旭旭宝宝", "彩虹夫妇", "琦儿", "陈三废姐弟",
               "高芋芋", "秦磊", "国岳", "潮爸老刘", "刘媛媛", "贾乃亮",
               "孙坚", "巴图", "四火姐姐", "孙铱", "董先生", "小小101"]
PRIZE_RE = re.compile(r"(iPhone\s?\d+\s?(?:Pro\s?Max|Pro|Plus)?|苹果\s?(?:\d+\s?(?:Pro\s?Max|Pro)?|Duo|Air)|"
                      r"iPad|MacBook|红米[^\s，。]*|小米[^\s，。]*|华为[^\s，。]*)", re.I)
# 核验确认的唯一原始证据：action=确认 且 result 以「参加成功 …真实开奖<iso>，」开头
# （runner 实测格式）。轮次汇总本身不带 confirmed 字段，不能凭汇总当确认，
# 也不能因为没字段就把已确认轮全记不明（2026-12-18 22:58 华为 confirmed=0 事故）。
SUCCESS_RE = re.compile(r"^参加成功 .*真实开奖(\S+?)，")


def now():
    return datetime.datetime.now(TZ)


def iso(dt):
    return dt.isoformat(timespec="seconds") if dt else None


def parse_iso(v):
    try:
        dt = datetime.datetime.fromisoformat(str(v))
        return dt if dt.tzinfo else dt.replace(tzinfo=TZ)
    except Exception:
        return None


def log(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (iso(now()), msg))
    except Exception:
        pass


def load_json(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return json.load(f)
    except Exception:
        return None


def clean_room(room, suggestions):
    raw = str(room or "").strip()
    s = suggestions.get(raw)
    if s and any(h in s for h in KNOWN_HOSTS) and len(s) <= 20:
        return s  # 千问建议已校验：落在已知主播词表内
    for h in KNOWN_HOSTS:
        if h in raw:
            rest = raw.split(h, 1)[1].lstrip()
            if rest.startswith("·"):
                # 「刘媛媛·媛之有物」保留分隔符；「刘媛媛·媛」是截断碎片，丢掉单字后缀
                suffix = rest[1:].strip(" .。·）)（(")
                suffix = re.sub(r"[.。…]+$", "", suffix)[:8]
                if len(suffix) > 1 and not suffix.startswith(("专属", "直播")):
                    return h + "·" + suffix
                return h
            # 保留主播名后的短后缀（如 贾乃亮12.1），去掉截断碎片
            tail = rest.strip(" .。·）)（(")
            tail = re.sub(r"\.+$", "", tail)[:8]
            return h + tail if tail and not tail.startswith(("专属", "直播")) else h
    s = re.sub(r"^[）)（(\s·.]+", "", raw)
    s = re.sub(r"[.。…]+$", "", s).strip()
    return s[:16] or "房间没读清"


def clean_prize(prize, suggestions):
    raw = str(prize or "").strip()
    s = suggestions.get(raw)
    if s and PRIZE_RE.fullmatch(s.replace(" ", "")) is None and PRIZE_RE.search(s) and len(s) <= 24:
        return s
    m = PRIZE_RE.search(raw.replace(" ", ""))
    if m:
        return m.group(1)
    if "会员红包" in raw:
        return "会员红包"
    return "奖品没读清"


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


def match_shot(shots, room, draw_dt, used):
    if not room or not draw_dt:
        return None
    best = None
    for s in shots:
        if s["room"] != room or s["id"] in used:
            continue
        delta = (draw_dt - s["ts_dt"]).total_seconds()
        if -SHOT_AFTER <= delta <= SHOT_BEFORE:
            if best is None or s["ts_dt"] > best["ts_dt"]:
                best = s
    return best


def public_shot(s):
    if not s:
        return None
    return {"id": s["id"], "ts": s["ts"], "path": s["path"]}


def attach(rounds, shots, used):
    for r in rounds:
        # 核验未确认/状态不明：成功截图不贴（shot=None），守房截图另走
        # unconfirmed_shot 并明确标注非成功证据（2026-12-19 用户问无截图）。
        s = None if r.get("confirmed") is False else match_shot(
            shots, r.get("room"), parse_iso(r.get("draw_at")), used)
        if s:
            used.add(s["id"])
        r["shot"] = public_shot(s)
        r.setdefault("unconfirmed_shot", None)


def attach_unconfirmed(rounds, ushshots, used):
    for r in rounds:
        if r.get("confirmed") is not False:
            r["unconfirmed_shot"] = None
            continue
        draw_dt = parse_iso(r.get("draw_at"))
        s = None
        if draw_dt:
            cands = [x for x in ushshots if x["room"] == r.get("room")
                     and x["id"] not in used
                     and -120 <= (draw_dt - x["ts_dt"]).total_seconds() <= 300]
            if cands:
                s = min(cands, key=lambda x: abs((draw_dt - x["ts_dt"]).total_seconds()))
        if s:
            used.add(s["id"])
        r["unconfirmed_shot"] = public_shot(s)


def parse_actions(root, key, today):
    path = os.path.join(root, "logs", "actions-%s.jsonl" % today)
    rounds, missed, shots, ushshots, guard_rounds = [], 0, [], [], []
    seen, seen_m, seen_s, seen_us, seen_g, confirmed_keys = set(), set(), set(), set(), set(), set()
    try:
        f = open(path, encoding="utf-8", errors="replace")
    except Exception:
        return None
    with f:
        for line in f:
            if ('"错过"' not in line and '"轮次汇总"' not in line
                    and '"参加成功' not in line and '"守房' not in line):
                continue
            try:
                o = json.loads(line)
            except Exception:
                continue
            act = o.get("action")
            if act == "错过":
                k = (o.get("room"), o.get("prize"),
                     o.get("draw_at") or o.get("ts_start"), o.get("result"))
                if k not in seen_m:
                    seen_m.add(k); missed += 1
            elif act == "轮次汇总" and o.get("draw_at"):
                k = (o.get("room"), o.get("prize"), o.get("draw_at"))
                if k in seen:
                    continue
                seen.add(k)
                result = str(o.get("result", ""))
                if "结果:" in result:
                    result = result.split("结果:", 1)[1].strip()
                rounds.append({"room": o.get("room"), "prize": o.get("prize"),
                               "draw_at": o.get("draw_at"), "result": result})
            elif act == "参加成功截图":
                s = parse_shot(o, key, root)
                if s and s["id"] not in seen_s:
                    seen_s.add(s["id"]); shots.append(s)
            elif act == "守房截图未确认":
                s = parse_shot(o, key, root)
                if s and s["id"] not in seen_us:
                    seen_us.add(s["id"]); ushshots.append(s)
            elif act == "守房/开奖" and o.get("draw_at") and o.get("room"):
                # 状态不明轮次只在 stats 内存里、重启清零；守房记录带
                # prize/draw_at/result，从日志重建才不丢旧轮次。
                k = (o.get("room"), o.get("draw_at"))
                if k not in seen_g:
                    seen_g.add(k)
                    guard_rounds.append({"room": o.get("room"),
                                         "prize": o.get("prize") or "",
                                         "draw_at": o.get("draw_at"),
                                         "result": str(o.get("result") or ""),
                                         "confirmed": False})
            elif act == "确认":
                m = SUCCESS_RE.match(str(o.get("result") or ""))
                if m and o.get("room"):
                    confirmed_keys.add((o["room"], m.group(1)))
    # 汇总轮次按同房间+真实开奖时间对确认行：对上=True，对不上=False（状态不明，
    # 不贴成功图）。stats 轮次自带 confirmed，合并时任一为 True 即确认。
    for r in rounds:
        r["confirmed"] = (r.get("room"), r.get("draw_at")) in confirmed_keys
    rounds.sort(key=lambda x: x["draw_at"])
    shots.sort(key=lambda x: x["ts_dt"])
    ushshots.sort(key=lambda x: x["ts_dt"])
    guard_rounds.sort(key=lambda x: x["draw_at"])
    return rounds, missed, shots, ushshots, guard_rounds


def run_state():
    data = load_json(r"C:\fudai-xiaomi\state\display_profile.json")
    if not isinstance(data, dict):
        return None
    reason = re.sub(r"\([^)]*\)", "", str(data.get("reason") or "")).strip(" :：")
    return {"profile": data.get("profile") if data.get("profile") in ("draw", "original") else None,
            "desired_profile": data.get("desired_profile")
            if data.get("desired_profile") in ("draw", "original") else None,
            "pending": bool(data.get("pending")),
            "reason": reason[:80] or None,
            "updated_at": data.get("updated_at") if parse_iso(data.get("updated_at")) else None}


def _is_won(res):
    """真中奖判定: 含中奖且不含未中/没中/需核实。
    「弹窗含中奖字样需核实」是优惠券弹窗待查, 不是中奖 (2026-12-20 won2假中奖)。"""
    res = str(res or "")
    return "中奖" in res and "未中" not in res and "没中" not in res and "需核实" not in res


def merge_and_score(today_rounds, stats_rounds, suggestions, guard_rounds=None):
    """合并去重（同房间+开奖时间），战绩程序聚合。"""
    merged, seen = [], {}
    for src in (stats_rounds, today_rounds, guard_rounds):
        for r in src or []:
            k = (r.get("room"), r.get("draw_at"))
            if k in seen:
                old = seen[k]
                if not old.get("shot") and r.get("shot"):
                    old["shot"] = r["shot"]
                if not old.get("unconfirmed_shot") and r.get("unconfirmed_shot"):
                    old["unconfirmed_shot"] = r["unconfirmed_shot"]
                # 同一轮两份记录：任一有确认证据即确认；结果优先已读到的
                # （未中/中奖），不让 stats 的「记待查」盖掉汇总的已读结果。
                if r.get("confirmed") is True:
                    old["confirmed"] = True
                elif old.get("confirmed") is None and r.get("confirmed") is not None:
                    old["confirmed"] = r["confirmed"]
                old_res, new_res = str(old.get("result") or ""), str(r.get("result") or "")
                if ("未中" in new_res or "没中" in new_res
                        or _is_won(new_res)) \
                        and "未中" not in old_res and "没中" not in old_res:
                    old["result"] = r["result"]
                continue
            item = dict(r)
            seen[k] = item
            merged.append(item)
    for r in merged:
        if r.get("confirmed") is False:
            r["shot"] = None
        elif r.get("confirmed") is True:
            r["unconfirmed_shot"] = None
    merged.sort(key=lambda x: x.get("draw_at") or "")
    for r in merged:
        r["room_display"] = clean_room(r.get("room"), suggestions)
        r["prize_display"] = clean_prize(r.get("prize"), suggestions)
    score = {"joined": len(merged), "confirmed": 0, "unknown": 0,
             "won": 0, "lost": 0, "pending": 0, "by_prize": {}}
    for r in merged:
        res = str(r.get("result") or "")
        conf = r.get("confirmed")
        if conf is True:
            score["confirmed"] += 1
        elif conf is False or conf is None:
            score["unknown"] += 1
        if _is_won(res):
            score["won"] += 1
        elif "未中" in res or "没中" in res:
            score["lost"] += 1
        else:
            score["pending"] += 1
        p = r["prize_display"]
        score["by_prize"][p] = score["by_prize"].get(p, 0) + 1
    return merged, score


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
            cur = latest.get(room_disp)
            if cur is None or item["ts"] > cur["ts"]:
                latest[room_disp] = item
    items = sorted(latest.values(), key=lambda x: x["ts"], reverse=True)[:10]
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
    items = (with_draw + without)[:12]
    return {"available": read_any, "window_minutes": 30,
            "generated_at": now_dt.isoformat(timespec="seconds"),
            "items": items}

# 历史战绩日历(2026-12-19用户): 按日期汇总已确认参加次数/分设备/奖品构成。
# 只统计核验确认(confirmed is True), 状态不明不算; 奖品名清洗与今日战绩
# 同一 clean_prize。原始 actions 文件不存在的日期不填数(页面空着),
# 文件存在但0确认如实记0。过去日期文件不变, 结果缓存 history-cache.json
# (按文件mtime+size+建议表哈希失效), 今天用 build 已合并轮次实时算。
HISTORY_CACHE = r"C:\fudai-board\history-cache.json"

def _history_prize(r):
    """历史奖品名归一(2026-12-19 15:21用户): iPhone写i17/i17pro/i18/
    iduo, 华为/红米/小米不分型号统一写品牌, iPad/MacBook/平板保持原名;
    奖品没读清返回None, 该轮不进日历(按次数按奖品都不放)。"""
    raw = str(r.get("prize") or "").replace(" ", "")
    m = re.search(r"iPhone(1[0-9]|2[0-9])(ProMax|Pro|Plus)?", raw, re.I)
    if m:
        return "i" + m.group(1) + (m.group(2).lower() if m.group(2) else "")
    m = re.search(r"苹果(Duo|Air|1[0-9]|2[0-9])(ProMax|Pro)?", raw)
    if m:
        if m.group(1) == "Duo":
            return "iduo"
        if m.group(1) == "Air":
            return "iair"
        return "i" + m.group(1) + (m.group(2).lower() if m.group(2) else "")
    if re.search(r"iPad", raw, re.I):
        return "iPad"
    if re.search(r"MacBook", raw, re.I):
        return "MacBook"
    if "平板" in raw:
        return "平板"
    if re.search(r"红米|Redmi", raw, re.I):
        return "红米"
    if "华为" in raw or re.search(r"荣耀|HUAWEI", raw, re.I):
        return "华为"
    if "小米" in raw and "专卖店" not in raw and "官方授权店" not in raw:
        return "小米"
    if "会员红包" in raw:
        return "会员红包"
    return None

def _confirmed_summary(merged):
    prizes = {}
    confirmed = 0
    for r in merged or []:
        if r.get("confirmed") is not True:
            continue
        p = _history_prize(r)
        if p is None:
            continue  # 奖品没读清不进日历, 两个模式都不放
        confirmed += 1
        prizes[p] = prizes.get(p, 0) + 1
    return confirmed, prizes

def history_calendar(today, devices, suggestions):
    sug_hash = hashlib.sha1(json.dumps(suggestions, sort_keys=True,
                                       ensure_ascii=False).encode("utf-8")).hexdigest()[:12]
    cache = load_json(HISTORY_CACHE)
    if not isinstance(cache, dict):
        cache = {}
    cache_dirty = False
    days = {}
    coverage = {}
    for key, label, root in DEVICES:
        if key == "iphone":
            continue
        coverage[key] = []
        pattern = os.path.join(root, "logs", "actions-*.jsonl")
        for path in sorted(glob.glob(pattern)):
            m = re.search(r"actions-(\d{4})(\d{2})(\d{2})\.jsonl$", path)
            if not m:
                continue
            ymd = "".join(m.groups())
            date = "%s-%s-%s" % m.groups()
            if ymd > today:
                continue  # 未来日期文件不算数, 页面必须空着
            coverage[key].append(date)
            if ymd == today:
                merged = (devices.get(key) or {}).get("merged_rounds") or []
                confirmed, prizes = _confirmed_summary(merged)
            else:
                try:
                    st = os.stat(path)
                    sig = [int(st.st_mtime), st.st_size, sug_hash, "histprize-v4"]
                except Exception:
                    continue
                ck = "%s|%s" % (key, ymd)
                hit = cache.get(ck)
                if isinstance(hit, dict) and hit.get("sig") == sig:
                    confirmed = int(hit.get("confirmed") or 0)
                    prizes = dict(hit.get("prizes") or {})
                else:
                    parsed = parse_actions(root, key, ymd)
                    if parsed is None:
                        continue
                    rounds, _missed, _shots, _ushots, guard_rounds = parsed
                    merged, _score = merge_and_score(rounds, [], suggestions,
                                                     guard_rounds)
                    confirmed, prizes = _confirmed_summary(merged)
                    cache[ck] = {"sig": sig, "confirmed": confirmed,
                                 "prizes": prizes}
                    cache_dirty = True
            day = days.setdefault(date, {"confirmed": 0, "devices": {},
                                         "prizes": {}})
            day["confirmed"] += confirmed
            day["devices"][key] = confirmed
            for p, n in prizes.items():
                day["prizes"][p] = day["prizes"].get(p, 0) + n
    if cache_dirty:
        try:
            tmp = HISTORY_CACHE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cache, f, ensure_ascii=False)
            os.replace(tmp, HISTORY_CACHE)
        except Exception:
            pass
    return {"available": True, "generated_at": iso(now()),
            "today": "%s-%s-%s" % (today[:4], today[4:6], today[6:8]),
            "days": days, "coverage": coverage}


def apply_overrides(key, merged, suggestions):
    """查通知定性覆盖（2026-12-19）：result_overrides.json 由查通知任务写，
    exclude=查无通知且证据显示没参加成功，不计入参加数；lost=通知确认未中。
    按台+房名包含+开奖分钟匹配，原始日志不改。"""
    data = load_json(OVERRIDES)
    if not isinstance(data, list) or not merged:
        return merged, None
    out = []
    for r in merged:
        hit = None
        for o in data:
            if o.get("device") != key:
                continue
            if str(o.get("draw_minute") or "") != str(r.get("draw_at") or "")[:16]:
                continue
            if str(o.get("room_contains") or "") not in str(r.get("room") or ""):
                continue
            hit = o
            break
        if hit and hit.get("action") == "exclude":
            continue
        if hit and hit.get("action") == "lost":
            r = dict(r)
            r["result"] = "未中奖（通知确认）"
            r["confirmed"] = True
            r["unconfirmed_shot"] = None
        out.append(r)
    if len(out) == len(merged) and all(
            str(r.get("result") or "") != "未中奖（通知确认）" for r in out):
        return merged, None
    merged2, score = merge_and_score(out, [], suggestions)
    return merged2, score


def build(today):
    suggestions = {}
    sug = load_json(SUGGEST)
    if isinstance(sug, dict) and isinstance(sug.get("map"), dict):
        suggestions = {str(k): str(v) for k, v in sug["map"].items()}
    devices = {}
    for key, label, root in DEVICES:
        status = load_json(os.path.join(root, "state", "status-now.json"))
        parsed = parse_actions(root, key, today)
        dev = {"key": key, "label": label, "status": status,
               "today_rounds": [], "today_missed": 0, "today_complete": False,
               "guard_shot": None, "run_state": None,
               "merged_rounds": [], "score": None}
        if parsed is not None:
            rounds, missed, shots, ushshots, guard_rounds = parsed
            attach(rounds, shots, set())
            stats_rounds = ((status or {}).get("stats") or {}).get("rounds") or []
            attach(stats_rounds, shots, set())  # 未确认轮在 attach 内不贴成功图
            attach(guard_rounds, shots, set())
            # 未确认守房截图：同台同房同开奖窗口、每张只贴一轮，单独字段。
            used_us = set()
            attach_unconfirmed(guard_rounds, ushshots, used_us)
            attach_unconfirmed(stats_rounds, ushshots, set(used_us))
            attach_unconfirmed(rounds, ushshots, set(used_us))
            guard = (status or {}).get("guard") or {}
            if guard.get("room") and guard.get("draw_epoch"):
                try:
                    draw_dt = datetime.datetime.fromtimestamp(float(guard["draw_epoch"]), TZ)
                except Exception:
                    draw_dt = None
                dev["guard_shot"] = None if guard.get("confirmed") is False else public_shot(
                    match_shot(shots, guard["room"], draw_dt, set()))
            dev["today_rounds"] = rounds
            dev["today_missed"] = missed
            dev["today_complete"] = True
            merged, score = merge_and_score(rounds, stats_rounds, suggestions, guard_rounds)
            merged, score2 = apply_overrides(key, merged, suggestions)
            if score2 is not None:
                score = score2
            dev["merged_rounds"] = merged
            dev["score"] = score
        if key == "xiaomi":
            dev["run_state"] = run_state()
        if parsed is None:
            # 整天没跑的台今日 actions 文件不存在是正常状态：
            # status 停在今天之前且程序已结束/小米已归还时，
            # 今日就是 0 轮，不报读不到、不拿昨日 stats 冒充。
            ts_dt = parse_iso((status or {}).get("ts"))
            doing = str((status or {}).get("doing") or "")
            ended = ("runner结束" in doing or "程序结束" in doing)
            rs = dev.get("run_state") or {}
            returned = (rs.get("profile") == "original"
                        and rs.get("desired_profile") != "draw")
            if ts_dt and ts_dt.strftime("%Y%m%d") < today and (ended or returned):
                dev["today_complete"] = True
                dev["merged_rounds"] = []
                dev["score"] = {"joined": 0, "confirmed": 0, "unknown": 0,
                                "won": 0, "lost": 0, "pending": 0,
                                "by_prize": {}}
        devices[key] = dev
    return {"schema": "board-data-1", "generated_at": iso(now()),
            "date": today, "devices": devices,
            "prize_situation": prize_situation(
                now(), lambda r: clean_room(r, suggestions)),
            "valid_rooms": valid_rooms(
                now(), lambda r: clean_room(r, suggestions),
                lambda p: clean_prize(p, suggestions)),
            "history_calendar": history_calendar(today, devices, suggestions),
            "qwen_suggestions_used": len(suggestions)}


def main():
    once = "--once" in sys.argv
    while True:
        t0 = time.time()
        try:
            data = build(now().strftime("%Y%m%d"))
            # Gemini 2026-12-20 board publish guard: errors -> keep old data
            guard_errors = []
            if validate_board is not None:
                try:
                    _ov = load_json(OVERRIDES)
                    guard_errors, guard_warnings = validate_board(
                        data, overrides=_ov if isinstance(_ov, list) else [])
                    for _w in guard_warnings:
                        log("GUARD-WARN " + _w)
                    for _e in guard_errors:
                        log("GUARD-BLOCK " + _e)
                    if not guard_errors:
                        log("GUARD ok warnings=%d" % len(guard_warnings))
                except Exception as _ge:
                    log("GUARD-FAIL %s" % type(_ge).__name__)
                    guard_errors = []
            if guard_errors:
                log("GUARD blocked publish, keep previous board-data.json")
            else:
                tmp = OUT + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False)
                os.replace(tmp, OUT)
            log("ok rounds=%s ms=%d" % (
                {k: len(v["merged_rounds"]) for k, v in data["devices"].items()},
                int((time.time() - t0) * 1000)))
        except Exception as e:
            log("FAIL %s" % type(e).__name__)
        if once:
            return
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
