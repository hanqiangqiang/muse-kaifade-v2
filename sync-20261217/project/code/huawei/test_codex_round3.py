# -*- coding: utf-8 -*-
"""Codex第三轮离线测试: 列表候选严格匹配/重启续守85秒/核验关不掉不记成功/
175vs345出发前决定/共享状态损坏/列表页不算无图标/截断房名。不碰手机。"""
import os, sys, time, tempfile, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import coord
_tmp = tempfile.mkdtemp(prefix='coord-r3-')
coord.SHARED_DIR=_tmp; coord.STATE_PATH=os.path.join(_tmp,'state.json'); coord.LOCK_PATH=os.path.join(_tmp,'state.lock')
import runner as R
R.STATE_DIR=_tmp  # 隔离真实status-now(Codex五轮Windows复跑)
R.ROOM_STATE_PATH=os.path.join(_tmp,'room_state.json')  # V7隔离正式冷却状态, 防测试覆盖
R.COORD=coord; now=time.time()
F=["国岳","孙铱","巴图","刘媛媛","陈三废","陈泽","陈伯","旭旭宝宝"]
R.CFG.update({"mode":"live","join_at_s":180,"return_lead_s":180,"all_prizes":False,"followed_rooms":F})
R.alog=lambda *a,**k: None
# 1 列表候选: 第一行仿冒第二行真房, find_in_list只点第二行
assert not coord.same_room_strict("国岳同款店","国岳")
assert coord.same_room_strict("国岳","国岳")
assert coord.same_room_strict("国岳17号数...","国岳17号数字...")
assert coord.followed_known(R.room_key,"国岳17号数字...",F) is True
assert coord.followed_known(R.room_key,"国岳同款店",F) is False
R.swipe=lambda *a,**k: None; R.time.sleep=lambda s: None
R.list_rooms=lambda: ([("国岳同款店",65,500),("国岳",65,900)],{"lines":[]})
assert R.find_in_list("国岳",deadline=time.time()+60)==(65,900)
# 小米三人翻屏守名单: 名单无三人时不进房
R.CFG["followed_rooms"]=["国岳"]; entered=[]
R.check_room=lambda *a,**k: entered.append(a) or "nobag"
R.list_rooms=lambda: ([("陈泽",65,500)],{"lines":[]}); R.navigate_to_list=lambda: None
R.visited_at.clear(); R.room_next_scan=lambda n: 0
assert R.scan_for_trio() is None and not entered
R.CFG["followed_rooms"]=F
# 手机壳非目标: handle_panel不参加
R.queue[:]=[]; joined=[]
R.join_panel=lambda *a,**k: joined.append(a) or True
d={"lines":[{"text":"超级福袋 福袋奖品 手机壳 02:00后开奖 参与任务","x":360,"y":600}]}
assert R.handle_panel("国岳",d)=="skip" and not joined
# 仿冒房进参加函数被拦
d2={"lines":[{"text":"超级福袋 福袋奖品 iPhone 17 02:00后开奖 参与任务","x":360,"y":600}]}
assert R.handle_panel("国岳同款店",d2)=="skip" and not joined
# 2 重启续守85秒优先于另一轮iPhone
qs=[{"room":"孙坚","prize":"iPhone 17","draw":now+60},
    {"room":"国岳","prize":"iPhone 17","draw":now+85,"_recover_guard":True}]
assert coord.pick_divided(R.room_key,qs,{"ts":now,"queue":[],"claims":[]},now,lead=180)["room"]=="国岳"
assert R.pick_queue(qs,now,lead=180)["room"]=="国岳"
# paid_total持久化保留
R.POSSIBLY_JOINED_PATH=os.path.join(_tmp,'pj.json')
assert R.save_possibly_joined("国岳","iPhone 17",now+85,paid_total=1)
assert R.save_possibly_joined("国岳","iPhone 17",now+85,state="joined")
assert R.load_possibly_joined()["paid_total"]==1
# 3 核验关不掉/无关闭入口 -> None不记成功
R.LAST_PANEL_SLOT=None; R.tap=lambda *a: None; R.ocr_safe=lambda: {"lines":[{"text":"超级福袋 任务已完成 等待开奖","x":360,"y":600}]}
assert R.reopen_panel_verify("国岳",{"lines":[]}) is None
panel_d={"lines":[{"text":"X","x":650,"y":600},{"text":"超级福袋","x":360,"y":700}]}
assert R.reopen_panel_verify("国岳",panel_d) is None
# 4 175红米 vs 345 iPhone出发前决定: 不选175, iPhone到期选iPhone
qs=[{"room":"国岳","prize":"红米","draw":now+175},{"room":"孙坚","prize":"iPhone 17","draw":now+345}]
assert coord.pick_divided(R.room_key,qs,{"ts":now,"queue":[],"claims":[]},now,lead=180) is None
assert R.pick_queue(qs,now,lead=180) is None
assert coord.pick_divided(R.room_key,qs,{"ts":now,"queue":[],"claims":[]},now+170,lead=180)["room"]=="孙坚"
# 共享状态损坏: 不当空, 认领拒绝且原文件不被覆盖
open(coord.STATE_PATH,'w').write('{broken')
ok,det=coord.try_join_claim('huawei',R.room_key,'国岳',now+300,account='huawei')
assert not ok and 'state_corrupt' in det['reason'],det
assert open(coord.STATE_PATH).read()=='{broken'
assert coord.publish('huawei',[],None,{},0) is False
assert open(coord.STATE_PATH).read()=='{broken'
os.remove(coord.STATE_PATH)
# 图标: 列表页不算稳定, 直播间页算
list_d={"lines":[{"text":"正在直播","x":100,"y":80},{"text":"直播中","x":100,"y":300},{"text":"国岳","x":100,"y":500},{"text":"孙坚","x":100,"y":700},{"text":"关注","x":100,"y":900}]}
room_d={"lines":[{"text":"国岳","x":100,"y":200},{"text":"关注","x":100,"y":300},{"text":"说点什么","x":100,"y":1400},{"text":"购物","x":100,"y":1200},{"text":"评论","x":100,"y":1300}]}
assert R.is_live_list(list_d) and not R.page_stable(list_d) and R.page_stable(room_d)
print("test_codex_round3 ALL PASS")
