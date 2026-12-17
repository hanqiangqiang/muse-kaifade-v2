# -*- coding: utf-8 -*-
import sys, time
import os; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import coord
rk = lambda s: (s or "").strip().rstrip(".…")
now = time.time()
def peer(queue=(), guard=None, ts=None, recent=None, browse=None, doing="", intent=None):
    return {"ts": ts or now, "queue": list(queue), "guard": guard,
            "recent_checks": recent or {}, "browse_due_at": browse, "doing": doing, "intent": intent}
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
assert len(coord.import_peer_queue(rk, [], p, now)) == 1
# 查房去重/刷视频错开
assert coord.peer_recently_checked(rk, "琦儿", peer(recent={"琦儿": now - 30}), now)
assert not coord.peer_recently_checked(rk, "琦儿", peer(recent={"琦儿": now - 300}), now)
assert coord.browse_stagger(peer(browse=now + 120), now, now) == now + 420
assert coord.browse_stagger(peer(browse=now + 590), now, now) is None  # 2026-12-17 regression: 10min apart already staggered, must not defer past 70min cap
assert coord.browse_stagger(peer(browse=now + 300), now, now - 1800) is None
# shared batch imported once only: missed/removed entry must not be re-imported (2026-12-16 tight loop)
seen = set()
p = peer(queue=[{"room": "roomA", "prize": "iPhone17", "draw": now + 400}])
assert len(coord.import_peer_queue(rk, [], p, now, seen=seen)) == 1
assert coord.import_peer_queue(rk, [], p, now, seen=seen) == []
assert coord.import_peer_queue(rk, [], p, now + 300, seen=seen) == []
# 2026-12-17 intent claim + unfollowed shared filter
p = peer(intent={"room": "刘媛媛", "prize": "iPhone17", "draw_epoch": now + 240})
a, d, q = coord.decide(rk, "刘媛媛", "iPhone17", now + 238,
                       [{"room": "陈三废", "prize": "iPhone17", "draw": now + 400}], p, now)
assert a == "skip_other", (a, d)
assert coord.peer_claim(p)["room"] == "刘媛媛"
p = peer(queue=[{"room": "孙铱", "prize": "iPhone17", "draw": now + 400},
                {"room": "国岳", "prize": "iPhone18Pro", "draw": now + 400}])
imp = coord.import_peer_queue(rk, [], p, now, known=lambda r: "国岳" in r)
assert len(imp) == 1 and imp[0]["room"] == "国岳", imp
print("coord tests all pass")
