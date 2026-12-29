# -*- coding: utf-8 -*-
"""底部粉丝团CTA支付链集成回归：预落盘必须早于CTA点击；拒付样本零点击。"""
import os
import sys
import tempfile
import time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import runner as R

TMP = tempfile.mkdtemp(prefix="fan-payment-flow-")
R.STATE_DIR = TMP
R.POSSIBLY_JOINED_PATH = os.path.join(TMP, "possibly_joined.json")
R.LOG_DIR = TMP
R.SHOT_DIR = TMP
R.CFG.update({"mode": "live", "join_at_s": 180, "return_lead_s": 180})


def line(text, x=360, y=600):
    return {"text": text, "x": x, "y": y}


def panel(cta_text):
    return {"lines": [
        line("超级福袋 福袋奖品 iPhone 17 02:00后开奖", y=450),
        line("参与条件", y=550),
        line("点亮粉丝团", x=220, y=700),
        line("未达成", x=600, y=700),
        line(cta_text, y=1320),
    ]}


def run_case(cta_text, frames):
    events, alerts = [], []
    ctx_token = R._ROUND.set({"round_id": "fan-payment-test"})
    old = {
        "load_possibly_joined": R.load_possibly_joined,
        "save_possibly_joined": R.save_possibly_joined,
        "room_frame": R.room_frame,
        "ocr_safe": R.ocr_safe,
        "reopen_panel_verify": R.reopen_panel_verify,
        "tap": R.tap,
        "stay": R.stay,
        "alog": R.alog,
        "_alert": R._alert,
        "diag_shot": R.diag_shot,
        "_patrol_sleep": R._patrol_sleep,
        "_patrol_remaining": R._patrol_remaining,
        "first_action_prize_gate": R.first_action_prize_gate,
        "save_queue": R.save_queue,
        "time_sleep": R.time.sleep,
        "random_uniform": R.random.uniform,
        "find_cd": R.find_cd,
        "anchored_secs": R.anchored_secs,
        "_PATROL_CUTOFF": R._PATROL_CUTOFF,
    }
    try:
        R.load_possibly_joined = lambda: {}
        def save(room, prize, draw_epoch, state="possibly_joined", paid_total=None, coin_paid_total=None):
            events.append(("save", state, paid_total, coin_paid_total))
            return True
        R.save_possibly_joined = save
        R.room_frame = lambda room, d: d
        frame_iter = iter(frames)
        R.ocr_safe = lambda: next(frame_iter, None)
        R.reopen_panel_verify = lambda room, d: d
        R.tap = lambda x, y: events.append(("tap", x, y))
        R.stay = lambda *a, **k: "offline-test-stay"
        R.alog = lambda *a, **k: None
        R._alert = lambda kind, **fields: alerts.append((kind, fields))
        R.diag_shot = lambda *a, **k: None
        R._patrol_sleep = lambda seconds: None
        R._patrol_remaining = lambda: None
        R.first_action_prize_gate = lambda *a, **k: None
        R.save_queue = lambda: None
        R.time.sleep = lambda seconds: None
        R.random.uniform = lambda a, b: 0
        R.find_cd = lambda d: 120
        R.anchored_secs = lambda secs, draw, now: (secs, False)
        R._PATROL_CUTOFF = [None]
        R.stats["rounds"][:] = []
        R.stats["joined"] = 0
        R.stats["join_remaining"][:] = []
        R.queue[:] = []
        result = R._join_panel_inner("陈泽", panel(cta_text), 120, "iPhone 17")
        return result, events, alerts
    finally:
        R._ROUND.reset(ctx_token)
        R.load_possibly_joined = old["load_possibly_joined"]
        R.save_possibly_joined = old["save_possibly_joined"]
        R.room_frame = old["room_frame"]
        R.ocr_safe = old["ocr_safe"]
        R.reopen_panel_verify = old["reopen_panel_verify"]
        R.tap = old["tap"]
        R.stay = old["stay"]
        R.alog = old["alog"]
        R._alert = old["_alert"]
        R.diag_shot = old["diag_shot"]
        R._patrol_sleep = old["_patrol_sleep"]
        R._patrol_remaining = old["_patrol_remaining"]
        R.first_action_prize_gate = old["first_action_prize_gate"]
        R.save_queue = old["save_queue"]
        R.time.sleep = old["time_sleep"]
        R.random.uniform = old["random_uniform"]
        R.find_cd = old["find_cd"]
        R.anchored_secs = old["anchored_secs"]
        R._PATROL_CUTOFF = old["_PATROL_CUTOFF"]


# 初次点击条件行后，第二次选择底部CTA；状态额度写入必须紧邻且早于CTA点按。
d0 = panel("加入粉丝团（1钻石）")
d1 = panel("加入粉丝团（1钻石）")
d2 = {"lines": [
    line("超级福袋 福袋奖品 iPhone 17 02:00后开奖", y=450),
    line("任务已完成 等待开奖", y=550),
    line("点亮粉丝团 已达成", y=700),
    line("发送评论 已达成", y=760),
]}
result, events, alerts = run_case("加入粉丝团（1钻石）", [d1, d2])
assert result is True, (result, events, alerts)
cta_tap_index = next(i for i, e in enumerate(events) if e[0] == "tap" and e[2] == 1320)
assert events[cta_tap_index - 1][0:3] == ("save", "possibly_joined", 1), events
assert any(k == "payment_made" and f.get("room") == "陈泽" and f.get("diamond") == 1
           for k, f in alerts), alerts
assert sum(1 for e in events if e[0] == "tap" and e[2] == 1320) == 1

# >1钻与金额无法识别：不点条件行，更不点底部CTA；必须记录对应告警。
for cta, alert_kind in (("加入粉丝团（2钻石）", "payment_over_limit"),
                         ("加入粉丝团（?钻石）", "payment_amount_unknown")):
    result, events, alerts = run_case(cta, [])
    assert result is False, (cta, result, events, alerts)
    assert not any(e[0] == "tap" for e in events), (cta, events)
    assert any(k == alert_kind and f.get("room") == "陈泽" for k, f in alerts), (cta, alerts)

print("fan CTA payment flow: 1 diamond pre-write-before-tap + room/amount alert; >1/unclear zero taps: PASS")
