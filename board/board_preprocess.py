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
    import unified as _unified
except Exception:
    _unified=None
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

# --- batch7 (7.2 看板少记与数字同源): 开关与 runner 同名同读法 ---
# runner load_config: 默认 batch7_enabled=False, config.json 覆盖, 现读。
# 看板是独立进程, 每次调用现读同目录 config.json 的 batch7_enabled
# (FUDAI_BOARD_CONFIG 可指另一份, 供离线测试); 读失败/无文件=关=旧行为。
# brushboard.py 部署时放看板同目录(或上一级); 开关开但 import 失败也回旧行为。
HERE = os.path.dirname(os.path.abspath(__file__))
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


_SHOT_ROOM_ALIASES = {"刘媛媛媛之有物": "刘媛媛", "刘媛媛媛": "刘媛媛",
                      "陈伯全能王": "陈伯", "陈三废": "陈三废姐弟"}
def _shot_room_key(room):
    # 与 brushboard.canonical_room 同口径, 防房名变体漏绑成功截图
    # (2026-12-30: 国岳30号草. vs 国岳30号草 精确相等漏绑)。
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
    for s in shots:
        if _shot_room_key(s["room"]) != room_key or s["id"] in used:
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


def attach(rounds, shots, used, b7=False):
    for r in rounds:
        # 核验未确认/状态不明：成功截图不贴（shot=None），守房截图另走
        # unconfirmed_shot 并明确标注非成功证据（2026-12-19 用户问无截图）。
        # batch7: 未确认(confirmed is not True)一律不放成功图。
        s = None if (r.get("confirmed") is not True if b7
                     else r.get("confirmed") is False) else match_shot(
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
            cands = [x for x in ushshots if _shot_room_key(x["room"]) == _shot_room_key(r.get("room"))
                     and x["id"] not in used
                     and -120 <= (draw_dt - x["ts_dt"]).total_seconds() <= 300]
            if cands:
                s = min(cands, key=lambda x: abs((draw_dt - x["ts_dt"]).total_seconds()))
        if s:
            used.add(s["id"])
        r["unconfirmed_shot"] = public_shot(s)


def parse_actions(root, key, today):
    """开关关逐字旧行为五元组只读当日; 开拼相邻日日志按开奖日
    归日去重(12-17 23:59确认+12-18 00:00开奖不丢), 六元组。"""
    _b7 = _brushboard() is not None
    _days = [today]
    if _b7:
        _base = datetime.datetime.strptime(today, "%Y%m%d")
        _days = [(_base + datetime.timedelta(days=d)).strftime("%Y%m%d")
                 for d in (-1, 0, 1)]
    rounds, missed, shots, ushshots, guard_rounds = [], 0, [], [], []
    missed_detail = []
    confirmed_rounds = []
    seen, seen_m, seen_s, seen_us, seen_g, confirmed_keys = set(), set(), set(), set(), set(), set()
    _lines = []
    _found = False
    for _day in _days:
        try:
            with open(os.path.join(root, "logs",
                                   "actions-%s.jsonl" % _day),
                      encoding="utf-8", errors="replace") as _f:
                _found = True
                _lines.extend(_f)
        except Exception:
            continue
    if not _found:
        return None
    def _draw_day(v):
        return str(v or "")[:10].replace("-", "")
    # dot142补修: 只认结构化终态(action=错过+disposition+round_uid)
    # 触发统计; 旧诊断文案(act=返房记错过等)不触发, 只作旧日志对齐
    # 证据(同房同开奖附近给旧终态补prize/draw)。旧终态(act=错过无
    # 结构化字段, 如14:22彩虹红米prize=null)与结构化/诊断对齐只计
    # 一次, 补齐奖品后归target_missed/other_phone, 不再unknown双计。
    def _prize_draw(o):
        _r = str(o.get("result") or "")
        _pz = o.get("prize")
        if not _pz and "prize=" in _r:
            _pz = _r.split("prize=", 1)[1].split(" draw=")[0].strip()
        if str(_pz).strip() in ("", "None", "null", "未知"):
            _pz = None
        _dr = o.get("draw_at") or (_r.split("draw=", 1)[1].split()[0]
                                   if "draw=" in _r else None)
        return _pz, _dr
    def _ts_of(v):
        _dt = parse_iso(v) if v else None
        return _dt.timestamp() if _dt else None
    def _prize_class(prize):
        _t = str(prize or "")
        if re.search(r"iPhone|苹果", _t, re.I):
            return "iphone"
        if re.search(r"MacBook", _t, re.I):
            return "macbook"
        if re.search(r"iPad|平板", _t, re.I):
            return "tablet"
        if re.search(r"红米|Redmi|小米|华为|荣耀|OPPO|vivo|三星|"
                     r"Samsung|一加|OnePlus|真我|realme|手机", _t, re.I):
            return "other_phone"
        return "other" if _t else None
    _diag, _structured_at, _panel, _yield_ev = [], [], [], []
    for _line in _lines:
        try:
            _o = json.loads(_line)
        except Exception:
            continue
        _pz, _dr = _prize_draw(_o)
        if _o.get("action") == "返房" and _pz and _dr:
            _diag.append((_o.get("room"), _ts_of(_dr), _pz, _dr))
        # dot144历史对账: 真实面板证据(带prize+draw_at字段的读奖品/
        # 轮次记录)与队列取舍让位证据, 只用于旧版终态对齐分类,
        # 不单独触发统计(新诊断仍不计)。
        if _o.get("prize") and _o.get("draw_at"):
            _panel.append((_o.get("room"), _ts_of(_o.get("draw_at")),
                           _o.get("prize"), _o.get("draw_at")))
        if _o.get("action") == "队列取舍":
            _ym = re.search(r"先返\S+\s+(.+?),\s*(\S+)\s+(.+?)让位\s*$",
                            str(_o.get("result") or ""))
            if _ym:
                # 小修: 同时记让位对象奖品; 对象未知(08:15先返未知待核)
                # 不强行归yielded, 记证据缺口
                _yield_ev.append((_ym.group(2), _ym.group(3).strip(),
                                  _ts_of(_o.get("ts_start")),
                                  _ym.group(1).strip()))
        if _o.get("action") == "错过" and _o.get("disposition") and \
                _o.get("round_uid"):
            _structured_at.append((_o.get("room"),
                                   _ts_of(_dr or _o.get("ts_start"))))
    if True:
        for line in _lines:
            if not _b7 and ('"错过"' not in line and '记错过' not in line and '"轮次汇总"' not in line
                    and '"参加成功' not in line and '"守房' not in line):
                continue
            try:
                o = json.loads(line)
            except Exception:
                continue
            act = o.get("action")
            _res = str(o.get("result") or "")
            # dot142补修: 诊断文案不触发统计, 只认结构化终态;
            # 旧终态对齐后只计一次(见上方_diag/_structured_at)。
            _structured = act == "错过" and o.get("disposition") in (
                "missed", "yielded", "host_ended", "unknown") and \
                bool(o.get("round_uid"))
            _legacy = act == "错过" and not _structured
            if _structured or _legacy:
                _prize, _draw = _prize_draw(o)
                _draw = _draw or o.get("ts_start")
                if _b7 and _draw_day(_draw) != today:
                    continue
                _ref_ts = _ts_of(_draw) or _ts_of(o.get("ts_start"))
                _aligned_skip = False
                if _legacy and _ref_ts:
                    # 与真实结构化轮对齐: 同房开奖±180秒已有结构化
                    # 终态, 旧终态不双计
                    _aligned_skip = any(
                        _rm == o.get("room") and _t and
                        abs(_t - _ref_ts) <= 180
                        for _rm, _t in _structured_at)
                    if not _aligned_skip and not _prize:
                        _near = [(_abs, _pz2, _dr2) for _rm, _t, _pz2, _dr2
                                 in _diag if _rm == o.get("room") and _t
                                 for _abs in (abs(_t - _ref_ts),)
                                 if _abs <= 180]
                        if _near:
                            _near.sort()
                            _prize, _draw = _near[0][1], _near[0][2]
                if not _aligned_skip:
                    # dot144: 旧终态奖品未知待核不列目标漏; 有队列
                    # 取舍让位证据(同房同奖品开奖在让位后15分钟内)
                    # 的旧终态归yielded不算目标漏(09:15/11:16样本)。
                    _unknown_prize = str(_prize or "").strip() in (
                        "未知待核", "未知", "待核")
                    _yield_match = [(_t, _tgt) for _rm, _pz2, _t, _tgt
                                    in _yield_ev
                                    if _legacy and _prize and _ref_ts
                                    and _rm == o.get("room")
                                    and _pz2 == _prize and _t
                                    and -60 <= _ref_ts - _t <= 900]
                    _yielded_ev = any(
                        str(_tgt or "").strip() not in
                        ("未知待核", "未知", "待核", "")
                        for _t, _tgt in _yield_match)
                    _evidence_gap = ("yield_target_unknown"
                                     if _yield_match and not _yielded_ev
                                     else None)
                    _disp = o.get("disposition") or (
                        "yielded" if _yielded_ev else
                        "host_ended" if ("直播已结束" in _res or
                                         "host_ended" in _res) else
                        "unknown" if _unknown_prize or not _prize
                        or _evidence_gap else
                        "missed")
                    if _unknown_prize:
                        _prize = None
                    if _disp == "host_ended":
                        _cat = "host_ended"
                    elif _disp == "yielded":
                        _cat = "yielded"
                    elif _evidence_gap:
                        _cat = "evidence_gap"
                    elif not _prize or _disp == "unknown":
                        _cat = "unknown_prize"
                    else:
                        _cat = "target_missed"
                    # 按round_uid去重 + 同房同开奖分钟对齐去重
                    # (多出口/旧新混排只计1次)
                    k = o.get("round_uid") or (
                        o.get("room"), str(_draw)[:16])
                    k2 = (o.get("room"), str(_draw)[:16])
                    if k not in seen_m and k2 not in seen_m:
                        seen_m.add(k); seen_m.add(k2); missed += 1
                        missed_detail.append({
                            "room": o.get("room"), "prize": _prize,
                            "draw_at": _draw, "category": _cat,
                            "prize_class": _prize_class(_prize),
                            "disposition": _disp,
                            "round_uid": o.get("round_uid") or ("%s:%s" % (o.get("room"), str(_draw)[:16])),
                            "legacy_aligned": bool(_legacy),
                            "evidence_gap": _evidence_gap,
                            "reason": _res[:160]})
            elif act == "返房" and "记错过/状态不明" in _res:
                # dot144: 旧版返房终态(14:22彩虹红米)无act=错过记录,
                # 按真实面板证据对齐: 同房面板开奖在终态后180秒内
                # 才计1条目标漏; 无面板证据不虚补, 与已有终态按
                # 房+开奖分钟去重不双计。新版诊断文案不含此串。
                _ts = _ts_of(o.get("ts_start"))
                _near = [(_t, _pz2, _dr2) for _rm, _t, _pz2, _dr2
                         in _panel if _rm == o.get("room") and _t and _ts
                         and -30 <= _t - _ts <= 180]
                if _near and (not _b7 or _draw_day(_near[0][2]) == today):
                    _near.sort()
                    _pz2, _dr2 = _near[0][1], _near[0][2]
                    k2 = (o.get("room"), str(_dr2)[:16])
                    if k2 not in seen_m:
                        seen_m.add(k2); missed += 1
                        missed_detail.append({
                            "room": o.get("room"), "prize": _pz2,
                            "draw_at": _dr2, "category": "target_missed",
                            "prize_class": _prize_class(_pz2),
                            "disposition": "missed",
                            "round_uid": "%s:%s" % (o.get("room"),
                                                    str(_dr2)[:16]),
                            "legacy_aligned": True,
                            "reason": _res[:160]})
            elif act in ("轮次汇总", "结果补账") and o.get("draw_at") and \
                    (not _b7 or _draw_day(o.get("draw_at")) == today):
                result = str(o.get("result", ""))
                if "结果:" in result:
                    result = result.split("结果:", 1)[1].strip()
                    result = result.split(" confirmed=")[0].strip()
                k = (o.get("room"), o.get("prize"), o.get("draw_at"))
                if k in seen:
                    # 迟到补账覆盖同轮pending, 不重复计轮
                    for _r in rounds:
                        _old = str(_r.get("result") or "")
                        _old_explicit = ("未中" in _old or "没中" in _old or "未抽中" in _old or "没抽中" in _old
                                         or _is_won(_old))
                        _new_explicit = ("未中" in result or "没中" in result or "未抽中" in result or "没抽中" in result
                                         or _is_won(result)
                                         or (act == "结果补账"
                                             and result.startswith("中奖")))
                        if (_r.get("room"), _r.get("prize"),
                                _r.get("draw_at")) == k and \
                                _new_explicit and not _old_explicit:
                            _r["result"] = result
                            _r["actual_joined"] = True
                    continue
                seen.add(k)
                rounds.append({"room": o.get("room"), "prize": o.get("prize"),
                               "draw_at": o.get("draw_at"), "result": result,
                               "confirmed": o.get("confirmed"),
                               "actual_joined": bool(o.get("actual_joined"))})
            elif act == "参加成功截图":
                s = parse_shot(o, key, root)
                if s and s["id"] not in seen_s:
                    seen_s.add(s["id"]); shots.append(s)
            elif act == "守房截图未确认":
                s = parse_shot(o, key, root)
                if s and s["id"] not in seen_us:
                    seen_us.add(s["id"]); ushshots.append(s)
            elif act == "守房/开奖" and o.get("draw_at") and o.get("room") and \
                    (not _b7 or _draw_day(o.get("draw_at")) == today):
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
                if m and o.get("room") and \
                        (not _b7 or _draw_day(m.group(1)) == today):
                    confirmed_keys.add((o["room"], m.group(1)))
                    pm = re.match(r"^参加成功\s*(.*?)\s*[，,]",
                                  str(o.get("result") or ""))
                    confirmed_rounds.append(
                        {"room": o["room"], "draw_at": m.group(1),
                         "prize": pm.group(1) if pm else "",
                         "result": "", "confirmed": True})
    # 汇总轮次按同房间+真实开奖时间对确认行：对上=True，对不上=False（状态不明，
    # 不贴成功图）。stats 轮次自带 confirmed，合并时任一为 True 即确认。
    # 核验阶段结果弹窗已存是诊断行(2027-01-02 20:20彩虹: 诊断
    # draw20:20:51奖品空, 轮次汇总draw20:20:54同轮), 同房±180秒
    # 已有正式汇总时不单独成轮防双计; 无汇总时保留作唯一证据。
    def _diag_capture(r):
        return str(r.get("result") or "").startswith("核验阶段结果弹窗已存")
    _formal = [r for r in rounds if not _diag_capture(r)]
    def _has_formal(r):
        rdt = parse_iso(r.get("draw_at"))
        if rdt is None:
            return False
        for f in _formal:
            if f.get("room") != r.get("room"):
                continue
            fdt = parse_iso(f.get("draw_at"))
            if fdt is not None and abs((fdt - rdt).total_seconds()) <= 180:
                return True
        return False
    rounds = [r for r in rounds
              if not (_diag_capture(r) and _has_formal(r))]
    for r in rounds:
        if r.get("confirmed") is None:
            r["confirmed"] = (r.get("room"), r.get("draw_at")) in confirmed_keys
    rounds.sort(key=lambda x: x["draw_at"])
    shots.sort(key=lambda x: x["ts_dt"])
    ushshots.sort(key=lambda x: x["ts_dt"])
    guard_rounds.sort(key=lambda x: x["draw_at"])
    if not _b7:
        return rounds, missed, shots, ushshots, guard_rounds
    return (rounds, missed, shots, ushshots, guard_rounds,
            confirmed_rounds, missed_detail)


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


def _score_b7(merged):
    """三入口同一聚合器brushboard.summarize: 参加/程序确认/守房/
    开奖/未知奖品/人工定性分列, 原始率与排除后分列。"""
    mod = _brushboard()
    browns = [{"joined": bool(r.get("joined")),
               "actual_joined": bool(r.get("actual_joined")),
               "result": r.get("result"),
               "program_confirmed": bool(r.get("program_confirmed")
                                         or r.get("confirmed")),
               "guard": bool(r.get("guard")),
               "draw_done": bool(r.get("draw_done")),
               "won": _is_won(r.get("result")),
               "excluded": bool(r.get("excluded")),
               "unknown_prize": bool(r.get("unknown_prize")),
               "manual_label": r.get("manual_label")} for r in merged]
    score = mod.summarize(browns) if mod is not None else {}
    score.update({"unknown": 0, "lost": 0, "pending": 0, "by_prize": {}})
    for r in merged:
        res = str(r.get("result") or "")
        if not r.get("excluded"):
            p = r.get("prize_display") or "未知"
            score["by_prize"][p] = score["by_prize"].get(p, 0) + 1
        # pending 与今日记录同源(2026-12-30): 状态不明守房轮(守了房但
        # 程序没确认参加、人工也没定性)计入 unknown+pending, 不因
        # joined=False 漏数; 这种轮即使弹窗读到未中也不算 lost
        # (参加没确认, 不能标未中)。人工定性 lost/won 已定性不算
        # pending(lost 另列 manual_lost), exclude 不算。参加已确认
        # 但结果没读到同样 pending。
        manual = r.get("manual_label")
        if r.get("excluded") or manual in ("exclude", "excluded"):
            continue
        confirmed = bool(r.get("program_confirmed") or r.get("confirmed"))
        if not confirmed and r.get("actual_joined") and (
                "未中" in res or "没中" in res or "未抽中" in res or "没抽中" in res or _is_won(res)):
            # 实际参加已证+结果明确: 未确认守完出口, 计lost/won
            # 不挂pending/unknown, confirmed仍为False单独列
            if not _is_won(res):
                score["lost"] += 1
            # won已由brushboard.summarize计数,不重复加(Codex终审)
        elif not confirmed and manual not in ("lost", "won") \
                and (r.get("joined") or r.get("guard")):
            score["unknown"] += 1
            score["pending"] += 1
        elif manual in ("lost", "won"):
            # 人工定性已决: 计 lost/won(另列 manual_lost), 不算 pending
            if manual == "lost":
                score["lost"] += 1
            elif not _is_won(res):
                score["won"] += 1
        elif r.get("joined"):
            if _is_won(res):
                pass
            elif "未中" in res or "没中" in res or "未抽中" in res or "没抽中" in res:
                score["lost"] += 1
            else:
                score["pending"] += 1
    return score


def _merge_b7(mod, device, today_rounds, stats_rounds, suggestions,
              guard_rounds=None, confirmed_rounds=None):
    """batch7: 原始记录(汇总/守房/确认/stats)喂 brushboard.merge_rounds,
    按(设备,房名,开奖时间)合并去重; 参加/确认/守房/开奖分开保留,
    守房不自动算确认, 单独确认轮不丢, 未知奖品单列。"""
    records, src = [], {}
    def note(r):
        k = (r.get("room"), r.get("draw_at"))
        cur = src.setdefault(k, {})
        for f in ("shot", "unconfirmed_shot"):
            if r.get(f) and not cur.get(f):
                cur[f] = r[f]
    for r in today_rounds or []:      # 轮次汇总 = 参加+开奖原始事实
        note(r)
        records.append({"device": device, "room": r.get("room"),
                        "draw_at": r.get("draw_at"), "kind": "joined",
                        "prize": r.get("prize"), "result": r.get("result"),
                        "actual_joined": bool(r.get("actual_joined")),
                        "won": _is_won(r.get("result"))})
        records.append({"device": device, "room": r.get("room"),
                        "draw_at": r.get("draw_at"), "kind": "draw",
                        "prize": r.get("prize"), "result": r.get("result"),
                        "actual_joined": bool(r.get("actual_joined")),
                        "won": _is_won(r.get("result"))})
    for r in guard_rounds or []:      # 守房记录只证明守房, 不算确认
        note(r)
        records.append({"device": device, "room": r.get("room"),
                        "draw_at": r.get("draw_at"), "kind": "guard",
                        "prize": r.get("prize"), "result": r.get("result"),
                        "won": _is_won(r.get("result"))})
    for r in confirmed_rounds or []:  # 确认记录单独成轮也不丢
        records.append({"device": device, "room": r.get("room"),
                        "draw_at": r.get("draw_at"), "kind": "confirmed",
                        "prize": r.get("prize")})
    for r in stats_rounds or []:      # stats 带 confirmed 才算程序确认
        if not isinstance(r, dict) or not r.get("room") or not r.get("draw_at"):
            continue
        note(r)
        records.append({"device": device, "room": r.get("room"),
                        "draw_at": r.get("draw_at"),
                        "kind": "confirmed" if r.get("confirmed") is True
                                else "joined",
                        "prize": r.get("prize"), "result": r.get("result"),
                        "actual_joined": bool(r.get("actual_joined")),
                        "won": _is_won(r.get("result"))})
        if r.get("confirmed") is False:
            records.append({"device": device, "room": r.get("room"),
                            "draw_at": r.get("draw_at"), "kind": "guard",
                            "prize": r.get("prize"),
                            "result": r.get("result")})
    merged = []
    for rd in mod.merge_rounds(records):
        item = {"room": rd["room"], "prize": rd["prize"],
                "draw_at": rd["draw_at"], "result": rd["result"],
                "confirmed": bool(rd["program_confirmed"]),
                "program_confirmed": bool(rd["program_confirmed"]),
                "joined": bool(rd["joined"]),
                "actual_joined": bool(rd.get("actual_joined")),
                "guard": bool(rd["guard"]),
                "draw_done": bool(rd["draw_done"]),
                "excluded": bool(rd["excluded"]),
                "manual_label": rd.get("manual_label"),
                "unknown_prize": bool(rd["unknown_prize"]),
                "sources": rd["sources"]}
        shots = src.get((rd["room"], rd["draw_at"])) or {}
        # 未确认不放成功图; 确认截图与开奖结果分开(shot_label)
        item["shot"] = shots.get("shot") if item["confirmed"] else None
        item["unconfirmed_shot"] = (None if item["confirmed"]
                                    else shots.get("unconfirmed_shot"))
        item["room_display"] = clean_room(item["room"], suggestions)
        _pd = clean_prize(item["prize"], suggestions)
        item["prize_display"] = ("未知" if item["unknown_prize"]
                                 else _pd if _pd != "奖品没读清"
                                 else mod.prize_display(item["prize"]))
        merged.append(item)
    merged.sort(key=lambda x: x.get("draw_at") or "")
    return merged, _score_b7(merged)


def merge_and_score(today_rounds, stats_rounds, suggestions, guard_rounds=None,
                    device="", confirmed_rounds=None):
    """合并去重（同房间+开奖时间），战绩程序聚合。
    batch7 开: 走 _merge_b7 原始记录重算, 旧只认汇总合并段不执行。"""
    mod = _brushboard()
    if mod is not None:
        return _merge_b7(mod, device, today_rounds, stats_rounds,
                         suggestions, guard_rounds, confirmed_rounds)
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
                if ("未中" in new_res or "没中" in new_res or "未抽中" in new_res or "没抽中" in new_res
                        or _is_won(new_res)) \
                        and "未中" not in old_res and "没中" not in old_res \
                        and "未抽中" not in old_res and "没抽中" not in old_res \
                        and not _is_won(old_res):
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
        elif "未中" in res or "没中" in res or "未抽中" in res or "没抽中" in res:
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
                # 6.2 非iPhone停巡标注: 写明本小时奖品类别与停巡到整点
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

def _day_summary_b7(mod, merged):
    """batch7 历史日汇总与今日同源: 确认不含排除, 未知奖品单列不扔,
    参加/确认/守房/中奖/排除/人工lost 分开。"""
    prizes, confirmed = {}, 0
    for r in merged or []:
        if r.get("confirmed") is True and not r.get("excluded"):
            confirmed += 1
            p = mod.prize_display(r.get("prize"))
            prizes[p] = prizes.get(p, 0) + 1
    sc = _score_b7(merged or [])
    return confirmed, prizes, {k: sc[k] for k in
            ("joined", "joined_raw", "confirmed", "confirmed_raw",
             "actual_joined", "unconfirmed_done", "unknown", "lost",
             "pending", "guard", "draw_done", "won", "excluded",
             "unknown_prize", "manual_lost", "rounds")}

def history_calendar(today, devices, suggestions):
    mod = _brushboard()
    sug_hash = hashlib.sha1(json.dumps(suggestions, sort_keys=True,
                                       ensure_ascii=False).encode("utf-8")).hexdigest()[:12]
    # batch7: 缓存键含人工修订摘要, 修订一变缓存自动失效重算
    ov_digest = mod.overrides_digest(_overrides_union(mod)) if mod else ""
    cache = load_json(HISTORY_CACHE)
    if not isinstance(cache, dict):
        cache = {}
    cache_dirty = False
    days = {}
    coverage = {}
    _today_dt = datetime.datetime.strptime(today, "%Y%m%d")
    recent_ymd = {(_today_dt - datetime.timedelta(days=d)).strftime("%Y%m%d")
                  for d in (1, 2, 3)}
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
            extra = None
            recent_rounds = None
            if ymd == today:
                merged = (devices.get(key) or {}).get("merged_rounds") or []
                if mod is not None:
                    confirmed, prizes, extra = _day_summary_b7(mod, merged)
                else:
                    confirmed, prizes = _confirmed_summary(merged)
            else:
                try:
                    st = os.stat(path)
                    sig = [int(st.st_mtime), st.st_size, sug_hash,
                           "histprize-b7" if mod else "histprize-v4",
                           ov_digest]
                    if mod is not None:
                        _base = datetime.datetime.strptime(ymd, "%Y%m%d")
                        for _d in (-1, 1):
                            _ap = os.path.join(
                                root, "logs", "actions-%s.jsonl" %
                                (_base + datetime.timedelta(days=_d)
                                 ).strftime("%Y%m%d"))
                            try:
                                _ast = os.stat(_ap)
                                sig += [int(_ast.st_mtime), _ast.st_size]
                            except Exception:
                                sig += [0, 0]
                except Exception:
                    continue
                ck = "%s|%s" % (key, ymd)
                hit = cache.get(ck)
                if ymd in recent_ymd:
                    hit = None  # 近3天逐轮带定性现算, 不吃汇总缓存
                if isinstance(hit, dict) and hit.get("sig") == sig:
                    confirmed = int(hit.get("confirmed") or 0)
                    prizes = dict(hit.get("prizes") or {})
                    extra = hit.get("extra")
                else:
                    parsed = parse_actions(root, key, ymd)
                    if parsed is None:
                        continue
                    (rounds, _missed, _shots, _ushots, guard_rounds,
                     *confirmed_rounds) = parsed
                    confirmed_rounds = confirmed_rounds[0] if confirmed_rounds else []
                    if ymd in recent_ymd:
                        attach(rounds, _shots, set(), b7=mod is not None)
                        attach(guard_rounds, _shots, set(), b7=mod is not None)
                    merged, _score = merge_and_score(
                        rounds, [], suggestions, guard_rounds,
                        device=key, confirmed_rounds=confirmed_rounds)
                    if mod is not None:
                        merged, _s2 = apply_overrides(key, merged, suggestions)
                        confirmed, prizes, extra = _day_summary_b7(mod, merged)
                        if ymd in recent_ymd:
                            recent_rounds = [{
                                "device": key,
                                "room": r.get("room_display") or r.get("room"),
                                "rawRoom": r.get("room"),
                                "prize": r.get("prize_display") or r.get("prize"),
                                "drawAt": r.get("draw_at"),
                                "confirmed": bool(r.get("confirmed")),
                                "joined": bool(r.get("joined")),
                                "guard": bool(r.get("guard")),
                                "excluded": bool(r.get("excluded")),
                                "manualLabel": r.get("manual_label"),
                                "resultText": r.get("manual_result")
                                    or r.get("result") or "",
                                "shot": r.get("shot") if r.get("confirmed")
                                    and not r.get("excluded") else None,
                            } for r in merged]
                    else:
                        confirmed, prizes = _confirmed_summary(merged)
                    cache[ck] = {"sig": sig, "confirmed": confirmed,
                                 "prizes": prizes, "extra": extra}
                    cache_dirty = True
            day = days.setdefault(date, {"confirmed": 0, "devices": {},
                                         "prizes": {}})
            day["confirmed"] += confirmed
            day["devices"][key] = confirmed
            for p, n in prizes.items():
                day["prizes"][p] = day["prizes"].get(p, 0) + n
            if extra:
                det = day.setdefault("detail", {})
                for k2, v2 in extra.items():
                    det[k2] = det.get(k2, 0) + v2
                day.setdefault("by_device_detail", {})[key] = extra
            if recent_rounds is not None:
                day.setdefault("rounds", []).extend(recent_rounds)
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


def _overrides_union(mod):
    """展示进程只读: 本地+incoming内存并集本地优先, 绝不写回;
    读/校验失败抛错中止(不拿空列表覆盖), 唯一写者是
    brushboard.sync_overrides_file。"""
    def _read(path, required=False):
        if not os.path.exists(path):
            if required:
                raise ValueError("overrides_missing")
            return []
        with open(path, "rb") as f:
            data = json.loads(f.read().decode("utf-8-sig"))
        return mod.validate_overrides(data, path)
    local = _read(OVERRIDES, required=True)
    incoming = _read(OVERRIDES + ".incoming")
    if not incoming:
        return local
    merged, _conflicts = mod.protect_overrides_detailed(local, incoming)
    return merged


def apply_overrides(key, merged, suggestions):
    """查通知定性覆盖（2026-12-19）：result_overrides.json 由查通知任务写，
    exclude=查无通知且证据显示没参加成功，不计入参加数；lost=通知确认未中。
    按台+房名包含+开奖分钟匹配，原始日志不改。
    batch7 开: 人工定性只写 manual_label, 与程序当时确认分开保留,
    lost 不置 confirmed=True, exclude 单列不删轮, 确认率不变。"""
    mod = _brushboard()
    if mod is not None:
        data = _overrides_union(mod)
        # 通知卡面分钟与真实开奖分钟可差1分钟(卡21:42/开奖21:43:04):
        # 每条定性只贴离它最近、120秒内、房名对得上的一轮, 不贴满窗口。
        best = {}
        for oi, o in enumerate(data):
            if o.get("device") != key:
                continue
            odt = parse_iso(str(o.get("draw_minute") or "") + ":00+08:00")
            if odt is None:
                continue
            cand = None
            for ri, r in enumerate(merged or []):
                if str(o.get("room_contains") or "") not in str(r.get("room") or ""):
                    continue
                rdt = parse_iso(r.get("draw_at"))
                if rdt is None:
                    continue
                delta = abs((rdt - odt).total_seconds())
                if delta <= 120 and (cand is None or delta < cand[0]):
                    cand = (delta, ri)
            if cand is not None:
                best.setdefault(cand[1], []).append((cand[0], oi))
        out = []
        for ri, r in enumerate(merged or []):
            r = dict(r)
            hits = sorted(best.get(ri) or [])
            if hits:
                o = data[hits[0][1]]
                r["manual_label"] = o.get("action")
                if o.get("actual_joined") is True:
                    # 历史补账实际参加证据: 只记actual, 不改confirmed
                    r["actual_joined"] = True
                    r["joined"] = True
                if o.get("action") == "exclude":
                    r["excluded"] = True
                    r["shot"] = None
                elif o.get("action") == "lost":
                    r["manual_result"] = "未中奖（通知确认）"
            out.append(r)
        return out, _score_b7(out)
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



# 内部日志不得进看板主状态（2026-12-31 09:56 华为卡关注=是串外露）：
# runner重启时资格表检查成为最新动作，status.doing/last被内部文本占用，
# 预处理整包嵌入status前先清洗，主状态只留人话。
_INTERNAL_STATUS_MARKERS = (
    "资格表", "已关注直播间检查", "关注=", "日志节流", "claim_attempt",
    "claim_release", "effective_config", "巡房清单", "列表房间[",
    "触发检查", "通道断恢复", "runner启动", "协同",
)
def _is_internal_status_text(text):
    t = str(text or "")
    return any(m in t for m in _INTERNAL_STATUS_MARKERS)
def sanitize_status(status):
    if not isinstance(status, dict):
        return status
    out = dict(status)
    doing, last = str(out.get("doing") or ""), str(out.get("last") or "")
    if _is_internal_status_text(doing) or _is_internal_status_text(last):
        guard = out.get("guard") if isinstance(out.get("guard"), dict) else None
        if guard and guard.get("room"):
            out["doing"] = "守房"
        elif out.get("queue") or out.get("queue_next"):
            out["doing"] = "排队等返房"
        else:
            out["doing"] = "巡房"
        out["last"] = "正在巡房找福袋" if out["doing"] == "巡房" else None
    return out

def build(today):
    suggestions = {}
    sug = load_json(SUGGEST)
    if isinstance(sug, dict) and isinstance(sug.get("map"), dict):
        suggestions = {str(k): str(v) for k, v in sug["map"].items()}
    devices = {}
    for key, label, root in DEVICES:
        status = load_json(os.path.join(root, "state", "status-now.json"))
        parsed = parse_actions(root, key, today)
        dev = {"key": key, "label": label, "status": sanitize_status(status),
               "today_rounds": [], "today_missed": 0, "today_complete": False,
               "guard_shot": None, "run_state": None,
               "merged_rounds": [], "score": None}
        mod = _brushboard()
        if parsed is not None:
            (rounds, missed, shots, ushshots, guard_rounds,
             *confirmed_rounds) = parsed
            _missed_detail = (confirmed_rounds[1]
                              if len(confirmed_rounds) > 1 else [])
            confirmed_rounds = confirmed_rounds[0] if confirmed_rounds else []
            attach(rounds, shots, set(), b7=mod is not None)
            stats_rounds = ((status or {}).get("stats") or {}).get("rounds") or []
            attach(stats_rounds, shots, set(), b7=mod is not None)
            attach(guard_rounds, shots, set(), b7=mod is not None)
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
                dev["guard_shot"] = None if (
                    guard.get("confirmed") is not True if mod is not None
                    else guard.get("confirmed") is False) else public_shot(
                    match_shot(shots, guard["room"], draw_dt, set()))
            dev["today_rounds"] = rounds
            dev["today_missed"] = missed
            dev["today_missed_detail"] = {
                "target_missed": sum(1 for m in _missed_detail
                                     if m["category"] == "target_missed"),
                "unknown_prize": sum(1 for m in _missed_detail
                                     if m["category"] == "unknown_prize"),
                "host_ended": sum(1 for m in _missed_detail
                                  if m["category"] == "host_ended"),
                "yielded": sum(1 for m in _missed_detail
                               if m["category"] == "yielded"),
                "evidence_gap": sum(1 for m in _missed_detail
                                    if m["category"] == "evidence_gap"),
                # other_phone_missed是target_missed的子集(红米等)
                "other_phone_missed": sum(
                    1 for m in _missed_detail
                    if m["category"] == "target_missed" and
                    m.get("prize_class") == "other_phone"),
                "items": _missed_detail}
            dev["today_complete"] = True
            merged, score = merge_and_score(
                rounds, stats_rounds, suggestions, guard_rounds,
                device=key, confirmed_rounds=confirmed_rounds)
            merged, score2 = apply_overrides(key, merged, suggestions)
            if score2 is not None:
                score = score2
            dev["merged_rounds"] = merged
            dev["score"] = score
            if mod is not None:
                # 三套数字同源 + 今日全列 + 接下来至少4轮分开 + 停更标注
                # 已合并轮次直接组三套, 避免二次合并丢 manual_label
                browns = []
                for r in merged:
                    browns.append({
                        "device": key, "room": r.get("room"),
                        "draw_at": r.get("draw_at"),
                        "joined": bool(r.get("joined")),
                        "actual_joined": bool(r.get("actual_joined")),
                        "result": r.get("result"),
                        "guard": bool(r.get("guard")),
                        "draw_done": bool(r.get("draw_done")),
                        "program_confirmed": bool(r.get("confirmed")),
                        "guard": bool(r.get("guard")),
                        "won": _is_won(r.get("result")),
                        "excluded": bool(r.get("excluded")),
                        "prize_display": r.get("prize_display") or "未知",
                        "unknown_prize": bool(r.get("unknown_prize")),
                        "manual_label": r.get("manual_label")})
                dev["numbers"] = mod.three_number_sets(browns)
                dev["today_rows"] = mod.today_rows(browns)
                queue = [q for q in ((status or {}).get("queue") or [])
                         if isinstance(q, dict)]
                nxt = mod.next_rounds(
                    [{"room": q.get("room"), "prize": q.get("prize"),
                      "draw_at": q.get("draw")} for q in queue],
                    n=max(4, len(queue)))
                dev["next_rounds"] = nxt
                ts_dt = parse_iso((status or {}).get("ts"))
                dev["staleness"] = mod.staleness(
                    {key: ts_dt.timestamp() if ts_dt else None},
                    now().timestamp())[key]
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
            **({"batch7_enabled": True} if _brushboard() is not None else {}),
            "date": today, "devices": devices,
            "prize_situation": prize_situation(
                now(), lambda r: clean_room(r, suggestions)),
            "valid_rooms": valid_rooms(
                now(), lambda r: clean_room(r, suggestions),
                lambda p: clean_prize(p, suggestions)),
            "history_calendar": history_calendar(today, devices, suggestions),
            "qwen_suggestions_used": len(suggestions)}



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

def _board_missing_check(statuses,last_valid=None):
    return _unified.board_missing(statuses,datetime.datetime.now(TZ),last_valid) if _unified else None
_LOCK_FH = None
def _acquire_single_writer():
    """dot144: preprocess唯一写入者。文件锁被占说明已有活进程在写
    board-data.json, 本进程直接退出不双写(重启回归根因)。"""
    global _LOCK_FH
    try:
        _lock_path = os.path.join(HERE, "preprocess.lock")
        # 锁文件已存在时只读打开(r+b不截断不写), 锁被占的--once完全只读
        _LOCK_FH = open(_lock_path, "r+b" if os.path.exists(_lock_path) else "a+b")
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(_LOCK_FH.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(_LOCK_FH, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except Exception:
        return False

def main():
    once = "--once" in sys.argv
    # 收口: --once同样拿文件锁; 锁被占仅报告退出/完全只读,
    # 不写进程状态/history-cache/正式JSON/日志, 不build候选
    _locked = _acquire_single_writer()
    if not _locked:
        print("preprocess writer lock held pid=%d, exit readonly "
              "(no process-status/history-cache/board-data written)"
              % os.getpid(), flush=True)
        return
    _write_board_process_status("board-preprocess")
    while True:
        t0 = time.time()
        try:
            data = build(now().strftime("%Y%m%d"))
            # Gemini 2026-12-20 board publish guard: errors -> keep old data
            try:
                if not callable(validate_board):
                    raise RuntimeError("validator unavailable")
                mod = _brushboard()
                overrides = _overrides_union(mod) if mod else load_json(OVERRIDES)
                if not isinstance(overrides, list):
                    raise ValueError("invalid overrides")
                errors, warnings = validate_board(data, overrides=overrides, batch7=mod is not None)
                if not isinstance(errors, list) or not isinstance(warnings, list):
                    raise TypeError("invalid guard response")
                for warning in warnings:
                    log("GUARD-WARN " + str(warning))
                for error in errors:
                    log("GUARD-BLOCK " + str(error))
            except Exception as exc:
                errors = [type(exc).__name__]
                log("GUARD-FAIL " + ("validator unavailable" if not callable(validate_board)
                                     else type(exc).__name__))
            if errors:
                log("GUARD blocked publish, keep previous board-data.json")
            else:
                log("GUARD ok warnings=%d" % len(warnings))
                import tempfile
                with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False,
                                                 dir=os.path.dirname(OUT) or ".") as f:
                    tmp = f.name
                    try:
                        json.dump(data, f, ensure_ascii=False)
                        f.close()
                        os.replace(tmp, OUT)
                    finally:
                        if os.path.exists(tmp):
                            f.close()
                            os.unlink(tmp)
                log("ok pid=%d rounds=%s ms=%d" % (os.getpid(),
                    {k: len(v["merged_rounds"]) for k, v in data["devices"].items()},
                    int((time.time() - t0) * 1000)))
        except Exception as e:
            log("FAIL %s" % type(e).__name__)
        if once:
            return
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
