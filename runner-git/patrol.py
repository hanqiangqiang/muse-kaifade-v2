# -*- coding: utf-8 -*-
"""第6批离线纯逻辑: 6.1巡房清单 / 6.2自然小时非iPhone停新巡 / 6.3删分档与双台去重120秒。

只做决策与状态, 不操作手机、不读运行目录。runner主循环负责刷新列表、
进房、守房与落盘文件路径; 本模块只提供可序列化状态与纯判定。
"""
from __future__ import annotations
try:
    import unified as _unified
except Exception:
    _unified=None

import json
import re
from dataclasses import dataclass, field

# ---------------------------------------------------------------- 6.1 巡房清单
# 状态: 待看/已看/暂缓/漏点。暂缓必须带原因; 已看必须带来源(self/peer)。
PENDING, SEEN, DEFERRED, MISSED = "pending", "seen", "deferred", "missed"
ENTRY_PATH = ("我", "关注", "直播中")  # 6.1: 进房走我->关注->直播中, 不用顶部页签固定坐标

# 空扫原因(6.1): 没房可去/没看清/无人在播/守房中断/整遍完成
EMPTY_NO_ROOM = "no_room_to_go"
EMPTY_NOT_READ_CLEAR = "not_read_clear"
EMPTY_NOBODY_LIVE = "nobody_live"
EMPTY_GUARD_INTERRUPT = "guard_interrupt"
EMPTY_ROUND_COMPLETE = "round_complete"
EMPTY_TEMPORARILY_UNABLE = "temporarily_unable"  # 本次暂时无法继续, 非整遍完成
EMPTY_ROUND_DONE_MISSED_FINAL = "round_done_missed_final"  # 整遍收尾: 漏点重试用尽暂缓本遍(不冒充已看)
MISSED_MAX_ATTEMPTS = 3  # 首次点不到 + 重试2次; 第3次仍点不到暂缓本遍


def patrol_mode(enabled: bool) -> str:
    """6.1 清单开关: 关=回滚旧扫一屏挑第一间; 开=清单逐间巡。"""
    return "checklist" if enabled else "legacy_scan_one_screen"


@dataclass
class PatrolEntry:
    room: str
    state: str = PENDING
    reason: str = ""              # 暂缓/漏点原因
    cooldown_until: float = 0.0   # 冷却房放后面, 到期才巡(6.1)
    seen_source: str = ""         # self / peer(对方看清并共享才算本台已看)
    seen_result: str = ""
    peer_claim_at: float = 0.0    # 对方认领时间(与看清时间分开, 6.1/6.3)
    peer_seen_at: float = 0.0     # 对方看清时间
    peer_claim_expires_at: float = 0.0
    peer_deferred_at: float = 0.0
    prize: str = ""               # 本台/对方看清时读到的奖品(平板门计数供给)
    updated_at: float = 0.0
    next_retry_at: float = 0.0    # 漏点/暂缓下次处理时间
    draw: float = 0.0             # 看清轮次开奖epoch(平板门有效期)
    host: str = ""                # 经证明主播身份(平板门去重)
    prize_seen_at: float = 0.0
    attempts: int = 0

    def to_dict(self):
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, d):
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})


class PatrolChecklist:
    """6.1 一轮巡房清单状态机。

    begin_round: 轮开始下拉刷新关注-直播中一次建清单(refresh_done须为True,
    由runner实际刷新后传入); merge_screen: 轮中回列表只读屏并入新见房,
    不刷新、不重头。落盘: to_dict/to_json 跨强停/守房中断/重启续看。
    """

    def __init__(self, enabled: bool = True):
        self.enabled = enabled
        self.round_id = ""
        self.entries: list[PatrolEntry] = []
        self.refreshed_at_start = False
        self.guard_interrupted = False   # 守房中断: 守完接着巡不重头
        self.started_at = 0.0

    # -- 建清单 ---------------------------------------------------------
    def begin_round(self, rooms, round_id: str, now: float, refresh_done: bool):
        """rooms: [(房名, followed)] 或 [房名]。只抽已关注, 未关注不入清单。"""
        if not refresh_done:
            raise ValueError("6.1: 每轮开始须先下拉刷新关注-直播中一次再建清单")
        self.round_id, self.started_at = round_id, now
        self.refreshed_at_start = True
        self.guard_interrupted = False
        self.entries = []
        self._add(rooms, now)
        return self

    def merge_screen(self, rooms, now: float):
        """轮中回列表只读屏: 并入本轮未见过的直播中房, 已有状态不重置。"""
        return self._add(rooms, now)

    def _add(self, rooms, now):
        known = {e.room for e in self.entries}
        added = 0
        for item in rooms or []:
            name, followed = (item[0], item[1]) if isinstance(item, (tuple, list)) else (item, True)
            name = str(name or "").strip()
            if not name or not followed or name in known:
                continue
            self.entries.append(PatrolEntry(room=name, updated_at=now))
            known.add(name)
            added += 1
        return added

    def get(self, room):
        for e in self.entries:
            if e.room == room:
                return e
        return None

    def _entry(self, room):
        e = self.get(room)
        if e is None:
            raise KeyError(f"房不在本轮清单: {room}")
        return e

    # -- 状态迁移 ---------------------------------------------------------
    def mark_seen(self, room, now, result="", source="self", prize="",
                  read_clear=True, draw=0.0, host=""):
        """只有看清(本台读清或对方有效共享看清)才计已看; 没看清
        转漏点带原因+下次时间, 绝不冒充已看。"""
        e = self._entry(room)
        if not read_clear:
            return self.mark_missed(room, now,
                                    reason=result or "not_read_clear")
        e.state, e.seen_source, e.seen_result = SEEN, source, result
        e.reason, e.updated_at, e.next_retry_at = "", now, 0.0
        if prize:
            e.prize = prize
            e.prize_seen_at = now
        if draw:
            e.draw = float(draw)
        if host:
            e.host = host
        if source == "peer":
            e.peer_seen_at = now
        return e

    def mark_deferred(self, room, now, reason, cooldown_until=0.0):
        if not str(reason or "").strip():
            raise ValueError("6.1: 暂缓必须记原因")
        e = self._entry(room)
        e.state, e.reason, e.updated_at = DEFERRED, reason, now
        if cooldown_until:
            e.cooldown_until = cooldown_until
        e.next_retry_at = e.cooldown_until or (now + 120.0)
        return e

    def mark_missed(self, room, now, reason, retry_after_s=120.0):
        if not str(reason or "").strip():
            raise ValueError("6.1: 漏点必须记原因")
        e = self._entry(room)
        e.attempts = int(getattr(e, "attempts", 0) or 0) + 1
        e.state, e.reason, e.updated_at = MISSED, reason, now
        if e.attempts >= MISSED_MAX_ATTEMPTS:
            # 首次+重试2次仍点不到: 暂缓本遍, 不再排重试时间;
            # next_room不得把它复活, 整遍靠其余房走完后收尾换新清单。
            if "missed_final" not in e.reason:
                e.reason = reason + "|missed_final"
            e.next_retry_at = 0.0
            e.cooldown_until = 0.0
            return e
        e.next_retry_at = now + float(retry_after_s)
        e.cooldown_until = e.next_retry_at
        return e

    @staticmethod
    def is_missed_final(entry) -> bool:
        """漏点重试用尽(暂缓本遍)。旧状态文件只有reason后缀也认。"""
        return bool(entry is not None and entry.state == MISSED
                    and (int(getattr(entry, "attempts", 0) or 0)
                         >= MISSED_MAX_ATTEMPTS
                         or "missed_final" in (entry.reason or "")))

    def set_cooldown(self, room, until):
        self._entry(room).cooldown_until = until

    # -- 对方认领/看清/暂缓/失效分开(6.1) ----------------------------------
    def apply_peer(self, room, kind, now, result="", claim_ttl_s=120.0,
                   current_now=None, prize="", draw=0.0, host=""):
        """kind: claimed(认领未看清->只能暂缓) / seen_clear(看清共享->本台已看)
        / deferred(对方暂缓->本台暂缓, 不算已看) / expired(认领失效->回待看)。"""
        e = self._entry(room)
        if e.state == SEEN:
            return e  # 本台已看不被对方后续状态改写
        if e.state == MISSED and kind != "seen_clear":
            return e  # 本台漏点只被对方看清改写, 认领/暂缓不改
        if kind == "claimed":
            if current_now is not None and current_now - now >= claim_ttl_s:
                e.peer_claim_at = now
                e.peer_claim_expires_at = now + claim_ttl_s
                if e.state == DEFERRED and e.reason == "peer_claimed_unseen":
                    e.state, e.reason, e.updated_at = PENDING, "", current_now
                    e.cooldown_until = e.next_retry_at = 0.0
                return e
            e.peer_claim_at = now
            e.peer_claim_expires_at = now + claim_ttl_s
            e.cooldown_until = e.peer_claim_expires_at
            e.state, e.reason, e.updated_at = DEFERRED, "peer_claimed_unseen", now
        elif kind == "seen_clear":
            # 120秒有效期按看清时刻算: 300秒前看清已过期, 重回待看,
            # 不计已看(两入口统一)。
            if current_now is not None and current_now - now >= claim_ttl_s:
                e.peer_seen_at = now
                if e.state != SEEN:
                    e.state, e.reason, e.updated_at = PENDING, "", current_now
                    e.cooldown_until = e.next_retry_at = 0.0
                return e
            e.peer_seen_at = now
            return self.mark_seen(room, now, result=result, source="peer",
                                  prize=prize, draw=draw, host=host)
        elif kind == "deferred":
            e.peer_deferred_at = now
            e.cooldown_until = now + claim_ttl_s
            e.state, e.reason, e.updated_at = DEFERRED, "peer_deferred", now
        elif kind == "expired":
            e.peer_claim_expires_at = 0.0
            if e.state == DEFERRED and e.reason == "peer_claimed_unseen":
                e.state, e.reason, e.updated_at = PENDING, "", now
                e.cooldown_until = 0.0
        else:
            raise ValueError(f"未知对方状态: {kind}")
        return e

    def expire_peer_claims(self, now):
        """认领到期未看清=失效, 回待看(不算已看)。返回失效房名。"""
        out = []
        for e in self.entries:
            if (e.state == DEFERRED and e.reason == "peer_claimed_unseen"
                    and e.peer_claim_expires_at and now >= e.peer_claim_expires_at):
                self.apply_peer(e.room, "expired", now)
                out.append(e.room)
        return out

    # -- 守房中断续巡(6.1) -------------------------------------------------
    def interrupt_for_guard(self):
        self.guard_interrupted = True

    def resume_after_guard(self):
        self.guard_interrupted = False

    # -- 选下一间: 冷却房放后面 --------------------------------------------
    def next_room(self, now):
        """返回决策dict。冷却未到期房排在其余待看之后; 只剩冷却房时
        legit_wait=True 等最早到期(合法等待, 4.4口径由调用方接探活)。"""
        if not self.enabled:
            return {"action": "legacy_scan_one_screen", "room": None}
        if self.guard_interrupted:
            return {"action": "guard_first", "room": None,
                    "empty_reason": EMPTY_GUARD_INTERRUPT}
        self.expire_peer_claims(now)
        # 暂缓中冷却已到期的回待看队列(仍排在从未暂缓者之后由排序保证)
        ready, cooling = [], []
        for idx, e in enumerate(self.entries):
            if e.state == MISSED:
                if self.is_missed_final(e):
                    # 重试用尽暂缓本遍: 不进ready也不进cooling,
                    # 既不复活重试, 也不拖住整遍等它。
                    e.next_retry_at = 0.0
                    e.cooldown_until = 0.0
                    continue
                # 漏点到下次处理时间回待看重试; 未到记暂时无法继续
                if e.next_retry_at and now >= e.next_retry_at:
                    e.state, e.reason = PENDING, ""
                    e.cooldown_until = e.next_retry_at = 0.0
                    ready.append((idx, e))
                else:
                    if not e.next_retry_at:
                        e.next_retry_at = e.updated_at + 120.0
                    cooling.append((idx, e))
            elif e.state == PENDING or (e.state == DEFERRED and e.cooldown_until
                                      and now >= e.cooldown_until
                                      and e.reason != "peer_claimed_unseen"):
                (ready if e.cooldown_until <= now else cooling).append((idx, e))
            elif e.state == DEFERRED and e.cooldown_until > now:
                cooling.append((idx, e))
            elif e.state == DEFERRED:
                # 暂缓未带冷却到期: 2分钟后重试, 不立刻重选打转
                e.cooldown_until = max(now, e.updated_at) + 120.0
                e.next_retry_at = e.cooldown_until
                cooling.append((idx, e))
        if ready:
            # 2026-12-30用户批准: 非冷却优先, 其次最久没看(updated_at最早)先看保覆盖
            ready.sort(key=lambda t: (t[1].cooldown_until > now, t[1].updated_at or 0, t[0]))
            return {"action": "visit", "room": ready[0][1].room}
        if cooling:
            wait_until = min((e.next_retry_at or e.cooldown_until)
                             for _, e in cooling)
            unable = any(e.state == MISSED for _, e in cooling)
            return {"action": "temporarily_unable" if unable
                    else "wait_cooldown", "room": None,
                    "wait_until": wait_until, "legit_wait": True,
                    "empty_reason": EMPTY_TEMPORARILY_UNABLE if unable
                    else EMPTY_NO_ROOM,
                    "counts": self.counts()}
        if self.counts()["complete"]:
            return {"action": "round_done", "room": None,
                    "empty_reason": EMPTY_ROUND_COMPLETE,
                    "counts": self.counts()}
        if self.counts()["round_done"]:
            # 待看0且无可重试漏点(只剩已看/暂缓/漏点用尽):
            # 整遍收尾换新清单; complete仍False, 漏点不冒充已看。
            return {"action": "round_done", "room": None,
                    "empty_reason": EMPTY_ROUND_DONE_MISSED_FINAL,
                    "counts": self.counts()}
        return {"action": "temporarily_unable", "room": None,
                "wait_until": now + 120.0, "legit_wait": True,
                "empty_reason": self.empty_scan_reason(now),
                "counts": self.counts()}

    def empty_scan_reason(self, now, read_clear=True):
        """6.1 空扫记原因。read_clear=False 表示本屏没看清。"""
        if self.guard_interrupted:
            return EMPTY_GUARD_INTERRUPT
        if not self.entries:
            return EMPTY_NOBODY_LIVE
        if not read_clear:
            return EMPTY_NOT_READ_CLEAR
        if all(e.state == SEEN for e in self.entries):
            return EMPTY_ROUND_COMPLETE
        if self.counts()["round_done"]:
            return EMPTY_ROUND_DONE_MISSED_FINAL
        if any(e.state == MISSED for e in self.entries):
            return EMPTY_TEMPORARILY_UNABLE
        if any(e.state == DEFERRED and e.reason == "not_read_clear"
               for e in self.entries):
            return EMPTY_NOT_READ_CLEAR
        return EMPTY_NO_ROOM

    def counts(self):
        """6.1 证明四数对账: 应看=已看+暂缓+漏点+待看。"""
        c = {"should": len(self.entries), "seen": 0, "deferred": 0,
             "missed": 0, "pending": 0}
        for e in self.entries:
            c[e.state] = c.get(e.state, 0) + 1
        c["reconciled"] = c["should"] == (
            c["seen"] + c["deferred"] + c["missed"] + c["pending"])
        # 整遍完成=全部看清; 漏点/暂缓/待看任一存在只是暂时无法
        # 继续, complete必须False(应看1已看0漏点1不得报完成)。
        c["all_seen"] = c["should"] > 0 and c["seen"] == c["should"]
        c["complete"] = c["all_seen"]
        _retryable = [e for e in self.entries if e.state == MISSED
                      and not self.is_missed_final(e)]
        c["missed_final"] = c["missed"] - len(_retryable)
        c["round_done"] = (c["should"] == 0) or (c["pending"] == 0 and not _retryable)
        # 整遍已收尾(哪怕有漏点用尽)就不是暂时无法继续
        c["temporarily_unable"] = not c["round_done"]
        c["missed_reasons"] = {e.room: {"reason": e.reason,
                                        "next_retry_at": e.next_retry_at}
                               for e in self.entries if e.state == MISSED}
        return c

    # -- 落盘序列化(跨强停/重启续看) ----------------------------------------
    def to_dict(self):
        return {"enabled": self.enabled, "round_id": self.round_id,
                "started_at": self.started_at,
                "refreshed_at_start": self.refreshed_at_start,
                "guard_interrupted": self.guard_interrupted,
                "entries": [e.to_dict() for e in self.entries]}

    @classmethod
    def from_dict(cls, d):
        obj = cls(enabled=bool(d.get("enabled", True)))
        obj.round_id = d.get("round_id", "")
        obj.started_at = d.get("started_at", 0.0)
        obj.refreshed_at_start = bool(d.get("refreshed_at_start"))
        obj.guard_interrupted = bool(d.get("guard_interrupted"))
        obj.entries = [PatrolEntry.from_dict(x) for x in d.get("entries", [])]
        return obj

    def to_json(self):
        return json.dumps(self.to_dict(), ensure_ascii=False)

    @classmethod
    def from_json(cls, s):
        return cls.from_dict(json.loads(s))


def no_entry_output_alarm(now, last_output_at, guarding=False,
                          legit_wait=False, threshold_s=600.0):
    """探活按产出报警: 合法等待只免强停, 不免报警。

    last_output_at=最近一次真进房读清/参加的墙钟时间。守房中不报
    (守房本身是产出); 其余情况哪怕标了合法等待, 满threshold秒
    零进房产出就报警, 防巡房停摆被合法等待掩盖。只报警不强停,
    强停仍走无响应弹窗判定。"""
    if guarding or not last_output_at:
        return {"alarm": False, "reason": "guarding_or_no_anchor",
                "no_output_s": 0.0}
    gap = float(now) - float(last_output_at)
    return {"alarm": gap >= float(threshold_s),
            "reason": "no_entry_output" if gap >= float(threshold_s)
                      else "within_threshold",
            "no_output_s": gap, "legit_wait": bool(legit_wait)}


# ------------------------------------------------- 6.2 自然小时非iPhone停新巡
# 全停口径(CALIBERS 4.1定版, 推翻旧"仅非可抽类别触发"默认): 当前自然
# 小时内明确读清奖品类别不是iPhone, 无论该类别可不可抽(MacBook/其他
# 手机/平板都触发), 这间本小时停新的主动巡查, 下个整点再看。只停新巡:
# 已排队具体轮次保留返房, 已参加/可能参加守完, 用户点名与已确定同间
# 下一轮豁免, 没读清/折扣页不触发, 其他冷却不得延过整点, 整点解除后
# 仍遵守时段规则。可抽轮次靠队列保留参加, 不因停巡跳过。
TRIO_ROOMS = ("陈泽", "陈伯", "旭旭宝宝")
# 明确不抽的产品词表(与runner EXPLICIT_NON_TARGET_PRODUCTS同口径):
# 只有明确读到具体产品才算other_product, 判不出返回None不触发。
EXPLICIT_NON_TARGET_PRODUCTS = (
    "电动自行车", "电瓶车", "电动车", "自行车", "摩托车", "Osmo", "大疆",
    "拍立得", "一次成像", "洗衣凝珠", "洗衣液", "凝珠", "手机壳", "保护壳",
    "保护套", "儿童手表", "扫地机器人", "大疆相机", "相机", "耳机",
    "FreeBuds", "面霜", "香水", "手环", "充电器", "数据线", "钢化膜", "表带",
    "支架", "空调", "冰箱", "洗衣机", "电视机", "音箱", "音响", "键盘",
    "鼠标", "洗护组合", "洗护")
_ACCESSORY_RE = re.compile(
    r"(?:iPhone|iPad|MacBook|华为|小米|苹果|红米|Redmi|OPPO|vivo|三星|"
    r"Samsung|荣耀|一加|OnePlus|真我|realme)[^，。；]{0,24}?"
    r"(?:手机壳|保护壳|保护套|耳机|手环|充电器|数据线|钢化膜|支架|表带)",
    re.I)
CATEGORY_LABELS = {"iphone": "iPhone", "macbook": "MacBook",
                   "tablet": "平板", "other_phone": "其他手机",
                   "other_product": "其他产品"}


def prize_category(text, room=None):
    """奖品类别(CALIBERS 4.3定版)。只看福袋奖品段文本, 先剥配件段再判;
    读不清/不确定/折扣满减页返回None(不触发停巡)。三人房会员红包按
    iPhone入口不触发; 裸"苹果"无型号判不出不触发, 苹果18/Duo/Air/手机
    才算iPhone。明确具体产品才算other_product, 未知不冒充。"""
    t = str(text or "").strip()
    if not t or t in ("未知", "没读清", "未识别", "奖品没读清"):
        return None
    if re.search(r"满\s*\d+\s*钻\s*减\s*\d+\s*钻", t):
        return None  # 折扣/满减页不是奖品读数
    # 明确不抽产品优先: 三人房读到洗衣液等具体产品照样触发,
    # 会员红包标记不整房放行。
    for prod in EXPLICIT_NON_TARGET_PRODUCTS:
        if prod.lower() in t.lower():
            if prod in ("电动自行车", "电瓶车", "电动车", "摩托车", "FreeBuds", "面霜", "香水", "洗护组合", "洗护") and re.search(
                    r"iPhone|苹果\s*(?:1[678]|Duo|Air|手机)", t, re.I):
                continue  # 混奖保留目标名称, 不误停iPhone轮
            return "other_product"
    if _ACCESSORY_RE.search(t):
        return "other_product"
    if room and any(x in str(room) for x in TRIO_ROOMS) \
            and "会员红包" in t:
        return "iphone"  # 三人会员红包是iPhone单独入口
    clean = _ACCESSORY_RE.sub("", t)
    if re.search(r"iPhone|苹果\s*(?:1[678]|Duo|Air|手机)", clean, re.I):
        return "iphone"
    if re.search(r"MacBook", clean, re.I):
        return "macbook"
    if re.search(r"iPad|平板|\d+(?:\.\d+)?\s*英寸[^，。]{0,16}?平"
                 r"|\d+\s*代[^，。]{0,8}?(?:8|9|10|11|12|13|14)(?:\.\d+)?\s*英寸"
                 r"|(?:8|9|10|11|12|13|14)(?:\.\d+)?\s*英寸"
                 r"[^，。]{0,16}?(?:代|GB|WiFi|蜂窝|256|128)",
                 clean, re.I):
        # 蒙安夫妇2026-12-31: "全新11代11英寸"无平板字样被判不确定漏1轮;
        # 8-14英寸+代际/容量是平板, 电视大尺寸不在此列。
        return "tablet"
    if re.search(r"红米|Redmi|(?:小米|华为|荣耀|OPPO|vivo|三星|Samsung|"
                 r"一加|OnePlus|真我|realme)\s*[A-Za-z0-9]|手机(?!壳)",
                 clean, re.I):
        return "other_phone"
    return None


def next_hour_boundary(epoch: float) -> float:
    return (int(epoch) // 3600 + 1) * 3600.0


class NonIPhoneHourGate:
    """6.2全停: 明确读清非iPhone类别即停本小时新巡, 不看当下可抽性
    (红米被让位门禁拦/平板供给>=5跳过/MacBook撞轮让位都照触发)。
    无论是否触发, 本类永不删队列; 已排队返房/已参加守完/点名/同间
    下一轮不受影响。同一小时重复读到只刷新记录, until恒为下个整点。"""

    def __init__(self):
        self.stops = {}  # room -> {until, prize, at, category}
        self.missed_iphone_count = 0

    def record_prize(self, room, prize_text, now, read_clear=True,
                     drawable=None):
        """返回是否触发停新巡。没读清(read_clear=False或类别None)不
        触发; iPhone/三人会员红包不触发; 其余明确类别全触发。
        drawable为旧调用兼容参数, 全停口径下不再决定触发。"""
        cat = prize_category(prize_text, room=room)
        # 2026-12-31: tablet/MacBook are target prizes (tablet gated
        # only by <5 iPhone rooms at join decision); never hour-stop
        # patrol for them, else next round in same room is missed.
        if not read_clear or cat is None or cat in ("iphone", "tablet", "macbook"):
            return False
        self.stops[room] = {"until": next_hour_boundary(now),
                            "prize": prize_text, "at": now,
                            "category": cat}
        # 旧记录只留最近2小时, 供整点后错过iPhone计数后清理
        self.stops = {r: v for r, v in self.stops.items()
                      if v.get("until", 0) > now - 3600}
        return True

    def record_stop(self, room, category, prize_text, now, until=None):
        """对方台共享停巡记录导入(类别+until), 同样只停新巡。"""
        if category in ("tablet", "macbook", "\u5e73\u677f"):
            return False  # target prize: ignore shared hour-stop
        until = until or next_hour_boundary(now)
        if until <= now:
            return False
        cur = self.stops.get(room)
        if cur and cur.get("until", 0) >= until:
            return False
        self.stops[room] = {"until": until, "prize": prize_text,
                            "at": now, "category": category}
        return True

    def stop_until(self, room, now):
        s = self.stops.get(room)
        return s["until"] if s and now < s["until"] else 0.0

    def stop_record(self, room, now):
        s = self.stops.get(room)
        return dict(s) if s and now < s["until"] else None

    def can_new_patrol(self, room, now, period_allows_patrol=True,
                       user_named=False, same_room_next_round=False):
        """新巡查判定。用户点名/已确定同间下一轮不受停巡影响;
        整点解除后仍须遵守时段规则(period_allows_patrol)。"""
        if user_named or same_room_next_round:
            return {"allowed": bool(period_allows_patrol),
                    "reason": "exempt" if period_allows_patrol else "period"}
        until = self.stop_until(room, now)
        if until:
            rec = self.stops.get(room) or {}
            return {"allowed": False, "reason": "non_iphone_this_hour",
                    "until": until, "category": rec.get("category"),
                    "prize": rec.get("prize")}
        if not period_allows_patrol:
            return {"allowed": False, "reason": "period"}
        return {"allowed": True, "reason": "ok"}

    def queue_action(self, entry, now):
        """已排队/已参加永不因停巡取消: 排队照常返房, 已参加守完。"""
        if entry.get("joined") or entry.get("possibly_joined") or entry.get("_recover_guard"):
            return "guard_to_finish"
        return "return_as_planned"

    def apply_to_queue(self, queue, room, now):
        """6.2 铁律: 停巡不删已排队。原样返回(不改入参)。"""
        return list(queue)

    def cap_cooldown_until(self, room, cooldown_until, now):
        """其他冷却不得延过整点使停巡规则落不了地(6.2/5.6)。
        max(now+wait, skip_until)式写法会跨整点, 一律封顶停巡until。"""
        until = self.stop_until(room, now)
        return min(cooldown_until, until) if until else cooldown_until

    def record_discovery(self, room, prize_text, now, read_clear=True,
                         source="patrol"):
        """所有奖品发现入口共用停巡记录: 主动巡查/返房/同间下一轮/
        队列发现/对方共享都走这里。奖品不清不触发; 已排/已守/点名/
        已知下一轮的执行不受停巡影响(queue_action/can_new_patrol
        豁免), 但停巡记录照记。返回(triggered, stop_record)。"""
        triggered = self.record_prize(room, prize_text, now,
                                      read_clear=read_clear)
        rec = self.stop_record(room, now)
        if rec is not None:
            rec = dict(rec, source=source)
            self.stops[room] = {k: rec[k] for k in
                                ("until", "prize", "at", "category")}
            self.stops[room]["source"] = source
        return triggered, rec

    def note_iphone_after_stop(self, room, now, too_late=False):
        """CALIBERS 4.5代价计数: 停巡整点解除后首巡发现iPhone且已
        太紧/开奖已过, 记non_iphone_stop_missed_iphone一次。"""
        s = self.stops.get(room)
        if not s or not too_late:
            return False
        if s["until"] <= now < s["until"] + 3600 \
                and not s.get("missed_counted"):
            s["missed_counted"] = True
            self.missed_iphone_count += 1
            return True
        return False

    def to_dict(self):
        return {"stops": self.stops,
                "missed_iphone_count": self.missed_iphone_count}

    @classmethod
    def from_dict(cls, d):
        obj = cls()
        obj.stops = {r: v for r, v in dict((d or {}).get("stops", {})).items()
                     if (v or {}).get("category") not in ("tablet", "macbook", "\u5e73\u677f")}
        obj.missed_iphone_count = int(
            (d or {}).get("missed_iphone_count") or 0)
        return obj


# ------------------------------------------------- 6.3 删分档残留 + 去重120秒
LEGACY_RESIDUE_PATTERNS = [
    "a_rooms", "QIER_HOURLY_ROOMS", "trio_scan_due", "scan_for_trio",
    "within=300", "_within = 300", "seeded", "qier-78entries",
]
DEDUP_WITHIN_S = 120  # 6.3: 两处within 300->120


def find_residue(source_text: str):
    """6.3 证明grep: 返回仍残留的分档/旧去重标记。"""
    return [p for p in LEGACY_RESIDUE_PATTERNS if p in source_text]


def clean_legacy_state(config: dict, room_state: dict):
    """删分档迁移: 配置与已存状态一起清。返回(新config, 新room_state, 已删清单)。
    不改入参。只删分档派生字段, 保留其他事实(正常冷却/奖品/计数):
    - 配置: a_rooms及分档/翻屏/种子键删除;
    - 带qier种子整行不丢: 清seeded标签与种子派生next_scan_at
      (3600隔离), 其余事实保留;
    - 其他行清分档标签(a_tier/visited_cd/trio_last_scan/seeded/
      tier/priority/scan_interval); next_scan_at仅在分档派生时清
      (带上述标签或420/600 visited派生标记), 正常冷却保留。"""
    cfg = dict(config or {})
    removed = []
    for k in ("a_rooms", "qier_hourly_rooms", "QIER_HOURLY_ROOMS",
              "trio_scan", "evening_trio_scan", "visited_cooldown_s",
              "a_tier_rooms"):
        if k in cfg:
            del cfg[k]
            removed.append(f"config.{k}")
    rooms = {}
    for rk, st in (room_state or {}).items():
        st = dict(st or {})
        seeded = str(st.get("seeded", ""))
        tier_derived = bool(seeded) or any(
            f in st for f in ("visited_cd", "trio_last_scan"))
        for f in ("a_tier", "visited_cd", "trio_last_scan", "seeded",
                  "tier", "priority", "scan_interval"):
            if f in st:
                del st[f]
                removed.append(f"room_state[{rk}].{f}")
        if seeded.startswith("qier"):
            # 整行保留, 只清种子派生隔离时刻; 种子连败计数不是事实
            if st.pop("next_scan_at", None) is not None:
                removed.append(f"room_state[{rk}].next_scan_at(seed)")
            if st.get("zero_output"):
                st.pop("zero_output", None)
                removed.append(f"room_state[{rk}].zero_output(seed)")
        elif tier_derived and st.get("next_scan_at"):
            # 分档派生next_scan清掉, 下轮清单重新判定; 无标签的
            # 正常冷却next_scan_at是事实, 保留。
            if st.pop("visited_cd_derived", None) or True:
                removed.append(f"room_state[{rk}].next_scan_at(tier)")
                st["next_scan_at"] = 0
        rooms[rk] = st
    return cfg, rooms, removed


def visited_cooldown_s(room) -> int:
    """6.3: 删420/600区别。轮内防重复由清单状态承担, visited统一0。"""
    return 0


def no_icon_cooldown_s(consecutive: int) -> int:
    """6.3: 删琦儿3600限次, 各房同等待: 首次8分钟, 连续>=2次15分钟。"""
    return _unified.no_icon_cooldown_s(consecutive) if _unified else (900 if consecutive>=3 else 600 if consecutive==2 else 300)


def icon_wait_s() -> int:
    return 30  # 6.3: 等图标统一30秒


def icon_wait_extension_s() -> int:
    return 0   # 6.3: 延长0


def return_lead_s(device: str) -> int:
    """6.3: 返房提前量不变: 华为180秒、小米120秒。"""
    return 180 if device == "huawei" else 120


@dataclass
class PeerCheck:
    room: str
    device: str
    claim_at: float = 0.0        # 认领时间
    seen_clear_at: float = 0.0   # 看清时间(与认领分开, 6.3)
    deferred_at: float = 0.0
    expired: bool = False
    result: str = ""

    def to_dict(self):
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, d):
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})


class PeerDedup:
    """6.3 双台去重120秒: 对方认领未失效且<120秒挡; 对方看清后<120秒挡;
    对方暂缓不挡(没看清不算查过); 认领/看清时间分别记、分别算龄。"""

    def __init__(self, within_s: int = DEDUP_WITHIN_S):
        self.within_s = within_s
        self.checks: dict[str, PeerCheck] = {}

    def claim(self, room, device, now):
        c = self.checks.setdefault(room, PeerCheck(room=room, device=device))
        c.device, c.claim_at, c.expired = device, now, False
        return c

    def mark_seen_clear(self, room, device, now, result=""):
        c = self.checks.setdefault(room, PeerCheck(room=room, device=device))
        c.device, c.seen_clear_at, c.result = device, now, result
        return c

    def mark_deferred(self, room, device, now):
        c = self.checks.setdefault(room, PeerCheck(room=room, device=device))
        c.device, c.deferred_at = device, now
        return c

    def expire_claim(self, room):
        c = self.checks.get(room)
        if c:
            c.expired = True
        return c

    def decision(self, room, my_device, now):
        c = self.checks.get(room)
        base = {"blocked": False, "reason": "no_peer_check",
                "claim_age_s": None, "seen_age_s": None,
                "within_s": self.within_s}
        if c is None or c.device == my_device:
            return base
        if c.claim_at:
            base["claim_age_s"] = now - c.claim_at
        if c.seen_clear_at:
            base["seen_age_s"] = now - c.seen_clear_at
        if c.seen_clear_at and now - c.seen_clear_at < self.within_s:
            return {**base, "blocked": True, "reason": "peer_seen_clear"}
        if c.claim_at and not c.expired and now - c.claim_at < self.within_s:
            return {**base, "blocked": True, "reason": "peer_claimed"}
        if c.deferred_at and not c.seen_clear_at:
            base["reason"] = "peer_deferred_not_seen"
        elif c.expired:
            base["reason"] = "peer_claim_expired"
        else:
            base["reason"] = "outside_120s"
        return base

    def peer_blocks(self, room, my_device, now) -> bool:
        return self.decision(room, my_device, now)["blocked"]

    def to_dict(self):
        return {"within_s": self.within_s,
                "checks": {k: v.to_dict() for k, v in self.checks.items()}}

    @classmethod
    def from_dict(cls, d):
        obj = cls(within_s=d.get("within_s", DEDUP_WITHIN_S))
        obj.checks = {k: PeerCheck.from_dict(v)
                      for k, v in d.get("checks", {}).items()}
        return obj
