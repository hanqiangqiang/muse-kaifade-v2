# -*- coding: utf-8 -*-
"""2026-12-18合批部署离线测试 A-E, 纯函数/静态, 不碰手机不碰正式state。"""
import ast, pathlib, re, sys, time
here = pathlib.Path(__file__).parent
sys.path.insert(0, str(here))
import coord
rk = lambda x: coord.strict_room_key(x)
now = time.time()
# A 变体/仿冒/潮爸只记录不放行
assert coord.followed_known(rk, "贾乃亮12.18早.", ["贾乃亮"]) is True
assert coord.followed_known(rk, "贾乃亮12.1...", ["贾乃亮"]) is True
assert coord.followed_known(rk, "贾乃亮同款店", ["贾乃亮"]) is False
assert coord.followed_known(rk, "贾乃亮早", ["贾乃亮"]) is False
assert coord.followed_known(rk, "陈伯(全能王)", ["陈伯"]) is True
assert coord.followed_known(rk, "潮爸老刘间", ["潮爸老刘"]) is False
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
