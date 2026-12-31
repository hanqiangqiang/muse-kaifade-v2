# -*- coding: utf-8 -*-
"""第5批离线决策模块: 红米让位/平板/提醒/同间下一轮/撞轮/无图标/奖品整点
(规格 5.1-5.6)。纯函数/小类, 无 I/O, 可被 runner 导入。
依赖第4批身份/进房决策 (实际主播已关注、进房结果) 由调用方先行判定后传入;
本模块不重复判身份。时间一律 epoch 秒由调用方传入。
奖品分档只看奖品文字, 不按主播名提级 (5.1 删主播名提最高优先级)。
"""
import re
from datetime import datetime, timedelta, timezone

# ---------------------------------------------------------------- 奖品分档
_ACCESSORY_RE = re.compile(
    r"(?:iPhone|iPad|MacBook|华为|小米|苹果|红米|Redmi|OPPO|vivo|三星|Samsung|"
    r"荣耀|一加|OnePlus|真我|realme)[^，。；]{0,24}?"
    r"(?:手机壳|保护壳|保护套|耳机|手环|充电器|数据线|钢化膜|支架|表带)", re.I)


def _clean(prize):
    return _ACCESSORY_RE.sub("", str(prize or "").replace(" ", ""))


def prize_tier(prize):
    """5.1/5.4 分档只看奖品: iPhone=0, MacBook=1, 其他手机=2, 平板=3,
    未知/其他=None。不按主播名提级 (陈伯 iPad 不是 iPhone 级)。"""
    p = _clean(prize)
    if not p:
        return None
    if re.search(r"iPhone|苹果(?:1[678]|Duo|Air)", p, re.I):
        return 0
    if re.search(r"MacBook", p, re.I):
        return 1
    if re.search(r"iPad|平板|\d+\s*代[^，。]{0,8}?(?:8|9|10|11|12|13|14)(?:\.\d+)?\s*英寸|(?:8|9|10|11|12|13|14)(?:\.\d+)?\s*英寸"
                 r"[^，。]{0,16}?(?:代|GB|WiFi|蜂窝|256|128|平)", p, re.I):
        return 3
    if re.search(r"红米|Redmi|(?:小米|华为|荣耀|OPPO|vivo|三星|Samsung|一加|"
                 r"OnePlus|真我|realme)[A-Za-z0-9]|手机(?!壳)", p, re.I):
        return 2
    return None


def is_top_prize(prize):
    """iPhone/MacBook 轮 (5.1 挡红米的顶级轮)。"""
    return prize_tier(prize) in (0, 1)


def is_low_value_phone(prize):
    """低价值手机: 非 iPhone/MacBook 的手机; 平板不在此列。"""
    return prize_tier(prize) == 2


def is_tablet_prize(prize):
    return prize_tier(prize) == 3


# ---------------------------------------------------------------- 5.1 红米
REDMI_SELF_LIMIT_S = 120        # 红米自身剩 120 秒内才参加
TOP_BLOCK_WINDOW_S = 300        # iPhone/MacBook 5 分钟内开奖挡红米


def redmi_yield_decision(prize, secs, known_rounds, now, user_named=False,
                         already_guarding=False, exclude_id=None):
    """5.1 红米让位。known_rounds: [{id?,room,prize,draw,eligible,peer_claimed}]
    eligible: True=本账号能参加, False=明确未关注不能参加, None=资格未知。
    规则: 本账号能参加的 iPhone/MacBook 轮 300 秒内开奖就不抽红米,
    哪怕另一台已认领 (peer_claimed 不解除阻挡); 明确无资格才不挡;
    资格未知不当未关注 (仍挡)。红米自身剩 >120 秒不参加。
    用户点名、已守房、平板不受影响。
    返回 dict: allow/reason/blocking_round。"""
    if is_tablet_prize(prize):
        return {"allow": True, "reason": "tablet_not_affected",
                "blocking_round": None}
    if not is_low_value_phone(prize):
        return {"allow": True, "reason": "not_low_value_phone",
                "blocking_round": None}
    if user_named:
        return {"allow": True, "reason": "user_named_not_blocked",
                "blocking_round": None}
    if already_guarding:
        return {"allow": True, "reason": "already_guarding_not_affected",
                "blocking_round": None}
    if secs is None or secs > REDMI_SELF_LIMIT_S:
        return {"allow": False, "reason": "redmi_self_over_120s",
                "blocking_round": None}
    blockers = []
    for q in known_rounds or []:
        if exclude_id is not None and q.get("id") == exclude_id:
            continue
        if not is_top_prize(q.get("prize")):
            continue
        remaining = q.get("draw", 0) - now
        if remaining <= 0 or remaining > TOP_BLOCK_WINDOW_S:
            continue
        if q.get("eligible") is False:
            continue            # 本账号明确不能参加才不挡
        # eligible True 或 None(未知) 都挡; peer_claimed 不解除
        blockers.append(q)
    if blockers:
        nearest = min(blockers, key=lambda q: q["draw"])
        return {"allow": False, "reason": "yield_to_top_within_300s",
                "blocking_round": nearest}
    return {"allow": True, "reason": "redmi_within_120s_no_top_within_300s",
            "blocking_round": None}


def unified_known_rounds(queue=None, claims=None, guard=None, now=0,
                         eligible_fn=None, room_key_fn=None):
    """5.1统一有效轮次供给: 本机/对方队列 + 认领 + 守房轮合并去重。

    只保留尚未开奖(draw>now)的有效轮; 对方只剩认领/守房、队列已空
    时也必须出现。eligible按本账号资格供给(eligible_fn优先于条目
    自带值, 返回None表示未知仍保留); peer_claimed只标注不剔除。
    同房同开奖(90秒内同批次)合并为一条, 来源取并集。"""
    rk = room_key_fn or (lambda r: str(r or "").strip())
    out = []
    def add(item, source, claimed=False):
        if not isinstance(item, dict):
            return
        draw = item.get("draw", item.get("draw_epoch"))
        try:
            draw = float(draw)
        except (TypeError, ValueError):
            return
        if draw <= now or not item.get("room"):
            return
        for old in out:
            if rk(old.get("room")) == rk(item.get("room")) and \
                    abs(old["draw"] - draw) < 90:
                old.setdefault("sources", []).append(source)
                if claimed:
                    old["peer_claimed"] = True
                if not old.get("prize") and item.get("prize"):
                    old["prize"] = item.get("prize")
                return
        entry = dict(item)
        entry["draw"] = draw
        entry["sources"] = [source]
        entry["peer_claimed"] = bool(claimed or item.get("peer_claimed"))
        entry.setdefault("id", "%s|%s" % (entry.get("room"), int(draw)))
        out.append(entry)
    for q in queue or []:
        add(q, q.get("source") or "queue",
            claimed=bool(q.get("peer_claimed")))
    for c in claims or []:
        add(c, "claim", claimed=True)
    if guard:
        add(guard, "guard", claimed=True)
    for entry in out:
        if eligible_fn is not None:
            try:
                entry["eligible"] = eligible_fn(entry.get("room"))
            except Exception:
                entry["eligible"] = None
        elif "eligible" not in entry:
            entry["eligible"] = entry.get("followed_known")
    return sorted(out, key=lambda q: q["draw"])


def both_feasible(first, second, operation_s=120, guard_tail_s=10):
    """先判两轮是否都赶得上: 守完第一轮(draw+10收尾)后, 第二轮
    剩余须够一次进房参加操作(operation_s)。MacBook剩30/iPhone剩
    180: 间隔150, 收尾后还剩140>=120, 两轮都赶得上先守MacBook;
    间隔100则收尾后只剩90<120, 只能选一才按奖品排序。"""
    if not first or not second:
        return True
    gap = float(second.get("draw", 0)) - float(first.get("draw", 0))
    return gap - guard_tail_s >= operation_s


# ---------------------------------------------------------------- 5.2 平板/观看
TABLET_IPHONE_ROOM_LIMIT = 5    # 当前有 iPhone 福袋直播间 <5 间才抽平板


def _proven_host(q):
    host = q.get("host") or q.get("proven_host") or q.get("actual_host")
    if not host and q.get("identity_proven") is True:
        host = q.get("room")
    if not host and q.get("room") and q.get("draw") and q.get("prize"):
        host = q.get("room")  # 队列轮房名+开奖+奖品为已发现事实
    if not host:
        return None
    # 日期标题与主播名同一间去重(潮爸老刘12月28日=潮爸老刘)
    host = re.sub(r"\d{1,2}月\d{1,2}日?.*$", "", str(host)).strip()
    host = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", host)
    return host or None


def count_iphone_rooms(rounds, now=None):
    """5.2 双台去重数当前iPhone房: 以经证明的主播身份+有效期计。

    now给出时只数draw>now的当前轮, 且必须有经证明身份(host/
    identity_proven); 清单行无开奖时间、标题房名、过期轮都不算。
    同一主播双台/标题变体只数一间。不要求已确认。now=None为旧
    离线调用兼容(只按房名去重)。"""
    rooms = set()
    for q in rounds or []:
        if prize_tier(q.get("prize")) != 0:
            continue
        if now is None:
            if q.get("room"):
                rooms.add(str(q["room"]).strip())
            continue
        host = _proven_host(q)
        if not host:
            continue
        draw = q.get("draw")
        try:
            valid = draw is not None and float(draw) > now
        except (TypeError, ValueError):
            valid = False
        if not valid and q.get("prize_seen_at") and now - q["prize_seen_at"] < 180:
            valid = True
        if not valid:
            continue
        rooms.add(host)
    return len(rooms)


def tablet_decision(prize, iphone_room_count):
    """5.2 平板只在 iPhone 福袋房 <5 间时进后续判断; >=5 跳过记原因。"""
    if not is_tablet_prize(prize):
        return {"allow": True, "reason": "not_tablet"}
    if iphone_room_count < TABLET_IPHONE_ROOM_LIMIT:
        return {"allow": True, "reason": "iphone_rooms_under_5",
                "iphone_room_count": iphone_room_count}
    return {"allow": False, "reason": "iphone_rooms_5_or_more_skip_tablet",
            "iphone_room_count": iphone_room_count}


def parse_watch_minutes(txt):
    """5.2 解析「观看直播N分钟」; 无此要求返回 None。"""
    m = re.search(r"观看直播\s*(\d+)\s*分钟", txt or "")
    return int(m.group(1)) if m else None


def parse_watch_task(txt, line_texts=None):
    """5.2观看任务自身进度: 只认观看任务那一段的已达成/进度。

    输入"观看直播3分钟 发表评论 已达成": 已达成属评论任务, 观看
    进度仍未知(watched_s=None), 不得填满。观看段自身写已达成,
    或"观看直播3分钟 2/3分钟""已观看2分钟"才算进度。"""
    segments = [str(x) for x in (line_texts or []) if str(x).strip()]
    if not any("观看直播" in x for x in segments):
        segments = []
    if not segments:
        segments = [seg for seg in re.split(r"[\n；;]", str(txt or ""))
                    if seg.strip()]
    for seg in segments:
        m = re.search(r"观看直播\s*(\d+)\s*分钟", seg)
        if not m:
            continue
        required = int(m.group(1))
        # 本段内观看任务之后、下一个任务词之前才是观看自身状态
        tail = seg[m.end():]
        tail = re.split(r"发表评论|加入粉丝团|点亮|关注主播|参与抽奖",
                        tail, 1)[0]
        watched = None
        pm = re.search(r"(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*分钟",
                       tail)
        if pm:
            watched = float(pm.group(1)) * 60
        else:
            pm = re.search(r"已观看\s*(\d+(?:\.\d+)?)\s*分钟", tail)
            if pm:
                watched = float(pm.group(1)) * 60
            elif "已达成" in tail:
                watched = required * 60.0
        return {"required_min": required, "watched_s": watched,
                "segment": seg}
    return {"required_min": None, "watched_s": None, "segment": None}


def watch_duration_decision(required_min, watched_s, remaining_s,
                            operation_s=0):
    """5.2 观看时长比较: 所需分钟、已看进度、操作耗时与本轮剩余比较,
    够才参加, 不够跳过记原因。未知不假设够。"""
    if required_min is None:
        return {"allow": True, "reason": "no_watch_requirement"}
    if watched_s is None or remaining_s is None:
        return {"allow": False, "reason": "watch_progress_or_remaining_unknown"}
    need_s = max(0.0, required_min * 60 - watched_s) + (operation_s or 0)
    if need_s <= remaining_s:
        return {"allow": True, "reason": "watch_time_enough", "need_s": need_s}
    return {"allow": False, "reason": "watch_time_not_enough_skip",
            "need_s": need_s, "remaining_s": remaining_s}


def watch_return_lead_s(required_min, configured_lead, operation_s=90):
    """观看任务返房提前量(2026-12-30用户定, 张白鸽看播3分钟):
    有观看任务的轮次不是进去就能参加, 必须提前进房累计观看,
    达成后才能点参加。提前量=观看所需秒数+进房/等图标/开面板/
    点参加操作余量90秒, 与设备原提前量取大。例: 看3分钟 ->
    开奖前270秒返房, 不是华为180/小米120秒才返房(那时已看不够)。"""
    try:
        lead = max(0.0, float(configured_lead))
    except (TypeError, ValueError):
        lead = 120.0
    if not required_min:
        return lead
    return max(lead, float(required_min) * 60 + operation_s)


def watch_join_decision(required_min, watched_s, remaining_s,
                        operation_s=30):
    """观看任务参加前判定: achieved=已达成可点参加; wait=未达成
    但剩余时间够留房累计; skip=剩余不够看满+操作, 不点参加。
    watched_s未知按0算(留房看满全程), 不假设已看过。"""
    if not required_min:
        return {"action": "achieved", "need_watch_s": 0.0}
    need = max(0.0, float(required_min) * 60 - float(watched_s or 0))
    if need <= 0:
        return {"action": "achieved", "need_watch_s": 0.0}
    if remaining_s is not None and need + operation_s <= remaining_s:
        return {"action": "wait", "need_watch_s": need}
    return {"action": "skip", "need_watch_s": need,
            "remaining_s": remaining_s}


# ---------------------------------------------------------------- 5.3 提醒
def find_card_deadline(draw, now, max_search_s=60):
    """找关注卡截止不用开奖-40秒: 未到期就尝试找, 最多找60秒,
    截止不晚于开奖前5秒; 已过期返回now(显式通知, 不再找)。"""
    if draw is None or draw <= now:
        return now
    return min(now + max_search_s, max(now, draw - 5))


def _parse_epoch(value):
    """开奖时间容错: epoch 数字/数字字符串/ISO 时间字符串都认。
    2026-12-30 21:21 用户队列 draw 写成 ISO 字符串, float() 抛错使
    runner 每次启动即崩、华为停抽约3分钟; 解析不了返回 None 走
    invalid_no_time 通知, 绝不让一张坏票拖死整个 runner。"""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        pass
    try:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone(timedelta(hours=8)))
    return dt.timestamp()


def normalize_user_reminder(item, now, found_in_followed=None,
                            guarding=False, existing=None):
    """5.3 用户提醒归一。item: {room, prize?, draw? 或 remaining_min?}。
    - 奖品未知保留提醒优先级、记未知待核, 不默认 iPhone。
    - 报的分钟数是一次性剩余: draw=now+remaining_min*60。
    - 过期 (draw<=now) 删票并告诉用户没赶上; 不得提前按剩 20 秒作废
      (draw>now 哪怕剩 <=20 秒仍保留)。
    - 关注列表找不到 (found_in_followed=False) 马上告诉用户,
      不自搜不自关注。
    - 已守房时提醒不能拆掉当前守房 (queue_but_do_not_interrupt_guard)。
    返回 dict 含 action/ticket/notify_user。"""
    room = item.get("room")
    _existing_draw = _parse_epoch(existing.get("draw")) if existing else None
    if existing and _existing_draw is not None and _existing_draw > now:
        # 首次收票固化绝对开奖: 重复票(哪怕重报remaining_min)
        # 不顺延, 一张票以首次draw为准。
        ticket = dict(existing)
        ticket.setdefault("shared_from", "user")
        ticket.setdefault("source", "user")
        ticket["user_priority"] = True
        return {"action": "duplicate_keep_first_draw", "ticket": ticket,
                "notify_user": False, "interrupt_guard": False,
                "reason": "first_ticket_draw_frozen"}
    if item.get("draw") is not None:
        draw = _parse_epoch(item["draw"])
    elif item.get("remaining_min") is not None:
        _rem = _parse_epoch(item["remaining_min"])
        draw = now + _rem * 60 if _rem is not None else None
    else:
        draw = None
    prize = item.get("prize") or None
    ticket = {"room": room, "prize": prize, "prize_unknown": prize is None,
              "draw": draw, "shared_from": "user", "source": "user",
              "label": "用户提醒", "user_priority": True}
    if draw is None:
        return {"action": "invalid_no_time", "ticket": ticket,
                "notify_user": True, "reason": "no_draw_or_remaining"}
    if draw <= now:
        return {"action": "expired_delete_ticket", "ticket": None,
                "notify_user": True, "reason": "missed_expired",
                "message": f"{room} 提醒轮次已过期, 没赶上"}
    if found_in_followed is False:
        return {"action": "notify_not_found", "ticket": ticket,
                "notify_user": True, "self_search": False,
                "self_follow": False,
                "message": f"关注列表找不到 {room}, 请确认"}
    if guarding:
        return {"action": "queue_do_not_interrupt_guard", "ticket": ticket,
                "notify_user": False, "interrupt_guard": False}
    return {"action": "queue_user_reminder", "ticket": ticket,
            "notify_user": False, "interrupt_guard": False}


def dedupe_user_reminders(tickets):
    """5.3 重复提醒一张票: 同房+同开奖只留一张 (先到为准)。"""
    seen, out = set(), []
    for t in tickets or []:
        if not t:
            continue
        key = (str(t.get("room", "")).strip(), t.get("draw"))
        if key in seen:
            continue
        seen.add(key)
        out.append(t)
    return out


def is_user_round(q):
    return bool(q) and (q.get("shared_from") == "user"
                        or q.get("user_priority"))


# ---------------------------------------------------------------- 5.4 排序/同间/差8秒
COLLISION_WINDOW_S = 180        # 180 秒内只能选一才按奖品档序


def sort_rounds(rounds, now=None):
    """5.3 用户提醒最高优先排序: 用户点名在普通轮前 (哪怕普通 iPhone
    剩 60 秒、用户点名剩 100 秒); 其余按开奖先后。"""
    return sorted(rounds or [],
                  key=lambda q: (0 if is_user_round(q) else 1,
                                 q.get("draw", 0)))


def pick_next_round(rounds, now, only_one=None, operation_s=120):
    """5.4 撞时间排序 (+5.3 用户优先)。
    - 用户提醒最高优先, 先于普通轮。
    - 时间够两轮 (only_one=False) 先开奖早的, 不为等 iPhone 放掉
      MacBook/马上开的其他手机轮。
    - 180 秒内只能选一 (only_one=True 且与最早轮差 <180) 才按
      iPhone>MacBook>其他手机顺序; 差 >=180 按开奖先后。
    rounds 元素需含 draw/prize, 可含 shared_from='user'。"""
    qs = [q for q in (rounds or []) if q.get("draw", 0) > now]
    if not qs:
        return None
    users = [q for q in qs if is_user_round(q)]
    if users:
        return min(users, key=lambda q: q["draw"])
    earliest = min(qs, key=lambda q: q["draw"])
    ordered = sorted(qs, key=lambda q: q["draw"])
    if len(ordered) >= 2 and both_feasible(
            ordered[0], ordered[1], operation_s=operation_s):
        return earliest  # 都赶得上先早开奖, 不按奖品排序丢早轮
    if only_one is False:
        return earliest
    cands = [q for q in qs
             if abs(q["draw"] - earliest["draw"]) < COLLISION_WINDOW_S]
    if len(cands) <= 1:
        return earliest
    return min(cands, key=lambda q: (
        prize_tier(q.get("prize")) if prize_tier(q.get("prize")) is not None
        else 99, q["draw"]))


NEXT_ROUND_STAY_LIMIT_S = 180   # 同间下一轮 3 分钟内留下
AFTER_DRAW_READ_S = 10          # 开奖后 10 秒读新信息


def icon_wait_s(context):
    """5.4 普通首次进房等图标 30 秒与开奖后下一轮判断分开:
    first_entry=30; after_draw_next=0 (不再启动 30 秒图标等待)。"""
    return 30 if context == "first_entry" else 0


def next_round_decision(draw_epoch, now, next_secs=None, prize_eligible=None,
                        read_clear=False, queue_near_within_240=False):
    """5.4 同间下一轮。守房到开奖后 10 秒完成收尾:
    - 开奖后 10 秒没读到新信息出去, 不推算、不额外等 30 秒;
    - 读清下一轮记队列; 符合奖品且 <=180 秒留下参加;
    - >180 秒或奖品不符合: 开奖后 10 秒按时离开按队列返房 (符合才记队列);
    - 队列 240 秒限制不挡本判断 (queue_near_within_240 不改变决策)。
    返回 dict: action=stay_join/leave_queue_return/leave_at_deadline/
    wait_until_deadline, record_queue, extra_icon_wait_s=0。"""
    deadline = draw_epoch + AFTER_DRAW_READ_S
    base = {"deadline": deadline, "extra_icon_wait_s": 0,
            "record_queue": False}
    if not read_clear or next_secs is None:
        if now >= deadline:
            return dict(base, action="leave_at_deadline",
                        reason="no_new_info_within_10s_no_extrapolation")
        return dict(base, action="wait_until_deadline",
                    reason="reading_next_round_within_10s")
    if now > deadline:
        return dict(base, action="leave_at_deadline",
                    record_queue=bool(prize_eligible),
                    reason="read_after_draw_plus_10_deadline")
    if not prize_eligible:
        return dict(base, action="leave_at_deadline",
                    reason="next_prize_not_eligible")
    if next_secs <= NEXT_ROUND_STAY_LIMIT_S:
        return dict(base, action="stay_join", record_queue=True,
                    reason="next_round_within_180s")
    return dict(base, action="leave_queue_return", record_queue=True,
                reason="next_round_over_180s_queue_and_return")


# 5/45/90 三处判断用途分开 (5.4): 不顺手改 90 秒去重。
TIME_TOLERANCE_PURPOSES = {
    5: "返房面板与原队列开奖不符判断 (handle_panel)",
    45: "核验重开倒计时同轮判断 (reopen_panel_verify)",
    90: "同房同奖品队列去重 (不作同轮认同上限)",
}


def dedupe_same_batch(draw_a, draw_b):
    """90 秒去重保持原样: 同房同奖品开奖差 <90 秒算同批次去重。"""
    return abs(draw_a - draw_b) < 90


def _prize_model(prize):
    p = _clean(prize)
    m = re.search(r"iPhone(\d+)|苹果(1[678]|Duo|Air)|iPad|MacBook|"
                  r"红米\w*|Redmi\w*", p, re.I)
    return m.group(0).lower() if m else (p.lower() or None)


def same_round_decision(queue_draw, page_secs, now, same_host=True,
                        same_prize=True, countdown_continuous=True,
                        explicit_switch=False, expected_prize=None,
                        page_prize=None, frames=None):
    """5.4 差 8 秒不放弃: 同主播同奖品、倒计时连续、无明确换轮信号时
    按页面当前倒计时参加守房; 不设 90 秒自动认同轮上限 (差 >90 也不
    因此放弃)。模糊轮次不继承已付款/已参加资格 (inherit_* 恒 False,
    须重新参加/核验)。明确换轮/异主播/异奖品/倒计时不连续 -> 按新轮
    重新判断, 同样不继承。"""
    page_draw = now + page_secs if page_secs is not None else None
    diff = abs(queue_draw - page_draw) if page_draw is not None else None
    base = {"page_draw": page_draw, "diff_s": diff,
            "inherit_paid": False, "inherit_eligible": False,
            "inherit_claim": False, "inherit_joined": False,
            "cap_90s_applied": False}
    if page_secs is None:
        return dict(base, action="reread_countdown")
    # 真实奖品判定: 同档不同型号(iPhone17->18)也是换轮信号,
    # 只比档次相等不算同奖品。
    exp_model = _prize_model(expected_prize) if expected_prize else None
    page_model = _prize_model(page_prize) if page_prize else None
    if exp_model and page_model and exp_model != page_model:
        explicit_switch = True
        same_prize = False
    # 连续帧判定: 倒计时须随时间连续递减; 跳增/重置/奖品变化=
    # 换轮信号; 帧证据缺失或奖品读不清=模糊, 不继承资格。
    ambiguous = same_prize is None or (frames is not None and len(frames)<2)
    if frames:
        prev = None
        for fr in frames:
            if not isinstance(fr, dict):
                ambiguous = True
                continue
            if fr.get("switch") or fr.get("explicit_switch"):
                explicit_switch = True
            fm = _prize_model(fr.get("prize")) if fr.get("prize") else None
            if fm and page_model and fm != page_model:
                explicit_switch = True
            if fr.get("secs") is None or fr.get("at") is None:
                ambiguous = True
                continue
            if prev is not None:
                elapsed = float(fr["at"]) - float(prev["at"])
                drop = float(prev["secs"]) - float(fr["secs"])
                if drop < -2 or drop > elapsed + 15:
                    explicit_switch = True
                    countdown_continuous = False
            prev = fr
    if expected_prize and not page_prize:
        ambiguous = True
    if explicit_switch or not same_host or same_prize is False \
            or not countdown_continuous:
        return dict(base, action="treat_as_new_round_reevaluate",
                    reason="switch_or_identity_or_discontinuous",
                    ambiguous=False)
    if ambiguous:
        return dict(base, action="ambiguous_reevaluate_no_inherit",
                    reason="evidence_ambiguous_no_inherit",
                    ambiguous=True)
    return dict(base, action="join_by_page_countdown",
                reason="same_host_prize_continuous_no_switch",
                ambiguous=False)


# ---------------------------------------------------------------- 5.5 无图标
class NoIconReentry:
    """5.5 无图标重进一次: 完整观察 30 秒无图标只退房重进一次,
    第二次仍无才记冷却; 重进与返房重试共用额度 (shared_quota=1),
    不重复计清单已看, 不提前记冷却。状态可序列化跨重启。"""

    def __init__(self, state=None):
        state = state or {}
        self.quota_used = int(state.get("quota_used", 0))  # 重进/返房重试共用
        self.no_icon_observations = int(state.get("no_icon_observations", 0))

    def to_dict(self):
        return {"quota_used": self.quota_used,
                "no_icon_observations": self.no_icon_observations}

    @classmethod
    def from_dict(cls, state):
        return cls(state)

    def use_return_retry(self):
        """返房重试占用同一额度; 返回是否还有额度可用。"""
        if self.quota_used >= 1:
            return False
        self.quota_used += 1
        return True

    def observe_no_icon(self, complete_30s=True):
        if not complete_30s:
            return {"action": "incomplete_observation_no_count",
                    "record_cooldown": False, "count_seen_again": False}
        self.no_icon_observations += 1
        if self.quota_used < 1:
            self.quota_used += 1
            return {"action": "exit_reenter_once", "record_cooldown": False,
                    "count_seen_again": False,
                    "observations": self.no_icon_observations}
        return {"action": "record_cooldown", "record_cooldown": True,
                "count_seen_again": False,
                "observations": self.no_icon_observations}

    def observe_icon_found(self):
        self.no_icon_observations = 0
        return {"action": "proceed_with_icon", "record_cooldown": False}


# ---------------------------------------------------------------- 5.6 奖品整点
def next_clock_hour(now):
    """当前时钟小时的下一个整点 (本地时区)。14:40->15:00, 15:00->16:00。"""
    dt = datetime.fromtimestamp(now)
    return (dt.replace(minute=0, second=0, microsecond=0)
            + timedelta(hours=1)).timestamp()


def non_target_skip_decision(now, prize_clearly_non_target,
                             other_cooldown_until=None, room=None,
                             old_prize=None, new_prize=None,
                             next_hour_in_draw_period=True):
    """5.6 奖品明确变不抽只取消当前时钟小时剩余, 下个整点再看。
    共享跳过/下次扫描/日志三处同用 skip_until; 其他冷却不得延续过整点。
    奖品没读清不触发。整点解除遵守时段规则 (下个整点不在抽奖时段
    不因解除就巡)。看板写明哪间从什么换成什么。"""
    if not prize_clearly_non_target:
        return {"triggered": False, "skip_until": None,
                "next_scan_at": other_cooldown_until,
                "reason": "prize_unclear_no_trigger"}
    skip_until = next_clock_hour(now)
    # 其他冷却封顶到整点, 不延过整点; 本规则本身取消到整点。
    next_scan = skip_until
    board_note = None
    if room and new_prize:
        board_note = f"{room} 福袋从{old_prize or '原奖品'}换成{new_prize}"
    return {"triggered": True, "skip_until": skip_until,
            "shared_skip_until": skip_until, "next_scan_at": next_scan,
            "log_skip_until": skip_until,
            "patrol_at_next_hour": bool(next_hour_in_draw_period),
            "board_note": board_note,
            "reason": "cancel_current_clock_hour_only"}
