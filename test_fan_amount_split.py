# -*- coding: utf-8 -*-
"""2026-12-26 00:26 旭旭宝宝实测回归: 底部按钮被OCR拆成同排两段
「加入粉丝团」(x=295,y=1363) + 「(1钻石)」(x=428,y=1363),
旧代码只拿前半段判金额 -> payment_amount_unknown 拦截没付。
修法: task_buttons 组装 fan_paid CTA 时合并同排右侧金额碎片,
金额门不变(明确1钻才付, >1停, 无金额仍不明)。不连接手机。"""
import ast, pathlib, re
HERE = pathlib.Path(__file__).resolve().parent
TREE = ast.parse((HERE / "runner.py").read_text(encoding="utf-8"))
PURE = {"panel", "texts", "btn_kind", "join_button_kind", "panel_pending_tasks",
        "task_buttons", "choose_join_btn", "diamond_fee", "coin_fee",
        "payment_decision", "fan_paid_cta_decision"}
NS = {"re": re,
      "JOIN_KEYS": ["一键发表评论", "去发表评论", "一键参与", "参与抽奖", "立即参与",
                    "加入粉丝团", "点亮粉丝灯牌", "点亮粉丝团", "加入粉丝团并点亮",
                    "点亮灯牌", "点亮粉丝团灯牌"],
      "FAN_KEYS": ["加入粉丝团", "点亮粉丝团", "点亮粉丝灯牌", "点亮灯牌", "加入购物粉丝团"],
      "COMMENT_KEYS": ["一键发表评论", "去发表评论", "发送评论", "发表评论"]}
exec(compile(ast.Module([n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name in PURE], []), "runner.py", "exec"), NS)

def row(text, x=360, y=600):
    return {"text": text, "x": x, "y": y}

def panel_lines(cta_rows):
    # 00:26:07 原始OCR关键行: 评论已达成, 粉丝团未达成, 底部红色按钮
    return {"lines": [
        row("福袋", y=779), row("203078人已参加", y=827),
        row("参与条件", x=119, y=1075),
        row("发送评论：点点关注+价值1万元苹果手机", x=288, y=1126),
        row("已达成", x=621, y=1126),
        row("加入粉丝团", x=123, y=1170),
        row("未达成", x=621, y=1169),
        *cta_rows,
    ]}

def cta_of(d):
    btns = NS["task_buttons"](d)
    ctas = [b for b in btns if NS["join_button_kind"](b) == "fan_paid"]
    assert len(ctas) == 1, btns
    return ctas[0]

# 1) 实测拆分形态: 同排两段 -> 合并后明确1钻, 允许付
cta = cta_of(panel_lines([row("加入粉丝团", x=295, y=1363), row("(1钻石)", x=428, y=1363)]))
assert "1钻石" in cta["text"], cta
assert NS["fan_paid_cta_decision"](cta) == ("pay", 1), cta
# 点过任务行后选中的应是底部CTA
btns = NS["task_buttons"](panel_lines([row("加入粉丝团", x=295, y=1363), row("(1钻石)", x=428, y=1363)]))
chosen = NS["choose_join_btn"](btns, {"fan", "comment"}, 52)
assert chosen is not None and NS["join_button_kind"](chosen) == "fan_paid", btns

# 2) 拆分但金额>1: 合并后仍拦截, 不付
cta5 = cta_of(panel_lines([row("加入粉丝团", x=295, y=1363), row("(5钻石)", x=428, y=1363)]))
assert NS["fan_paid_cta_decision"](cta5) == ("stop", 5), cta5

# 3) 只有标签没有金额碎片: 仍判不明, 不付(原安全门不变)
cta0 = cta_of(panel_lines([row("加入粉丝团", x=295, y=1363)]))
assert NS["fan_paid_cta_decision"](cta0) == ("unknown", None), cta0

# 4) 金额碎片不在同一排(别的行): 不许乱合并
cta_far = cta_of(panel_lines([row("加入粉丝团", x=295, y=1363), row("(1钻石)", x=428, y=1500)]))
assert NS["fan_paid_cta_decision"](cta_far) == ("unknown", None), cta_far

# 5) 已付过一笔: 合并出1钻也不许第二笔
assert NS["fan_paid_cta_decision"](cta, paid_diamond=1) == ("stop", 1)

print("fan CTA amount split-row merge regression: PASS")
