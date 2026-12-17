# -*- coding: utf-8 -*-
"""Codex第二轮离线全流程测试: 返房->参加双认领复用/仿冒名/认领释放接管/
175vs345选轮/skip_claimed保留/付费累计/守房恢复1-25秒。不碰手机。"""
import os, sys, time, shutil, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import coord
_tmp = tempfile.mkdtemp(prefix='coord-r2-')
coord.SHARED_DIR = _tmp; coord.STATE_PATH = os.path.join(_tmp, 'state.json'); coord.LOCK_PATH = os.path.join(_tmp, 'state.lock')
import runner as R
R.STATE_DIR=_tmp  # 隔离真实status-now(Codex五轮Windows复跑)
R.ROOM_STATE_PATH=os.path.join(_tmp,'room_state.json')  # V7隔离正式冷却状态, 防测试覆盖
R.COORD = coord
now = time.time()
# --- 严格关注: 仿冒汉字后缀不放行, 实测别名/截断放行 ---
F = ["国岳", "孙铱", "巴图", "孙坚", "琦儿", "刘媛媛", "陈三废", "遥发服装", "高芋芋"]
for bad in ["国岳同款店", "孙铱同款", "巴图同款店", "孙坚同款", "琦儿同款店", "刘媛媛同款", "国岳旗舰店"]:
    assert coord.followed_known(R.room_key, bad, F) is False, bad
for good in ["国岳", "国岳15号", "国岳17号数...", "孙铱", "宜婴红山茶花", "宜婴红山茶花1512",
             "巴图", "巴图&博谷", "孙坚", "刘媛媛", "刘媛媛·媛之有物", "陈三废", "陈三废姐弟",
             "陈三废姐", "刘媛媛·媛", "遥发服装", "遥发服装降温来2万", "高眭眭"]:
    assert coord.followed_known(R.room_key, good, F) is True, good
# --- 选轮: 175普通 vs 345 iPhone 先抽175, 不选未到期 ---
qs = [{"room": "国岳", "prize": "红米", "draw": now + 175},
      {"room": "孙坚", "prize": "iPhone 17", "draw": now + 345}]
# Codex三轮改出发前决定: 175红米撞345 iPhone不出发(原二轮先选175进房后被conflict拦白跑)
assert coord.pick_divided(R.room_key, qs, {"ts": now, "queue": [], "claims": []}, now, lead=180) is None
assert R.pick_queue(qs, now, lead=180) is None
# skip_claimed重试窗内不重选
qs[0]["_claim_retry_at"] = now + 20
assert coord.pick_divided(R.room_key, qs, {"ts": now, "queue": [], "claims": []}, now, lead=180) is None
del qs[0]["_claim_retry_at"]
# --- 认领复用+释放接管双向 ---
coord.publish('huawei', [], None, {}, 0); coord.publish('xiaomi', [], None, {}, 0)
ok, d = coord.try_join_claim('huawei', R.room_key, '国岳', now + 300, account='huawei'); assert ok
ok, d = coord.try_join_claim('huawei', R.room_key, '国岳', now + 300, account='huawei')
assert ok and d['reason'] == 'already_claimed_same_account_reuse', d  # 自己不拦自己
ok, d = coord.try_join_claim('xiaomi', R.room_key, '国岳', now + 300, account='xiaomi'); assert not ok
assert coord.release_join_claim('huawei', R.room_key, '国岳', now + 300)
ok, d = coord.try_join_claim('xiaomi', R.room_key, '国岳', now + 300, account='xiaomi'); assert ok, d
assert coord.release_join_claim('xiaomi', R.room_key, '国岳', now + 300)
ok, d = coord.try_join_claim('huawei', R.room_key, '国岳', now + 300, account='huawei'); assert ok
assert coord.release_join_claim('huawei', R.room_key, '国岳', now + 300)
# 对方刚巡查同房(<60秒)时返房认领被拒, 不重复进房
coord.publish('xiaomi', [], None, {}, 0)
ok, _ = coord.try_scan_claim('xiaomi', R.room_key, '孙坚', 120); assert ok
ok, d = coord.try_join_claim('huawei', R.room_key, '孙坚', now + 120, account='huawei')
assert not ok and d['reason'] == 'peer_scan_claim', d
# --- 完整返房->参加: return_to认领 + handle_panel再认领, join_panel只调1次 ---
R.CFG.update({"mode": "live", "join_at_s": 180, "return_lead_s": 180, "all_prizes": False,
              "followed_rooms": F, "focus_rooms": ["国岳"]})
R.queue[:] = []; R.COORD_PEER[0] = None; R.stats["missed"][:] = []
R.alog = lambda *a, **k: None; R.write_status = lambda *a, **k: None
R.coord_publish = lambda *a, **k: None; R.coord_sync = lambda: None
R.save_queue = lambda: None; R.record_target_prize = lambda *a: None
R.load_possibly_joined = lambda: None
calls = []
_real_join_panel = R.join_panel
R.join_panel = lambda room, d, secs, prize: calls.append(room) or True
fake_d = {"lines": [{"text": "超级福袋 福袋奖品 iPhone 17 02:00后开奖 参与任务", "x": 360, "y": 600}]}
R.check_room = lambda room, ax, ay, claimed=False: R.handle_panel(room, fake_d)
R.find_in_list = lambda room, deadline=None: (100, 100)
coord.publish('huawei', [], None, {}, 0); coord.publish('xiaomi', [], None, {}, 0)
draw = time.time() + 120
R.return_to({"room": "国岳", "prize": "iPhone 17", "draw": draw})
assert calls == ["国岳"], calls  # 双认领复用, 正常参加1次(原版0次)
# 巡房发现直接参加入口同样只参加1次
calls.clear(); coord.release_join_claim('huawei', R.room_key, '国岳', draw)
assert R.handle_panel("国岳", fake_d) == "joined" and calls == ["国岳"], calls
coord.release_join_claim('huawei', R.room_key, '国岳', time.time() + 120)
# 找房失败释放: 对方随后可认领接管
R.find_in_list = lambda room, deadline=None: None
draw2 = time.time() + 100
R.return_to({"room": "孙坚", "prize": "iPhone 17", "draw": draw2, "_return_retries": 1})
ok, d = coord.try_join_claim('xiaomi', R.room_key, '孙坚', draw2, account='xiaomi')
assert ok, d  # 华为找房失败已释放, 小米接管
coord.release_join_claim('xiaomi', R.room_key, '孙坚', draw2)
# 未到返房时间retain不认领
assert R.return_to({"room": "国岳", "prize": "iPhone 17", "draw": time.time() + 345}) == "retain"
ok, d = coord.try_join_claim('xiaomi', R.room_key, '国岳', time.time() + 345, account='xiaomi')
assert ok, d  # retain没占认领
coord.release_join_claim('xiaomi', R.room_key, '国岳', time.time() + 345)
# 可能已参加时_release_claim不释放
coord.try_join_claim('huawei', R.room_key, '琦儿', now + 200, account='huawei')
R.load_possibly_joined = lambda: {"room": "琦儿", "draw_epoch": now + 200, "state": "possibly_joined"}
R._release_claim('琦儿', now + 200)
ok, d = coord.try_join_claim('xiaomi', R.room_key, '琦儿', now + 200, account='xiaomi'); assert not ok
R.load_possibly_joined = lambda: None
# --- 守房恢复1-25秒原地守, 不清除 ---
stayed = []; cleared = []
R.stay = lambda room, draw_epoch, prize="", confirmed=False: stayed.append((room, confirmed)) or "未中奖"
R.clear_possibly_joined = lambda: cleared.append(1)
R.load_possibly_joined = lambda: {"room": "国岳", "prize": "iPhone 17", "draw_epoch": time.time() + 10, "state": "joined"}
R.queue[:] = []; R.recover_possibly_joined()
assert stayed == [("国岳", True)] and not cleared, (stayed, cleared)
R.load_possibly_joined = lambda: {"room": "国岳", "prize": "iPhone 17", "draw_epoch": time.time() + 300, "state": "joined"}
R.recover_possibly_joined(); assert stayed[-1] == ("国岳", True) and len(R.queue) == 0  # Codex四轮: >25秒也原地续守不入普通队列
R.load_possibly_joined = lambda: {"room": "国岳", "draw_epoch": time.time() - 60}
R.recover_possibly_joined(); assert cleared == [1]
# --- 付费累计: 两任务各1钻, 第二次停付守房 ---
R.join_panel = _real_join_panel
orig_sleep = time.sleep; time.sleep = lambda s: None
try:
    seq = [
        {"lines": [{"text": "确认支付 1钻石", "x": 1, "y": 1200}]},            # after tap: confirm dialog
        {"lines": [{"text": "去发表评论 1钻石", "x": 1, "y": 1200}]},          # after pay
        {"lines": [{"text": "去发表评论 1钻石 02:00后开奖", "x": 1, "y": 1200}]},  # verify reopen
    ]
    R.ocr = lambda: seq.pop(0) if seq else {"lines": []}
    R.reopen_panel_verify = lambda room, d: d
    R.save_possibly_joined = lambda *a, **k: True
    R.tap = lambda x, y: None
    R.stay = lambda *a, **k: "未中奖"
    R.stats["rounds"][:] = []
    d0 = {"lines": [{"text": "加入粉丝团 1钻石", "x": 1, "y": 1200}]}
    # panel()取y>350行; find()找按钮; diamond_fee读panel文本
    res = R.join_panel("国岳", d0, 120, "iPhone 17")
    assert res is False  # 第二任务累计2钻停付, 已点守房后返回False(不退房)
finally:
    time.sleep = orig_sleep
shutil.rmtree(_tmp, ignore_errors=True)
# 先到先认领: 华为队列有同轮但未认领, 小米在房内可认领(删huawei_first_queue)
coord.publish('huawei', [{"room": "陈三废", "prize": "iPhone17", "draw": now + 200}], None, {}, 0)
coord.publish('xiaomi', [], None, {}, 0)
ok, d = coord.try_join_claim('xiaomi', R.room_key, '陈三废', now + 200, prefer_peer=True, account='xiaomi')
assert ok, d
coord.release_join_claim('xiaomi', R.room_key, '陈三废', now + 200)
print("codex round2 tests all pass")
