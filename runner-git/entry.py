# -*- coding: utf-8 -*-
"""第4批离线决策模块: 进房/身份/读屏/探活/核验诊断 (规格 4.1-4.5)。

纯函数/小类, 无 I/O、无手机操作、无全局状态, 可被 runner 导入。
调用方负责: 真正点按/读屏/落盘/报警发送/强停执行 (强停只认规格 2.2 两条,
本模块只给出决策与计数, 不执行关抖音)。
时间一律由调用方传入 epoch 秒 (float), 便于离线回放与模拟。
"""
import re
from dataclasses import dataclass, field

# ---------------------------------------------------------------- 4.1 常量
TAP_OFFSETS = (0, 3, 6, 9)      # 4.1: 0/3/6/9 秒最多点 4 次
TAP_STOP_S = 12                 # 4.1: 12 秒停点 (发出前检查, 到 12 不发)
REREAD_LIMIT_S = 25             # 4.1: 加载/读不清补读到进房总计 25 秒
BLUR_LIMIT_S = 10               # 4.1: 整屏模糊页首次识别起 10 秒 (与 25 双上限)
MAX_TAPS = 4

# 页面状态词 (与 runner._entry_frame_state 对齐, 另加 blur=整屏模糊加载页)
ENTERED, LIST, WRONG, UNKNOWN, BLUR, LOADING = (
    "entered", "list", "wrong", "unknown", "blur", "loading")


def is_blur_loading_frame(d):
    """整屏模糊加载页识别 (CALIBERS 1.4): 状态栏行 (y<=60) 在、正文区
    零可读行 (y>60 且非单独 X/x/×)。空帧不是模糊页 (识图失败/息屏
    走 25 秒, 不借 10 秒短路); X 不作必需; 不看置信度/加载文本词。"""
    lines = (d or {}).get("lines") or []
    if not lines:
        return False
    status = [l for l in lines if isinstance(l, dict)
              and l.get("y", 0) <= 60]
    content = [l for l in lines if isinstance(l, dict)
               and l.get("y", 0) > 60
               and str(l.get("text", "")).strip() not in ("X", "x", "×")]
    return bool(status) and not content


@dataclass
class EntrySession:
    """4.1 一次进房尝试的时间基准。t0=第一次进房请求时刻, 全程共用。

    slots_consumed: 已用掉的点按格 (含错过未补的格); taps_done: 实际发出数。
    blur_first_at: 首次识别到整屏模糊页的时刻 (None=未见)。
    unreadable_recorded: 真读不清只记一次的闩。
    """
    t0: float
    slots_consumed: int = 0
    taps_done: int = 0
    blur_first_at: float = None
    unreadable_recorded: bool = False
    finished: bool = False

    # -- 截止 ----------------------------------------------------------
    def blur_deadline(self):
        """4.1 双上限: min(模糊首次+10, 进房总计25), 哪个先到按哪个, 不叠加。"""
        if self.blur_first_at is None:
            return None
        return min(self.blur_first_at + BLUR_LIMIT_S, self.t0 + REREAD_LIMIT_S)

    def reread_deadline(self):
        """当前补读截止: 见过模糊页取双上限, 否则进房总计 25 秒。"""
        bd = self.blur_deadline()
        return bd if bd is not None else self.t0 + REREAD_LIMIT_S

    def remaining_budget(self, now):
        """4.1 每次识图用剩余时间预算: 返回还能等识图的秒数 (>=0)。"""
        return max(0.0, self.reread_deadline() - now)

    def note_blur(self, now):
        """首次识别整屏模糊页才起算 10 秒; 后续模糊帧不重置。"""
        if self.blur_first_at is None:
            self.blur_first_at = now
        return self.blur_deadline()

    # -- 点按 ----------------------------------------------------------
    def tap_decision(self, now):
        """4.1 下一格点按决策 (决策时刻)。返回 dict:
        action=tap/wait/missed_no_catchup/stop_12s/no_slots_left。
        错过的格 (已过该格+3 秒) 不补点, 只推进格子; 调用方对
        missed_no_catchup 应 consume_slot() 后再问下一格。
        """
        elapsed = now - self.t0
        if elapsed >= TAP_STOP_S:
            return {"action": "stop_12s", "elapsed": elapsed}
        if self.slots_consumed >= MAX_TAPS or self.taps_done >= MAX_TAPS:
            return {"action": "no_slots_left", "elapsed": elapsed}
        offset = TAP_OFFSETS[self.slots_consumed]
        if elapsed < offset:
            return {"action": "wait", "wait_s": offset - elapsed,
                    "offset": offset, "elapsed": elapsed}
        if elapsed >= offset + 3:
            return {"action": "missed_no_catchup", "offset": offset,
                    "elapsed": elapsed}
        return {"action": "tap", "offset": offset, "elapsed": elapsed,
                "tap_index": self.taps_done + 1}

    def can_emit_tap(self, emit_now):
        """4.1 每次实际发出前检查: 尽量靠近真正发出处调用本函数。
        到 12 秒不发; 已发满 4 次不发; 当前格已错过不补发。"""
        d = self.tap_decision(emit_now)
        return d["action"] == "tap"

    def consume_slot(self, tapped):
        """用掉一格。tapped=True 表示点按已实际发出。"""
        self.slots_consumed += 1
        if tapped:
            self.taps_done += 1

    # -- 帧决策 --------------------------------------------------------
    def _exit_unreadable(self, now, reason):
        """4.1 记一次真读不清退出; 重复调用不重复计数。"""
        count = 0 if self.unreadable_recorded else 1
        self.unreadable_recorded = True
        self.finished = True
        return {"action": "exit_unreadable", "count_unreadable": count,
                "reason": reason, "elapsed": now - self.t0,
                "force_stop_candidate": True}  # 连着三次关抖音走 2.2 第二条, 此处只标记

    def frame_decision(self, state, now, card_present=True):
        """4.1 一帧页面状态 -> 下一步动作。state 见模块顶部常量。

        - entered: 上限内继续 (continue_entered); 超过补读截止的迟到结果
          不驱动旧动作 (stale_no_action)。
        - list: 明确在列表。12 秒前且卡片在 -> 按节奏 tap/wait;
          卡片消失不用旧坐标去下一间; >=12 秒去下一间; 均不计真读不清。
          但模糊双上限已过才读到列表, 按双上限先到记一次真读不清。
        - unknown/loading: 停点只复读不提前离开, 到 25 秒记一次读不清。
        - blur: 起算/沿用双上限, 上限内复读, 到上限记一次真读不清。
        - wrong: 停点不乱点退出, 不计真读不清。
        """
        elapsed = now - self.t0
        if state == BLUR:
            self.note_blur(now)
        deadline = self.reread_deadline()
        past_deadline = now >= deadline
        if state == ENTERED:
            if past_deadline:
                return {"action": "stale_no_action", "elapsed": elapsed,
                        "reason": "entered_after_deadline"}
            self.finished = True
            return {"action": "continue_entered", "elapsed": elapsed,
                    "count_unreadable": 0}
        if state == WRONG:
            self.finished = True
            return {"action": "exit_wrong", "elapsed": elapsed,
                    "count_unreadable": 0}
        if state == LIST:
            if self.blur_first_at is not None and past_deadline:
                return self._exit_unreadable(now, "blur_deadline_before_list")
            if self.blur_first_at is not None:
                # First blur, then explicitly back on the list (card
                # still there or not): move to the next room at once,
                # never tap again, never count a failure (Codex 4.1).
                self.finished = True
                return {"action": "exit_list_next", "elapsed": elapsed,
                        "count_unreadable": 0,
                        "reason": "blur_then_list_next"}
            if not card_present:
                self.finished = True
                return {"action": "exit_list_next", "elapsed": elapsed,
                        "count_unreadable": 0, "reason": "card_gone_no_old_coord"}
            if elapsed >= TAP_STOP_S:
                self.finished = True
                return {"action": "exit_list_next", "elapsed": elapsed,
                        "count_unreadable": 0, "reason": "still_list_at_12s"}
            d = self.tap_decision(now)
            d["count_unreadable"] = 0
            return d
        if state in (UNKNOWN, LOADING, BLUR):
            if past_deadline:
                reason = ("blur_dual_limit" if state == BLUR or
                          self.blur_first_at is not None else "reread_25s")
                return self._exit_unreadable(now, reason)
            return {"action": "reread", "elapsed": elapsed,
                    "count_unreadable": 0, "tap": False,
                    "budget_s": self.remaining_budget(now),
                    "deadline": deadline}
        return {"action": "reread", "elapsed": elapsed, "count_unreadable": 0,
                "tap": False, "budget_s": self.remaining_budget(now),
                "reason": "unrecognised_state_treated_unknown"}

    def is_stale_result(self, result_at):
        """4.1 迟到结果: 补读截止之后返回的识图结果不得驱动旧动作。"""
        return result_at >= self.reread_deadline()


def simulate_entry(t0, frames):
    """4.1 离线回放小工具: frames=[(now, state, card_present), ...]。
    返回 (tap_times, decisions)。tap 只在 frame_decision 给 tap 且
    can_emit_tap(now) 为真时记 (发出前检查与决策同一时刻的简化回放)。
    """
    s = EntrySession(t0)
    taps, decisions = [], []
    for fr in frames:
        now, state = fr[0], fr[1]
        card = fr[2] if len(fr) > 2 else True
        d = s.frame_decision(state, now, card_present=card)
        while d["action"] == "missed_no_catchup":
            s.consume_slot(tapped=False)
            d = s.frame_decision(state, now, card_present=card)
        if d["action"] == "tap":
            if s.can_emit_tap(now):
                taps.append(now)
                s.consume_slot(tapped=True)
            else:
                d = {"action": "stop_12s", "elapsed": now - t0}
        decisions.append(d)
        if s.finished:
            break
    return taps, decisions


# ---------------------------------------------------------------- 4.2 身份
_IMPOSTOR_RE = re.compile(r"同款|旗舰|店$")


def exact_name_match(a, b):
    """4.2 名称不简化: 只去首尾空白后完整相等; 不去数字/后缀, 不子串。"""
    if a is None or b is None:
        return False
    return str(a).strip() == str(b).strip() and str(a).strip() != ""


def _norm_name(s):
    n = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", str(s or "")).lower()
    # 日期尾巴不算名字一部分: 郭小29日->郭小, 琦儿29号8->琦儿;
    # 名字本身尾巴数字不剥(小小101保持完整, 靠一半门槛防误认)。
    n = re.sub(r"\d{1,2}月\d{1,2}日.*$", "", n)
    n = re.sub(r"\d{1,2}日.*$", "", n)
    n = re.sub(r"\d{1,2}号.*$", "", n)
    return n


def keyword_name_match(a, b):
    """完整名字关键字命中: 一方完整出现在另一方里(去标点后),
    如名片'马帅归来|29号9点得'含关注名'马帅归来'、标题'琦儿29号8'
    含'琦儿'。不简化名字本身: '小小101'不在'小小伞叶黄素专场'里,
    不命中。仿冒后缀(同款/旗舰/店)由调用方先拦。2026-12-29实测:
    精确相等把带日期后缀的已关注房全筛掉, 巡房清单为空。"""
    na, nb = _norm_name(a), _norm_name(b)
    if len(na) < 2 or len(nb) < 2:
        return exact_name_match(a, b)
    if na in nb or nb in na:
        # 用户2026-12-29定: 两字命中即算(马帅/老刘/郭小/小胖);
        # 单字不算; 小小对小小101不算(短方是长方前缀且余下全数字)。
        short, long_ = (na, nb) if len(na) <= len(nb) else (nb, na)
        if len(short) < 2:
            return False
        if long_.startswith(short) and long_[len(short):].isdigit():
            return False
        return True
    # 双向截断变体(2026-12-31蒙安夫妇): 列表读'安夫妇'(首字被挡)、
    # 队列/名片读'蒙安夫..'(尾字截断), 两边都不完整包含对方, 旧法
    # 判串房/确属他人。只认边缘重叠: 一方后缀=另一方前缀, 重叠>=2字
    # 且>=短方长度-1, 重叠不是同字重复(小小不算), 带数字尾巴不走
    # 这条(小小101防误认不变)。
    if min(len(na), len(nb)) <= 4 and not na[-1].isdigit() \
            and not nb[-1].isdigit():
        for x, y in ((na, nb), (nb, na)):
            for k in range(min(len(x), len(y)) - 1, 1, -1):
                ov = x[-k:]
                if ov == y[:k] and k >= min(len(na), len(nb)) - 1 \
                        and len(set(ov)) > 1:
                    return True
    return False


def title_matches_card(title, target, alias=None):
    """列表标题找卡片: 标题含完整博主名或已存别名即算
    (日期后缀/截断标题是常态); '小小101'不匹配'小小伞叶黄素专场'
    (完整名字不在标题里)。"""
    return keyword_name_match(title, target) or keyword_name_match(title, alias)


@dataclass
class IdentityContext:
    """4.2 四者分开, 互不继承: 队列目标 / 实际主播 / 列表标题别名 /
    已参加·已付款身份。"""
    queue_target: str = None        # 原队列目标主播
    actual_host: str = None         # 实际识别主播 (名片)
    list_alias: str = None          # 列表标题别名 (只找卡)
    joined_identity: str = None     # 已参加身份
    paid_identity: str = None       # 已付款身份


def identity_decision(ctx, followed_status, phase="patrol",
                      in_live_room=False, shared_queue=False):
    """4.2 串房身份决策。

    followed_status: dict 名->True/False/None, 或 callable(name)->True/False/None。
      True=本账号已关注, False=明确未关注, None=资格未知。
    phase: patrol/return (参加前) 或 joining/paying/recovering_guard (进行中)。
    返回 dict: action / accounting_room / inherit_* / original_disposition 等。
    顺序: 名片未读清 -> 仿冒拦截 -> 已关注核验 -> 同/异主播分流。
    """
    def followed(name):
        if callable(followed_status):
            return followed_status(name)
        return (followed_status or {}).get(name)

    base = {"inherit_draw": False, "inherit_claim": False,
            "inherit_join": False, "inherit_pay": False,
            "accounting_room": None, "original_disposition": None,
            "count_unreadable": 0, "force_stop": False,
            "actual_host": None, "phase": phase,
            "new_round_required": False, "queue_target": ctx.queue_target}
    actual = (ctx.actual_host or "").strip() if ctx.actual_host else None
    base["actual_host"] = actual
    if actual in ("优质主播", "主播", "会员", "已关注", "关注", "粉丝团",
                  "小时榜", "人气第", "本场点赞"):
        actual = None  # 通用标签不是名片, 算读不清不拦
        base["actual_host"] = None
    if not actual:
        # 用户2026-12-29定: 从关注直播中进房默认正确, 读不清不拦,
        # 继续看福袋; 只有明确未关注/仿冒才拦。
        return dict(base, action="continue_same",
                    accounting_room=ctx.queue_target,
                    inherit_draw=True, inherit_claim=True,
                    use_old_identity=True,
                    in_live_room=bool(in_live_room))
    # 仿冒拦截: 同款/旗舰/店后缀含关键字也拦 (与目标完整相等除外)。
    if _IMPOSTOR_RE.search(actual) and not exact_name_match(actual, ctx.queue_target):
        return dict(base, action="block_impostor", exit_room=True,
                    return_to_queue=False)
    # 标题卡页面(2026-12-29郭小胖/潮爸老刘wrong_room): 名牌区读到
    # 标题'好来&郭小胖'/'1229·潮爸老刘专场', 博主名关键字命中即对上,
    # 不得被followed精确查不到(False)先拦成进错房。
    if keyword_name_match(actual, ctx.queue_target):
        return dict(base, action="continue_same", accounting_room=actual,
                    inherit_draw=True, inherit_claim=True)
    f = followed(actual)
    if f is False:
        # 明确未关注拦截退出; 共享队列未关注不返房。
        return dict(base, action="block_unfollowed", exit_room=True,
                    return_to_queue=not shared_queue)
    if f is not True:
        # 资格未知不拦(用户2026-12-29): 两字命中目标或任一关注名即继续;
        # 都不命中也按实际主播继续看, 只有明确未关注(f is False)才拦。
        _keys = []
        if not callable(followed_status):
            _keys = [k for k, v in (followed_status or {}).items() if v is True]
        if keyword_name_match(actual, ctx.queue_target) or \
                any(keyword_name_match(actual, k) for k in _keys):
            return dict(base, action="continue_same", accounting_room=actual,
                        inherit_draw=True, inherit_claim=True)
        if phase in ("joining", "paying", "recovering_guard"):
            return dict(base, action="continue_same",
                        accounting_room=ctx.joined_identity or ctx.queue_target,
                        inherit_draw=True, inherit_claim=True)
        return dict(base, action="continue_actual", accounting_room=actual,
                    original_disposition="missed_or_refind",
                    new_round_required=True)
    if keyword_name_match(actual, ctx.queue_target):
        return dict(base, action="continue_same", accounting_room=actual,
                    inherit_draw=True, inherit_claim=True)
    # 实际是另一位已关注主播 (完整命中关注名单)。
    if phase in ("joining", "paying", "recovering_guard"):
        # 进行中识别到另一位关注主播也不转移正在处理的轮次。
        return dict(base, action="block_no_transfer", exit_room=False,
                    keep_current_round=True,
                    accounting_room=ctx.joined_identity or ctx.paid_identity
                    or ctx.queue_target)
    # 参加前串房: 按实际主播记账, 原轮单独记错过/再找, 不继承其开奖/认领/参加/付款。
    return dict(base, action="continue_actual", accounting_room=actual,
                original_disposition="missed_or_refind",
                new_round_required=True)


def queue_identity_record(target, alias=None, draw=None):
    """4.2 队列存博主名 + 列表标题别名, 返房两样都认 (找卡), 身份仍认博主名。"""
    return {"room": target, "list_alias": alias, "draw": draw}


def return_card_matches(title, record):
    """4.2 返房找卡: 标题与博主名或别名完整相等 (见 title_matches_card)。"""
    return title_matches_card(title, record.get("room"),
                              record.get("list_alias"))


# ---------------------------------------------------------------- 4.3 读屏
class LogicalReadBudget:
    """4.3 一次逻辑读屏总共最多请求 2 次 (首次算在内, 超时只重试一次)。
    外层重复调用必须共用同一 budget 对象 (或同一 logical_id 经
    ReadRetryGate 取), 不得把一次逻辑读取放大成多组重试。"""
    MAX_ATTEMPTS = 2

    def __init__(self, logical_id=None, deadline=None):
        self.logical_id = logical_id
        self.deadline = deadline      # 如进房 25 秒剩余预算截止 (epoch)
        self.attempts = 0
        self.done = False

    def acquire(self, now=None):
        """取一次请求额度; 返回第几次 (1/2) 或 None (额度用完/已过截止)。"""
        if self.done or self.attempts >= self.MAX_ATTEMPTS:
            return None
        if self.deadline is not None and now is not None and now >= self.deadline:
            return None
        self.attempts += 1
        return self.attempts

    def remaining(self):
        return max(0, self.MAX_ATTEMPTS - self.attempts)

    def timeout_for(self, now, cap=15.0):
        """HTTP timeout bounded by the remaining deadline; None when
        the deadline has already passed (make no request)."""
        if self.deadline is None or now is None:
            return cap
        left = self.deadline - now
        return min(cap, left) if left > 0 else None


class ReadRetryGate:
    """4.3 按 logical_id 复用同一预算: 外层连调同一逻辑读取不放大。"""

    def __init__(self):
        self._budgets = {}

    def budget_for(self, logical_id, deadline=None):
        b = self._budgets.get(logical_id)
        if b is None:
            b = LogicalReadBudget(logical_id, deadline=deadline)
            self._budgets[logical_id] = b
        return b

    def forget(self, logical_id):
        self._budgets.pop(logical_id, None)


def run_logical_read(request_fn, budget, now_fn=None):
    """4.3 执行一次逻辑读屏: request_fn() 成功返回结果, 抛异常算失败 (含 502/超时)。
    总请求 <=2; 仍失败记未知不盲点; 502/超时不增加真读不清计数。
    返回 dict: ok/result/attempts/status/blind_tap/count_unreadable_delta。
    """
    last_err = None
    while True:
        now = now_fn() if now_fn else None
        n = budget.acquire(now)
        if n is None:
            break
        try:
            result = request_fn()
            budget.done = True
            return {"ok": True, "result": result, "attempts": budget.attempts,
                    "status": "read_ok", "blind_tap": False,
                    "count_unreadable_delta": 0}
        except Exception as e:  # 502/超时等: 只重试一次 (预算封顶)
            last_err = e
    budget.done = True
    return {"ok": False, "result": None, "attempts": budget.attempts,
            "status": "unknown", "blind_tap": False,
            "count_unreadable_delta": 0, "error": repr(last_err),
            "exception": last_err}


# ---------------------------------------------------------------- 4.4 探活
PROBE_INTERVAL_S = 300          # 4.4: 5 分钟无进展触发检查


@dataclass
class ProbeTimer:
    """4.4 探活计时: 从首次跳转进第一个直播间起算 (不等首次成功进房),
    不从进程启动算; 合法等待区间 (刷视频/排队等返房/冷却/清单暂缓) 扣除。
    process_start_at 仅留档, 不参与计时。"""
    process_start_at: float = None
    first_jump_at: float = None
    last_progress_at: float = None   # 最近一次真进房读清/参加
    legit_intervals: list = field(default_factory=list)  # [(start, end, kind)]
    _legit_open: tuple = None        # (start, kind)

    def mark_first_jump(self, now):
        if self.first_jump_at is None:
            self.first_jump_at = now
        return self.first_jump_at

    def mark_progress(self, now):
        self.last_progress_at = now

    def begin_legit_wait(self, now, kind="legit"):
        if self._legit_open is None:
            self._legit_open = (now, kind)

    def end_legit_wait(self, now):
        if self._legit_open is not None:
            start, kind = self._legit_open
            self.legit_intervals.append((start, max(start, now), kind))
            self._legit_open = None

    def add_legit_interval(self, start, end, kind="legit"):
        self.legit_intervals.append((start, max(start, end), kind))

    def _anchor(self):
        cands = [t for t in (self.first_jump_at, self.last_progress_at)
                 if t is not None]
        return max(cands) if cands else None

    def effective_no_progress_s(self, now):
        """扣除合法等待后的无进展秒数; 未首次跳转返回 None (不触发)。"""
        anchor = self._anchor()
        if anchor is None or now <= anchor:
            return None if anchor is None else 0.0
        legit = 0.0
        intervals = list(self.legit_intervals)
        if self._legit_open is not None:
            intervals.append((self._legit_open[0], now, self._legit_open[1]))
        for start, end, _kind in intervals:
            lo, hi = max(start, anchor), min(end, now)
            if hi > lo:
                legit += hi - lo
        return max(0.0, (now - anchor) - legit)

    def to_dict(self):
        return {"process_start_at": self.process_start_at,
                "first_jump_at": self.first_jump_at,
                "last_progress_at": self.last_progress_at,
                "legit_intervals": [list(x) for x in self.legit_intervals],
                "legit_open": list(self._legit_open)
                if self._legit_open else None}

    @classmethod
    def from_dict(cls, state):
        state = state or {}
        t = cls(process_start_at=state.get("process_start_at"),
                first_jump_at=state.get("first_jump_at"),
                last_progress_at=state.get("last_progress_at"),
                legit_intervals=[tuple(x) for x in
                                 state.get("legit_intervals", [])])
        if state.get("legit_open"):
            t._legit_open = tuple(state["legit_open"])
        return t

    def due_in_s(self, now):
        """Seconds until the independent probe check is due (None =
        no first jump yet, never due).  Legit waits push it out."""
        eff = self.effective_no_progress_s(now)
        if eff is None:
            return None
        return max(0.0, PROBE_INTERVAL_S - eff)

    def in_legit_wait(self, now):
        if self._legit_open is not None:
            return True
        return any(s <= now < e for s, e, _k in self.legit_intervals)


def probe_decision(timer, now, unresponsive_popup=False, guarding=False,
                   legit_wait_now=None):
    """4.4 探活决策。5 分钟无进展=触发检查事件; 真无响应弹窗=关应用事件,
    两者分开记。是否关抖音回到 2.2 两条: 本函数只在认出无响应弹窗且
    非守房时给 close_app_unresponsive; 无弹窗不因 5 分钟本身关;
    合法等待中只检查不强停; 守房中认出无响应只记不关, 开奖后处理。"""
    eff = timer.effective_no_progress_s(now)
    legit = timer.in_legit_wait(now) if legit_wait_now is None else legit_wait_now
    base = {"effective_no_progress_s": eff, "legit_wait": bool(legit),
            "probe_check_event": False, "close_app_event": False}
    if eff is None or eff < PROBE_INTERVAL_S:
        return dict(base, action="no_trigger")
    base["probe_check_event"] = True
    if unresponsive_popup:
        if guarding:
            return dict(base, action="record_only_guarding",
                        reason="unresponsive_while_guarding_no_close")
        return dict(base, action="close_app_unresponsive",
                    close_app_event=True, reason="path_2_2_unresponsive")
    if legit:
        return dict(base, action="check_only_legit_wait")
    return dict(base, action="check_only_no_popup",
                reason="no_progress_alone_does_not_close")


class UnconfirmedTracker:
    """4.4 连续真正参加未确认报警: 连两轮只截图分析报警告诉用户,
    不关抖音、不打断守房。按不同有效轮次累计, 跨重启保存 (to_dict/from_dict
    由调用方落盘), 确认成功清零, 同故障不重复发。与 panelfail 开袋失败
    计数分开不共用 (本类不读不写 panelfail)。"""

    def __init__(self, state=None):
        state = state or {}
        self.streak = int(state.get("streak", 0))
        self.seen_round_ids = list(state.get("seen_round_ids", []))
        self.alerted_faults = list(state.get("alerted_faults", []))
        self.panelfail_streak = int(state.get("panelfail_streak", 0))

    def to_dict(self):
        return {"streak": self.streak,
                "seen_round_ids": list(self.seen_round_ids),
                "alerted_faults": list(self.alerted_faults),
                "panelfail_streak": self.panelfail_streak}

    @classmethod
    def from_dict(cls, state):
        return cls(state)

    def record_panel_fail(self):
        """4.4 开袋失败两次只检查报警不关抖音; 与未确认计数分开。"""
        self.panelfail_streak += 1
        return {"action": "check_and_alert" if self.panelfail_streak >= 2
                else "record", "close_app": False,
                "panelfail_streak": self.panelfail_streak,
                "unconfirmed_streak": self.streak}

    def record_round(self, round_id, joined, confirmed, fault_key=None,
                     eligible=True):
        """记一轮结果。eligible=False (没福袋/没参加/不合规) 不计;
        joined=False 不计; 同 round_id 重复不重复计; confirmed 成功清零。"""
        if confirmed:
            self.streak = 0
            self.alerted_faults = []
            if round_id not in self.seen_round_ids:
                self.seen_round_ids.append(round_id)
            return {"action": "cleared", "streak": 0, "alert": False,
                    "close_app": False, "interrupt_guard": False}
        if not eligible or not joined:
            return {"action": "not_counted", "streak": self.streak,
                    "alert": False, "close_app": False,
                    "interrupt_guard": False}
        if round_id in self.seen_round_ids:
            return {"action": "duplicate_round", "streak": self.streak,
                    "alert": False, "close_app": False,
                    "interrupt_guard": False}
        self.seen_round_ids.append(round_id)
        self.streak += 1
        fault = fault_key or "unconfirmed"
        alert = False
        if self.streak >= 2 and fault not in self.alerted_faults:
            alert = True
            self.alerted_faults.append(fault)
        return {"action": "alert_user" if alert else "recorded",
                "streak": self.streak, "alert": alert,
                "screenshot_and_analyse": alert,
                "close_app": False, "interrupt_guard": False,
                "fault_key": fault}


# ---------------------------------------------------------------- 4.5 诊断
def verify_tap_diagnostic(room, slot=None, tap_xy=None, icon_bounds=None,
                          popup_seen=None, frame_path=None, view=None,
                          attempts=0, countdown_delta_s=None):
    """4.5 核验点不开只加诊断记录, 不移坐标、不猜原因、不关抖音。
    icon_bounds=(x_min,y_min,x_max,y_max); 只量落点是否在图标内留证据,
    等步帧连续截图查点按被吞原因、量图标边界再定坐标与等待。"""
    inside = None
    if tap_xy is not None and icon_bounds is not None:
        x, y = tap_xy
        x0, y0, x1, y1 = icon_bounds
        inside = bool(x0 <= x <= x1 and y0 <= y <= y1)
    return {
        "kind": "verify_tap_diagnostic", "room": room, "slot": slot,
        "tap_xy": tap_xy, "icon_bounds": icon_bounds,
        "tap_inside_icon": inside, "popup_seen": popup_seen,
        "frame_path": frame_path, "view": view, "attempts": attempts,
        "countdown_delta_s": countdown_delta_s,
        "action": "diagnose_only", "move_coordinate": False,
        "close_app": False, "claimed_root_cause": None,
        "evidence_needed": ["step_frames_consecutive", "icon_boundary_measure"],
    }
