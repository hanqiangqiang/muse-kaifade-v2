# -*- coding: utf-8 -*-
"""第7批离线纯逻辑: 7.1刷视频 / 7.2看板少记与数字同源 / 7.3华为手机日志两项。

只做决策与重算, 不操作手机、不读运行目录。7.3采集命令未在华为实测,
本模块只给字段格式化与输出解析纯函数, 命令候选标注未验证。
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import uuid
import re
from datetime import datetime, timedelta

# ------------------------------------------------------------------ 7.1 刷视频
# 01:30-03:00不刷(01:30/02:00/02:30都不开始); 15:00-20:00华为每半小时3个
# 只补剩余, 20:00停; 黄金时段满1小时1个, 守房不打断, 跨重启落盘, 双台错开。
BRUSH_CONSTRAINTS = ("只看", "不点赞", "不评论", "偶尔看评论")
AFTERNOON_TARGET = 3
GOLDEN_INTERVAL_S = 3600


def _mins(dt):
    return dt.hour * 60 + dt.minute


def period_mode(dt: datetime) -> str:
    """时段: golden可抽 / afternoon 15-20不抽刷视频 / night_standby
    01:30-03:00待命不刷 / organize 03:00后整理。停抽时段不拉起抽奖。"""
    m = _mins(dt)
    if 90 <= m < 180:
        return "night_standby"
    if 180 <= m < 480:
        return "organize"
    if 900 <= m < 1200:
        return "afternoon"
    return "golden"


def afternoon_slot(dt: datetime):
    """15:00-20:00每半小时一槽; 20:00整已停, 返回None。"""
    if period_mode(dt) != "afternoon":
        return None
    return dt.strftime("%Y-%m-%d ") + f"{dt.hour:02d}:{(dt.minute // 30) * 30:02d}"


def afternoon_slot_end_epoch(dt: datetime):
    """本半小时槽截止epoch(下一槽开始/20:00停); 非下午返回None。
    runner刷视频不得越过槽截止把旧槽剩余记到新槽。"""
    if afternoon_slot(dt) is None:
        return None
    end = dt.replace(minute=(dt.minute // 30) * 30, second=0,
                     microsecond=0) + timedelta(minutes=30)
    return end.timestamp()


def stagger_offset_s(device: str, devices=("huawei", "xiaomi")) -> int:
    """7.1 双台错开: 按设备序每台错开10分钟(确定性, 不用随机)。"""
    devs = list(devices)
    return devs.index(device) * 600 if device in devs else 0


class BrushState:
    """刷视频状态, 可序列化跨重启: 下午槽已刷数 + 黄金计时/待刷。"""

    def __init__(self, device="huawei"):
        self.device = device
        self.slot = None          # 当前下午槽
        self.slot_done = 0        # 本槽已刷(重启/失败只补剩余)
        self.golden_credit_s = 0  # 黄金时段累计抽奖秒数(跨重启落盘)
        self.golden_pending = 0   # 已挣得待刷个数
        self.golden_due_at = 0.0  # 含双台错开的到期epoch
        self.golden_last_done_at = 0.0  # 上次黄金刷成epoch(跨重启落盘)

    def record_afternoon_done(self, dt, n=1):
        slot = afternoon_slot(dt)
        if slot is None:
            return 0
        if self.slot != slot:
            self.slot, self.slot_done = slot, 0
        self.slot_done = min(AFTERNOON_TARGET, self.slot_done + n)
        return self.slot_done

    def record_afternoon_failure(self, dt):
        """失败不抹已刷数, 下次只补剩余(7.1)。"""
        slot = afternoon_slot(dt)
        if slot is not None and self.slot != slot:
            self.slot, self.slot_done = slot, 0

    def add_golden_interval(self, start_epoch, end_epoch):
        """按有效抽奖时段切分累计: 只计golden区间, 下午/夜待命/
        整理不计; 长守房整段计入不封顶900秒。返回本次计入秒数。"""
        if end_epoch is None or start_epoch is None or end_epoch <= start_epoch:
            return 0.0
        total = 0.0
        cur = float(start_epoch)
        end = float(end_epoch)
        while cur < end:
            dt = datetime.fromtimestamp(cur)
            mode = period_mode(dt)
            # 下一时段边界(01:30/03:00/08:00/15:00/20:00/24:00)
            bounds = []
            for hh, mm in ((1, 30), (3, 0), (8, 0), (15, 0), (20, 0)):
                b = dt.replace(hour=hh, minute=mm, second=0,
                               microsecond=0).timestamp()
                if b > cur:
                    bounds.append(b)
            bounds.append(dt.replace(hour=0, minute=0, second=0,
                                     microsecond=0).timestamp() + 86400)
            nxt = min(min(bounds), end)
            if mode == "golden":
                total += nxt - cur
            cur = nxt
        if total:
            self.add_golden_drawing_time(total, end)
        return total

    def add_golden_drawing_time(self, seconds, now_epoch):
        """黄金时段每抽满1小时挣1个; 挣得时刻+错开=到期。"""
        self.golden_credit_s += max(0, seconds)
        while self.golden_credit_s >= GOLDEN_INTERVAL_S:
            self.golden_credit_s -= GOLDEN_INTERVAL_S
            self.golden_pending += 1
            if not self.golden_due_at:
                self.golden_due_at = now_epoch + stagger_offset_s(self.device)
        return self.golden_pending

    def record_golden_done(self, now_epoch):
        self.golden_last_done_at = now_epoch
        if self.golden_pending > 0:
            self.golden_pending -= 1
        self.golden_due_at = (now_epoch + stagger_offset_s(self.device)
                              if self.golden_pending else 0.0)

    def to_dict(self):
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, d):
        obj = cls(device=d.get("device", "huawei"))
        for k in ("slot", "slot_done", "golden_credit_s",
                  "golden_pending", "golden_due_at",
                  "golden_last_done_at"):
            if k in d:
                setattr(obj, k, d[k])
        return obj

    def to_json(self):
        return json.dumps(self.to_dict(), ensure_ascii=False)

    @classmethod
    def from_json(cls, s):
        return cls.from_dict(json.loads(s))


def decide_brush(dt: datetime, state: BrushState, now_epoch: float,
                 guarding=False, peer_browsing=False, peer_due_at=None):
    """7.1 刷视频时段决策。返回 action: brush_afternoon/brush_golden/
    defer_guard(守房中不打断, 开奖后执行)/none + 个数与原因。"""
    mode = period_mode(dt)
    base = {"count": 0, "mode": mode, "constraints": BRUSH_CONSTRAINTS,
            "start_lottery": False}
    if mode == "night_standby":
        return {**base, "action": "none", "reason": "01:30-03:00不刷视频"}
    if mode == "organize":
        return {**base, "action": "none", "reason": "03:00后整理, 不刷不拉起抽奖"}
    if mode == "afternoon":
        if state.device != "huawei":
            return {**base, "action": "none", "reason": "15:00-20:00仅华为刷"}
        slot = afternoon_slot(dt)
        done = state.slot_done if state.slot == slot else 0
        if peer_browsing:
            return {**base, "action": "defer_peer", "slot": slot,
                    "done": done, "reason": "对方正在刷, 双台错开"}
        remaining = AFTERNOON_TARGET - done  # 只补剩余, 旧槽不堆积
        if remaining <= 0:
            return {**base, "action": "none", "reason": "本半小时已刷满3个",
                    "slot": slot, "done": done}
        return {**base, "action": "brush_afternoon", "count": remaining,
                "slot": slot, "done": done, "reason": "每半小时3个只补剩余"}
    # 黄金时段
    if state.golden_pending <= 0:
        return {**base, "action": "none", "reason": "黄金计时未满1小时"}
    if now_epoch < state.golden_due_at:
        return {**base, "action": "none", "reason": "双台错开未到期",
                "due_at": state.golden_due_at}
    if guarding:
        return {**base, "action": "defer_guard", "count": 1,
                "reason": "守房中不打断, 开奖后执行"}
    if peer_browsing or (peer_due_at and abs(peer_due_at - now_epoch) < 600):
        return {**base, "action": "defer_peer", "count": 1,
                "reason": "对方正在刷/到期临近, 双台错开延后"}
    return {**base, "action": "brush_golden", "count": 1,
            "reason": "黄金时段满1小时刷1个"}


# ------------------------------------------------------- 7.2 看板少记与数字同源
# 按原始记录重算: 同轮按(设备,房名,开奖时间)合并去重; 参加/确认/守房/开奖
# 分开保留, 守房本身不自动算确认; 人工定性与程序确认分开; 未知奖品单列不扔。
UNKNOWN_PRIZE = "未知"


def _norm_draw(v):
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).strftime("%H:%M:%S") \
                if fmt == "%H:%M:%S" else int(datetime.strptime(s, fmt).timestamp())
        except ValueError:
            continue
    return s


def prize_display(prize):
    """奖品归一展示; 未识别标未知单列, 不扔(7.2)。"""
    raw = str(prize or "").replace(" ", "")
    if not raw or raw in ("未知", "未识别", "没读清", "奖品没读清"):
        return UNKNOWN_PRIZE
    m = re.search(r"iPhone(1[0-9]|2[0-9])(ProMax|Pro|Plus)?", raw, re.I)
    if m:
        return "i" + m.group(1) + (m.group(2).lower() if m.group(2) else "")
    m = re.search(r"苹果(1[0-9]|2[0-9]|Duo|Air)(ProMax|Pro|Plus)?", raw)
    if m:
        return "i" + m.group(1).lower() + \
            (m.group(2).lower() if m.group(2) else "")
    if re.search(r"iPhone|苹果手机|苹果\d", raw, re.I):
        return UNKNOWN_PRIZE  # 如 iPhone 0: 型号没读清, 未知单列不扔
    if re.search(r"iPad", raw, re.I):
        return "iPad"
    if re.search(r"MacBook", raw, re.I):
        return "MacBook"
    if "平板" in raw:
        return "平板"
    if "会员红包" in raw:
        return "会员红包"
    if re.search(r"红米|Redmi", raw, re.I):
        return "红米"
    if re.search(r"华为|荣耀|HUAWEI", raw, re.I):
        return "华为"
    if "小米" in raw and "专卖店" not in raw and "官方授权店" not in raw:
        return "小米"
    return raw


_ROOM_ALIASES = {"刘媛媛媛之有物": "刘媛媛", "刘媛媛媛": "刘媛媛",
                 "陈伯全能王": "陈伯", "陈三废": "陈三废姐弟"}


def canonical_room(room):
    """看板去重可信房名归一: 去日期/标点/截断尾巴与已知别名;
    只用于同一事实表去重, 不作身份授权。"""
    t = re.sub(r"^\d{1,2}月\d{1,2}日?", "", str(room or "").strip())
    t = re.sub(r"\d{1,2}月\d{1,2}.*$", "", t)
    t = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", t)
    t = re.sub(r"\d{1,2}号$", "", t)
    return _ROOM_ALIASES.get(t, t)


def merge_rounds(records):
    """原始记录 -> 合并轮次。record字段: device/room/draw_at/kind
    (joined|confirmed|guard|draw|excluded)/prize/won/result。
    确认只认kind=confirmed(或其confirmed=True), 守房记录绝不自动算确认。"""
    rounds = {}
    for r in records or []:
        key = (r.get("device", ""), canonical_room(r.get("room", "")),
               _norm_draw(r.get("draw_at")))
        rd = rounds.setdefault(key, {
            "device": key[0], "room": key[1], "draw_at": key[2],
            "joined": False, "actual_joined": False,
            "program_confirmed": False, "guard": False,
            "draw_done": False, "won": False, "excluded": False,
            "prize": "", "result": "", "manual_label": None, "sources": [],
        })
        kind = r.get("kind", "")
        _old_won = bool(rd.get("won"))
        rd["sources"].append(kind)
        if r.get("actual_joined") is True:
            # 实际参加证据与程序确认分开: actual不升级confirmed
            rd["actual_joined"] = True
            rd["joined"] = True
        if kind == "joined":
            rd["joined"] = True
        elif kind == "confirmed":
            rd["joined"] = True
            rd["actual_joined"] = True
            rd["program_confirmed"] = True
        elif kind == "guard":
            rd["guard"] = True
            # 守房不推定参加/确认: 只有原始记录明确joined才计参加
            rd["joined"] = rd["joined"] or r.get("joined") is True
        elif kind == "draw":
            rd["draw_done"] = True
            rd["won"] = rd["won"] or bool(r.get("won"))
        elif kind == "excluded":
            rd["excluded"] = True
        if r.get("won"):
            rd["won"] = True
        if r.get("manual_label") or r.get("manualLabel"):
            rd["manual_label"] = r.get("manual_label") or r.get("manualLabel")
            if rd["manual_label"] in ("exclude", "excluded"):
                rd["excluded"] = True
        # 奖品取已识别者: 未知/没读清不盖住同轮另一条原始记录的真奖品
        if r.get("prize") and (not rd["prize"]
                               or prize_display(rd["prize"]) == UNKNOWN_PRIZE):
            if prize_display(r["prize"]) != UNKNOWN_PRIZE or not rd["prize"]:
                rd["prize"] = r["prize"]
        # 结果取已读到的(中/未中), 不让「记待查」盖掉
        new_res, old_res = str(r.get("result") or ""), str(rd["result"] or "")
        if new_res and (not old_res or (
                ("未中" in new_res or "没中" in new_res or "未抽中" in new_res or "没抽中" in new_res or r.get("won"))
                and "未中" not in old_res and "没中" not in old_res
                        and "未抽中" not in old_res and "没抽中" not in old_res
                        and not _old_won
                        and not ("中奖" in old_res and "未中" not in old_res
                                 and "没中" not in old_res))):
            rd["result"] = r["result"]
    out = list(rounds.values())
    for rd in out:
        rd["prize_display"] = prize_display(rd["prize"])
        rd["unknown_prize"] = rd["prize_display"] == UNKNOWN_PRIZE
    out.sort(key=lambda x: (str(x["draw_at"]), x["device"], x["room"]))
    return out


def summarize(rounds):
    """同一事实表一套数字: 参加/程序确认/守房/开奖/未知奖品/
    人工定性分列; 原始率与排除后数字分列, 三入口共用本聚合器。
    joined/confirmed为排除后口径(与历史看板一致), *_raw为原始。"""
    def cnt(pred):
        return sum(1 for r in rounds if pred(r))
    joined_raw = cnt(lambda r: r.get("joined"))
    confirmed_raw = cnt(lambda r: r.get("program_confirmed"))
    joined = cnt(lambda r: r.get("joined") and not r.get("excluded"))
    confirmed = cnt(lambda r: r.get("program_confirmed")
                    and not r.get("excluded"))
    actual_joined = cnt(lambda r: (r.get("actual_joined")
                                   or r.get("program_confirmed"))
                        and not r.get("excluded"))
    unconfirmed_done = cnt(
        lambda r: (r.get("actual_joined") and not r.get("program_confirmed")
                   and ("未中" in str(r.get("result") or "")
                        or "没中" in str(r.get("result") or "")
                        or "未抽中" in str(r.get("result") or "")
                        or "没抽中" in str(r.get("result") or "")
                        or r.get("won")))
        and not r.get("excluded"))
    # unknown/lost/pending与_score_b7同cohort同口径单列(2027-01-02晚
    # dot三层漏unknown: numbers层此前无这三字段, actual又因漏传字段
    # 只剩confirmed, 三层对不上还报reconciled)。未确认+actual+结果
    # 明确=未确认守完计lost不挂unknown; 未确认守房/参加无定性=
    # unknown+pending; 人工定性计lost/won不挂pending。
    unknown = lost = pending = 0
    for r in rounds:
        if r.get("excluded") or r.get("manual_label") in ("exclude", "excluded"):
            continue
        res = str(r.get("result") or "")
        explicit_lost = any(k in res for k in ("未中", "没中", "未抽中", "没抽中"))
        confirmed_r = bool(r.get("program_confirmed") or r.get("confirmed"))
        manual = r.get("manual_label")
        if not confirmed_r and r.get("actual_joined") and (explicit_lost or r.get("won")):
            if not r.get("won"):
                lost += 1
        elif not confirmed_r and manual not in ("lost", "won") \
                and (r.get("joined") or r.get("guard")):
            unknown += 1; pending += 1
        elif manual in ("lost", "won"):
            if manual == "lost":
                lost += 1
        elif r.get("joined"):
            if r.get("won"):
                pass
            elif explicit_lost:
                lost += 1
            else:
                pending += 1
    return {
        "rounds": len(rounds),
        "joined": joined, "joined_raw": joined_raw,
        "joined_after_exclude": joined,
        "confirmed": confirmed, "confirmed_raw": confirmed_raw,
        "confirmed_after_exclude": confirmed,
        "program_confirmed": confirmed,
        "actual_joined": actual_joined,
        "unconfirmed_done": unconfirmed_done,
        "unknown": unknown, "lost": lost, "pending": pending,
        "guard": cnt(lambda r: r.get("guard")),
        "draw_done": cnt(lambda r: r.get("draw_done")),
        "won": cnt(lambda r: r.get("won") and not r.get("excluded")),
        "won_raw": cnt(lambda r: r.get("won")),
        "excluded": cnt(lambda r: r.get("excluded")),
        "unknown_prize": cnt(lambda r: r.get("unknown_prize")
                             and not r.get("excluded")),
        "unknown_prize_raw": cnt(lambda r: r.get("unknown_prize")),
        "manual_lost": cnt(lambda r: r.get("manual_label") == "lost"),
        "manual_exclude": cnt(lambda r: r.get("manual_label")
                              in ("exclude", "excluded")),
        "confirm_rate_raw": (confirmed_raw / joined_raw
                             if joined_raw else None),
        "confirm_rate": (confirmed / joined if joined else None),
        "confirm_rate_after_exclude": (confirmed / joined
                                       if joined else None),
    }


def three_number_sets(rounds):
    """7.2 三套数字同源: 总览/分设备/分奖品都从同一合并清单算,
    分项之和须与总览对账; 参加/确认/中奖/排除分别展示不强制改相同。"""
    by_device, by_prize = {}, {}
    for r in rounds:
        by_device.setdefault(r["device"], []).append(r)
        by_prize.setdefault(r["prize_display"], []).append(r)
    total = summarize(rounds)
    dev = {k: summarize(v) for k, v in by_device.items()}
    pri = {k: summarize(v) for k, v in by_prize.items()}
    reconciled = all(
        sum(s[f] for s in dev.values()) == total[f]
        and sum(s[f] for s in pri.values()) == total[f]
        for f in ("rounds", "joined", "joined_raw", "confirmed",
                  "confirmed_raw", "actual_joined", "unconfirmed_done",
                  "unknown", "lost", "pending",
                  "guard", "draw_done", "won",
                  "excluded", "unknown_prize", "manual_lost"))
    return {"total": total, "by_device": dev, "by_prize": pri,
            "reconciled": reconciled}


def apply_manual_overrides(rounds, overrides):
    """人工修订: 只写manual_label, 不改程序当时确认(修旧lost->confirmed=True)。
    overrides: {(device,room,draw_at): label} 或 [{device,room,draw_at,label}]。"""
    if isinstance(overrides, dict):
        items = [{"device": k[0], "room": k[1], "draw_at": k[2], "label": v}
                 for k, v in overrides.items()]
    else:
        items = list(overrides or [])
    idx = {(r["device"], r["room"], r["draw_at"]): r for r in rounds}
    applied = 0
    for o in items:
        rd = idx.get((o.get("device", ""), o.get("room", ""),
                      _norm_draw(o.get("draw_at"))))
        if rd is not None:
            rd["manual_label"] = o.get("label")
            if o.get("label") == "excluded":
                rd["excluded"] = True
            applied += 1
    return applied


def overrides_digest(overrides) -> str:
    canon = json.dumps(overrides, ensure_ascii=False, sort_keys=True,
                       default=str)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def override_identity(o):
    """修订对象标识: 设备+房+开奖分钟, 不含action/label。
    同轮相反定性是同一对象冲突, 不能并存靠顺序命中。"""
    return (str(o.get("device", "")),
            canonical_room(o.get("room", "") or o.get("room_contains", "")),
            str(_norm_draw(o.get("draw_at") or o.get("draw_minute") or ""))[:16])


def _override_action(o):
    return o.get("label", "") or o.get("action", "")


def validate_overrides(data, source="overrides"):
    """读校验: 必须是list[dict]且每条有设备/房/开奖标识与定性;
    失败抛ValueError, 同步中止, 绝不当空列表覆盖。"""
    if not isinstance(data, list):
        raise ValueError(f"{source}_not_a_list")
    for i, o in enumerate(data):
        if not isinstance(o, dict):
            raise ValueError(f"{source}[{i}]_not_a_dict")
        dev, room, minute = override_identity(o)
        if not dev or not minute or not _override_action(o):
            # room_contains可为空(真实169条中59条), 设备+开奖分钟
            # 仍是对象标识; 设备/分钟/定性缺失才算校验失败
            raise ValueError(f"{source}[{i}]_missing_identity_or_action")
    return data


def protect_overrides_detailed(local, incoming):
    """本地优先并集+冲突记录。返回(merged, conflicts)。
    同标识不同定性: 本地优先, 冲突逐条记录; 同标识同定性去重。"""
    validate_overrides(local or [], "local")
    validate_overrides(incoming or [], "incoming")
    merged, conflicts, seen = [], [], {}
    for o in local or []:
        k = override_identity(o)
        if k in seen:
            if _override_action(seen[k]) != _override_action(o):
                conflicts.append({"identity": k, "kept": seen[k],
                                  "rejected": o, "source": "local"})
            continue
        seen[k] = o
        merged.append(o)
    for o in incoming or []:
        k = override_identity(o)
        if k in seen:
            if _override_action(seen[k]) != _override_action(o):
                conflicts.append({"identity": k, "kept": seen[k],
                                  "rejected": o, "source": "incoming"})
            continue
        seen[k] = o
        merged.append(o)
    return merged, conflicts


def protect_overrides_on_sync(local, incoming):
    """7.2 人工修订保护: 本地优先取并集, 键不含action。
    返回(合并后, 条数, 摘要)。冲突细节见protect_overrides_detailed。"""
    merged, _conflicts = protect_overrides_detailed(local, incoming)
    return merged, len(merged), overrides_digest(merged)


_OVERRIDES_WRITE_LOCK = threading.Lock()


def _read_overrides_file(path, required=False):
    if not os.path.exists(path):
        if required:
            raise ValueError(f"overrides_missing:{path}")
        return []
    with open(path, "rb") as f:
        raw = f.read()
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except Exception as e:
        raise ValueError(f"overrides_corrupt:{path}:{type(e).__name__}")
    return validate_overrides(data, path)


def sync_overrides_file(local_path, incoming_path=None):
    """人工修订唯一加锁写者。展示进程只读, 同步只走这里:
    读校验失败中止不写; 按对象标识判冲突本地优先并记录冲突;
    保留原件(.bak-<摘要>), 唯一临时文件替换, 替换后复核逐条
    内容与摘要, 复核失败回滚原件。返回结果dict。"""
    incoming_path = incoming_path or (local_path + ".incoming")
    with _OVERRIDES_WRITE_LOCK:
        # 跨进程锁文件(独占创建), 拿不到锁中止不并发写
        lock_path = local_path + ".sync.lock"
        fd = None
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise ValueError("overrides_sync_locked")
        try:
            local = _read_overrides_file(local_path, required=True)
            incoming = _read_overrides_file(incoming_path)
            merged, conflicts = protect_overrides_detailed(local, incoming)
            result = {"local": len(local), "incoming": len(incoming),
                      "merged": len(merged), "conflicts": conflicts,
                      "digest": overrides_digest(merged),
                      "written": False}
            if merged == local and not conflicts:
                return result
            if conflicts:
                cpath = local_path + ".conflicts.json"
                tmpc = f"{cpath}.tmp-{os.getpid()}-{uuid.uuid4().hex}"
                with open(tmpc, "w", encoding="utf-8") as f:
                    json.dump(conflicts, f, ensure_ascii=False, indent=1,
                              default=str)
                    f.flush(); os.fsync(f.fileno())
                os.replace(tmpc, cpath)
                result["conflicts_path"] = cpath
            if merged == local:
                return result
            with open(local_path, "rb") as f:
                original = f.read()
            backup = local_path + ".bak-" + \
                hashlib.sha256(original).hexdigest()[:12]
            if not os.path.exists(backup):
                with open(backup, "wb") as f:
                    f.write(original); f.flush(); os.fsync(f.fileno())
            result["backup"] = backup
            fd_tmp, tmp = tempfile.mkstemp(
                prefix=os.path.basename(local_path) + ".tmp-",
                dir=os.path.dirname(os.path.abspath(local_path)))
            try:
                with os.fdopen(fd_tmp, "w", encoding="utf-8") as f:
                    json.dump(merged, f, ensure_ascii=False, indent=1)
                    f.flush(); os.fsync(f.fileno())
                os.replace(tmp, local_path)
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)
            # 替换后复核逐条内容+摘要, 失败回滚原件
            try:
                reread = _read_overrides_file(local_path, required=True)
                if reread != merged or \
                        overrides_digest(reread) != result["digest"]:
                    raise ValueError("overrides_verify_mismatch")
            except Exception:
                fd_tmp, tmp = tempfile.mkstemp(
                    prefix=os.path.basename(local_path) + ".rollback-",
                    dir=os.path.dirname(os.path.abspath(local_path)))
                with os.fdopen(fd_tmp, "wb") as f:
                    f.write(original); f.flush(); os.fsync(f.fileno())
                os.replace(tmp, local_path)
                raise
            result["written"] = True
            return result
        finally:
            if fd is not None:
                os.close(fd)
            try:
                os.remove(lock_path)
            except OSError:
                pass


class BoardCache:
    """7.2 缓存随修订失效: 键含原始记录与人工修订两份摘要。"""

    def __init__(self):
        self._key = None
        self._value = None

    @staticmethod
    def make_key(records, overrides):
        return (overrides_digest(records), overrides_digest(overrides))

    def get(self, records, overrides):
        return self._value if self._key == self.make_key(records, overrides) else None

    def put(self, records, overrides, value):
        self._key = self.make_key(records, overrides)
        self._value = value
        return value


def today_rows(rounds):
    """7.2 今日记录全列可下滑: 不设上限, 按开奖时间倒序。"""
    return sorted(rounds, key=lambda r: str(r["draw_at"]), reverse=True)


def next_rounds(queue, n=4):
    """接下来至少4轮与今日记录分开; 不足如实标, 不编造。"""
    items = sorted(queue or [], key=lambda q: q.get("draw_at", 0))[:n]
    return {"items": items, "count": len(items),
            "insufficient": len(items) < n}


def staleness(updated_at_by_device: dict, now: float, limit_s=180):
    """7.2 每台数据时间分开标, 停更>3分钟红字。"""
    out = {}
    for dev, ts in (updated_at_by_device or {}).items():
        age = now - ts if ts else None
        out[dev] = {"age_s": age, "stale": age is None or age > limit_s,
                    "color": "red" if (age is None or age > limit_s) else "normal"}
    return out


def shot_label(round_):
    """7.2 未确认轮不放图; 确认截图标「参与成功」, 与开奖结果分开。"""
    if not round_.get("program_confirmed"):
        return None
    return {"shot_label": "参与成功", "draw_result": round_.get("result", "")}


def confirm_rate(rounds):
    """排除后确认率(与summarize同源); 原始率见confirm_rate_raw。"""
    return summarize(rounds)["confirm_rate_after_exclude"]


def confirm_rate_raw(rounds):
    return summarize(rounds)["confirm_rate_raw"]


# ------------------------------------------------- 7.3 华为手机自身日志加两项
# 加当前前台应用、存储剩余; 充电状态/屏幕锁不加(用户定)。前台只记必要标识,
# 存储单位写清(MB), 采集失败写unknown(未知), 旧字段不丢。
# 命令候选未在华为实测, 实施时实测可用再定 —— 未验证。
COLLECT_TIMEOUT_S = 3
FOREGROUND_CMD_CANDIDATES_UNVERIFIED = (
    "dumpsys activity activities | grep -m1 topResumedActivity",
    "dumpsys window windows | grep -m1 mCurrentFocus",
)
STORAGE_CMD_CANDIDATES_UNVERIFIED = ("df -k /sdcard", "df -k /data")


def parse_foreground_pkg(text):
    """从dumpsys输出提取前台包名(只记必要标识); 解析不到返回None。"""
    if not text:
        return None
    m = re.search(r"([a-zA-Z][\w]*(?:\.[\w]+){2,})/", str(text))
    return m.group(1) if m else None


def parse_df_free_kb(text):
    """从df -k输出取可用KB(最后一行第4列); 解析不到返回None。"""
    lines = [ln.split() for ln in str(text or "").strip().splitlines() if ln.strip()]
    for cols in reversed(lines):
        if len(cols) >= 4 and cols[3].isdigit():
            return int(cols[3])
    return None


def format_phone_log_fields(foreground_app=None, storage_free_kb=None,
                            storage_free_mb=None, storage_free_bytes=None):
    """两项字段格式化。失败/缺失写unknown; 存储统一storage_free_mb写清单位。"""
    fg = parse_foreground_pkg(foreground_app) or (
        str(foreground_app).strip().split()[0].split("/")[0]
        if foreground_app and re.fullmatch(r"[\w.]+(/[\w.$]+)?",
                                           str(foreground_app).strip())
        else None)
    mb = None
    if storage_free_mb is not None:
        mb = int(storage_free_mb)
    elif storage_free_kb is not None:
        mb = int(storage_free_kb) // 1024
    elif storage_free_bytes is not None:
        mb = int(storage_free_bytes) // (1024 * 1024)
    return (f"fg_app={fg or 'unknown'} "
            f"storage_free_mb={mb if mb is not None else 'unknown'}")


def append_phone_log_fields(old_line: str, foreground_app=None, **storage):
    """旧字段不丢: 原行原样保留, 末尾追加两项。"""
    return (f"{str(old_line).rstrip()} "
            f"{format_phone_log_fields(foreground_app, **storage)}")
