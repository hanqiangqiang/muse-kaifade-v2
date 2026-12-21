# -*- coding: utf-8 -*-
import sys, time
import os; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import coord
rk = lambda s: (s or "").strip().rstrip(".…")
now = time.time()
def peer(queue=(), guard=None, ts=None, recent=None, browse=None, doing=""):
    return {"ts": ts or now, "queue": list(queue), "guard": guard,
            "recent_checks": recent or {}, "browse_due_at": browse, "doing": doing}
# 用户例: 小米5分钟iPhone, 华为3分钟iPhone -> 都去近的
p = peer(queue=[{"room": "华为房", "prize": "iPhone17", "draw": now + 180}])
a, d, q = coord.decide(rk, "小米房", "iPhone17", now + 300, [], p, now)
assert a == "redirect_near" and q["room"] == "华为房", (a, d)
# 同批次对方已守+有其他轮 -> 去别的
p = peer(guard={"room": "陈三废", "prize": "红米", "draw_epoch": now + 120},
         queue=[{"room": "四火", "prize": "iPhone17", "draw": now + 400}])
a, d, q = coord.decide(rk, "陈三废", "红米", now + 125, [], p, now)
assert a == "skip_other" and q["room"] == "四火", (a, d)
# 同批次对方已守+无其他轮 -> 双守
p = peer(guard={"room": "陈三废", "prize": "iPhone17", "draw_epoch": now + 120})
a, _, _ = coord.decide(rk, "陈三废", "iPhone17", now + 118, [], p, now)
assert a == "join"
# 跨台撞时间: 我红米, 对方iPhone差100秒 -> 让位
p = peer(queue=[{"room": "四火", "prize": "iPhone17", "draw": now + 220}])
a, _, _ = coord.decide(rk, "陈三废", "红米", now + 120, [], p, now)
assert a == "yield_peer_iphone"
# 对方离线 -> 独立参加 + 接管队列
p = peer(queue=[{"room": "四火", "prize": "iPhone17", "draw": now + 400}], ts=now - 600)
a, _, _ = coord.decide(rk, "陈三废", "红米", now + 120, [], p, now)
assert a == "join"
imp = coord.import_peer_queue(rk, [], p, now, takeover=True)
assert len(imp) == 1 and imp[0]["shared_from"] == "peer_takeover"
# 共享发现去重
p = peer(queue=[{"room": "四火", "prize": "iPhone17", "draw": now + 400}])
assert coord.import_peer_queue(rk, [{"room": "四火", "draw": now + 405}], p, now) == []
assert coord.import_peer_queue(rk, [], p, now) == []  # online peer queue is shadow only
assert len(coord.shadow_peer_queue(p, now)) == 1
# 查房去重/刷视频错开
assert coord.peer_recently_checked(rk, "琦儿", peer(recent={"琦儿": now - 30}), now)
assert not coord.peer_recently_checked(rk, "琦儿", peer(recent={"琦儿": now - 300}), now)
assert coord.browse_stagger(peer(browse=now + 120), now, now) == now + 420
assert coord.browse_stagger(peer(browse=now + 590), now, now) is None  # 2026-12-17 regression: 10min apart already staggered, must not defer past 70min cap
assert coord.browse_stagger(peer(browse=now + 300), now, now - 1800) is None
# shared batch imported once only: missed/removed entry must not be re-imported (2026-12-16 tight loop)
seen = set()
p = peer(queue=[{"room": "roomA", "prize": "iPhone17", "draw": now + 400}])
assert len(coord.import_peer_queue(rk, [], p, now, takeover=True, seen=seen)) == 1
assert coord.import_peer_queue(rk, [], p, now, seen=seen) == []
assert coord.import_peer_queue(rk, [], p, now + 300, seen=seen) == []
# 2026-12-17小米返房慢: 未关注共享轮标注+不选, 撞时间认领分工
assert coord.followed_known(rk, "孙铱17号..", ["陈三废姐弟", "国岳"]) is False
assert coord.followed_known(rk, "国岳17号数...", ["陈三废姐弟", "国岳"]) is True
assert coord.followed_known(rk, "孙铱", []) is False  # Codex四轮空名单fail-closed
p = peer(queue=[{"room": "孙铱17号..", "prize": "iPhone17", "draw": now + 400}])
imp = coord.import_peer_queue(rk, [], p, now, takeover=True, followed_rooms=["国岳"])
assert imp[0]["followed_known"] is False
qs = [{"room": "宜婴", "prize": "iPhone17", "draw": now + 100, "followed_known": False},
      {"room": "孙铱", "prize": "iPhone17", "draw": now + 100, "followed_known": False},
      {"room": "刘媛媛", "prize": "iPhone17", "draw": now + 400, "followed_known": True}]
assert coord.pick_divided(rk, qs, peer(), now) is None  # 未关注不返房找
qs = [{"room": "数字管理", "prize": "iPhone18Pro", "draw": now + 100},
      {"room": "国岳", "prize": "iPhone18Pro", "draw": now + 102}]
p = peer(guard={"room": "数字管理", "prize": "iPhone18Pro", "draw_epoch": now + 100})
assert coord.pick_divided(rk, qs, p, now)["room"] == "国岳"  # 对方已守, 我去别的
p = peer(); p["claims"] = [{"room": "国岳", "draw": now + 102, "ts": now}]
assert coord.pick_divided(rk, qs, p, now)["room"] == "数字管理"  # 对方已认领国岳
assert coord.pick_divided(rk, qs[:1], peer(guard={"room": "数字管理", "draw_epoch": now + 100}), now) is None  # Codex二轮: 对方已守不重复返房, 巡别的房(双守只在已进房decide路径)
# 2026-12-21 iPhone>MacBook>其他: 我MacBook撞对方未认领iPhone差120 -> 让位去接iPhone
p = peer(queue=[{"room": "四火", "prize": "iPhone17", "draw": now + 240}])
a, _, q = coord.decide(rk, "罗拉密码", "MacBook Pro", now + 120, [], p, now)
assert a == "yield_peer_iphone" and q["room"] == "四火", (a, q)
# 我MacBook, 对方iPhone差480 -> 不让位, 先抽MacBook
p = peer(queue=[{"room": "四火", "prize": "iPhone17", "draw": now + 600}])
a, _, _ = coord.decide(rk, "罗拉密码", "MacBook Pro", now + 120, [], p, now)
assert a == "join", a
# 我iPhone撞对方MacBook -> 不让位
p = peer(queue=[{"room": "罗拉密码", "prize": "MacBook Pro", "draw": now + 240}])
a, _, _ = coord.decide(rk, "四火", "iPhone17", now + 120, [], p, now)
assert a == "join", a
# 用户点名MacBook轮撞对方iPhone -> 不让位(用户提醒最高)
p = peer(queue=[{"room": "四火", "prize": "iPhone17", "draw": now + 240}])
a, _, _ = coord.decide(rk, "罗拉密码", "MacBook Pro", now + 120, [], p, now, user_round=True)
assert a == "join", a
# pick_divided: MacBook早iPhone120选iPhone; 早480先MacBook; 边界179/180/181
for _d, _want in ((120, "彩虹夫妇"), (480, "罗拉密码"), (179, "彩虹夫妇"), (180, "罗拉密码"), (181, "罗拉密码")):
    _qs = [{"room": "罗拉密码", "prize": "MacBook Pro", "draw": now + 100},
           {"room": "彩虹夫妇", "prize": "iPhone17", "draw": now + 100 + _d}]
    assert coord.pick_divided(rk, _qs, peer(), now, lead=300)["room"] == _want, _d
assert coord._prio("iPhone17") == 0 and coord._prio("MacBook Pro") == 1 and coord._prio("红米14C") == 2
print("coord tests all pass")

# --- 接手门槛分手机(2026-12-21 17:43用户定: 小米>=40/华为>=75, 覆盖60->20) ---
assert coord.takeover_min_s("xiaomi") == 40 and coord.takeover_min_s("huawei") == 75
for _dev, _secs, _want in (("xiaomi", 39, 0), ("xiaomi", 40, 1), ("xiaomi", 41, 1),
                           ("huawei", 74, 0), ("huawei", 75, 1), ("huawei", 76, 1)):
    _p = peer(queue=[{"room": "四火", "prize": "iPhone17", "draw": now + _secs}], ts=now - 600)
    _imp = coord.import_peer_queue(rk, [], _p, now, takeover=True, device_id=_dev)
    assert len(_imp) == _want, (_dev, _secs, _imp)
# 让位接手同样按本机门槛: 华为剩74不让位赶, 75让位; 小米剩40让位, 39不让
for _dev, _secs, _want in (("huawei", 74, "join"), ("huawei", 75, "yield_peer_iphone"),
                           ("xiaomi", 39, "join"), ("xiaomi", 40, "yield_peer_iphone")):
    _p = peer(queue=[{"room": "四火", "prize": "iPhone17", "draw": now + _secs}])
    _a, _, _ = coord.decide(rk, "陈三废", "红米", now + _secs + 100, [], _p, now, my_device=_dev)
    assert _a == _want, (_dev, _secs, _a)
# 已守房不打断/有别的轮分工不硬抢: 对方守同批次+有其他轮 -> 去别的, 不抢守房轮
_p = peer(guard={"room": "陈三废", "prize": "iPhone17", "draw_epoch": now + 100},
          queue=[{"room": "四火", "prize": "iPhone17", "draw": now + 400}])
_a, _, _q = coord.decide(rk, "陈三废", "iPhone17", now + 100, [], _p, now, my_device="huawei")
assert _a == "skip_other" and _q["room"] == "四火", (_a, _q)
print("takeover threshold xiaomi40/huawei75 boundaries ok (2026-12-21 user)")
