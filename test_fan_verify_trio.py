# -*- coding: utf-8 -*-
"""2026-12-24用户定: 旭旭宝宝/陈泽/陈伯必须参与粉丝团, 点完福袋再点开确认,
让加入粉丝团就加入。确认须评论+粉丝团两项完整已达成。"""
import ast, pathlib, re
HERE = pathlib.Path(__file__).resolve().parent
SRC = (HERE / "runner.py").read_text(encoding="utf-8")
TREE = ast.parse(SRC)
PURE = {"panel", "texts", "btn_kind", "join_button_kind", "panel_pending_tasks",
        "task_buttons", "choose_join_btn", "join_confirmed"}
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
