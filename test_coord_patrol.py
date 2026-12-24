# -*- coding: utf-8 -*-
import os, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import coord
# isolate shared state
_d = tempfile.mkdtemp()
coord.SHARED_DIR = _d
coord.STATE_PATH = os.path.join(_d, "state.json")
coord.LOCK_PATH = os.path.join(_d, "state.lock")
rk = lambda r: (r or "").replace("...", "").strip()
now = time.time()
# shadow: online peer queue not executable, takeover is
peer = {"ts": now, "queue": [{"room": "国岳", "prize": "iPhone17", "draw": now + 600}], "guard": None, "recent_checks": {}, "claims": []}
assert coord.shadow_peer_queue(peer, now)[0]["shadow"] is True
assert coord.import_peer_queue(rk, [], peer, now, takeover=False) == []
assert len(coord.import_peer_queue(rk, [], peer, now, takeover=True)) == 1
# scan claim: first wins, peer rejected with owner/within, same owner refresh ok
ok, d = coord.try_scan_claim("huawei", rk, "国岳", 300, now=now); assert ok, d
ok, d = coord.try_scan_claim("xiaomi", rk, "国岳", 300, now=now + 10)
assert not ok and d["owner"] == "huawei" and d["within_used"] == 300 and d["reason"] == "peer_scan_claim", d
ok, d = coord.try_scan_claim("huawei", rk, "国岳", 300, now=now + 20); assert ok, d
# join claim single-draw: peer rejected; allow_double different account ok
coord.publish("huawei", [], None, {}, 0, "")
coord.publish("xiaomi", [], None, {}, 0, "")
ok, d = coord.try_join_claim("huawei", rk, "刘媛媛", now + 300, now=now, account="huawei"); assert ok, d
ok, d = coord.try_join_claim("xiaomi", rk, "刘媛媛", now + 300, now=now + 5, account="xiaomi")
assert not ok and d["reason"] in ("peer_claim", "peer_join_claim_or_guard"), d
ok, d = coord.try_join_claim("xiaomi", rk, "刘媛媛", now + 300, now=now + 6,
                             account="xiaomi", allow_double=True, double_decided=True)
assert ok, d
# 100x same account same round: join_claims key unique
for i in range(100):
    coord.try_join_claim("huawei", rk, "陈三废", now + 900, now=now + i, account="huawei", allow_double=True)
st = coord.read_state()
keys = [k for k in st["join_claims"] if k.startswith("陈三废|")]
assert len(keys) == 1, keys
print("test_coord_patrol PASS")
