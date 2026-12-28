# -*- coding: utf-8 -*-
"""2026-12-24用户定: 旭旭宝宝/陈泽/陈伯必须参与粉丝团, 点完福袋再点开确认,
让加入粉丝团就加入。确认须评论+粉丝团两项完整已达成。"""
import ast, pathlib, re
HERE = pathlib.Path(__file__).resolve().parent
SRC = (HERE / "runner.py").read_text(encoding="utf-8")
TREE = ast.parse(SRC)
PURE = {"panel", "texts", "btn_kind", "join_button_kind", "panel_pending_tasks",
        "task_buttons", "choose_join_btn", "join_confirmed",
        "diamond_fee", "payment_decision", "fan_paid_cta_decision",
        "fan_diamond_confirm"}
NS = {"re": re,
      "JOIN_KEYS": ["一键发表评论", "去发表评论", "一键参与", "参与抽奖", "立即参与",
                    "加入粉丝团", "点亮粉丝灯牌", "点亮粉丝团", "加入粉丝团并点亮",
                    "点亮灯牌", "点亮粉丝团灯牌"],
      "FAN_KEYS": ["加入粉丝团", "点亮粉丝团", "点亮粉丝灯牌", "点亮灯牌", "加入购物粉丝团"],
      "COMMENT_KEYS": ["一键发表评论", "去发表评论", "发送评论", "发表评论"]}
exec(compile(ast.Module([n for n in TREE.body
                         if isinstance(n, ast.FunctionDef) and n.name in PURE], []),
             "runner.py", "exec"), NS)
jc, tb, cb = NS["join_confirmed"], NS["task_buttons"], NS["choose_join_btn"]

# 21:31形态: 只读到评论条件已达成, 粉丝团行没读到 -> 三人房不确认, 普通房不变
only_comment = "参与条件 发送评论：点点关注 已达成 100人已参加"
assert jc(only_comment, only_comment, [only_comment], "旭旭宝宝") is False
assert jc(only_comment, only_comment, [only_comment], "国岳") is True
# 两项都已达成 -> 确认
both = "参与条件 发送评论：点点关注 已达成 点亮粉丝团 已达成 100人已参加"
assert jc(both, both, [both], "旭旭宝宝") is True
# 粉丝团未达成 -> 不确认
fan_no = "参与条件 发送评论：点点关注 已达成 点亮粉丝团 未达成"
assert jc(fan_no, fan_no, [fan_no], "陈伯") is False
# 任务已完成字样也不能绕过三人粉丝团确认
assert jc("任务已完成 等待开奖 发送评论 已达成", "", ["任务已完成"], "陈泽") is False

# 核验重开面板出现粉丝团未达成+底部1钻CTA, 评论已点过 -> 补点底部加入粉丝团
def row(text, x=360, y=600): return {"text": text, "x": x, "y": y}
d = {"lines": [row("参与条件", y=500), row("发送评论：点点关注", y=560),
               row("已达成", x=600, y=560), row("点亮粉丝团", y=640),
               row("未达成", x=600, y=640), row("加入粉丝团（1钻石）", y=900)]}
btn = tb(d)
chosen = cb(btn, {"comment"}, secs=100)
assert chosen is not None and NS["join_button_kind"](chosen) == "fan_paid", btn
print("test_fan_verify_trio OK")

# 2026-12-26 23:44陈伯/12-27 00:11旭旭宝宝弹窗形态: 标题确认支付,
# 正文确认一键支付1钻石加入粉丝团吗, 按钮确认并不再提醒/取消。
fdc = NS["fan_diamond_confirm"]
pop = [row("确认支付", x=180, y=680), row("主播设置仅粉丝团成员参与本次福", y=760),
       row("袋，确认一键支付1钻石加入粉丝", y=820), row("团吗", x=120, y=880),
       row("确认并不再提醒", x=380, y=940), row("取消", x=560, y=940),
       row("加入粉丝团（1钻石）", y=1363)]
amt, cbtn = fdc(pop, " ".join(r["text"] for r in pop))
assert amt == 1 and cbtn is not None and cbtn["text"] == "确认并不再提醒", (amt, cbtn)
# 同屏余额/奖池钻数不冒充应付, 只认一键支付句里的数
amt, cbtn = fdc(pop, "钻石余额100 总10000钻石 确认一键支付1钻石加入粉丝团吗 确认并不再提醒")
assert amt == 1 and cbtn is not None, (amt, cbtn)
# 超1钻如实读出交门拦截, 不是看不清
amt, cbtn = fdc(pop, "确认一键支付5钻石加入粉丝团吗 确认并不再提醒")
assert amt == 5 and NS["payment_decision"](amt, None) == "stop", (amt, cbtn)
# 只有标题: 不是粉丝团确认, 不认按钮
assert fdc([row("确认支付", y=680)], "确认支付") == (None, None)
# 正文/按钮只读到一半: 金额或按钮缺一, 调用方停下不点标题
amt, cbtn = fdc(pop[:4], "确认支付 确认一键支付1钻石加入粉丝团吗")
assert amt == 1 and cbtn is None, (amt, cbtn)
amt, cbtn = fdc([row("确认并不再提醒", y=940)], "确认支付 确认并不再提醒")
assert amt is None and cbtn is not None, (amt, cbtn)
# 点亮粉丝团（1钻石）底部按钮同走fan_paid严格1钻门; 5钻被门停
for label, want in (("点亮粉丝团（1钻石）", "pay"), ("点亮粉丝团（5钻石）", "stop"),
                    ("点亮粉丝团", "unknown")):
    d2 = {"lines": [row("参与条件", y=500), row("发送评论：点点关注", y=560),
                    row("已达成", x=600, y=560), row("点亮粉丝团", y=640),
                    row("未达成", x=600, y=640), row(label, y=900)]}
    btn2 = tb(d2)
    chosen2 = cb(btn2, {"comment"}, secs=100)
    assert chosen2 is not None and NS["join_button_kind"](chosen2) == "fan_paid", (label, btn2)
    assert NS["fan_paid_cta_decision"](chosen2)[0] == want, (label, chosen2)
print("test_fan_pay_confirm OK")

# 2026-12-27 21:46陈泽弹窗形态: 正文是"点亮粉丝团"不是"加入粉丝团",
# OCR还把"粉丝 团"拆开; 金额必须认出, 超1钻同样交门拦截
pop2 = [row("确认支付", x=180, y=680), row("仅点亮粉丝团成员可参与本次福", y=760),
        row("袋，确认一键支付1钻石点亮粉丝", y=820), row("团吗", x=120, y=880),
        row("确认并不再提醒", x=380, y=940), row("取消", x=560, y=940),
        row("点亮粉丝团（1钻石）", y=1363)]
amt, cbtn = fdc(pop2, " ".join(r["text"] for r in pop2))
assert amt == 1 and cbtn is not None and cbtn["text"] == "确认并不再提醒", (amt, cbtn)
amt, cbtn = fdc(pop2, "确认支付 仅点亮粉丝团成员可参与本次福 袋，确认一键支付1钻石点亮粉丝 团吗 确认并不再提醒 取消")
assert amt == 1 and cbtn is not None, (amt, cbtn)
amt, cbtn = fdc(pop2, "确认一键支付5钻石点亮粉丝团吗 确认并不再提醒")
assert amt == 5 and NS["payment_decision"](amt, None) == "stop", (amt, cbtn)
amt, cbtn = fdc(pop2, "确认一键支付1钻石吗 确认并不再提醒")
assert amt is None and cbtn is not None, (amt, cbtn)
print("test_fan_dianliang_confirm OK")
