# -*- coding: utf-8 -*-
"""2026-12-31陈伯钻石福袋面板回放: 背景宣传苹果/平板不算本轮奖品,
真福袋面板不被open_panel关掉换红包槽记panelfail。"""
import ast, pathlib, re
_here = pathlib.Path(__file__).resolve().parent
_src_path = _here / "runner.py"
if not _src_path.exists():
    _src_path = _here.parent / "runner.py"
src = _src_path.read_text(encoding="utf-8")
tree = ast.parse(src)
want = {"ocr_fix", "normalize_prize_text", "is_target_prize", "classify_panel",
        "is_diamond_bag", "prize_segment", "explicit_non_target_product"}
ns = {"re": re, "EXPLICIT_NON_TARGET_PRODUCTS": ()}
for n in tree.body:
    if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "_ACCESSORY_RE":
        exec(compile(ast.Module([n], []), "x", "exec"), ns)
for n in tree.body:
    if isinstance(n, ast.FunctionDef) and n.name in want:
        exec(compile(ast.Module([n], []), "x", "exec"), ns)
cp, db = ns["classify_panel"], ns["is_diamond_bag"]

promo = ("限时抽奖 陈伯的开荒之旅 参与方式 点击下方下载游戏 "
         "苹果18Pro max 幸运抽奖 小米平板 先到先得 ")
diamond = promo + ("福袋 160400人已参加 02:14 总1000钻石 倒计时 1个福袋 "
                   "参与条件 发送评论 么么哒16888夜宵 未达成 去发表评论")
assert db(diamond) is True
assert cp(diamond, promo, "陈伯(全能王)") == "nontarget"

phone = ("福袋 74213人已参加 06:48 苹果18pro一台> 倒计时 2个福袋 参与条件 "
         "发送评论 点点关注+价值1万元苹果手机 未达成 加入粉丝团 未达成 去发表评论")
assert db(phone) is False
assert cp(phone, phone, "旭旭宝宝") == "target"

pool = "超级福袋 福袋奖品 iPhone 17 Pro Max 总10000钻石 10个福袋 人已参加 参与条件 去发表评论 会员红包"
assert db(pool) is False
assert cp(pool, "福袋奖品 iPhone 17 Pro Max 总10000钻石", "陈泽") == "target"

assert cp("福袋奖品 总10000钻石 10个福袋", "福袋奖品 总10000钻石", "旭旭宝宝") == "uncertain"
assert 'not any(k in txt for k in ("去发表评论", "参与条件", "人已参加", "超级福袋", "福袋奖品"))' in src
print("diamond panel replay: PASS")
