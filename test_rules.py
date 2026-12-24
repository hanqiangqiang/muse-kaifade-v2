import ast, pathlib, re
src = pathlib.Path(__file__).with_name("runner.py").read_text(encoding="utf-8")
tree = ast.parse(src)
ns = {"re": re, "geo": lambda k: {"icon_fallback_xy": [45, 265], "icon_y": [240, 320]}[k]}
for _assign in ("ROOM_ALIAS", "ROOM_PREFIX_ALIAS"):
    _node = next(n for n in tree.body if isinstance(n, ast.Assign)
                 and getattr(n.targets[0], "id", "") == _assign)
    exec(compile(ast.Module([_node], []), "runner.py", "exec"), ns)
for name in ("join_decision", "anchored_secs", "ocr_fix", "room_key", "is_pseudo_room", "prize_segment", "prize_priority", "pick_queue", "conflict_top", "icon_candidates", "icon_hits", "prize_of"):
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    exec(compile(ast.Module([fn], []), "runner.py", "exec"), ns)
# pick_queue now applies per-round effective return lead; keep its fixture focused on
# the already-loaded prize tier policy rather than importing the entire OCR classifier.
ns["is_low_value_phone"] = lambda prize: bool(re.search(r"红米|Redmi", str(prize or ""), re.I))
_eff_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "effective_return_lead")
exec(compile(ast.Module([_eff_fn], []), "runner.py", "exec"), ns)
f = ns["join_decision"]
assert f(549) == "queue" and f(301) == "queue" and f(300) == "wait" and f(180) == "join" and f(157) == "join" and f(1) == "too_late"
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
assert "record_no_icon(room" in src and "abs(q[\"draw\"] - (time.time() + secs)) < 90" in src
# 撞时间取舍(2026-12-14 11:29实测: 红米11:29:07 vs 彩虹iPhone17 11:29:36差29秒)
now = 1000000
qs = [{"room": "陈三废姐弟", "prize": "红米Redmi14C", "draw": now + 250},
      {"room": "彩虹夫妇", "prize": "iPhone17", "draw": now + 279},
      {"room": "高芋芋", "prize": "iPhone17", "draw": now + 900}]
assert ns["pick_queue"](qs, now)["room"] == "彩虹夫妇"  # 差<180 iPhone优先于更早的红米
assert ns["pick_queue"](qs[:1], now) is None  # 红米有效返房提前量封顶120秒, 250秒时继续巡房
assert ns["pick_queue"]([{"room": "陈三废姐弟", "prize": "红米Redmi14C", "draw": now + 120}], now)["room"] == "陈三废姐弟"
far = [{"room": "陈三废姐弟", "prize": "红米", "draw": now + 100},
       {"room": "彩虹夫妇", "prize": "iPhone17", "draw": now + 100 + 180}]
assert ns["pick_queue"](far, now)["room"] == "陈三废姐弟"  # 差>=180不让位
assert ns["conflict_top"](qs, now + 250, "红米Redmi14C")["room"] == "彩虹夫妇"
assert ns["conflict_top"](qs, now + 279, "iPhone17") is None  # 本轮是iPhone不让位
assert ns["conflict_top"](far, now + 100, "红米") is None
# 2026-12-21 iPhone>MacBook: MacBook早iPhone120秒选iPhone; 早480秒先MacBook两轮都抽
_mb_ip = [{"room": "罗拉密码", "prize": "MacBook Pro", "draw": now + 100},
          {"room": "彩虹夫妇", "prize": "iPhone17", "draw": now + 220}]
assert ns["pick_queue"](_mb_ip, now)["room"] == "彩虹夫妇"
assert ns["conflict_top"](_mb_ip, now + 100, "MacBook Pro", "罗拉密码")["room"] == "彩虹夫妇"
_mb_far = [{"room": "罗拉密码", "prize": "MacBook Pro", "draw": now + 100},
           {"room": "彩虹夫妇", "prize": "iPhone17", "draw": now + 580}]
assert ns["pick_queue"](_mb_far, now)["room"] == "罗拉密码"  # 差480>=180不让位, 先抽早的
assert ns["conflict_top"](_mb_far, now + 100, "MacBook Pro", "罗拉密码") is None
# MacBook vs 红米差120选MacBook; iPhone vs 红米差120选iPhone
assert ns["pick_queue"]([{"room": "陈三废姐弟", "prize": "红米14C", "draw": now + 100},
                         {"room": "罗拉密码", "prize": "MacBook Pro", "draw": now + 220}], now)["room"] == "罗拉密码"
assert ns["pick_queue"]([{"room": "陈三废姐弟", "prize": "红米14C", "draw": now + 100},
                         {"room": "彩虹夫妇", "prize": "iPhone17", "draw": now + 220}], now)["room"] == "彩虹夫妇"
# 边界179/180/181: 现行口径差<180才让位, =180不让位
for _d, _want in ((179, "彩虹夫妇"), (180, "罗拉密码"), (181, "罗拉密码")):
    _qs = [{"room": "罗拉密码", "prize": "MacBook Pro", "draw": now + 100},
           {"room": "彩虹夫妇", "prize": "iPhone17", "draw": now + 100 + _d}]
    assert ns["pick_queue"](_qs, now)["room"] == _want, _d
    assert (ns["conflict_top"](_qs, now + 100, "MacBook Pro", "罗拉密码") is not None) == (_d < 180), _d
assert ns["prize_priority"]("iPhone17") == 0 and ns["prize_priority"]("MacBook Pro") == 1 and ns["prize_priority"]("红米14C") == 2  # 2026-12-21用户定 iPhone>MacBook>其他手机
# 2026-12-16 23:36实测: 琦儿红米23:36:04 vs 陈伯会员红包23:36:46(队列prize截断无iPhone字样)差42秒, 须选陈伯
_qier_chenbo = [{"room": "琦儿12月16...", "prize": "福袋奖品 （免费购） 470人成功参与／18：50后开奖 官方正品 【琦儿专属】", "draw": now + 250},
                {"room": "陈伯(全能王)", "prize": "149 福袋 122233人已参加 09:37 总10钻石 倒计时 1个福袋 参", "draw": now + 292}]
assert ns["pick_queue"](_qier_chenbo, now)["room"] == "陈伯(全能王)"
assert ns["conflict_top"](_qier_chenbo, now + 250, "红米Redmi17C", "琦儿12月16...")["room"] == "陈伯(全能王)"
assert ns["prize_priority"]("总10钻石", "陈泽") == 0 and ns["prize_priority"]("总10钻石", "琦儿") == 2
# 防卡死(2026-12-14 12:25停更238秒): 单步超时15秒/找房先回顶部+时限/放弃继续队列
assert "def _req(path, data=None, timeout=15)" in src
assert "find_in_list(room, deadline=q[\"draw\"] - 40)" in src
fil = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_find_in_list_inner")
fil_src = ast.get_source_segment(src, fil)
assert fil_src.index("scroll_to_top(deadline)") < fil_src.index("list_rooms()")  # 先回顶部
assert "deadline" in fil_src
wd = pathlib.Path(__file__).with_name("watchdog.py").read_text(encoding="utf-8")
assert "act_age > 120" in wd and "last_review >= 30" in wd
assert "resume_dead_runner" in wd and "runner_dead_resume_no_maintenance_lock" in wd  # 死runner拉起不被维护锁挡(2026-12-15 10:35)
# 维护持锁时不空转拉起(2026-12-15 14:54-15:01 qier-stderr维护, resume反复失败误报no_maintenance_lock)
_wdtree = ast.parse(wd); _wdns = {"time": __import__("time"), "pid_alive": lambda pid, *a: pid == 4242}
_fn = next(n for n in _wdtree.body if isinstance(n, ast.FunctionDef) and n.name == "maintenance_lock_active")
exec(compile(ast.Module([_fn], []), "watchdog.py", "exec"), _wdns)
_mla = _wdns["maintenance_lock_active"]; _now = 2000000
assert _mla({"owner": "qier-stderr-maint", "pid": 4242, "heartbeat_at": _now - 5}, _now) is True
assert _mla({"owner": "qier-stderr-maint", "pid": 4242, "heartbeat_at": _now - 100, "maintenance_deadline": _now + 60}, _now) is True
assert _mla({"owner": "qier-stderr-maint", "pid": 4242, "heartbeat_at": _now - 100, "maintenance_deadline": _now - 1}, _now) is False
assert _mla({"owner": "qier-stderr-maint", "pid": 9999, "heartbeat_at": _now - 5}, _now) is False  # 持锁进程已死
assert _mla({"owner": "runner", "pid": 4242, "heartbeat_at": _now - 5}, _now) is False
assert _mla(None, _now) is False
assert _mla({"owner": "huawei-optimize", "pid": 0, "heartbeat_at": _now - 5, "lease_expiry": _now + 55, "maintenance_deadline": _now + 120}, _now) is True  # cloud holder pid=0 fresh hb (2026-12-17 04:48)
assert _mla({"owner": "huawei-optimize", "pid": 0, "heartbeat_at": _now - 30, "lease_expiry": _now + 30}, _now) is True  # cloud holder within lease
assert _mla({"owner": "huawei-optimize", "pid": 0, "heartbeat_at": _now - 100, "lease_expiry": _now - 40, "maintenance_deadline": _now + 60}, _now) is False  # cloud holder lease expired, resume
assert "maintenance_lock_active_skip_resume" in wd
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
assert ns["icon_candidates"]([{"x": 142, "y": 273}]) == [(130, 268), (45, 265)]  # 右优先, 左兜底, 同侧不重复
assert ns["icon_candidates"]([]) == [(45, 265)]  # 删140盲点只用OCR位置
assert ns["icon_candidates"]([{"x": 60, "y": 293}, {"x": 142, "y": 273}]) == [(130, 268), (48, 288)]
# 图标y收窄(2026-12-15 17:01时钟17:01 y225误认倒计时丢陈三废iPhone轮; 当天303命中302次y264-276)
assert ns["icon_hits"]({"lines":[{"text":"17:01","x":146,"y":225}]}) == []
assert len(ns["icon_hits"]({"lines":[{"text":"709:12","x":143,"y":273}]})) == 1
assert len(ns["icon_hits"]({"lines":[{"text":"待参与","x":60,"y":273}]})) == 1
assert 'geo("icon_y")[0] < l["y"] < geo("icon_y")[1]' in src  # 图标y范围走geometry
assert "关后换边" in src and "icon_candidates(icon_hits(d2))" in src  # 关券后复核图标位置
assert "(140, 255)" not in src and "关弹窗后复读仍有弹窗" in src
assert "confirmed=True" in src and "已点参加未确认守房" in src  # stay分confirmed
assert "绝不自动退房" in src and "冻结不盲重" in src  # 状态不明只告警不退房(2026-12-15四家汇总)
print("test_rules OK: >300不参加/非手机跳过/伪房名/归一去重/守房不退/双轨退避/队列去重90s/撞时间iPhone优先/防卡死超时15s+找房时限+停更120s")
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
assert "scan_for_trio()" in src and "翻屏4屏见到三人" in src  # 2026-12-18诚实日志: 见到谁写谁
# 2026-12-14晚实测回放: 首屏只有陈伯时旧逻辑每轮重置计时, 整晚没翻屏找陈泽/旭旭宝宝
fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "trio_all_present")
ns2["REDPACKET"] = {"陈伯", "陈泽", "旭旭宝宝"}
import coord as _coord; ns2["canon_room"] = _coord.strict_room_key  # 2026-12-18单一身份解析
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
# HH:MM:SS活动倒计时不得截MM:SS(2026-12-17 00:45陈伯锦囊00:06:41后开奖误记00:52队列)
d_act={"lines":[{"text":"百万幸运抽奖 00:06:41后开奖","x":360,"y":900}]}
assert ns3["find_cd"](d_act) is None
d_mix={"lines":[{"text":"百万幸运抽奖 00:06:41后开奖","x":360,"y":900},{"text":"09:47后开奖","x":360,"y":950}]}
assert ns3["find_cd"](d_mix)==587
print("hh:mm:ss activity countdown excluded ok")
assert "先点倒计时最长的图标" in src and "需1钻" in src
assert "每种任务只点一次" in src and "choose_join_btn" in src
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

# --- 2026-12-15四家审查汇总落地 ---
assert f(301) == "queue" and f(300) == "wait" and f(181) == "wait"  # 队列提前300秒返房
assert "7200" not in src, "非目标2小时冷却必须改掉"
assert "状态不明守房40分钟仍无" not in src and "绝不自动退房" in src
assert "10分钟告警" in src and "25分钟升级告警" in src and "40分钟重大异常告警" in src
assert "if not clicked_kinds and not save_possibly_joined(room, prize, clicked_draw)" in src  # 点击前先落盘, 失败不点
_jp = src[src.index("def _join_panel_inner"):src.index("def prize_segment")]  # 2026-12-18修正过期指向(wrapper无点击)
assert _jp.index("save_possibly_joined(room, prize, clicked_draw)") < _jp.index('tap(btn[0]["x"], btn[0]["y"])')
assert "room_next_scan(name) > time.time()" in src  # 冷却期内不重复查
assert "record_non_target(room, prize, product=_product)" in src and "统一15/30/45" in src
assert "icon_first_seen_s" in src and "页面未加载完整(ui_unresolved)不计数" in src
ns4 = {"re": re, "time": __import__("time"),
       "QIER_HOURLY_ROOMS": {"琦儿"}, "NON_TARGET_COOLDOWN": [900, 1800, 2700],
       "room_state": {}, "room_key": ns["room_key"]}
for name in ("no_icon_cooldown_s", "non_target_cooldown_s",
             "browse_due", "next_browse_time"):
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    exec(compile(ast.Module([fn], []), "runner.py", "exec"), ns4)
# 2026-12-21用户取消名单分档: 无图标冷却统一首次8分钟/连续>=2次15分钟, 琦儿每小时最多1次
assert [ns4["no_icon_cooldown_s"]("彩虹夫妇", i) for i in (1, 2, 3, 9)] == [480, 900, 900, 900]
assert [ns4["no_icon_cooldown_s"]("陈泽", i) for i in (1, 2, 9)] == [480, 900, 900]
assert [ns4["no_icon_cooldown_s"]("琦儿", i) for i in (1, 2, 9)] == [3600, 3600, 3600]
assert [ns4["non_target_cooldown_s"](i) for i in (1, 2, 3, 9)] == [900, 1800, 2700, 2700]
# 刷视频落盘: 重启读回逾期补刷/守房不打断(主循环GUARD门禁)/失败不更新
assert ns4["browse_due"](None, 100000) is False
assert ns4["browse_due"](100000 - 3599, 100000) is False
assert ns4["browse_due"](100000 - 3600, 100000) is True
assert ns4["next_browse_time"](100000 - 7200, 100000) <= 100000  # 逾期启动即到期, 安全空档补
assert "load_last_browse_at()" in src and "save_last_browse_at()" in src
assert "not GUARD" in src and "失败不更新" in src or "没刷成, 不更新" in src
assert src.index("_browsed = browse_one()") < src.index("if _browsed:")  # 2026-12-15刷视频异常包裹后结构
# 等图标统一30秒(2026-12-21用户定, 取消30/32/42分档), 延长0
assert "icon_wait_trio_s" not in src and "icon_wait_focus_s" not in src and "icon_wait_ordinary_s" not in src
assert "focus_rooms" not in src and "is_focus" not in src and "focus_seen_no_enter" not in src
_iw = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "icon_wait_for")
_iw_ns = {"CFG": {"icon_wait_s": 30}}
exec(compile(ast.Module([_iw], []), "runner.py", "exec"), _iw_ns)
assert [_iw_ns["icon_wait_for"](r) for r in ("陈泽", "陈伯", "旭旭宝宝", "彩虹夫妇", "琦儿", "随便一间")] == [30] * 6
assert "icon_wait_extend_s" in src and "福袋免费抢" in src
# 设备锁纯函数
import importlib.util, tempfile, os as _os, json as _json, time as _time
spec = importlib.util.spec_from_file_location("device_lock", pathlib.Path(__file__).with_name("device_lock.py"))
dl = importlib.util.module_from_spec(spec); spec.loader.exec_module(dl)
now = _time.time()
fresh = {"owner": "runner", "pid": 999999, "heartbeat_at": now - 3, "guard_state": {"room": "x"}}
assert dl.acquire_decision(fresh, "notify", 111, now, False, maintenance=True)[0] is False
assert dl.acquire_decision(None, "notify", 111, now, True, maintenance=True)[0] is False  # 守房不抢
stale_guard = {"owner": "runner", "pid": 999999, "heartbeat_at": now - 60, "guard_state": {"room": "x"}}
assert dl.acquire_decision(stale_guard, "notify", 111, now, False, maintenance=True)[0] is False  # 锁过期不释放守房
assert dl.acquire_decision(stale_guard, "runner", 222, now, False)[0] is True  # runner接管续守
with tempfile.TemporaryDirectory() as td:
    lp = _os.path.join(td, "device_lock.json"); sp = _os.path.join(td, "status-now.json")
    _json.dump({"guard": {"room": "彩虹夫妇", "draw_epoch": now + 200}, "queue": []}, open(sp, "w"))
    assert dl.guard_block(now, sp)[0] is True
    _json.dump({"guard": None, "queue": [{"room": "x", "draw": now + 900}]}, open(sp, "w"))
    assert dl.guard_block(now, sp)[0] is False
    lk = dl.DeviceLock("runner", path=lp, status_path=sp)
    assert lk.acquire(wait_s=0)[0] and lk.heartbeat(force=True)
    lk2 = dl.DeviceLock("notify", maintenance=True, path=lp, status_path=sp)
    assert lk2.acquire(wait_s=0)[0] is False  # 同一时间只许一个
    lk.release(); assert lk2.acquire(wait_s=0)[0]; lk2.release()
print("four-ai summary + browse persist + device lock ok")
# 登录页停手等待(2026-12-15 11:56实测账号退出登录): 认登录页文字, 等待中不强停
assert "登录后，体验完整功能" in src and "请输入手机号" in src and "验证并登录" in src
assert "等待登录" in nav_src and "is_login_page(d)" in nav_src
_no = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_navigate_once")
_no_src = ast.get_source_segment(src, _no)
assert _no_src.index("is_login_page(d)") < _no_src.index('any("通知消息" in t')  # 登录页在任何点按/返回键前拦截
print("login page wait ok")
_bo = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "browse_one")
assert "is_login_page(d)" in ast.get_source_segment(src, _bo)  # 登录页不假装刷过
print("browse login guard ok")

# 确认重读倒计时误读不许提前退房(2026-12-15 14:02陈三废iPhone17: 参加剩余176秒,
# 确认误读1秒覆盖后14:03:19提前退房, 开奖14:05:08前约102秒离开)
_a = ns["anchored_secs"]
_now = 1000000; _draw = _now + 158  # 确认时刻真实剩余158秒
assert _a(1, _draw, _now) == (158, True)      # 误读1秒: 按锚点守房
assert _a(155, _draw, _now) == (155, False)   # 正常微调照常采用
assert _a(None, _draw, _now) == (158, False)  # 读不到: 按锚点
assert _a(600, _draw, _now) == (158, True)    # 误读成下一轮也不许改锚点
assert "anchored_secs(secs2, clicked_draw" in src  # join_panel确认路径已接入
print("anchored_secs tests ok")

# 底行不再专门上滑(2026-12-21用户取消名单分档): 底行点不到等列表滚动下一轮
assert "bottom_focus" not in src and "_last_focus_scroll" not in src
print("no bottom-row special scroll ok")

# 参加确认门回归(2026-12-15 10:47/11:06原始识图样本: 任务已完成等待开奖+加入购物粉丝团已达成)
_jc_fns = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ("btn_kind", "join_button_kind", "panel_pending_tasks", "choose_join_btn", "join_confirmed")]
_jc_ns = {"re": re, "FAN_KEYS": ["加入粉丝团", "点亮粉丝团", "点亮粉丝灯牌", "点亮灯牌", "加入购物粉丝团"], "COMMENT_KEYS": ["一键发表评论", "去发表评论", "发送评论", "发表评论"]}
exec(compile(ast.Module(_jc_fns, []), "runner.py", "exec"), _jc_ns)
_jc = _jc_ns["join_confirmed"]
_s1047 = "超级福袋 完成任务抽取奖品 福袋奖品（免费购）3.4万人成功参与/ 02:28 后开奖 iPhone17手 0元带走 共1份 ￥6799参考价值 任务已完成等待开奖 加入购物粉丝团 已达成 发送评论：澳版原装进口！保税仓直发！破价全 已达成 请勿离开直播间，否则会失去抽奖资格哦"
_s1106 = "超级福袋 完成任务抽取奖品 福袋奖品（免费购）5.2万人成功参与／00：35 后开奖 iPhone17手 0元带走 共1份 ￥6799参考价值 任务已完成等待开奖 加入购物粉丝团 已达成 发送评论：什么？买一个还送一个正装？ 已达成 请勿离开直播间，否则会失去抽奖资格哦"
assert _jc(_s1047, _s1047, _s1047.split()) is True # 10:47样本必须判确认
assert _jc(_s1106, _s1106, _s1106.split()) is True # 11:06样本必须判确认
assert _jc("加入购物粉丝团 未达成", "加入购物粉丝团 未达成", ["加入购物粉丝团"]) is False # 反例: 只有粉丝团按钮
assert _jc("任务已完成等待开奖 去发表评论", "任务已完成等待开奖 去发表评论", ["任务已完成等待开奖", "去发表评论"]) is False # 还有待办不确认
assert "join_confirmed(txt2, full2, texts(d))" in src and '["参与抽奖", "去发表评论"] + FAN_KEYS' not in src
print("join_confirmed regression ok (10:47/11:06 samples + fan-only counterexample)")
# 参加后核验(2026-12-17用户重申): 每次点参加后关面板再点开核验; 待办补点; 不重复点已点过的
assert "reopen_panel_verify(room, d)" in src and "再点开核验" in src
assert "clicked_kinds" in _jp and "choose_join_btn(btn, clicked_kinds, secs)" in _jp
_pt = _jc_ns["panel_pending_tasks"]; _cb = _jc_ns["choose_join_btn"]
assert _pt("加入购物粉丝团 已达成 发送评论：x 已达成", ["加入购物粉丝团", "发送评论：x"]) == []
assert _pt("加入粉丝团 发送评论", ["加入粉丝团", "发送评论"]) == ["fan", "comment"]
assert _pt("加入粉丝团 已达成 发送评论", ["加入粉丝团", "发送评论"]) == []  # 现行口径: 已达成个数>=待办数清待办(2026-12-18拆行样本)
_fan = {"text": "加入粉丝团", "x": 360, "y": 1400}; _com = {"text": "发送评论", "x": 360, "y": 1470}
assert _cb([_fan, _com], set()) is _fan          # 首次粉丝团优先
assert _cb([_fan, _com], {"fan"}) is _com        # 核验后补评论, 不重复粉丝团
assert _cb([_fan], {"fan"}) is None              # 只剩已点过的粉丝团: 不重复点
assert _cb([_com], {"comment"}) is None
assert _jc("任务已完成等待开奖 加入粉丝团", "已参与 任务已完成等待开奖 加入粉丝团", ["加入粉丝团"]) is False  # 已参与但有待办不算确认
print("reopen verify + pending tasks + no repeat click ok")
# 三人会员面板核验(2026-12-17用户强调旭旭宝宝/陈泽/陈伯也要核验; 昨晚真实面板文字回放)
_trio = ["福袋 106314人已参加", "参与条件", "发送评论：点点关注 未达成", "点亮粉丝团 未达成", "去发表评论"]
assert _pt(" ".join(_trio), _trio) == ["fan", "comment"]
assert _jc(" ".join(_trio), " ".join(_trio), _trio) is False
_trio_done = ["福袋 106314人已参加", "参与条件", "发送评论：点点关注 已达成", "点亮粉丝团 已达成", "去发表评论"]
assert _jc(" ".join(_trio_done), " ".join(_trio_done), _trio_done) is True
_trio_half = ["参与条件", "发送评论：点点关注 已达成", "加入粉丝团 未达成", "去发表评论"]
assert _jc(" ".join(_trio_half), " ".join(_trio_half), _trio_half) is False
assert _cb([_fan, _com], set(), 35) is _com   # 剩余<70秒评论优先(陈伯23:04)
assert _cb([_fan, _com], set(), 177) is _fan  # 时间够粉丝团优先
assert "LAST_PANEL_SLOT" in src and "slot = LAST_PANEL_SLOT" in src  # 核验关/重开同一槽位
print("trio member panel verify ok")


# 写日志被占用不许崩进程(2026-12-15 15:13 PermissionError整进程退出停2分半)
import json as _json, os as _os, tempfile as _tf, types as _types
_ap_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_append")
with _tf.TemporaryDirectory() as _td:
    _ap_ns = {"os": _os, "json": _json, "LOG_DIR": _td, "day": lambda: "20261215",
              "time": _types.SimpleNamespace(sleep=lambda s: None)}
    exec(compile(ast.Module([_ap_fn], []), "runner.py", "exec"), _ap_ns)
    assert _ap_ns["_append"]("actions", {"a": 1}) is True
    _os.remove(_os.path.join(_td, "actions-20261215.jsonl"))
    _os.mkdir(_os.path.join(_td, "actions-20261215.jsonl"))  # 模拟写不进
    assert _ap_ns["_append"]("actions", {"a": 2}) is False  # 不抛错
    _fb = pathlib.Path(_td, "actions-fallback-20261215.jsonl").read_text(encoding="utf-8")
    assert _json.loads(_fb) == {"a": 2}
print("log append fallback ok (2026-12-15 15:13 PermissionError)")

# --- 别名绕冷却修复(2026-12-15实测room_state拆键样本): 变体必须同冷却键 ---
_rk = ns["room_key"]
assert _rk("1215潮爸老刘") == _rk("潮爸老刘") == "潮爸老刘"
assert _rk("12月15日潮爸老刘") == "潮爸老刘"
assert _rk("遥发服装降温来..．4万") == _rk("遥发服装降温来..．2万") == _rk("遥发服装") == "遥发服装"
assert _rk("ELIXI") == _rk("ELIXIL") == _rk("ELIXIR") == "elixir"
assert _rk("佰澳朗德儿童D.") == _rk("百澳朗德儿童DH") == _rk("佰澳朗德儿童...") == "佰澳朗德儿童"
assert _rk("植然方适霸气回归1万") == _rk("植然方适霸气回归") == _rk("植然方适霸气")
assert "room_key(name) == room_key(room)" in src  # find_in_list截断名匹配
assert _rk("怡丽丝尔面霜居..．1万") == _rk("怡丽丝尔专场") == "怡丽丝尔"
assert _rk("宜婴红山茶花..1512") == _rk("宜婴红山茶花纸..．1万") == _rk("宜婴红山茶花")
assert _rk("孙铱（15号...") == "孙铱" and _rk("高矮胖瘦·1..") == _rk("高矮胖瘦·1...")
assert _rk("白鸽搬新家了！") == _rk("张白鸽") and _rk("陈三废") == _rk("陈三废姐弟")
assert _rk("彩虹夫妇（...") == _rk("彩虹夫妇") and _rk("琦儿12月15.") == "琦儿"
assert _rk("澳门COCC") == _rk("澳门COCO") and _rk("王都来") == _rk("王都归来")
# 伪房名(标题碎片/人数/日期)不许进候选绕真房冷却
for _pseudo in ("4万", "4048", "12月15日", "12月151", "直插时间：", "直损时间：", "早8点", "阔蓄；双12.年终", "1万", "xC."):
    assert ns["is_pseudo_room"](_pseudo), _pseudo
for _real in ("陈三废姐弟", "潮爸老刘", "琦儿12月15.", "小小101", "ELIXIR"):
    assert not ns["is_pseudo_room"](_real), _real
assert "rooms = [r for r in rooms if not is_pseudo_room(r[0])]" in src  # list_rooms统一过滤
# 旧拆键状态加载时合并: 取最晚冷却/最大连败, 伪房名状态丢弃
_mg_ns = {"re": re, "room_key": _rk, "is_pseudo_room": ns["is_pseudo_room"]}
_mg_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_merge_room_state")
exec(compile(ast.Module([_mg_fn], []), "runner.py", "exec"), _mg_ns)
_merged = _mg_ns["_merge_room_state"]({
    "1215潮爸老刘": {"name": "1215潮爸老刘", "next_scan_at": 2000, "non_target_streak": 5},
    "潮爸老刘": {"name": "潮爸老刘", "next_scan_at": 1000, "non_target_streak": 4},
    "12月15日": {"name": "12月15日", "next_scan_at": 9999, "non_target_streak": 2},
    "遥发服装降温来4万": {"name": "遥发服装降温来..．4万", "next_scan_at": 3000, "consecutive_no_icon": 1},
    "遥发服装": {"name": "遥发服装", "next_scan_at": 500, "consecutive_no_icon": 2}})
assert set(_merged) == {"潮爸老刘", "遥发服装"}, _merged
assert _merged["潮爸老刘"]["next_scan_at"] == 2000 and _merged["潮爸老刘"]["non_target_streak"] == 5
assert _merged["遥发服装"]["next_scan_at"] == 3000 and _merged["遥发服装"]["consecutive_no_icon"] == 2
assert "_merge_room_state(json.load" in src  # load_room_state已接入合并
print("room alias canonical key + pseudo filter + state merge ok")

# --- 返房持久化: 崩溃在返房途中队列条目不丢, 重启读回; 异常保留重试一次 ---
_qd_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "queue_return_done")
_qd_ns = {}; exec(compile(ast.Module([_qd_fn], []), "runner.py", "exec"), _qd_ns)
_qd = _qd_ns["queue_return_done"]; _now2 = 2000000
assert _qd({"draw": _now2 + 250}, _now2, True) is True       # 正常结束删
assert _qd({"draw": _now2 + 250}, _now2, False) is False     # 异常且还远: 保留重返
assert _qd({"draw": _now2 + 250, "_return_retries": 1}, _now2, False) is True  # 已重试过删防死循环
assert _qd({"draw": _now2 + 60}, _now2, False) is True       # 临开奖异常删
assert "queue_return_done(q, time.time(), _return_ok)" in src
# save_queue落盘 -> 模拟进程崩溃(不执行finally删除) -> 新进程load_queue读回同一轮
import tempfile as _tf2, os as _os2, json as _json2, time as _time2
with _tf2.TemporaryDirectory() as _td2:
    _q_ns = {"os": _os2, "json": _json2, "time": _time2, "STATE_DIR": _td2,
             "queue": [{"room": "陈三废姐弟", "prize": "iPhone17", "draw": _time2.time() + 250}]}
    for _fname in ("_atomic_json", "save_queue", "load_queue"):
        _fn2 = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == _fname)
        exec(compile(ast.Module([_fn2], []), "runner.py", "exec"), _q_ns)
    _q_ns["save_queue"]()  # 主循环pick_queue前落盘(1447行同序)
    _q_ns["queue"] = []  # 崩溃重启: 内存队列清空, 只剩落盘文件
    _q_ns["load_queue"]()
    assert len(_q_ns["queue"]) == 1 and _q_ns["queue"][0]["room"] == "陈三废姐弟"
print("queue return persistence ok (crash during return, restart reloads round)")

# --- 看门狗维护锁: 持锁不拉起/等释放立刻拉/探活失败分支不绕锁 ---
assert "maintenance_lock_released_resume_now" in wd
assert "resume_dead_runner(iso(), _act_age, log_age" in wd  # probe-fail分支走统一入口
assert "maintenance_lock_active_skip_heal" in wd
_rd_fn = next(n for n in _wdtree.body if isinstance(n, ast.FunctionDef) and n.name == "resume_dead_runner")
def _run_resume(lock_seq, wait_cap_s=200):
    _calls = {"resume": 0, "alert": []}
    _seq = list(lock_seq)
    import datetime as _dt
    _ns = {"datetime": _dt,
           "time": _types.SimpleNamespace(sleep=lambda s: None, time=lambda: 2000000),
           "os": _types.SimpleNamespace(path=_types.SimpleNamespace(
               exists=lambda p: False, join=lambda *a: "/".join(a))),
           "STATE_DIR": "state", "DeviceLock": object,
           "read_lock": lambda: _seq.pop(0) if len(_seq) > 1 else _seq[0],
           "pid_alive": lambda pid, *a: True,
           "hands_off": lambda: False, "organize_blocks_resume": lambda: False,
           "auto_attempt": lambda kind: True, "auto_success": lambda kind: None,
           "_outage_active": lambda: False,
           "maintenance_lock_active": _mla,
           "clog": lambda *a: None, "iso": lambda: "t",
           "log_age": lambda name: 9999, "stop_is_stale": lambda: False,
           "resume_task": lambda actions: _calls.__setitem__("resume", _calls["resume"] + 1),
           "alert": lambda *a, **k: _calls["alert"].append(a),
           "note_result": lambda kind, ok: False}
    exec(compile(ast.Module([_rd_fn], []), "watchdog.py", "exec"), _ns)
    _ns["resume_dead_runner"]("found", 999, 999, wait_cap_s=wait_cap_s)
    return _calls
_maint = {"owner": "qier-stderr-maint", "pid": 4242, "heartbeat_at": _time2.time() - 5}
assert _run_resume([_maint], wait_cap_s=0)["resume"] == 0          # 持锁不拉起
assert _run_resume([_maint, None])["resume"] == 1                  # 释放后立刻拉起
assert _run_resume([None])["resume"] == 1                          # 无锁正常拉起
print("watchdog maintenance lock wait-release resume ok")

# --- 崩溃存档启动器: stdout+stderr追加落盘/退出码透传/不覆盖 ---
import subprocess as _sp, sys as _sys
with _tf2.TemporaryDirectory() as _td3:
    _dummy = pathlib.Path(_td3, "dummy.py")
    _dummy.write_text("import sys; print('out-line'); print('err-line', file=sys.stderr); sys.exit(3)", encoding="utf-8")
    _env = dict(_os2.environ, FUDAI_LOG_DIR=_td3)
    _launcher = str(pathlib.Path(__file__).with_name("launch_runner.py"))
    _r1 = _sp.run([_sys.executable, _launcher, str(_dummy)], env=_env, capture_output=True)
    _r2 = _sp.run([_sys.executable, _launcher, str(_dummy)], env=_env, capture_output=True)
    assert _r1.returncode == 3 and _r2.returncode == 3
    _logs = list(pathlib.Path(_td3).glob("runner-stdout-*.log"))
    assert len(_logs) == 1
    _log_txt = _logs[0].read_text(encoding="utf-8")
    assert _log_txt.count("=== runner start") == 2 and _log_txt.count("exit_code=3") == 2  # 追加不覆盖
    assert _log_txt.count("out-line") == 2 and _log_txt.count("err-line") == 2
print("launcher stdout/stderr archive ok")

# --- 底行点不到跳过 + _append不可序列化不崩 ---
assert "if ay > 1380:" in src and "bottom_focus" not in src
with _tf.TemporaryDirectory() as _td4:
    _ap_ns2 = {"os": _os, "json": _json, "LOG_DIR": _td4, "day": lambda: "20261215",
               "time": _types.SimpleNamespace(sleep=lambda s: None)}
    exec(compile(ast.Module([_ap_fn], []), "runner.py", "exec"), _ap_ns2)
    assert _ap_ns2["_append"]("actions", {"x": object()}) is True  # default=str不崩
print("bottom row skip + append non-serializable ok")


# --- 返房读到更早非目标批次不吃队列目标轮(2026-12-15 16:32彩虹夫妇实测) ---
_qt_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "queued_target_after")
_qt_ns = {"room_key": ns["room_key"]}; exec(compile(ast.Module([_qt_fn], []), "runner.py", "exec"), _qt_ns)
_qt = _qt_ns["queued_target_after"]; _n3 = 3000000
_qs3 = [{"room": "彩虹夫妇", "prize": "小米红米Redmi14C", "draw": _n3 + 237}]
assert _qt(_qs3, "彩虹夫妇", _n3, 46) is _qs3[0]          # HW剩46秒, 红米237秒后: 等
assert _qt(_qs3, "彩虹夫妇", _n3, 121) is None            # 当前批次太久不等
assert _qt(_qs3, "陈三废姐弟", _n3, 46) is None           # 他房队列不算
assert _qt([{"room": "彩虹夫妇", "prize": "红米", "draw": _n3 + 100}], "彩虹夫妇", _n3, 46) is None  # 差<=90同批
assert _qt([{"room": "彩虹夫妇", "prize": "红米", "draw": _n3 + 900}], "彩虹夫妇", _n3, 46) is None  # 不在返房窗口
assert "queued_target_after(queue, room, time.time(), secs" in src and "不上冷却, 等本批开奖后重读面板" in src
assert 'return "retry_queue"' in src and '_ret = return_to(q); _return_ok = _ret not in ("retain", "defer_prize")' in src
print("queued target after earlier non-target batch ok (2026-12-15 16:32 sample)")


# --- 奖池总钻石不是参加费 + X分Y秒后开奖(2026-12-15 21:10陈泽/21:07旭旭宝宝实测) ---
_df_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "diamond_fee")
_df_ns = {"re": re}; exec(compile(ast.Module([_df_fn], []), "runner.py", "exec"), _df_ns)
_df = _df_ns["diamond_fee"]
assert _df("福袋 143414人已参加 03:34 总10000钻石 倒计时 200个福袋 参与条件 发送评论 点亮粉丝团 去发表评论") is None
assert _df("总10000钻石 点亮粉丝团 1钻石") == 1
assert _df("满100钻减20钻") is None
assert _df("支付5钻石确认") == 5
assert _df("没有钻石字样") is None
assert "diamond_fee(txt)" in src and "diamond_fee(txt2)" in src
assert r"(\d{1,2})\s*分\s*(\d{1,2})\s*秒\s*后\s*开奖" in src
print("diamond fee pool exclusion + fen-miao countdown ok (2026-12-15 21:10 sample)")

# --- 刷视频回列表异常不崩溃 + 高芋芋别名(2026-12-15 21:57手机掉线502崩溃/21:36别名缺口) ---
assert ns["room_key"]("高眭眭·...") == "高芋芋"
assert "focus_rooms" not in src  # 2026-12-21取消名单分档
assert "刷完回列表异常" in src and "_browsed = browse_one()" in src
assert "time.sleep(dwell)" in src and "save_last_browse_at()" in src
print("browse crash guard + gaoyuyu alias ok (2026-12-15 21:57 sample)")

# --- 通道分层修复第2层可达 + bridge存活判定(2026-12-15 22:36心跳: 手机5555拒绝, 看门狗attempt恒1) ---
_wd_tree = ast.parse(pathlib.Path(__file__).with_name("watchdog.py").read_text(encoding="utf-8"))
_ha_fn = next(n for n in _wd_tree.body if isinstance(n, ast.FunctionDef) and n.name == "heal_attempt_for")
_ha_ns = {}; exec(compile(ast.Module([_ha_fn], []), "watchdog.py", "exec"), _ha_ns)
_ha = _ha_ns["heal_attempt_for"]
assert [_ha(i) for i in range(1, 12)] == [1, 2, 1, 1, 1, 1, 1, 1, 1, 2, 1]
_wd_src = pathlib.Path(__file__).with_name("watchdog.py").read_text(encoding="utf-8")
assert 'ok_bridge = isinstance(h, dict) and "ok" in h' in _wd_src
assert "attempt=heal_attempt_for(heals)" in _wd_src and "min(fails // 2, 2)" not in _wd_src
print("channel heal attempt2 reachable + bridge alive probe ok (2026-12-15 22:36 sample)")

# --- 陈泽/陈伯/旭旭宝宝只读到一个图标误开红包页后换槽位(2026-12-17 01:06陈伯) ---
assert "for c in ((132, 265), (217, 265), (45, 265)):" in src
print("redpacket slot fallback ok (2026-12-17 01:06 sample)")

# 空列表不绕过三人翻屏(2026-12-17心跳: 空分支须先查trio_scan_due再continue)
assert "空列表翻屏找三人异常" in src and src.index("空列表翻屏找三人异常") < src.index("正在直播列表为空")

# --- 点按手法+抽屉页(2026-12-21 17:01-17:10实测) ---
assert 'return _action_req("/tap", {"x": int(x), "y": int(y)})' in src
_nv_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "nav_tap_variant")
_nv_ns = {}; exec(compile(ast.Module([_nv_fn], []), "runner.py", "exec"), _nv_ns)
assert [_nv_ns["nav_tap_variant"](i) for i in range(4)] == [("tap",0),("tap",-30),("swipe120",-15),("tap",0)]
_dr_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "is_drawer")
_dr_ns = {"texts": lambda d: [l["text"] for l in d.get("lines", [])]}
exec(compile(ast.Module([_dr_fn], []), "runner.py", "exec"), _dr_ns)
assert _dr_ns["is_drawer"]({"lines":[{"text":"扫一扫"},{"text":"通知消息"},{"text":"常用功能"},{"text":"首页"}]})
assert not _dr_ns["is_drawer"]({"lines":[{"text":"通知消息"},{"text":"超级福袋助手"}]})
assert not _dr_ns["is_drawer"](None)
assert src.count("if is_drawer(d):") >= 3 and "nav_tap(hit[0]" in src
print("tap input + nav variant + drawer guard ok (2026-12-21 17:01 sample)")

# --- 状态不明守房+10秒 / 奖品变不抽只取消1小时 / 支付分界(2026-12-21用户定) ---
assert "end = draw_epoch + 10" in src and "draw_epoch + 8" not in src
assert "skip_until = now + 3600" in src and "skip_until = prize_period_end(now)" not in src
assert "只取消1小时" in src
_cf_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "coin_fee")
_pd_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "payment_decision")
_pay_ns = {"re": re}
exec(compile(ast.Module([_cf_fn, _pd_fn], []), "runner.py", "exec"), _pay_ns)
assert _pay_ns["coin_fee"]("实付 1抖币 立即支付") == 1
assert _pay_ns["coin_fee"]("需支付 6抖币") == 6
assert _pay_ns["coin_fee"]("1抖币 另需10抖币") == 10  # 取最大防掩盖
assert _pay_ns["coin_fee"]("总10000钻石") is None
_pd = _pay_ns["payment_decision"]
assert _pd(1, None) == "pay" and _pd(None, 1) == "pay" and _pd(1, 1) == "stop"
assert _pd(2, None) == "stop" and _pd(None, 2) == "stop" and _pd(None, 1, paid_coin=1) == "stop"
assert _pd(5, None, trio=True) == "stop" and _pd(5, 2, trio=True) == "stop"  # trio不再豁免, 全房统一单次≤1
assert _pd(None, None) is None
assert "payment_over_limit" in src and '"payment-over-limit"' in src
print("stay+10s + prize skip 1h + payment boundary ok (2026-12-21 user)")

# --- 自己主页标志/刷视频误入返回(2026-12-21 17:18剑灵主页样本) ---
assert '("编辑主页", "编辑资料")' in src and '"抖音号", "获赞"))' not in src
assert "点评论误入别人主页/别页也要返回推荐页" in src
print("own-profile marker + gap browse back ok (2026-12-21 17:18 sample)")
assert "for attempt in range(14):" in src
print("navigate attempts 14 ok (2026-12-21 17:20 sample)")

# --- 进房点法0/3/6/9共4次12秒离开(2026-12-21 17:41用户定) ---
def _enter_case(frames):
    _clock = [1000.0]; _taps = []; _frames = list(frames)
    class _T:
        @staticmethod
        def time(): return _clock[0]
    def _sleep(s): _clock[0] += s
    def _tap(x, y): _taps.append((round(_clock[0] - 1000.0, 1), x, y))
    def _ocr(): return _frames.pop(0) if _frames else None
    _list = {"lines": [{"text": "正在直播", "x": 100, "y": 200},
                       {"text": "陈泽", "x": 180, "y": 600}]}
    _in = {"lines": [{"text": "陈泽", "x": 180, "y": 90}, {"text": "说点什么", "x": 200, "y": 1400}]}
    _wrong = {"lines": [{"text": "扫一扫", "x": 100, "y": 300},
                        {"text": "通知消息", "x": 100, "y": 400},
                        {"text": "常用功能", "x": 100, "y": 500}]}
    _map = {"list": _list, "in": _in, "wrong": _wrong}
    _frames = [_map[f] for f in frames]
    _ns = {"time": _T, "tap": _tap, "ocr_safe": _ocr, "_patrol_sleep": _sleep,
           "alog": lambda *a, **k: None, "geo": lambda k: 300,
           "room_key": lambda n: str(n),
           "texts": lambda d: [l["text"] for l in d.get("lines", [])],
           "is_live_list": lambda d: any(l["text"] == "正在直播" for l in d.get("lines", [])),
           "is_drawer": lambda d: any(l["text"] == "常用功能" for l in d.get("lines", [])),
           "is_lock_screen": lambda d: False, "is_login_page": lambda d: False,
           "page_stable": lambda d: any(l["text"] == "说点什么" for l in d.get("lines", [])),
           "host_state": lambda room, d: "same"}
    for _name in ("_entry_frame_state", "try_enter_room"):
        _fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == _name)
        exec(compile(ast.Module([_fn], []), "runner.py", "exec"), _ns)
    _st, _d = _ns["try_enter_room"]("陈泽", 65, 600)
    return _st, _taps, round(_clock[0] - 1000.0, 1)
_st, _taps, _el = _enter_case(["in"])  # 第1次进: 只点1次立刻停
assert _st == "entered" and _taps == [(0.0, 180, 450)] and _el == 3.0, (_st, _taps, _el)
_st, _taps, _el = _enter_case(["list", "list", "list", "in"])  # 第4次进
assert _st == "entered" and [t[0] for t in _taps] == [0.0, 3.0, 6.0, 9.0] and _el == 12.0, (_st, _taps, _el)
_st, _taps, _el = _enter_case(["list", "list", "list", "list"])  # 4次进不去12秒走
assert _st == "list" and len(_taps) == 4 and _el == 12.0, (_st, _taps, _el)
_st, _taps, _el = _enter_case(["wrong"])  # 进错页面停点不乱点
assert _st == "wrong" and len(_taps) == 1, (_st, _taps, _el)
print("enter taps 0/3/6/9 x4 leave at 12s ok (2026-12-21 user)")

# --- 断连提醒每次断都报(2026-12-21 17:42用户定, 覆盖10分钟只报一次) ---
import tempfile, os, json, datetime
_wd_alert_fn = next(n for n in _wd_tree.body if isinstance(n, ast.FunctionDef) and n.name == "alert")
with tempfile.TemporaryDirectory() as _td:
    _clock = [2000.0]
    class _WT:
        @staticmethod
        def time(): return _clock[0]
    _ans = {"time": _WT, "os": os, "json": json, "datetime": datetime,
            "LOG_DIR": _td, "STATE_DIR": _td, "iso": lambda: "2026-12-21T17:42:00+08:00",
            "clog": lambda *a, **k: None, "_last_alert": {}, "_disconnect_alert_active": [False]}
    exec(compile(ast.Module([_wd_alert_fn], []), "watchdog.py", "exec"), _ans)
    _al = _ans["alert"]
    assert _al("channel", 4, "t", [], "probe adb=False bridge=True", escalate=True) is not None  # 断: 报
    _clock[0] += 60
    assert _al("channel", 4, "t", [], "probe adb=False bridge=True", escalate=True) is None  # 持续断: 不重复
    _clock[0] += 60
    assert _al("channel", 4, "t", [], "probe adb=True bridge=True") is not None  # 恢复清状态
    _clock[0] += 60  # 距首次断仅180秒(<10分钟)又断: 新一次必须再报
    assert _al("channel", 4, "t", [], "probe adb=False bridge=False", escalate=True) is not None
    # 其他告警仍10分钟去重, 不受影响
    assert _al("failure_rate", 3, "t", [], "x", escalate=True) is not None
    assert _al("failure_rate", 3, "t", [], "x", escalate=True) is None
print("disconnect alert per-incident, recovered-then-down re-alerts ok (2026-12-21 user)")

# --- 进房身份简化(2026-12-21 17:46用户定: 关注直播进去就信) ---
import re as _re2
_hs_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "host_state")
_hns = {"re": _re2, "geo": lambda k: (0, 0), "GEO_DEFAULT": {"exit_xy": (0, 0)},
        "is_live_list": lambda d: False, "is_lock_screen": lambda d: False,
        "is_login_page": lambda d: False,
        "is_followed": lambda n: n in ("陈泽", "陈伯", "旭旭宝宝", "国岳"),
        "canon_room": lambda n: n, "COORD": None,
        "_ENTRY_FROM_FOLLOWED_LIST": [True]}
exec(compile(ast.Module([_hs_fn], []), "runner.py", "exec"), _hns)
_hs = _hns["host_state"]
_unread = {"lines": [{"text": "说点什么", "x": 200, "y": 1400}]}  # 名片没读到
_blocked = {"lines": [{"text": "发送", "x": 600, "y": 900},
                      {"text": "点点关注", "x": 200, "y": 1000}]}  # 名片被评论框挡
_other = {"lines": [{"text": "国岳", "x": 180, "y": 90, "score": .99}]}
_fake = {"lines": [{"text": "国岳同款店", "x": 180, "y": 90, "score": .99}]}
_low = {"lines": [{"text": "陈", "x": 180, "y": 90, "score": .5}]}
assert _hs("陈泽", _unread) == "same"    # 关注列表来源+看不清: 放行
assert _hs("陈泽", _blocked) == "same"   # 名片被挡: 放行
assert _hs("陈泽", _low) == "same"       # 读不清低分: 放行
assert _hs("陈泽", _other) == "other"    # 明确别人: 拦
assert _hs("国岳", _fake) == "other"     # 同款店仿冒: 拦
_hns["_ENTRY_FROM_FOLLOWED_LIST"][0] = False
assert _hs("陈泽", _unread) == "unknown"  # 非关注来源看不清: 不参加
assert _hs("陈泽", _other) == "other"
print("identity from followed list trusted, other/fake blocked ok (2026-12-21 user)")
