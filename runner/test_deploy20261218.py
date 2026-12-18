# -*- coding: utf-8 -*-
"""2026-12-18合批部署离线测试 A-E, 纯函数/静态, 不碰手机不碰正式state。"""
import ast, pathlib, re, sys, time
here = pathlib.Path(__file__).parent
sys.path.insert(0, str(here))
import coord
rk = lambda x: coord.strict_room_key(x)
now = time.time()
# A 变体/仿冒/潮爸变体用户确认放行
assert coord.followed_known(rk, "贾乃亮12.18早.", ["贾乃亮"]) is True
assert coord.followed_known(rk, "贾乃亮12.1...", ["贾乃亮"]) is True
assert coord.followed_known(rk, "贾乃亮同款店", ["贾乃亮"]) is False
assert coord.followed_known(rk, "贾乃亮早", ["贾乃亮"]) is True  # 核心名变体放宽
assert coord.followed_known(rk, "陈伯(全能王)", ["陈伯"]) is True
assert coord.followed_known(rk, "潮爸老刘间", ["潮爸老刘"]) is True
assert coord.followed_known(rk, "1218·潮爸老刘", ["潮爸老刘"]) is True
assert coord.followed_known(rk, "潮爸老刘同款店", ["潮爸老刘"]) is False
assert coord.followed_known(rk, "1218潮爸老刘同款店", ["潮爸老刘"]) is False
# 核心名变体放宽(2026-12-18): 核心名匹配关注名单即放行, 同款/旗舰/店仿冒仍拦
assert coord.followed_known(rk, "刘媛媛·海参20.", ["刘媛媛"]) is True
assert coord.followed_known(rk, "刘媛媛·海", ["刘媛媛"]) is True
assert coord.followed_known(rk, "刘媛媛同款店", ["刘媛媛"]) is False
assert coord.followed_known(rk, "刘媛媛旗舰店", ["刘媛媛"]) is False
assert coord.followed_known(rk, "国岳同款店", ["国岳"]) is False
assert coord.followed_known(rk, "国岳旗舰店", ["国岳"]) is False
assert coord.followed_known(rk, "陈三废海参", ["陈三废"]) is True
assert coord.core_match("刘媛媛·海参20.", "刘媛媛") and coord.core_match("贾乃亮早", "贾乃亮")
assert coord.core_match("刘媛媛·海", "刘媛媛·媛之有物")
assert not coord.core_match("国岳同款店", "国岳") and not coord.core_match("国岳", "国岳同款店")
assert coord.same_room_strict("刘媛媛·海参20.", "刘媛媛") and coord.same_room_strict("贾乃亮早", "贾乃亮")
assert not coord.same_room_strict("贾乃亮同款店", "贾乃亮")
print("core variant ok")
# A 双账号100秒 / 普通轮排他
peer = {"ts": now, "guard": {"room": "贾乃亮", "draw_epoch": now + 90}, "queue": [], "claims": []}
a, d, _ = coord.decide(rk, "贾乃亮12.18早.", "iPhone18Pro", now + 90, [], peer, now, double_room=True)
assert a == "join" and "双账号" in d
peer2 = {"ts": now, "guard": {"room": "国岳", "draw_epoch": now + 90},
         "queue": [{"room": "刘媛媛", "prize": "iPhone", "draw": now + 200}], "claims": []}
a, _, _ = coord.decide(rk, "国岳", "iPhone", now + 90, [], peer2, now)
assert a == "skip_other"
# A 让位目标可执行才让位: decide给目标, runner静态含建不了不让位
src = (here / "runner.py").read_text(encoding="utf-8")
assert "建不了不让位" in src and "YIELD_SUPPRESS" in src and "让位接管任务已建" in src
assert '"贾乃亮"' in src.split("FOCUS_ORDER")[1][:200]
assert "qualification_table" in src and "业务告警" in src and "让位60秒后无接管" in src
print("batch A ok")

# B 页面分类回放
tree = ast.parse(src); ns = {"re": re, "CFG": {}}
for _a in ("_ACCESSORY_RE",):
    _n = next(n for n in tree.body if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == _a)
    exec(compile(ast.Module([_n], []), "runner.py", "exec"), ns)
for _f in ("ocr_fix", "normalize_prize_text", "is_target_prize", "classify_panel", "panel_pending_tasks"):
    _n = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == _f)
    exec(compile(ast.Module([_n], []), "runner.py", "exec"), ns)
ns["FAN_KEYS"] = ["加入粉丝团", "点亮粉丝团"]; ns["COMMENT_KEYS"] = ["去发表评论", "发送评论"]
assert ns["classify_panel"]("会员红包 满100钻减20钻 共1份", "", "陈泽") == "discount"
assert ns["classify_panel"]("满50钻减10钻 送礼", "", "旭旭宝宝") == "discount"
assert ns["classify_panel"]("超级福袋 福袋奖品 苹果 05:41 18pro 人已参加", "福袋奖品 苹果 05:41 18pro", "陈泽") == "target"
assert ns["classify_panel"]("福袋奖品 总10000钻石 10个福袋", "福袋奖品 总10000钻石", "旭旭宝宝") == "uncertain"
assert ns["classify_panel"]("会员红包 参与条件 人已参加", "会员红包", "陈泽") == "uncertain"  # 特殊放行默认关
assert ns["classify_panel"]("福袋奖品 洗衣液", "福袋奖品 洗衣液", "陈伯") == "nontarget"
assert ns["panel_pending_tasks"]("加入粉丝团 已达成", ["加入粉丝团 已达成"]) == []
print("batch B ok")

# C 统一入口纯函数
import importlib.util
_spec = importlib.util.spec_from_file_location("maint", here / "maint.py")
maint = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(maint)
ok, _ = maint.pause_decision({"guard": {"room": "x", "draw_epoch": now + 100}}, [], now)
assert not ok
ok, _ = maint.pause_decision({}, [{"draw": now + 200}], now, budget_s=600, return_lead_s=180)
assert not ok  # 已进返房窗口
ok, _ = maint.pause_decision({}, [{"draw": now + 3600}], now, budget_s=600, return_lead_s=180)
assert ok
m = maint.merge_config_patch({"return_lead_s": 120, "focus_rooms": ["a"]},
                             {"return_lead_s": 180, "focus_rooms": ["b"]})
assert m["return_lead_s"] == 120 and m["focus_rooms"] == ["b"]  # 不覆盖120
print("batch C ok")

# D 退房X已优先(静态) + 券弹窗2次失败强停 + 核验避券槽
assert "点退房X" in src and "关2次失败, 强停抖音升级" in src and "COUPON_SLOTS" in src
print("batch D ok")

# E 刷视频门槛 + 秦磊退避共享 + 失败率告警静态
assert "browse_queue_threshold" in src and "补刷延后" in src and "未刷成" in src
assert coord.peer_nobag_until(rk, "秦磊", {"ts": now, "nobag": {rk("秦磊"): now + 600}}, now) > now
assert coord.peer_nobag_until(rk, "秦磊", {"ts": now - 999, "nobag": {rk("秦磊"): now + 600}}, now) == 0
wd = (here / "watchdog.py").read_text(encoding="utf-8")
assert "failure_rate_check" in wd and "act_age > 120" in wd
print("batch E ok")

# OCRv6 无冒号倒计时解析
assert "PP-OCRv6无冒号形态" in src
import re as _re
_cd = _re.compile(r"(?<![\d:：])(\d{1,2})\s*[（(]?\s*(\d{2})\s*[）)]?\s*后开奖")
assert _cd.search("成功参与/01 13 后开奖").groups() == ("01", "13")
assert _cd.search("01 (15) 后开奖").groups() == ("01", "15")
print("ocrv6 find_cd ok")

# 远期队列巡房不干等(2026-12-18 16:42用户)
assert "def patrol_plan" in src and "远期只排队不守房" in src
import re as _re2
_m=_re2.search(r"def patrol_plan.*?\n(?=def queue_str)",src,_re2.S)
_ns={}; exec(_m.group(0),_ns); pp=_ns["patrol_plan"]
assert pp([1000+900],1000,120)==(3,15)   # 远期: 多翻屏+干等封顶15
assert pp([1000+240],1000,120)==(2,15)
assert pp([1000+150],1000,120)==(1,30)   # 近轮: 等到返房时刻
assert pp([1000+100],1000,120)==(1,0)    # 已到返房窗口不干等
assert pp([],1000,120)==(3,15)
print("patrol_plan ok")
