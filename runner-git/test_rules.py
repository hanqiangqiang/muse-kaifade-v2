import ast, pathlib, re
src = pathlib.Path(__file__).with_name("runner.py").read_text(encoding="utf-8")
tree = ast.parse(src)
ns = {"re": re, "ROOM_ALIAS": {"澳门COCC": "澳门COCO", "王都来": "王都归来"}}
for name in ("join_decision", "ocr_fix", "room_key", "is_pseudo_room", "prize_segment", "prize_priority", "pick_queue", "conflict_top", "icon_candidates", "prize_of"):
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    exec(compile(ast.Module([fn], []), "runner.py", "exec"), ns)
f = ns["join_decision"]
assert f(549) == "queue" and f(271) == "queue" and f(270) == "wait" and f(180) == "join" and f(157) == "join" and f(1) == "too_late"
# 非手机跳过正则(与handle_panel同一表达式)
phone = re.compile(r"iPhone|MacBook|苹果\s*1[678]|红米|Redmi|小米|华为|荣耀|OPPO|vivo|三星|Samsung|一加|OnePlus|真我|realme|手机", re.I)
assert phone.search("iPhone17手机") and phone.search("MacBook Pro") and not phone.search("拍立得相机") and not phone.search("洗衣凝珠")
# 伪房名/房名归一去重
assert ns["is_pseudo_room"]("1万") and ns["is_pseudo_room"]("xC.") and not ns["is_pseudo_room"]("陈三废姐弟")
assert ns["room_key"]("陈三废姐弟.") == ns["room_key"]("陈三废姐弟")
assert ns["room_key"]("琦儿12月14...") == ns["room_key"]("琦儿12月14.")
# 守房不退: stay()内无exit_room/key(4)调用(静态检查)
stay = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "stay")
calls = [n.func.id for n in ast.walk(stay) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
assert "exit_room" not in calls and "key" not in calls, calls
# 冷却/去重代码存在
assert "nobag_until[rk] = time.time() + 480" in src and "abs(q[\"draw\"] - (time.time() + secs)) < 90" in src
# 撞时间取舍(2026-12-14 11:29实测: 红米11:29:07 vs 彩虹iPhone17 11:29:36差29秒)
now = 1000000
qs = [{"room": "陈三废姐弟", "prize": "红米Redmi14C", "draw": now + 250},
      {"room": "彩虹夫妇", "prize": "iPhone17", "draw": now + 279},
      {"room": "高芋芋", "prize": "iPhone17", "draw": now + 900}]
assert ns["pick_queue"](qs, now)["room"] == "彩虹夫妇"  # 差<180 iPhone优先于更早的红米
assert ns["pick_queue"](qs[:1], now)["room"] == "陈三废姐弟"  # 无撞时间照常返
far = [{"room": "陈三废姐弟", "prize": "红米", "draw": now + 250},
       {"room": "彩虹夫妇", "prize": "iPhone17", "draw": now + 250 + 180}]
assert ns["pick_queue"](far, now)["room"] == "陈三废姐弟"  # 差>=180不让位
assert ns["conflict_top"](qs, now + 250, "红米Redmi14C")["room"] == "彩虹夫妇"
assert ns["conflict_top"](qs, now + 279, "iPhone17") is None  # 本轮是iPhone不让位
assert ns["conflict_top"](far, now + 250, "红米") is None
assert ns["prize_priority"]("MacBook Pro") == 0 and ns["prize_priority"]("红米14C") == 1
# 防卡死(2026-12-14 12:25停更238秒): 单步超时15秒/找房先回顶部+时限/放弃继续队列
assert "def _req(path, data=None, timeout=15)" in src
assert "find_in_list(room, deadline=q[\"draw\"] - 40)" in src
fil = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "find_in_list")
fil_src = ast.get_source_segment(src, fil)
assert fil_src.index("swipe(360, 500, 360, 1300)") < fil_src.index("list_rooms()")  # 先回顶部
assert "deadline" in fil_src
wd = pathlib.Path(__file__).with_name("watchdog.py").read_text(encoding="utf-8")
assert "act_age > 120" in wd and "last_review >= 30" in wd
# 应用无响应弹窗(2026-12-14 13:49实测打转16分钟): 认弹窗文字+关闭应用, 点关闭重开不点等待; 回列表连败3次强停重开
assert "无响应。是否将其关闭" in src and "(247, 1288)" in src
assert 'kind == "应用无响应" and "关闭应用" not in txt' in src
cp = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "close_popup")
cp_src = ast.get_source_segment(src, cp)
assert 'find(d, ["关闭应用"])' in cp_src and "monkey" in cp_src
assert 'tap(btn[0]["x"], btn[0]["y"])' in cp_src
nav = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "navigate_to_list")
nav_src = ast.get_source_segment(src, nav)
assert "_nav_fail_streak[0] >= 3" in nav_src and 'recover_app("列表页")' in nav_src
# 点图标状态机(2026-12-14 GPT损耗: 左60误开券208/打开71, 同坐标重试131次仍误开券)
assert ns["icon_candidates"]([{"x": 142, "y": 273}]) == [(142, 235), (60, 255)]  # 右优先, 左兜底, 同侧不重复
assert ns["icon_candidates"]([]) == [(60, 255)]  # 删140盲点只用OCR位置
assert ns["icon_candidates"]([{"x": 60, "y": 293}, {"x": 142, "y": 273}]) == [(142, 235), (60, 255)]
assert "关后换边" in src and "icon_candidates(icon_hits(d2))" in src  # 关券后复核图标位置
assert "(140, 255)" not in src and "关弹窗后复读仍有弹窗" in src
assert "confirmed=True" in src and "已点参加未确认守房" in src  # stay分confirmed
assert "继续守到40分钟上限" in src and "冻结不盲重" in src  # 状态不明守房有界40分钟(2026-12-15四家审查)
print("test_rules OK: >270不参加/非手机跳过/伪房名/归一去重/守房不退/冷却480/队列去重90s/撞时间iPhone优先/防卡死超时15s+找房时限+停更120s")
# 三人翻屏查找(2026-12-14 22:25用户: 陈泽/陈伯/旭旭宝宝别落下; 只看首屏会漏下面几屏)
ns2 = {}
fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "trio_scan_due")
exec(compile(ast.Module([fn], []), "runner.py", "exec"), ns2)
d = ns2["trio_scan_due"]
assert d(23, 0, 100000) and d(0, 0, 100000) and d(22, 0, 100000)
assert not d(21, 0, 100000) and not d(2, 0, 100000) and not d(15, 0, 100000)
assert not d(23, 100000 - 899, 100000) and d(23, 100000 - 900, 100000)
assert not d(23, 0, 100000, queue_next_draw=100000 + 600)
assert d(23, 0, 100000, queue_next_draw=100000 + 601)
assert "scan_for_trio()" in src and "翻屏4屏未见陈泽/陈伯/旭旭宝宝" in src
# 2026-12-14晚实测回放: 首屏只有陈伯时旧逻辑每轮重置计时, 整晚没翻屏找陈泽/旭旭宝宝
fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "trio_all_present")
ns2["REDPACKET"] = {"陈伯", "陈泽", "旭旭宝宝"}
exec(compile(ast.Module([fn], []), "runner.py", "exec"), ns2)
assert not ns2["trio_all_present"](["陈伯(全能王)", "彩虹夫妇"])  # 只有陈伯, 必须继续翻屏找另外两人
assert not ns2["trio_all_present"](["陈伯(全能王)", "陈泽"])
assert ns2["trio_all_present"](["陈伯(全能王)", "陈泽", "旭旭宝宝"])
assert "trio_all_present([r[0] for r in rooms])" in src
print("trio scan ok")
# 陈伯福袋页(2026-12-14 22:52-22:54截图实测): 页面打开慢复读/倒计时夹奖品名/会员页换图标/收集三图标/去发表评论点发送
assert "判未打开前等3秒复读一次" in src and "去发表评论" in src and "人已参加" in src
assert "打开的是红包页不是福袋页，关掉换下一个图标" in src
assert "先收集最多15秒/凑齐3个位置再点" in src
assert "去发表评论后点发送" in src
ns3 = {"re": re}
for name in ("panel", "find_cd"):
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    exec(compile(ast.Module([fn], []), "runner.py", "exec"), ns3)
d_chenbo = {"lines": [{"text": "08:40", "x": 120, "y": 942}, {"text": "价值26499元的苹果Duo2TB", "x": 461, "y": 939},
                      {"text": "1个福袋", "x": 617, "y": 983}, {"text": "倒计时", "x": 96, "y": 992}]}
assert ns3["find_cd"](d_chenbo) == 520
print("chenbo panel ok")
assert "先点倒计时最长的图标" in src and "需1钻" in src
assert "只第一次点粉丝团, 第二次必须点评论按钮" in src
# 列表底部空转(2026-12-15): 读到暂时没有更多/上滑后同屏 -> 回顶部刷新, 不反复上滑
assert "暂时没有更多" in src and "列表已到底，回顶部刷新重新查房" in src
assert "sig == last_list_sig" in src
print("list bottom ok")

# 识图纠错(2026-12-15): Pr0->Pro/全角归一/同房变体归一, 只纠判定词不改原始记录
assert ns["ocr_fix"]("苹果18Pr0") == "苹果18Pro" and ns["ocr_fix"]("ｉＰｈｏｎｅ１７") == "iPhone17"
assert ns["prize_of"]("苹果18Pr0") == "苹果18Pro" and ns["prize_priority"]("苹果18Pr0") == 0
assert ns["room_key"]("澳门COCC") == ns["room_key"]("澳门COCO")
assert ns["room_key"]("王都来") == ns["room_key"]("王都归来")
assert "seg = ocr_fix(prize_segment(txt))" in src
print("ocr fix ok")
