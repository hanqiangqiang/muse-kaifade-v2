# -*- coding: utf-8 -*-
"""2026-12-23/24粉丝团底部1钻CTA、统一支付门与核验重开回归。不连接手机。"""
import ast
import pathlib
import re
import types

HERE = pathlib.Path(__file__).resolve().parent
SRC = (HERE / "runner.py").read_text(encoding="utf-8")
TREE = ast.parse(SRC)

# 只执行纯函数，避免 runner import 时创建运行态目录/读取设备配置。
PURE_NAMES = {
    "panel", "texts", "btn_kind", "join_button_kind", "panel_pending_tasks",
    "task_buttons", "choose_join_btn", "diamond_fee", "coin_fee",
    "payment_decision", "fan_paid_cta_decision", "join_confirmed",
}
PURE_FUNCS = [n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name in PURE_NAMES]
NS = {
    "re": re,
    "JOIN_KEYS": ["一键发表评论", "去发表评论", "一键参与", "参与抽奖", "立即参与",
                  "加入粉丝团", "点亮粉丝灯牌", "点亮粉丝团", "加入粉丝团并点亮",
                  "点亮灯牌", "点亮粉丝团灯牌"],
    "FAN_KEYS": ["加入粉丝团", "点亮粉丝团", "点亮粉丝灯牌", "点亮灯牌", "加入购物粉丝团"],
    "COMMENT_KEYS": ["一键发表评论", "去发表评论", "发送评论", "发表评论"],
}
exec(compile(ast.Module(PURE_FUNCS, []), "runner.py", "exec"), NS)

# 模拟12-23三人房面板：任务行未达成，另有位于更下方的底部付费CTA。
def row(text, x=360, y=600):
    return {"text": text, "x": x, "y": y}

pending = {
    "lines": [
        row("超级福袋", y=450),
        row("参与条件", y=520),
        row("点亮粉丝团", x=220, y=700),
        row("未达成", x=600, y=700),
        row("加入粉丝团（1钻石）", y=1320),
        row("发送评论", y=1400),
        row("未达成", x=600, y=1400),
    ]
}
buttons = NS["task_buttons"](pending)
cta = next(b for b in buttons if NS["join_button_kind"](b) == "fan_paid")
assert cta["text"] == "加入粉丝团（1钻石）"
assert NS["fan_paid_cta_decision"](cta) == ("pay", 1)

# 点过条件行fan后，底部CTA仍是另一个动作，可被选中；CTA点过后不得重复。
normal_fan = next(b for b in buttons if NS["join_button_kind"](b) == "fan")
assert NS["choose_join_btn"](buttons, set(), 120) is normal_fan
assert NS["choose_join_btn"](buttons, {"fan"}, 120) is cta
assert NS["choose_join_btn"](buttons, {"fan", "fan_paid"}, 120) is not cta

# >1钻拒绝；金额不清拒绝；已经付过钻或抖币则拒绝第二笔。
for label, expected in (("加入粉丝团（2钻石）", ("stop", 2)),
                        ("加入粉丝团（?钻石）", ("unknown", None)),
                        ("加入粉丝团（钻石）", ("unknown", None))):
    sample = dict(row(label, y=1320), _join_kind="fan_paid")
    assert NS["fan_paid_cta_decision"](sample) == expected, (label, NS["fan_paid_cta_decision"](sample))
assert NS["fan_paid_cta_decision"](cta, paid_diamond=1) == ("stop", 1)
assert NS["fan_paid_cta_decision"](cta, paid_coin=1) == ("stop", 1)

# 已达成即使旧CTA文字仍残留，也不返回付费CTA，不重复加入/扣费。
completed = {
    "lines": [
        row("超级福袋", y=450), row("参与条件", y=520),
        row("点亮粉丝团", x=220, y=700), row("已达成", x=600, y=700),
        row("加入粉丝团（1钻石）", y=1320),
    ]
}
assert not any(NS["join_button_kind"](b) == "fan_paid" for b in NS["task_buttons"](completed))
assert NS["choose_join_btn"]([cta], {"fan", "fan_paid"}, 120) is None

# 所有房间统一同一支付门：单轮只允许一种币的一笔<=1支付，trio不再豁免。
pay = NS["payment_decision"]
assert pay(1, None) == "pay"
assert pay(None, 1) == "pay"
assert pay(2, None, trio=True) == "stop"
assert pay(None, 2, trio=True) == "stop"
assert pay(1, 1) == "stop"  # 双币种同屏金额不明确
assert pay(None, 1, paid_diamond=1) == "stop"
assert pay(1, None, paid_coin=1) == "stop"
assert pay(None, None) is None

# 核验判定样本：三人会员红包与普通福袋都必须识别为目标面板；确认门仍要求任务全达成。
VERIFY_NAMES = {"verification_view", "reopen_panel_verify"}
VERIFY_FUNCS = [n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name in VERIFY_NAMES]
trio = {
    "lines": [
        row("福袋 106314人已参加", y=500), row("参与条件", y=560),
        row("发送评论：点点关注 未达成", y=650), row("点亮粉丝团 未达成", y=700),
        row("去发表评论", y=760), row("02:00后开奖", y=800),
    ]
}
normal_bag = {
    "lines": [row("超级福袋", y=450), row("福袋奖品 iPhone 17", y=520),
              row("参与条件", y=600), row("02:00后开奖", y=650)]
}

class Clock:
    def __init__(self):
        self.now = 1000.0
    def time(self):
        return self.now
    def sleep(self, seconds):
        self.now += seconds

# 驱动重开流程：关面板后先出现一帧unknown，随后回到直播间；点原槽位后
# 先出现一帧unknown，再读到同一目标面板。复读不追加盲点，最终仍过同轮倒计时门。
clock = Clock()
room_visible = {"lines": [row("02:00", x=150, y=235), row("说点什么", x=360, y=1400)]}
initial = {"lines": [row("X", x=650, y=600), *normal_bag["lines"]]}
reopened = {"lines": [row("X", x=650, y=600), *normal_bag["lines"]]}
frames = iter([
    {"lines": [row("加载中", y=500)]},  # close tap后瞬时OCR不明
    room_visible,
    {"lines": [row("加载中", y=500)]},  # open tap后瞬时OCR不明
    reopened,
])
taps = []
VERIFY_NS = {
    "time": types.SimpleNamespace(time=clock.time, sleep=clock.sleep),
    "LAST_PANEL_SLOT": (150, 255),
    "room_frame": lambda room, d: d,
    "find_cd": lambda d: (120 if any("02:00后开奖" in x["text"] for x in d.get("lines", [])) else
                         60 if any("01:00后开奖" in x["text"] for x in d.get("lines", [])) else None),
    "_ROUND": types.SimpleNamespace(get=lambda: None),
    "load_possibly_joined": lambda: {},
    "verification_view": None,
    "is_live_list": lambda d: False,
    "panel": NS["panel"],
    "texts": NS["texts"],
    "popup_kind": lambda text: None,
    "icon_hits": lambda d: [x for x in d.get("lines", []) if 150 < x.get("y", 0) < 300 and x.get("x", 0) < 300],
    "icon_candidates": lambda hits: [(150, 255)],
    "tap": lambda x, y: taps.append((x, y)),
    "ocr_safe": lambda: next(frames, None),
    "alog": lambda *a, **k: None,
    "diag_shot": lambda *a, **k: None,
    "close_popup": lambda room, d: d,
}
exec(compile(ast.Module(VERIFY_FUNCS, []), "runner.py", "exec"), VERIFY_NS)
VERIFY_NS["verification_view"] = VERIFY_NS["verification_view"]
assert VERIFY_NS["verification_view"](trio, "陈泽") == "target_panel"
assert VERIFY_NS["verification_view"](normal_bag, "国岳") == "target_panel"
assert VERIFY_NS["reopen_panel_verify"]("国岳", initial) == reopened
# 重开样例同轮通过，且只执行一次关面板和一次原槽位重开。
assert taps == [(650, 600), (150, 255)], taps

# 同样的入口若重开倒计时已变成另一轮，必须拒绝；确认门不被放宽。
clock2 = Clock()
frames2 = iter([room_visible, {"lines": [row("02:00", y=235), row("说点什么", y=1400)]},
                {"lines": [row("超级福袋", y=450), row("福袋奖品 iPhone 17", y=520),
                           row("参与条件", y=600), row("01:00后开奖", y=650)]}])
VERIFY_NS2 = dict(VERIFY_NS)
VERIFY_NS2.update({
    "time": types.SimpleNamespace(time=clock2.time, sleep=clock2.sleep),
    "ocr_safe": lambda: next(frames2, None),
    "tap": lambda *a: None,
    "diag_shot": lambda *a, **k: None,
})
exec(compile(ast.Module(VERIFY_FUNCS, []), "runner.py", "exec"), VERIFY_NS2)
assert VERIFY_NS2["reopen_panel_verify"]("国岳", initial) is None

# 任务未全部达成不能被当成参加成功；全部达成的原门仍通过。
pending_txt = "参与条件 发送评论：点点关注 未达成 点亮粉丝团 已达成"
done_txt = "参与条件 发送评论：点点关注 已达成 点亮粉丝团 已达成"
assert NS["join_confirmed"](pending_txt, pending_txt, pending_txt.split()) is False
assert NS["join_confirmed"](done_txt, done_txt, done_txt.split()) is True

print("fan payment + CTA no-repeat + trio cap + verification retry/gate regression: PASS")
