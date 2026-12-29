# -*- coding: utf-8 -*-
"""Batch 3 pure decisions: payment amount binding + join confirmation.

Spec: windows-spec-20261228/spec-readback-blurfix.md sections 3.1-3.2,
plus the Codex batch0-7 review, batch 3 items 1-4.  Side-effect free:
plain text / line dicts / button dicts in, plain dicts out.  The runner
owns tapping, persistence and alerting; it must atomically reserve the
round's single payment slot in the independent ledger store *before*
tapping, check the tap return value, and write the outcome
(not_sent / unknown_result / submitted_pending_verify) to the store
*before* the next screen read.  Douyin gives no receipt, so a tap can
never produce "confirmed".

Binding rule (Codex 3.1): an amount counts only inside the same text
segment as its payable sentence, and a bound match that overlaps an
excluded segment (balance / already-paid / prize pool / coupon) is
discarded -- the excluded fragment may never be reused as the payable
amount.  Buttons are not generic: each confirm label pairs only with
its known sentence kind.  The caller passes only the foreground
transaction area (task area / payment dialog lines); prize prices
(参考价值¥3799, product ¥ prices) are not a recharge page and a lone
¥/￥ never blocks.
"""

import copy
import re

TRIO_ROOMS = ("陈泽", "陈伯", "旭旭宝宝")
MAX_AMOUNT = 1            # per round at most 1 diamond OR 1 coin, once
MAX_BAG_TAPS = 6          # per account+round, first open + verify reopen

# ------------------------------------------------------------ 3.1 --
_CCY = r"(钻石|钻|抖币)"
_AMT = r"(\d+(?:\.\d+)?)"
# (kind, pattern); kind drives which button may correspond.
_BOUND_PATTERNS = [
    ("onetap_fan",
     r"一键支付\s*" + _AMT + r"\s*" + _CCY + r"\s*(?:加入|点亮)\s*(?:购物)?粉丝\s*团"),
    ("payable",
     r"(?:应付|需支付|需要支付|支付金额|应支付|合计应付|实付金额)\s*(?:金额)?\s*[:：]?\s*"
     + _AMT + r"\s*" + _CCY),
    ("fan_need",
     r"(?:加入|点亮)(?:购物)?粉丝\s*团\s*(?:需|需要|支付)\s*" + _AMT + r"\s*" + _CCY),
    ("join_need",
     r"(?:参与|参加)(?:抽奖)?\s*(?:需|需要|支付)\s*" + _AMT + r"\s*" + _CCY),
    ("pay_verb",
     r"(?:确认支付|立即支付|支付|付款)\s*" + _AMT + r"\s*" + _CCY),
    ("fan_cta",
     r"(?:加入|点亮)(?:购物)?粉丝\s*团\s*[（(]?\s*" + _AMT + r"\s*" + _CCY),
    ("fan_cta",
     _AMT + r"\s*" + _CCY + r"\s*(?:加入|点亮)(?:购物)?粉丝\s*团"),
    ("need", r"需\s*" + _AMT + r"\s*" + _CCY),
]
_BOUND_NO_CCY = re.compile(
    r"(?:应付|需支付|需要支付|支付金额|一键支付|另需支付|支付|付款)"
    r"\s*(?:金额)?\s*[:：]?\s*(\d+(?:\.\d+)?)(?!\s*(?:钻|抖币))")
_EXCLUDED_PATTERNS = [
    r"(?:账户)?余额\s*[:：]?\s*" + _AMT + r"\s*" + _CCY,
    r"可用\s*" + _AMT + r"\s*" + _CCY,
    r"总\s*" + _AMT + r"\s*" + _CCY,
    r"奖池[^0-9]{0,6}" + _AMT + r"\s*" + _CCY,
    r"满\s*" + _AMT + r"\s*" + _CCY + r"\s*减\s*" + _AMT + r"\s*" + _CCY,
    r"剩余\s*" + _AMT + r"\s*" + _CCY,
    r"已(?:支付|付|扣款|扣除)\s*" + _AMT + r"\s*" + _CCY,
    r"(?:参考价值|价值|实付价|到手价|售价|价格)\s*[:：]?\s*[¥￥]?\s*\d+(?:\.\d+)?",
]
_ANY_AMOUNT = re.compile(_AMT + r"\s*" + _CCY)
# Recharge / RMB payment page: explicit recharge wording in the
# foreground transaction area.  A lone ¥/￥ (prize 参考价值¥3799,
# product prices) is NOT a recharge page (Codex 3.1, 118/154).
_RECHARGE_KEYS = ("充值并支付", "充值", "购买抖币", "买抖币", "人民币支付",
                  "微信支付", "支付宝支付", "支付宝", "银行卡支付",
                  "收银台")
_PASSWORD_KEYS = ("输入支付密码", "请输入密码", "请输入支付密码", "支付密码",
                  "指纹支付", "面容支付", "刷脸支付")


def _norm_ccy(ccy):
    return "diamond" if ccy.startswith("钻") else "coin"


def _segments(text, lines=None):
    """Foreground segments: one OCR line each when lines are given
    (binding never crosses a line), else the text split on newlines."""
    if lines:
        out = []
        for l in lines:
            t = l.get("text", "") if isinstance(l, dict) else str(l or "")
            if t.strip():
                out.append(t)
        if out:
            return out
    return [s for s in str(text or "").split("\n") if s.strip()] or [""]


def _excluded_spans(segment):
    spans = []
    for pat in _EXCLUDED_PATTERNS:
        for m in re.finditer(pat, segment):
            spans.append(m.span())
    return spans


def _bound_matches(segment):
    """Bound (amount, currency, kind, span) in one segment, with any
    match overlapping an excluded fragment discarded (same-segment
    exclusivity: 已支付1钻 / 余额1钻加入粉丝团 never bind)."""
    excluded = _excluded_spans(segment)
    out = []
    for kind, pat in _BOUND_PATTERNS:
        for m in re.finditer(pat, segment):
            if any(m.start() < e and s < m.end() for s, e in excluded):
                continue
            groups = [g for g in m.groups() if g is not None]
            try:
                out.append((float(groups[0]), _norm_ccy(groups[1]),
                            kind, m.span()))
            except (ValueError, IndexError):
                pass
    # A shorter pattern contained in a longer same-amount match is the
    # same sentence read twice (需1钻 inside 加入粉丝团需1钻).
    out.sort(key=lambda b: (b[3][0], -(b[3][1] - b[3][0])))
    kept = []
    for b in out:
        if any(b[0] == k[0] and b[1] == k[1]
               and k[3][0] <= b[3][0] and b[3][1] <= k[3][1]
               for k in kept):
            continue
        kept.append(b)
    return kept


def extract_bound_amounts(text, lines=None):
    """Payable-bound (amount, currency) pairs only, exclusivity applied."""
    out = []
    for seg in _segments(text, lines):
        out.extend((a, c) for a, c, _k, _s in _bound_matches(seg))
    return out


def extract_excluded_amounts(text, lines=None):
    out = []
    for seg in _segments(text, lines):
        for pat in _EXCLUDED_PATTERNS:
            for m in re.finditer(pat, seg):
                groups = [g for g in m.groups() if g is not None]
                for i in range(0, len(groups) - 1, 2):
                    try:
                        out.append((float(groups[i]),
                                    _norm_ccy(groups[i + 1])))
                    except (ValueError, IndexError):
                        pass
    return out


def _button_text(btn):
    return btn.get("text", "") if isinstance(btn, dict) else str(btn or "")


# Which sentence kinds each confirm label may correspond to.  A bare
# 确认/支付/点亮 is never a generic confirm (Codex 3.1): it pairs only
# with its own sentence kind and only when the caller annotated it as
# a real button row.
_BUTTON_PAIRINGS = {
    "确认并不再提醒": ("onetap_fan",),
    "立即支付": ("payable", "pay_verb", "join_need"),
    "继续支付": ("payable", "pay_verb", "join_need"),
    "确认付款": ("payable", "pay_verb"),
    "确认支付": ("payable", "pay_verb", "onetap_fan"),
    "确认点亮": ("onetap_fan", "fan_need", "fan_cta"),
    "确认": ("onetap_fan", "payable"),
    "支付": ("payable", "pay_verb"),
    "点亮": ("fan_need", "fan_cta"),
}
_ANNOTATED_ONLY = ("确认", "支付", "点亮", "确认支付")


def _button_corresponds(btn, amount, currency, kinds):
    btn_text = _button_text(btn).strip()
    annotated = isinstance(btn, dict) and bool(btn.get("is_button"))
    if btn_text in _ANNOTATED_ONLY and not annotated:
        return False    # dialog title / chat word, not a button
    own = _bound_matches(btn_text)
    if own:
        return all(a == amount and c == currency for a, c, _k, _s in own)
    own_any = [(float(m.group(1)), _norm_ccy(m.group(2)))
               for m in _ANY_AMOUNT.finditer(btn_text)]
    if own_any:
        return all(a == amount and c == currency for a, c in own_any)
    pairing = _BUTTON_PAIRINGS.get(btn_text)
    if pairing is None:
        return False
    return any(k in pairing for k in kinds)


def decide_payment(text, buttons=(), ledger=None, room=None,
                   paid_diamond=0, paid_coin=0, lines=None):
    """May this foreground transaction area be paid, and for how much?

    Pay only when: exactly one payable-bound amount in its own
    segment, amount == 1, currency explicit, exactly one corresponding
    button (known pairing, never generic), no other unexplained
    amount, no recharge/password page, and this round has not already
    reserved/submitted/unknown-paid.  Zero, over-limit, ambiguous,
    recharge and password all refuse the tap and notify the user.
    `lines` (foreground OCR line dicts) keeps binding inside one line
    and keeps prize prices / chat outside the decision.
    """
    segments = _segments(text, lines)
    btn_texts = [_button_text(b) for b in (buttons or ())]
    full = " ".join(segments + btn_texts)

    def no(reason, action="no_pay", amount=None, currency=None):
        return {"action": action, "amount": amount, "currency": currency,
                "reason": reason, "room": room, "notify_user": True}

    if any(k in seg for seg in segments for k in _PASSWORD_KEYS):
        return no("password_page_do_not_click_tell_user",
                  action="do_not_click_alert")
    if any(re.search(r"(?:应付|需支付|确认支付|实际支付|支付金额|充值|合计支付)\s*[:：]?\s*[¥￥]", seg)
           for seg in segments) or any(k in seg for seg in segments for k in _RECHARGE_KEYS):
        return no("recharge_or_rmb_do_not_click_tell_user",
                  action="do_not_click_alert")
    if ledger is not None and not ledger_can_pay(ledger):
        return no("round_already_reserved_or_submitted_no_repeat_pay")
    if (paid_diamond or 0) > 0 or (paid_coin or 0) > 0:
        return no("round_already_paid_no_repeat_pay")

    bound = []
    for seg in segments:
        bound.extend(_bound_matches(seg))
    if not bound:
        bound = [b for t in btn_texts for b in _bound_matches(t)]
    # A payable-looking amount with no currency anywhere in the
    # foreground makes attribution unclear even beside a bound 1
    # (应付1钻 另需支付5 must not pay).
    def _has_unbound_no_ccy(seg):
        spans = [s for _a, _c, _k, s in _bound_matches(seg)]
        return any(not any(m.start() < e and s < m.end()
                           for s, e in spans)
                   for m in _BOUND_NO_CCY.finditer(seg))
    no_ccy = [seg for seg in segments if _has_unbound_no_ccy(seg)]
    if no_ccy:
        amt = bound[0][0] if bound else None
        ccy = bound[0][1] if bound else None
        return no("amount_currency_unclear_no_pay", amount=amt, currency=ccy)
    if not bound:
        if extract_excluded_amounts(full):
            return no("only_balance_or_pool_amount_no_payable_sentence")
        return no("no_payable_bound_amount_no_pay")
    distinct = sorted({(a, c) for a, c, _k, _s in bound})
    if len(distinct) > 1:
        return no("multiple_bound_amounts_attribution_unclear_no_pay",
                  amount=distinct[0][0], currency=distinct[0][1])
    amount, currency = distinct[0]
    kinds = {k for a, c, k, _s in bound if (a, c) == (amount, currency)}
    if any(_bound_matches(_button_text(b))
           and not _button_corresponds(b, amount, currency, kinds)
           for b in (buttons or ())):
        return no("amount_and_button_different_charge_no_pay",
                  amount=amount, currency=currency)
    excluded = set(extract_excluded_amounts(full))
    others = {(float(m.group(1)), _norm_ccy(m.group(2)))
              for m in _ANY_AMOUNT.finditer(full)}
    unexplained = {o for o in others
                   if o != (amount, currency) and o not in excluded}
    if unexplained:
        return no("other_amount_on_screen_attribution_unclear_no_pay",
                  amount=amount, currency=currency)
    if amount == 0:
        return no("payable_zero_no_pay", amount=amount, currency=currency)
    if amount != MAX_AMOUNT:
        return no("payable_not_exactly_one_no_pay",
                  amount=amount, currency=currency)
    matching = [_button_text(b) for b in (buttons or ())
                if _button_corresponds(b, amount, currency, kinds)]
    if len(matching) != 1:
        return no("no_unique_corresponding_button_no_pay",
                  amount=amount, currency=currency)
    unit = "钻石" if currency == "diamond" else "抖币"
    return {"action": "pay", "amount": amount, "currency": currency,
            "reason": "unique_bound_one_amount_currency_button_match",
            "room": room, "button": matching[0], "kinds": sorted(kinds),
            "notify_user": True,
            "notify_text": "已提交支付：%s 1%s（已提交待核）" % (room or "", unit)}


def foreground_transaction_lines(lines, task_area=()):
    """Foreground transaction area from a full frame: the anchored
    task area plus any payment-dialog lines (confirm sentence/button,
    recharge/password wording) wherever they sit.  Prize prices and
    chat outside these lines never enter decide_payment."""
    out, seen = [], set()
    for l in list(task_area or ()):
        if id(l) not in seen:
            seen.add(id(l)); out.append(l)
    keys = ("一键支付", "应付", "需支付", "支付金额", "确认并不再提醒",
            "立即支付", "继续支付", "确认付款", "确认支付", "充值",
            "购买抖币", "支付密码", "请输入密码", "微信支付", "支付宝",
            "银行卡", "收银台", "余额")
    keys += _RECHARGE_KEYS + _PASSWORD_KEYS
    rows = list(lines or ())
    for i, l in enumerate(rows):
        t = l.get("text", "") if isinstance(l, dict) else str(l or "")
        # Only complete a wrapped noun within one dialog. Never join
        # numbers, currencies or verbs from separate OCR rows.
        if isinstance(l, dict) and "一键支付" in t and t.endswith("粉丝") and i+1 < len(rows):
            tail = rows[i+1]
            if (isinstance(tail, dict) and tail.get("text","").strip() in ("团吗","团吗？")
                    and 0 < tail.get("y",0) - l.get("y",0) <= 60):
                joined = dict(l, text=t + tail["text"])
                out = [joined if x is l else x for x in out]
                if id(l) not in seen:
                    out.append(joined)
                seen.add(id(l))
        if id(l) not in seen and any(k in t for k in keys):
            seen.add(id(l)); out.append(l)
    return out


# ------------------------------------------- payment ledger (3.1) --
LEDGER_STATES = ("none", "reserved", "submitted_pending_verify",
                 "unknown_result", "notification_determined", "not_sent")


def new_ledger(round_id=None, room=None, account=None):
    return {"round_id": round_id, "room": room, "account": account,
            "state": "none", "amount": None, "currency": None,
            "history": []}


def ledger_can_pay(ledger):
    return bool(ledger) and ledger.get("state") in ("none", "not_sent")


def _transition(ledger, state, event, **kw):
    out = copy.deepcopy(ledger)
    prior = out.get("state")
    out["state"] = state
    out.update(kw)
    out.setdefault("history", []).append(
        {"event": event, "state": state, "prior_state": prior, **kw})
    return out


def ledger_reserve(ledger, amount, currency):
    if not ledger_can_pay(ledger) or amount != MAX_AMOUNT \
            or currency not in ("diamond", "coin"):
        return ledger, False
    return _transition(ledger, "reserved", "reserve",
                       amount=amount, currency=currency), True


def ledger_mark_submitted(ledger):
    if ledger.get("state") != "reserved":
        return ledger, False
    return _transition(ledger, "submitted_pending_verify", "submitted"), True


def ledger_mark_unknown(ledger):
    if ledger.get("state") not in ("reserved", "submitted_pending_verify"):
        return ledger, False
    return _transition(ledger, "unknown_result", "result_unknown"), True


def ledger_mark_not_sent(ledger, explicit_evidence=False):
    if ledger.get("state") != "reserved":
        return ledger, False
    if not explicit_evidence:
        return ledger_mark_unknown(ledger)
    return _transition(ledger, "not_sent", "explicitly_not_sent"), True


def ledger_apply_notification(ledger, outcome):
    """Notification determination; the original state is preserved in
    history/prior_state and a not-paid outcome never re-pays."""
    if ledger.get("state") not in ("submitted_pending_verify",
                                   "unknown_result"):
        return ledger, False
    if outcome not in ("paid", "not_paid"):
        return ledger, False
    return _transition(ledger, "notification_determined",
                       "notification", outcome=outcome,
                       prior_state=ledger.get("state")), True


def ledger_apply_balance_change(ledger, delta):
    """余额下降不作证据 (spec 3.1): balance movement changes nothing."""
    return ledger, False


def normalize_payment_status(status):
    return {
        "confirmed": "submitted_pending_verify",
        "submitted": "submitted_pending_verify",
        "submitted_by_fan_cta": "submitted_pending_verify",
        "reserved": "reserved",
        "unknown": "unknown_result",
        "notification_determined": "notification_determined",
    }.get(status, "unknown_result" if status else "none")


def tap_result_state(result):
    """Classify a tap() return value (Codex 3.2): only an explicit
    dispatched=False / gate_busy proves not-sent; ok=True is
    submitted; timeout / ok=False / anything else is unknown and
    must never be reported as submitted."""
    if isinstance(result, dict):
        if result.get("dispatched") is False or \
                result.get("err") == "gate_busy":
            return "not_sent"
        if result.get("ok") is True:
            return "submitted"
        return "unknown"
    return "unknown"


# Independent persistent store (pure dict transforms; the runner
# persists atomically under a file lock).  Keyed by account + stable
# round; diamond and coin share the one slot.
def ledger_store_key(account, round_id):
    return "%s|%s" % (account or "", round_id or "")


def store_get_ledger(store, account, round_id, room=None):
    led = (store or {}).get(ledger_store_key(account, round_id))
    if isinstance(led, dict) and led.get("state"):
        return copy.deepcopy(led)
    return new_ledger(round_id, room, account=account)


def store_reserve(store, account, round_id, room, amount, currency):
    """Atomic-reserve transform: refuses when the account+round slot
    is already reserved/submitted/unknown in either currency."""
    store = copy.deepcopy(store or {})
    led = store_get_ledger(store, account, round_id, room)
    led, ok = ledger_reserve(led, amount, currency)
    if not ok:
        return store, led, False
    led["account"], led["round_id"], led["room"] = account, round_id, room
    store[ledger_store_key(account, round_id)] = led
    return store, copy.deepcopy(led), True


def store_transition(store, account, round_id, room, outcome,
                     explicit_evidence=False):
    """outcome: submitted / unknown / not_sent / paid / not_paid."""
    store = copy.deepcopy(store or {})
    led = store_get_ledger(store, account, round_id, room)
    if outcome == "submitted":
        led, ok = ledger_mark_submitted(led)
    elif outcome == "unknown":
        led, ok = ledger_mark_unknown(led)
    elif outcome == "not_sent":
        led, ok = ledger_mark_not_sent(
            led, explicit_evidence=explicit_evidence)
    elif outcome in ("paid", "not_paid"):
        led, ok = ledger_apply_notification(led, outcome)
    else:
        return store, led, False
    if not ok:
        return store, led, False
    led["account"], led["round_id"] = account, round_id
    if room:
        led["room"] = room
    store[ledger_store_key(account, round_id)] = led
    return store, copy.deepcopy(led), True


# -------------------------------------- bag-tap counter (3.4) --
def bag_tap_key(account, room):
    return "%s|%s" % (account or "", room or "")


def bag_tap_reserve(store, account, room, draw_epoch=None, now=None, phase=None):
    """Reserve one bag-icon tap against the persistent per
    account+round counter (first open, slot change, task refill and
    verify reopen all share it; re-entry never resets).  The 7th tap
    is refused.  A stored draw in the past with a clearly different
    new draw starts the next round's counter."""
    store = copy.deepcopy(store or {})
    # Verify reopen gets its own budget (max 3 center taps): joining
    # taps reaching 6 must not block post-join verification
    # (2026-12-29 xiaoxiao101 verify swallowed 4x then limit refused).
    _limit = 3 if phase == "verify" else MAX_BAG_TAPS
    key = bag_tap_key(account, room) + ("|verify" if phase == "verify" else "")
    rec = store.get(key) or {"count": 0, "draw_epoch": None,
                             "room": room, "account": account}
    # 2026-12-29根治: 计数认轮次。旧轮开奖已过/新轮开奖明显不同=新轮清零;
    # 未绑轮次的计数过期(180秒无更新)清零, 不许永久拦截下一轮第一下。
    _old_draw = rec.get("draw_epoch")
    _upd = rec.get("updated_at")
    if now is not None and _old_draw and now > float(_old_draw) + 30:
        rec = {"count": 0, "draw_epoch": draw_epoch,
               "room": room, "account": account}
    elif draw_epoch and _old_draw and \
            abs(float(draw_epoch) - float(_old_draw)) > 90:
        rec = {"count": 0, "draw_epoch": draw_epoch,
               "room": room, "account": account}
    elif not _old_draw and now is not None and _upd and \
            now - float(_upd) > 180:
        rec = {"count": 0, "draw_epoch": draw_epoch,
               "room": room, "account": account}
    if draw_epoch and not rec.get("draw_epoch"):
        rec["draw_epoch"] = draw_epoch
    # 2026-12-29漏轮修: 发现阶段点满6次后记队列离开, 返房参加是新一轮
    # 尝试, 不能被发现阶段计数永久拒绝(旭旭宝宝20:34返房拒第7下丢轮)。
    # 距上次点按>=90秒且本轮未开奖=新尝试, 预算清零; 同一尝试内点按
    # 间隔远小于90秒, 仍受合计6次上限。
    if (int(rec.get("count", 0)) >= _limit and now is not None
            and _upd and now - float(_upd) >= 90
            and (not rec.get("draw_epoch") or float(rec["draw_epoch"]) > now)):
        rec = {"count": 0, "draw_epoch": draw_epoch or rec.get("draw_epoch"),
               "room": room, "account": account}
    if int(rec.get("count", 0)) >= _limit:
        store[key] = rec
        return store, rec, False
    rec["count"] = int(rec.get("count", 0)) + 1
    rec["updated_at"] = now
    store[key] = rec
    return store, copy.deepcopy(rec), True


def bag_tap_bind_draw(store, account, room, draw_epoch, now=None):
    store = copy.deepcopy(store or {})
    key = bag_tap_key(account, room)
    rec = store.get(key)
    if rec is None:
        rec = {"count": 0, "draw_epoch": draw_epoch,
               "room": room, "account": account}
    elif draw_epoch and rec.get("draw_epoch") and \
            abs(float(draw_epoch) - float(rec["draw_epoch"])) > 90:
        rec = {"count": 0, "draw_epoch": draw_epoch,
               "room": room, "account": account}
    elif draw_epoch:
        rec["draw_epoch"] = draw_epoch
    store[key] = rec
    return store, copy.deepcopy(rec)


# ------------------------------------------------------------ 3.2 --
_NEGATIONS = ("未参与成功", "未达成", "未完成", "未参与", "参与未成功")
_FAN_LABEL = re.compile(
    r"点亮粉丝团|加入粉丝团并点亮|加入粉丝团|点亮粉丝灯牌|"
    r"点亮粉丝团灯牌|点亮灯牌|加入购物粉丝团")
_COMMENT_LABEL = re.compile(r"发送评论|发表评论")
_CHAT_MARKERS = ("加入了直播间", "说点什么", "说些什么", "大家说",
                 "超级福袋助手")


def is_trio_room(room):
    return bool(room) and any(x in str(room) for x in TRIO_ROOMS)


def _both_sentences_close(task_area_lines):
    rows = [l for l in (task_area_lines or ()) if isinstance(l, dict)]
    ys_done = [l.get("y", 0) for l in rows
               if "任务已完成" in str(l.get("text", ""))]
    ys_wait = [l.get("y", 0) for l in rows
               if "等待开奖" in str(l.get("text", ""))]
    if not ys_done or not ys_wait:
        return False
    return min(abs(a - b) for a in ys_done for b in ys_wait) <= 60


def _row_status(rows, label_re, other_re):
    """Status bound to one task row: 已达成 in the label's own line,
    or in a status-only line at the same y (±15) to its right.  One
    已达成 can never serve both tasks, and a status on another row
    (Chen Ze y600/730/839) does not bind."""
    for row in rows:
        text = str(row.get("text", ""))
        if not label_re.search(text):
            continue
        if "未达成" in text:
            return False
        if "已达成" in text and not other_re.search(
                text.split("已达成")[0].split(label_re.search(text).group(0))[-1]):
            return True
        for s in rows:
            st = str(s.get("text", "")).strip()
            if st in ("已达成", "未达成") and \
                    s.get("x", 0) > row.get("x", 0) and \
                    abs(s.get("y", 0) - row.get("y", 0)) <= 15:
                return st == "已达成"
    return False


def decide_join_confirmation(room, task_area_text, chat_text=None,
                             full_text=None, task_area_lines=None):
    """Join confirmation over the complete task area only; chat rows
    are excluded even when they fall below the panel anchor.  Trio:
    comment and fan items each bound to their own 已达成.  Other
    hosts: 任务已完成 + 等待开奖 as one banner, any negation vetoes."""
    rows = [l for l in (task_area_lines or ()) if isinstance(l, dict)
            and not any(k in str(l.get("text", ""))
                        for k in _CHAT_MARKERS)]
    task = task_area_text or ""
    if rows:
        task = " ".join(str(l.get("text", "")) for l in rows)
    trio = is_trio_room(room)
    negated = any(k in task for k in _NEGATIONS)
    if rows:
        fan_done = _row_status(rows, _FAN_LABEL, _COMMENT_LABEL)
        comment_done = _row_status(rows, _COMMENT_LABEL, _FAN_LABEL)
    else:
        # Text-only: each task needs its own 已达成 token; a single
        # token shared across both labels binds neither.
        fan_m = re.search(
            r"(?:点亮粉丝团|加入粉丝团并点亮|加入粉丝团|点亮粉丝灯牌|"
            r"点亮粉丝团灯牌|点亮灯牌|加入购物粉丝团)\s*已达成", task)
        com_m = re.search(r"(?:发送评论|发表评论)([^未]{0,16}?)已达成", task)
        if com_m and _FAN_LABEL.search(com_m.group(1)):
            com_m = None    # the 已达成 belongs to the fan row
        fan_done = bool(fan_m)
        comment_done = bool(com_m)
        if fan_m and com_m and fan_m.span() == com_m.span():
            fan_done = comment_done = False
    if trio:
        confirmed = fan_done and comment_done and not negated
        return {"confirmed": confirmed, "trio": True,
                "reason": ("trio_both_items_fully_achieved" if confirmed
                           else "trio_needs_comment_and_fan_both_"
                                "achieved_no_negation"),
                "fan_done": fan_done, "comment_done": comment_done,
                "negated": negated}
    both = "任务已完成" in task and "等待开奖" in task
    if both and task_area_lines is not None:
        both = _both_sentences_close(rows)
    confirmed = both and not negated
    return {"confirmed": confirmed, "trio": False,
            "reason": ("task_area_both_sentences" if confirmed else
                       "needs_task_completed_and_waiting_draw_in_task_area"),
            "fan_done": fan_done, "comment_done": comment_done,
            "negated": negated}


def join_confirmed_new(room, task_area_text, chat_text=None, full_text=None,
                       task_area_lines=None):
    return decide_join_confirmation(
        room, task_area_text, chat_text, full_text,
        task_area_lines=task_area_lines)["confirmed"]


def decide_shopping_fan_click(buttons):
    """Only the annotated bottom big button 加入购物粉丝团并关注/
    并点亮主播 may be tapped; the upper task row never counts."""
    matches = []
    for btn in buttons or ():
        if not isinstance(btn, dict):
            continue
        text = _button_text(btn)
        area = btn.get("area") or btn.get("position")
        if area in ("task_row", "upper", "panel_row"):
            continue
        if area != "bottom_cta" and btn.get("_join_kind") != "fan_shop":
            continue
        if "加入购物粉丝团" not in text:
            continue
        if "并关注" not in text and "并点亮" not in text:
            continue
        matches.append(btn)
    if not matches:
        return None
    deduped = []
    for btn in sorted(matches, key=lambda b: b.get("y", 0), reverse=True):
        if any(abs(btn.get("y", 0) - kept.get("y", 0)) <= 15
               for kept in deduped):
            continue
        deduped.append(btn)
    return deduped[0]


def decide_post_join_action(confirmed, readable=True, draw_epoch=None,
                            now=None):
    guard_until = draw_epoch + 10 if draw_epoch else None
    if confirmed:
        return {"action": "guard_until_draw_plus_10s",
                "guard_until": guard_until, "confirmed": True,
                "rejoin": False, "repay": False, "leave_early": False,
                "verify_required": True,
                "reason": "confirmed_guard_to_cleanup"}
    return {"action": "guard_until_draw_plus_10s_record_unconfirmed",
            "guard_until": guard_until, "confirmed": False,
            "rejoin": False, "repay": False, "leave_early": False,
            "verify_required": True,
            "reason": "unconfirmed_or_unreadable_guard_no_repeat"
            if readable else
            "unreadable_record_unconfirmed_guard_no_repeat"}

def bag_tap_refund(store, account, room):
    """Wrong page (redpacket/discount/popup) does not burn bag budget."""
    store = copy.deepcopy(store or {})
    key = bag_tap_key(account, room)
    rec = store.get(key)
    if rec:
        rec["count"] = max(0, int(rec.get("count", 0)) - 1)
        store[key] = rec
    return store

def bag_tap_new_attempt(store, account, room, draw_epoch=None, now=None):
    """Re-entry / new open_panel attempt gets a fresh 6-tap budget."""
    store = copy.deepcopy(store or {})
    key = bag_tap_key(account, room)
    rec = store.get(key) or {"room": room, "account": account}
    rec["count"] = 0
    if draw_epoch:
        rec["draw_epoch"] = draw_epoch
    rec["updated_at"] = now
    store[key] = rec
    return store
