#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
抖音福袋动作记录离线统计（纯标准库，可在 Windows 上跑）。

用法示例：
  python stats_coverage.py actions-20261214.jsonl
  python stats_coverage.py actions-20261214.jsonl --cutoff 2026-12-14T23:59:59+08:00
  python stats_coverage.py actions-20261215.jsonl --cutoff 2026-12-15T08:40:00+08:00

口径：
  * 一批 = 同一房间身份 + 同一奖品型号 + 同一开奖时间簇。
    房间身份优先用奖品面板里的【X专属】，没有才用归一化房名
    （去掉尾部点号/括号残片、日期前缀等识图变体）。
    开奖时间允许 --tol-seconds 秒抖动（默认 60 秒：实测守房行 draw_at
    可比发现行晚约 30-49 秒；同房同型号下一轮通常隔 10 分钟以上）。
  * 合格奖品 = 手机 / iPad平板 / MacBook。陈伯/陈泽/旭旭宝宝的会员红包
    按含 iPhone 计合格（--redpacket-rooms 可改）。
  * 覆盖 = 已参加并守房到开奖（有“守房/开奖”行）。程序当场确认成功、
    状态不明守房分开报；“参加成功截图”行本身不算确认成功证据
    （状态不明时程序也截图）。
  * 分钟数 = ts_start/ts_end 墙钟区间并集，重叠不重复计；
    不直接加 dur_ms，也不把零时长行里写的“等60秒”加进去
    （那段时间落在记录间隙里，单独报）。
  * 分母只能是程序发现过的批次。没进房、图标没出现、购物车里藏着、
    停机期间开奖的批次不在分母里，所以覆盖率必然虚高。
"""
import argparse
import collections
import json
import re
import sys
from datetime import datetime, timedelta


def parse_ts(s):
    if not s or not isinstance(s, str):
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def fmt_ts(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S") if dt else "-"


def fmt_hms(dt):
    return dt.strftime("%H:%M:%S") if dt else "-"


def union_minutes(intervals):
    iv = sorted((a, b) for a, b in intervals if a and b and b > a)
    if not iv:
        return 0.0
    total = 0.0
    s, e = iv[0]
    for a, b in iv[1:]:
        if a <= e:
            if b > e:
                e = b
        else:
            total += (e - s).total_seconds()
            s, e = a, b
    total += (e - s).total_seconds()
    return total / 60.0


def pct(n, d):
    return "%d/%d=%.1f%%" % (n, d, n / d * 100) if d else "%d/0=-" % n


def normalize_room(room):
    r = (room or "").strip()
    r = re.sub(r"^\d{4}(?=[\u4e00-\u9fff])", "", r)
    r = r.rstrip(".．…·。")
    r = re.sub(r"12月\d{1,2}日?$", "", r)
    r = re.sub(r"[（(][.．…]*$", "", r)
    r = r.rstrip(".．…·。 ")
    if r.startswith("遥发服装"):
        r = "遥发服装"
    return r or (room or "")


OWNER_RE = re.compile(r"【([^】]{1,12}?)(?:专属|专享|专)】?")


def extract_owner(text):
    if not text:
        return None
    for m in OWNER_RE.finditer(text):
        name = m.group(1).strip()
        if name and name not in ("粉丝", "官方正品") and len(name) >= 2:
            return name
    m = re.search(r"【([\u4e00-\u9fffA-Za-z0-9]{2,8})专$", text.strip())
    if m and not m.group(1).startswith("粉丝"):
        return m.group(1)
    m = re.search(r"【([\u4e00-\u9fff]{2,6})[；;]", text)
    if m and not m.group(1).startswith("粉丝"):
        return m.group(1)
    return None


def classify_prize(prize, result, room, redpacket_rooms):
    """返回 (类别, 型号键, 是否合格 True/False/None, 证据说明)。"""
    prize = prize or ""
    result = result or ""
    room_n = normalize_room(room)
    is_red = any(k in room_n or k in (room or "") for k in redpacket_rooms)

    def from_text(t, where):
        low = t.lower().replace(" ", "")
        if "macbook" in low or "macb00k" in low:
            return ("MacBook", "macbook", True, where + "含MacBook")
        if "ipad" in low or "1pad" in low or "平板" in t:
            return ("iPad平板", "ipad", True, where + "含iPad/平板")
        m = re.search(r"iphone(\d+)?(pro)?", low)
        if m:
            model = "iphone" + (m.group(1) or "") + (m.group(2) or "")
            return ("手机", model, True, where + "含" + m.group(0))
        m = re.search(r"苹果(\d+)", t)
        if m:
            pro = "pro" if ("pr0" in low or "pro" in low) else ""
            return ("手机", "iphone" + m.group(1) + pro, True,
                    where + "含苹果" + m.group(1))
        if "苹果duo" in low or "苹果du0" in low or "duo2tb" in low or "du02tb" in low:
            return ("手机", "apple-duo", True, where + "含苹果Duo")
        if "红米" in t or "redmi" in low:
            return ("手机", "redmi", True, where + "含红米/Redmi")
        if "ccd" in low:
            return ("非目标", "ccd", False, where + "含CCD相机")
        if "versace" in low or "范思哲" in t or "香水" in t:
            return ("非目标", "perfume", False, where + "含香水")
        if "日进斗" in t:
            return ("非目标", "non-target", False, where + "含日进斗全")
        if "手机" in t:
            return ("手机", "phone-generic", True, where + "含手机")
        return None

    if prize and len(prize) <= 20:
        hit = from_text(prize, "prize")
        if hit:
            return hit
    m = re.search(r"专属】(.{0,80})", result)
    if m:
        hit = from_text(m.group(1), "面板专属后")
        if hit:
            return hit
    hit = from_text(prize, "prize")
    if hit:
        return hit
    hit = from_text(result, "result全文(低置信)")
    if hit:
        return hit
    if is_red:
        return ("手机", "phone-generic", True,
                "红包房会员红包含iPhone，奖品名未读全也按合格计")
    return ("未知", "unknown", None, "奖品名截断/未读到，无法判定是否合格")


def models_compatible(a, b):
    if a == b or "unknown" in (a, b):
        return True
    if a == "phone-generic" or b == "phone-generic":
        return True
    if a == "iphone" and b.startswith("iphone"):
        return True
    if b == "iphone" and a.startswith("iphone"):
        return True
    return False


class Batch(object):
    def __init__(self, obs_list):
        self.id = 0
        self.obs = obs_list
        self.evidence = []
        self.join_clicks = []
        self.state_unknown_rows = []
        self.screenshot_rows = []
        self.skip_rows = []
        self.false_miss_rows = []

    @property
    def draws(self):
        return sorted(o["draw_dt"] for o in self.obs)

    @property
    def draw_at(self):
        disc = [o["draw_dt"] for o in self.obs
                if o["action"] in ("读奖品倒计时", "查房发现")]
        pool = disc or self.draws
        return collections.Counter(pool).most_common(1)[0][0]

    @property
    def draw_spread_s(self):
        d = self.draws
        return (d[-1] - d[0]).total_seconds() if len(d) > 1 else 0

    @property
    def rooms_raw(self):
        return sorted(set(o["room"] for o in self.obs))

    @property
    def identity(self):
        owners = [o["owner"] for o in self.obs if o["owner"]]
        if owners:
            return collections.Counter(owners).most_common(1)[0][0]
        rooms = [normalize_room(o["room"]) for o in self.obs]
        return collections.Counter(rooms).most_common(1)[0][0]

    @property
    def category(self):
        cats = [o["category"] for o in self.obs if o["category"] != "未知"]
        if not cats:
            return "未知"
        return collections.Counter(cats).most_common(1)[0][0]

    @property
    def model(self):
        models = [o["model"] for o in self.obs
                  if o["model"] not in ("unknown", "phone-generic", "iphone")]
        if models:
            return collections.Counter(models).most_common(1)[0][0]
        models = [o["model"] for o in self.obs if o["model"] != "unknown"]
        if models:
            return collections.Counter(models).most_common(1)[0][0]
        return "unknown"

    @property
    def qualified(self):
        qs = [o["qualified"] for o in self.obs if o["qualified"] is not None]
        if not qs:
            return None
        return collections.Counter(qs).most_common(1)[0][0]

    @property
    def guarded(self):
        return any(o["action"] == "守房/开奖" for o in self.obs)

    @property
    def guard_obs(self):
        gs = [o for o in self.obs if o["action"] == "守房/开奖"]
        return gs[0] if gs else None

    @property
    def confirmed(self):
        return any(o["action"] == "确认" and "参加成功" in o["result"]
                   for o in self.obs)

    @property
    def first_discovery(self):
        disc = [o for o in self.obs if o["action"] in ("读奖品倒计时", "查房发现")]
        return min(disc, key=lambda o: o["idx"]) if disc else None

    @property
    def first_remaining_s(self):
        d = self.first_discovery
        return d.get("countdown_s") if d else None

    def label(self):
        return ("#%d %s %s %s/%s 房名标签=%s"
                % (self.id, fmt_ts(self.draw_at), self.identity,
                   self.category, self.model, self.rooms_raw))


def cluster_batches(rows, tol_s, redpacket_rooms):
    seeds = []
    for r in rows:
        draw_dt = parse_ts(r.get("draw_at"))
        if draw_dt is None:
            continue
        cat, model, qual, why = classify_prize(
            r.get("prize"), r["result"], r["room"], redpacket_rooms)
        seeds.append({
            "idx": r["_idx"], "line": r["_line"], "ts_start": r["_start"],
            "ts_end": r["_end"], "room": r["room"], "action": r["action"],
            "result": r["result"], "prize": r.get("prize"),
            "countdown_s": r.get("countdown_s"), "draw_dt": draw_dt,
            "owner": extract_owner(r.get("prize") or "") or extract_owner(r["result"]),
            "category": cat, "model": model, "qualified": qual, "why": why,
        })
    parent = list(range(len(seeds)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    order = sorted(range(len(seeds)), key=lambda i: seeds[i]["draw_dt"])
    for pos, i in enumerate(order):
        for j in order[pos + 1:]:
            a, b = seeds[i], seeds[j]
            if (b["draw_dt"] - a["draw_dt"]).total_seconds() > tol_s:
                break
            if not models_compatible(a["model"], b["model"]):
                continue
            same_owner = bool(a["owner"] and b["owner"] and (
                a["owner"] == b["owner"]
                or a["owner"].startswith(b["owner"])
                or b["owner"].startswith(a["owner"])))
            same_room = normalize_room(a["room"]) == normalize_room(b["room"])
            if "unknown" in (a["model"], b["model"]) and not (same_owner or same_room):
                continue
            if same_owner or same_room:
                union(i, j)
    # 程序自己写了“与队列同房同奖品同批次，去重”的观测，
    # 与队列里同型号同开奖时间的批次合并（房名标签不同也算同一批）
    seed_by_idx = {s_["idx"]: i for i, s_ in enumerate(seeds)}
    for r in rows:
        if "与队列同房同奖品同批次" not in r["result"]:
            continue
        i = seed_by_idx.get(r["_idx"] - 1)
        if i is None:
            continue
        cands = []
        for j, other in enumerate(seeds):
            if j == i or find(j) == find(i):
                continue
            if abs((other["draw_dt"] - seeds[i]["draw_dt"]).total_seconds()) <= tol_s \
                    and models_compatible(seeds[i]["model"], other["model"]):
                cands.append(j)
        if cands:
            best = min(cands, key=lambda j: abs(
                (seeds[j]["draw_dt"] - seeds[i]["draw_dt"]).total_seconds()))
            union(i, best)
    groups = collections.defaultdict(list)
    for i, s in enumerate(seeds):
        groups[find(i)].append(s)
    batches = []
    for obs_list in groups.values():
        obs_list.sort(key=lambda o: o["idx"])
        batches.append(Batch(obs_list))
    batches.sort(key=lambda b: (b.draw_at, b.identity))
    for n, bt in enumerate(batches, 1):
        bt.id = n
    return batches, seeds


def attach_evidence(rows, batches, redpacket_rooms):
    unattached = []
    seed_idx_to_batch = {}
    for bt in batches:
        for o in bt.obs:
            seed_idx_to_batch[o["idx"]] = bt
    guard_batches = sorted([b for b in batches if b.guarded],
                           key=lambda b: b.guard_obs["idx"])

    def next_guard_after(idx, room):
        for bt in guard_batches:
            g = bt.guard_obs
            if g["idx"] > idx and normalize_room(g["room"]) == normalize_room(room):
                return bt
        return None

    for r in rows:
        idx, act, res = r["_idx"], r["action"], r["result"]
        if idx in seed_idx_to_batch:
            continue
        if act == "跳过":
            bt = seed_idx_to_batch.get(idx - 1) or seed_idx_to_batch.get(idx - 2)
            if bt:
                bt.skip_rows.append(r)
                bt.evidence.append((r["_line"], "跳过:" + res))
            else:
                unattached.append(r)
            continue
        if act in ("参加决策", "参加") and r.get("prize") \
                and isinstance(r.get("countdown_s"), int):
            derived = r["_start"] + timedelta(seconds=r["countdown_s"])
            cat, model, qual, _w = classify_prize(
                r.get("prize"), res, r["room"], redpacket_rooms)
            owner = extract_owner(r.get("prize") or "") or extract_owner(res)
            cands = []
            for bt in batches:
                room_ok = (normalize_room(r["room"]) == normalize_room(bt.identity)
                           or normalize_room(r["room"]) in
                           [normalize_room(x) for x in bt.rooms_raw]
                           or (owner and owner == bt.identity))
                if abs((bt.draw_at - derived).total_seconds()) <= 120 \
                        and models_compatible(model, bt.model) and room_ok:
                    cands.append(bt)
            if cands:
                bt = min(cands,
                         key=lambda b: abs((b.draw_at - derived).total_seconds()))
                if act == "参加":
                    bt.join_clicks.append(r)
                bt.evidence.append((r["_line"], act + ":" + res[:80]))
            else:
                unattached.append(r)
            continue
        if act == "参加" and "付费" in res and "超过" in res:
            bt = None
            for b in batches:
                if any(e[0] == r["_line"] - 1 for e in b.evidence):
                    bt = b
                    break
            if bt is None:
                near = [b for b in batches
                        if normalize_room(b.identity) == normalize_room(r["room"])
                        and abs((b.draw_at - r["_start"]).total_seconds()) <= 600]
                if near:
                    bt = min(near, key=lambda b: abs(
                        (b.draw_at - r["_start"]).total_seconds()))
            if bt:
                bt.skip_rows.append(r)
                bt.evidence.append((r["_line"], "付费停下:" + res[:80]))
            else:
                unattached.append(r)
            continue
        if act == "参加" and "状态不明" in res:
            bt = next_guard_after(idx, r["room"])
            if bt:
                bt.state_unknown_rows.append(r)
                bt.evidence.append((r["_line"], "参加状态不明:" + res[:80]))
            else:
                unattached.append(r)
            continue
        if act == "参加成功截图":
            bt = next_guard_after(idx, r["room"])
            if bt and bt.guard_obs["idx"] - idx <= 3:
                bt.screenshot_rows.append(r)
            else:
                unattached.append(r)
            continue
        if act == "错过":
            same = [b for b in guard_batches
                    if b.guard_obs["ts_start"] == r["_start"]]
            if same:
                same[0].false_miss_rows.append(r)
                same[0].evidence.append(
                    (r["_line"],
                     "错过行房名=%s 与本批守房同一时刻，疑同批变体误记" % r["room"]))
            else:
                unattached.append(r)
            continue
    return unattached


def classify_outcome(bt, horizon, batches, rows):
    """返回 (大类, 小类, 说明)。"""
    if bt.draw_at > horizon:
        extra = "，文件内后来已守房" if bt.guarded else ""
        return ("未到期", "开奖在统计截点之后",
                "开奖%s>%s%s" % (fmt_ts(bt.draw_at), fmt_ts(horizon), extra))
    if bt.guarded:
        if bt.confirmed:
            return ("已守房确认", "程序当场确认参加成功", "有确认/参加成功行")
        return ("已守房状态不明", "已点参加守房到开奖，程序未确认成功",
                "无确认成功行；截图行不算确认证据")
    for r in bt.skip_rows:
        res = r["result"]
        if "付费" in res and "超过" in res:
            return ("规则跳过", "付费超过1钻石停下",
                    "行%d:%s" % (r["_line"], res[:70]))
        if "非手机" in res:
            if bt.category == "iPad平板":
                return ("规则跳过", "iPad/平板被当时非手机口径跳过",
                        "行%d:%s（现行口径含iPad，属口径变更漏失）"
                        % (r["_line"], res))
            return ("规则跳过", "非目标奖品跳过", "行%d:%s" % (r["_line"], res))
    if bt.qualified is False:
        return ("规则跳过", "非目标奖品", "奖品不在手机/iPad/MacBook范围")
    rem = bt.first_remaining_s
    decisions = [o["result"] for o in bt.obs if "决策=" in o["result"]]
    if any("too_late" in d for d in decisions) or (rem is not None and rem <= 30):
        if rem is not None and rem <= 5:
            sub = "临开奖才读到(首次发现剩余<=5秒)"
            return ("技术或调度漏失", sub, "首次发现剩余%s秒" % rem)
        if rem is not None and rem > 30:
            return ("技术或调度漏失", "早已发现但返房/参加太晚",
                    "首次发现剩余%s秒，最后读到时已 too_late" % rem)
        return ("技术或调度漏失", "发现太晚来不及参加",
                "首次发现剩余%s秒" % rem)
    if bt.join_clicks:
        return ("技术或调度漏失", "已点参加但没守房到开奖",
                "参加点击%d次，无守房/开奖行" % len(bt.join_clicks))
    for other in batches:
        if other is bt or not other.guarded:
            continue
        g = other.guard_obs
        if g["ts_start"] <= bt.draw_at <= g["ts_end"]:
            return ("技术或调度漏失", "守房撞时间",
                    "开奖时正在守 " + other.label())
    iv = sorted((r["_start"], r["_end"]) for r in rows
                if r["_start"] and r["_end"] and r["_end"] > r["_start"])
    prev_end = None
    for a, b in iv:
        if prev_end and prev_end < bt.draw_at < a \
                and (a - prev_end).total_seconds() > 120:
            return ("技术或调度漏失", "停机或无记录期间开奖",
                    "记录间隙 %s->%s" % (fmt_hms(prev_end), fmt_hms(a)))
        if prev_end is None or b > prev_end:
            prev_end = b
    last = max(bt.obs, key=lambda o: o["idx"])
    near = min(rows, key=lambda r: abs((r["_start"] - bt.draw_at).total_seconds()))
    queued = any("记队列" in o["result"] or "决策=queue" in o["result"]
                 for o in bt.obs)
    sub = "记队列后到期未返房/未参加" if queued else "发现后未参加，原因不明"
    return ("技术或调度漏失", sub,
            "最后观测行%d %s；开奖时最近记录行%d %s %s/%s"
            % (last["line"], fmt_hms(last["ts_start"]), near["_line"],
               fmt_hms(near["_start"]), near["room"], near["action"]))


def evidence_strength(bt, rows):
    """守房批次参加证据强弱分（只用于排差异候选，不是成功判定）。"""
    score = 0
    notes = []
    if bt.confirmed:
        score += 100
        notes.append("程序确认参加成功+100")
    g = bt.guard_obs
    if g:
        if g["result"].startswith("未中奖"):
            score += 30
            notes.append("守房弹窗读到未中+30")
        elif "含中奖字样" in g["result"]:
            score += 20
            notes.append("弹窗含中奖字样需核实+20(不是中奖通知)")
        else:
            notes.append("开奖弹窗未读到结果+0")
        room_set = [normalize_room(x) for x in bt.rooms_raw]
        room_set.append(normalize_room(bt.identity))
        win = [r for r in rows[max(0, g["idx"] - 30):g["idx"]]
               if normalize_room(r["room"]) in room_set]
        clicks = [r for r in win if r["action"] == "参加"]
        comment = [r for r in clicks if any(
            k in r["result"] for k in ("一键发表评论", "去发表评论", "点发送",
                                       "参与抽奖", "点亮粉丝团"))]
        fan_only = [r for r in clicks if "加入粉丝团" in r["result"]
                    and "购物" not in r["result"]]
        if comment:
            score += 30
            notes.append("点过参加/发表评论%d次+30" % len(comment))
        elif fan_only:
            score += 5
            notes.append("只点加入粉丝团%d次、没点发表评论+5" % len(fan_only))
        confirm_text = " ".join(r["result"] for r in win if r["action"] == "确认")
        if "已成功参与" in confirm_text:
            score += 50
            notes.append("复核全文含已成功参与+50")
        if "发送评论" in confirm_text and "未达成" in confirm_text:
            score -= 20
            notes.append("复核全文发送评论未达成-20")
    if bt.screenshot_rows:
        notes.append("有截图行+0(状态不明也截图，不算证据)")
    return score, "；".join(notes)


def load_rows(path):
    rows, bad = [], 0
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line_no, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                bad += 1
                continue
            if not isinstance(r, dict):
                bad += 1
                continue
            r["_line"] = line_no
            r["_idx"] = len(rows)
            r["_start"] = parse_ts(r.get("ts_start"))
            r["_end"] = parse_ts(r.get("ts_end"))
            r.setdefault("room", "")
            r.setdefault("action", "")
            r.setdefault("result", "")
            rows.append(r)
    return rows, bad


def report_file(path, cutoff, tol_s, redpacket_rooms, out):
    rows, bad = load_rows(path)
    if not rows:
        out.append("文件 %s 无有效记录" % path)
        return
    starts = [r["_start"] for r in rows if r["_start"]]
    ends = [r["_end"] for r in rows if r["_end"]]
    file_start, file_end = min(starts), max(ends)
    horizon = cutoff or file_end

    out.append("=" * 78)
    out.append("文件: " + path)
    out.append("记录 %d 条（坏行 %d），时间 %s -> %s"
               % (len(rows), bad, fmt_ts(file_start), fmt_ts(file_end)))
    out.append("统计截点: %s%s" % (fmt_ts(horizon),
                                   "（--cutoff 指定）" if cutoff else "（文件末尾）"))
    out.append("分母警告: 分母只是程序发现过的批次。没进房/图标没出现/购物车藏袋/"
               "停机期间的批次不在分母里，覆盖率必然虚高，不是真实供给覆盖率。")
    out.append("")

    out.append("[1] 字段结构（实测，不假设）")
    fields = collections.Counter()
    types = collections.defaultdict(collections.Counter)
    for r in rows:
        for k, v in r.items():
            if k.startswith("_"):
                continue
            fields[k] += 1
            types[k][type(v).__name__] += 1
    for k, c in fields.most_common():
        out.append("  %s: %d (%.1f%%) 类型%s"
                   % (k, c, c / len(rows) * 100, dict(types[k])))
    for field in ("prize", "draw_at", "countdown_s"):
        carriers = collections.Counter(r["action"] for r in rows if field in r)
        out.append("  字段 %s 出现在动作: %s" % (field, dict(carriers.most_common())))
    prizes = [r["prize"] for r in rows if isinstance(r.get("prize"), str)]
    if prizes:
        out.append("  prize 最长 %d 字，恰好40字(疑截断) %d 条"
                   % (max(len(p) for p in prizes),
                      sum(1 for p in prizes if len(p) == 40)))
    out.append("  room 原始 distinct %d，归一后 %d"
               % (len(set(r["room"] for r in rows)),
                  len(set(normalize_room(r["room"]) for r in rows))))
    out.append("  mode %s，code_ver %d 个版本"
               % (dict(collections.Counter(r.get("mode") for r in rows)),
                  len(set(r.get("code_ver") for r in rows))))
    mono_bad = sum(1 for a, b in zip(rows, rows[1:])
                   if a["_start"] and b["_start"] and b["_start"] < a["_start"])
    out.append("  ts_start 非单调 %d 处（守房等长区间行后补写，属正常）" % mono_bad)
    out.append("")

    out.append("[2] 分钟数（ts_start/ts_end 墙钟区间并集，重叠不重复计）")
    span_min = (file_end - file_start).total_seconds() / 60
    uni = union_minutes([(r["_start"], r["_end"]) for r in rows])
    naive = sum(r.get("dur_ms") or 0 for r in rows) / 60000.0
    out.append("  文件跨度 %.1f 分钟；动作区间并集 %.1f 分钟；"
               "直接加 dur_ms %.1f 分钟（多出 %.1f 分钟是重叠重复计）"
               % (span_min, uni, naive, naive - uni))
    out.append("  无动作区间覆盖的间隙 %.1f 分钟"
               "（停机/等待/零时长行写的等待都在这里，不能全算浪费）"
               % (span_min - uni))
    zero_rows = [r for r in rows if not r.get("dur_ms")]
    out.append("  零时长行 %d/%d 条" % (len(zero_rows), len(rows)))
    wait_claim = []
    for r in zero_rows:
        m = re.search(r"等(\d+)秒", r["result"])
        if m:
            wait_claim.append(int(m.group(1)))
    if wait_claim:
        out.append("  零时长行 result 里写“等X秒” %d 条合计 %.1f 分钟"
                   "（落在间隙里，未加进并集，避免重复计）"
                   % (len(wait_claim), sum(wait_claim) / 60.0))
    by_action = collections.defaultdict(list)
    for r in rows:
        by_action[r["action"]].append(r)
    out.append("  按动作（次数 / 并集分钟 / dur_ms直加分钟）:")
    for act, sub in sorted(
            by_action.items(),
            key=lambda kv: -union_minutes([(r["_start"], r["_end"]) for r in kv[1]])):
        u = union_minutes([(r["_start"], r["_end"]) for r in sub])
        n = sum(r.get("dur_ms") or 0 for r in sub) / 60000.0
        out.append("    %s: %d 次 / %.1f / %.1f" % (act, len(sub), u, n))
    cats = [
        ("等图标-无福袋图标",
         lambda r: r["action"] == "等图标" and "无福袋图标" in r["result"]),
        ("等图标-发现图标",
         lambda r: r["action"] == "等图标" and "发现" in r["result"]),
        ("点图标-误开优惠券",
         lambda r: r["action"] == "点图标" and "误开优惠券" in r["result"]),
        ("关弹窗-优惠券",
         lambda r: r["action"] == "关弹窗" and "优惠券" in r["result"]),
        ("误开券合计(点图标误开+关券并集)",
         lambda r: (r["action"] == "点图标" and "误开优惠券" in r["result"])
         or (r["action"] == "关弹窗" and "优惠券" in r["result"])),
        ("守房/开奖(参加后必须守)", lambda r: r["action"] == "守房/开奖"),
        ("进房+退房", lambda r: r["action"] in ("进房", "退房")),
        ("参加+确认+截图",
         lambda r: r["action"] in ("参加", "确认", "参加成功截图")),
        ("刷视频", lambda r: r["action"] == "刷视频"),
        ("通道断恢复+执行异常",
         lambda r: r["action"] in ("通道断恢复", "执行异常")),
    ]
    out.append("  按类别（并集分钟）:")
    for name, pred in cats:
        sub = [r for r in rows if pred(r)]
        out.append("    %s: %d 条 / %.1f 分钟"
                   % (name, len(sub),
                      union_minutes([(r["_start"], r["_end"]) for r in sub])))
    iv = sorted([(r["_start"], r["_end"], r["_line"]) for r in rows
                 if r["_start"] and r["_end"] and r["_end"] > r["_start"]])
    gaps = []
    if iv:
        s, e, li = iv[0]
        for a, b, i in iv[1:]:
            if a > e:
                gaps.append(((a - e).total_seconds(), e, a))
                s, e, li = a, b, i
            elif b > e:
                e, li = b, i
    gaps.sort(key=lambda x: -x[0])
    out.append("  记录间隙 >60秒 %d 处，最大几处:"
               % sum(1 for g in gaps if g[0] > 60))
    for sec, e, a in gaps[:8]:
        out.append("    %.1f 分钟 %s -> %s" % (sec / 60.0, fmt_ts(e), fmt_ts(a)))
    by_room = collections.defaultdict(list)
    for r in rows:
        by_room[normalize_room(r["room"])].append(r)
    out.append("  按归一房名（并集分钟 / 进房次数 / 等图标无图标次数）前12:")
    room_stats = []
    for room, sub in by_room.items():
        room_stats.append((
            union_minutes([(r["_start"], r["_end"]) for r in sub]), room,
            sum(1 for r in sub if r["action"] == "进房"),
            sum(1 for r in sub if r["action"] == "等图标"
                and "无福袋图标" in r["result"])))
    for u, room, enters, nobag in sorted(room_stats, reverse=True)[:12]:
        out.append("    %s: %.1f 分钟 / 进房%d / 无图标%d"
                   % (room, u, enters, nobag))
    out.append("")

    batches, seeds = cluster_batches(rows, tol_s, redpacket_rooms)
    unattached = attach_evidence(rows, batches, redpacket_rooms)
    exact_keys = set((o["room"], o["prize"], o["draw_dt"]) for o in seeds)
    out.append("[3] 批次去重")
    out.append("  带 draw_at 的观测行 %d 条；原始房间+奖品+开奖时间精确键 %d 个"
               "（房名变体/奖品截断/时间抖动会把同一批拆成多个键，不能直接当批次数）"
               % (len(seeds), len(exact_keys)))
    out.append("  归一聚类后批次 %d 个（房间身份+型号+开奖时间簇，容差%d秒）"
               % (len(batches), tol_s))
    multi = [b for b in batches if len(b.rooms_raw) > 1]
    out.append("  多个房名标签合并成一批的 %d 批（识图变体/点错列表项进同一面板）:"
               % len(multi))
    for bt in multi:
        out.append("    %s 观测%d条" % (bt.label(), len(bt.obs)))
    spread = [b for b in batches if b.draw_spread_s > 15]
    out.append("  开奖时间观测抖动>15秒的 %d 批:" % len(spread))
    for bt in spread:
        out.append("    %s 抖动%.0f秒 观测时间%s"
                   % (bt.label(), bt.draw_spread_s,
                      [fmt_hms(d) for d in bt.draws]))
    cross = [b for b in batches
             if b.draw_at.date() > file_end.date()
             or b.draw_at.date() < file_start.date()]
    if cross:
        out.append("  开奖日期在文件日期范围外的 %d 批（跨午夜，两天文件会重复出现，"
                   "不能把两天分母直接相加）:" % len(cross))
        for bt in cross:
            out.append("    " + bt.label())
    out.append("  挂不上批次的证据行 %d 条（%s），不硬凑"
               "（多为无福袋图标的冷却跳过，本来就没有对应批次）"
               % (len(unattached),
                  dict(collections.Counter(r["action"] for r in unattached))))
    out.append("")

    def coverage_table(hz, title):
        out.append("  -- %s（截点 %s）" % (title, fmt_ts(hz)))
        qual = [b for b in batches if b.qualified is True]
        due = [b for b in qual if b.draw_at <= hz]
        not_due = [b for b in qual if b.draw_at > hz]
        outcomes = collections.Counter()
        sub_outcomes = collections.Counter()
        for bt in due:
            big, sub, _why = classify_outcome(bt, hz, batches, rows)
            outcomes[big] += 1
            sub_outcomes[(big, sub)] += 1
        guarded = outcomes["已守房确认"] + outcomes["已守房状态不明"]
        out.append("    合格批次(手机/iPad平板/MacBook)共 %d，"
                   "截点前已开奖 %d，未到期 %d" % (len(qual), len(due), len(not_due)))
        out.append("    覆盖率(已守房/已开奖合格) " + pct(guarded, len(due)))
        out.append("    其中程序确认成功 %s；状态不明守房 %s，占已守房 %s"
                   % (pct(outcomes["已守房确认"], len(due)),
                      pct(outcomes["已守房状态不明"], len(due)),
                      pct(outcomes["已守房状态不明"], guarded)))
        out.append("    规则跳过 %s；技术或调度漏失 %s"
                   % (pct(outcomes["规则跳过"], len(due)),
                      pct(outcomes["技术或调度漏失"], len(due))))
        for (big, sub), c in sorted(sub_outcomes.items()):
            out.append("      %s-%s: %d" % (big, sub, c))
        due_no_last = [b for b in due
                       if not (b.first_remaining_s is not None
                               and b.first_remaining_s <= 5 and not b.guarded)]
        g2 = sum(1 for b in due_no_last if b.guarded)
        out.append("    敏感性: 剔除临开奖(<=5秒)才首次读到的未守房批次后覆盖 "
                   + pct(g2, len(due_no_last)))
        unknown = [b for b in batches
                   if b.qualified is None and b.draw_at <= hz]
        if unknown:
            out.append("    奖品未知批次(未进分母) %d 批；若全算合格，覆盖率降为 %s"
                       % (len(unknown), pct(guarded, len(due) + len(unknown))))
        non_target = [b for b in batches
                      if b.qualified is False and b.draw_at <= hz]
        out.append("    非目标奖品批次(规则跳过，不进合格分母) %d 批"
                   % len(non_target))
        # 同开奖时间同型号、房名不同未合并的批次：可能是同一面板重复发现，
        # 也可能是不同房同时开奖，分母有不确定性，给合并口径上限
        amb_parent = list(range(len(due)))

        def amb_find(x):
            while amb_parent[x] != x:
                amb_parent[x] = amb_parent[amb_parent[x]]
                x = amb_parent[x]
            return x

        for i in range(len(due)):
            for j in range(i + 1, len(due)):
                if abs((due[i].draw_at - due[j].draw_at).total_seconds()) <= tol_s \
                        and models_compatible(due[i].model, due[j].model) \
                        and due[i].identity != due[j].identity:
                    ri, rj = amb_find(i), amb_find(j)
                    if ri != rj:
                        amb_parent[rj] = ri
        amb_groups = collections.defaultdict(list)
        for i, bt in enumerate(due):
            amb_groups[amb_find(i)].append(bt)
        amb = [g for g in amb_groups.values() if len(g) > 1]
        if amb:
            extra = sum(len(g) - 1 for g in amb)
            out.append("    分母不确定性: 同时间同型号不同房名未合并 %d 组"
                       "（多计至多 %d 批）；若全是同一面板重复发现，"
                       "覆盖率上限 %s；若是不同房同时开奖，维持主口径"
                       % (len(amb), extra, pct(guarded, len(due) - extra)))
            for g in amb:
                out.append("      疑似同批组: " + " | ".join(
                    "#%d %s %s/%s" % (b.id, fmt_hms(b.draw_at),
                                      b.identity, b.model) for b in g))

    out.append("[4] 合格批次覆盖率（分母=程序发现批次，虚高，见文件头警告）")
    coverage_table(horizon, "主口径")
    if cutoff and cutoff != file_end:
        coverage_table(file_end, "对照口径: 文件末尾")
    out.append("")

    out.append("[5] 合格批次逐批清单（按开奖时间；证据行号指本文件行号）")
    for bt in [b for b in batches if b.qualified is True]:
        big, sub, why = classify_outcome(bt, horizon, batches, rows)
        lines = ",".join(str(o["line"]) for o in bt.obs)
        out.append("  %s 首次发现剩余%s秒 结果=%s/%s 观测行[%s] %s"
                   % (bt.label(), bt.first_remaining_s, big, sub, lines, why))
        for line_no, note in bt.evidence:
            out.append("      行%d %s" % (line_no, note))
    out.append("  非目标/奖品未知批次:")
    for bt in [b for b in batches if b.qualified is not True]:
        big, sub, why = classify_outcome(bt, horizon, batches, rows)
        lines = ",".join(str(o["line"]) for o in bt.obs)
        out.append("  %s 合格=%s 结果=%s/%s 观测行[%s] %s"
                   % (bt.label(), bt.qualified, big, sub, lines, why))
    out.append("")

    out.append("[6] 对账（参加轮数几种数法为什么对不上）")
    guard_rows = [r for r in rows if r["action"] == "守房/开奖"]
    confirm_rows = [r for r in rows
                    if r["action"] == "确认" and "参加成功" in r["result"]]
    shot_rows = [r for r in rows if r["action"] == "参加成功截图"]
    summary_rows = [r for r in rows if r["action"] == "轮次汇总"]
    guarded_batches = [b for b in batches if b.guarded]
    out.append("  守房/开奖行 %d 条 = 守房批次 %d 批（尝试参加并守到开奖的轮数）"
               % (len(guard_rows), len(guarded_batches)))
    out.append("  确认/参加成功行 %d 条；轮次汇总行 %d 条"
               "（只汇总程序确认成功的轮次，状态不明轮次不在里面）"
               % (len(confirm_rows), len(summary_rows)))
    out.append("  参加成功截图行 %d 条（状态不明也截图，截图数不是参加成功数）"
               % len(shot_rows))
    out.append("  已守房中程序确认 %d 批，状态不明 %d 批"
               % (sum(1 for b in guarded_batches if b.confirmed),
                  sum(1 for b in guarded_batches if not b.confirmed)))
    miss_rows = [r for r in rows if r["action"] == "错过"]
    if miss_rows:
        attached_miss = sum(len(b.false_miss_rows) for b in batches)
        out.append("  错过行 %d 条，其中 %d 条与某守房批次同一时刻、"
                   "房名是识图变体，疑同批重复误记，不计技术漏失"
                   % (len(miss_rows), attached_miss))
    scored = sorted(((evidence_strength(b, rows), b) for b in guarded_batches),
                    key=lambda x: x[0][0])
    out.append("  守房批次参加证据最弱的 8 批（实际参加数若比守房数少，"
               "差异先在这几批里找；最终定性要靠通知核查，动作记录本身定不了）:")
    for (score, notes), bt in scored[:8]:
        out.append("    分%d %s %s" % (score, bt.label(), notes))
    if cutoff:
        drawn_by = [b for b in guarded_batches if b.draw_at <= cutoff]
        drawn_after = [b for b in guarded_batches if b.draw_at > cutoff]
        out.append("  截点 %s 前已开奖的守房批次 %d 批"
                   % (fmt_ts(cutoff), len(drawn_by)))
        out.append("  文件里有守房记录但开奖在截点之后的 %d 批"
                   "（把这几批算进去就会比截点口径多）:" % len(drawn_after))
        for bt in drawn_after:
            g = bt.guard_obs
            out.append("    %s 守房行%d %s->%s"
                       % (bt.label(), g["line"], fmt_ts(g["ts_start"]),
                          fmt_ts(g["ts_end"])))
        joined_not_drawn = [b for b in batches if b.qualified is True
                            and not b.guarded and b.draw_at > file_end
                            and (b.join_clicks or b.state_unknown_rows)]
        out.append("  文件末尾已点参加但还没开奖/没守房行的合格批次 %d 批:"
                   % len(joined_not_drawn))
        for bt in joined_not_drawn:
            out.append("    " + bt.label())
        for r in [x for x in unattached if x["action"] == "参加成功截图"]:
            out.append("    挂不上守房批次的截图行%d %s %s"
                       "（已参加未开奖的证据，不能算已开奖轮数）"
                       % (r["_line"], fmt_ts(r["_start"]), r["room"]))
    out.append("")
    out.append("[7] 局限")
    out.append("  - 分母虚高: 只算程序发现过的批次；图标没出现、没进的房、"
               "购物车藏袋、停机期间开奖的真实供给不在分母里。")
    out.append("  - 房名/奖品是识图文字: prize 截断40字、房名有变体、"
               "开奖时间有抖动，聚类靠专属名+型号+时间簇，"
               "个别同时间同型号不同房可能误合并/误拆分，"
               "多房名合并批已在[3]逐批列出。")
    out.append("  - 状态不明守房批次到底参加上没有，动作记录定不了，"
               "要靠通知核查；本脚本只给证据强弱排序。")
    out.append("  - 分钟并集只算有起止时间的动作区间；零时长行和间隙里的"
               "等待单独报，不能把间隙全算浪费（里面有停机和供给为零）。")
    out.append("")


def main(argv=None):
    ap = argparse.ArgumentParser(description="抖音福袋动作记录离线统计")
    ap.add_argument("files", nargs="+", help="actions-YYYYMMDD.jsonl 路径，可多个")
    ap.add_argument("--cutoff", default=None,
                    help="统计截点 ISO 时间，如 2026-12-15T08:40:00+08:00")
    ap.add_argument("--tol-seconds", type=int, default=60,
                    help="同批开奖时间抖动容差秒数（默认60）")
    ap.add_argument("--redpacket-rooms", default="陈伯,陈泽,旭旭宝宝",
                    help="会员红包含iPhone的房间名关键词，逗号分隔")
    args = ap.parse_args(argv)
    cutoff = parse_ts(args.cutoff) if args.cutoff else None
    if args.cutoff and cutoff is None:
        ap.error("--cutoff 解析不了: " + args.cutoff)
    redpacket_rooms = [s.strip() for s in args.redpacket_rooms.split(",")
                       if s.strip()]
    out = []
    for path in args.files:
        report_file(path, cutoff, args.tol_seconds, redpacket_rooms, out)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    sys.stdout.write("\n".join(out) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
