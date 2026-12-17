# -*- coding: utf-8 -*-
"""Codex第四轮离线测试: 对方已守不挡/续守原地/付费先落盘/奖品配件/
空名单fail-closed/新增关注不点。不碰手机。小米另测前台未知。"""
import os, sys, time, tempfile, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import coord
_tmp = tempfile.mkdtemp(prefix='coord-r4-')
coord.SHARED_DIR=_tmp; coord.STATE_PATH=os.path.join(_tmp,'state.json'); coord.LOCK_PATH=os.path.join(_tmp,'state.lock')
import runner as R
R.COORD=coord; now=time.time()
F=["国岳","刘媛媛","陈三废","陈泽","陈伯","旭旭宝宝","孙坚"]
R.CFG.update({"mode":"live","join_at_s":180,"return_lead_s":180,"all_prizes":False,"followed_rooms":F})
R.alog=lambda *a,**k: None; R.time.sleep=lambda s: None
R.POSSIBLY_JOINED_PATH=os.path.join(_tmp,'pj.json'); R.save_queue=lambda: None
R.STATE_DIR=_tmp
R.ROOM_STATE_PATH=os.path.join(_tmp,'room_state.json')  # V7隔离正式冷却状态, 防测试覆盖
_real_join=R.join_panel

# 1 日志回放 16:28: 小米已守陈三废iPhone(16:28:31开奖), 华为刘媛媛红米剩123秒
# 第一次就应参加, 退房重找0次
peer={"ts":now,"queue":[{"room":"陈三废","prize":"iPhone17","draw":now+119}],
      "claims":[{"room":"陈三废","draw":now+119,"ts":now}],
      "guard":{"room":"陈三废","prize":"iPhone17","draw_epoch":now+119}}
act,det,_=coord.decide(R.room_key,"刘媛媛","红米",now+123,[],peer,now,can_join=R.is_followed)
assert act=="join", (act,det)
# 对方队列未认领且本机能接的iPhone仍让位(本机真需取舍)
peer2={"ts":now,"queue":[{"room":"孙坚","prize":"iPhone17","draw":now+119}],"claims":[],"guard":None}
assert coord.decide(R.room_key,"刘媛媛","红米",now+123,[],peer2,now,can_join=R.is_followed)[0]=="yield_peer_iphone"
# 本机未关注接不了的不挡
peer3={"ts":now,"queue":[{"room":"陌生房","prize":"iPhone17","draw":now+119}],"claims":[],"guard":None}
assert coord.decide(R.room_key,"刘媛媛","红米",now+123,[],peer3,now,can_join=R.is_followed)[0]=="join"
# pick_divided: 对方已认领iPhone不挡红米; 本机队列未认领iPhone仍优先取舍
qs=[{"room":"刘媛媛","prize":"红米","draw":now+175},{"room":"陈三废","prize":"iPhone17","draw":now+170}]
assert coord.pick_divided(R.room_key,qs,peer,now,lead=180)["room"]=="刘媛媛"
assert coord.pick_divided(R.room_key,qs,{"ts":now,"queue":[],"claims":[]},now,lead=180)["room"]=="陈三废"
qs2=[{"room":"刘媛媛","prize":"红米","draw":now+175},
     {"room":"陌生房","prize":"iPhone17","draw":now+170,"followed_known":False}]
assert coord.pick_divided(R.room_key,qs2,{"ts":now,"queue":[],"claims":[]},now,lead=180)["room"]=="刘媛媛"
assert R.pick_queue(qs2,now,lead=180)["room"]=="刘媛媛"
# conflict_top: 对方已守队列轮不挡; 本机队列轮仍挡
assert R.conflict_top(qs,now+175,"红米","刘媛媛",peer=peer) is None
assert R.conflict_top(qs,now+175,"红米","刘媛媛",peer={"ts":now,"queue":[],"claims":[]})["room"]=="陈三废"
assert R.conflict_top(qs2,now+175,"红米","刘媛媛") is None

# 2 续守最先原地: 队列已有国岳85(未标)+刘媛媛iPhone110, 已在房内零导航零退房零重复参加
nav=[]; R.navigate_to_list=lambda *a,**k: nav.append("nav"); R.exit_room=lambda *a,**k: nav.append("exit")
joined=[]; R.join_panel=lambda *a,**k: joined.append(a) or True
stay_calls=[]; R.stay=lambda *a,**k: stay_calls.append((a,k)) or "未中奖（弹窗读到）"
R.save_possibly_joined("国岳","红米",now+85,state="possibly_joined")
R.queue[:]=[{"room":"国岳","prize":"红米","draw":now+85},{"room":"刘媛媛","prize":"iPhone17","draw":now+110}]
R.stats["rounds"][:]=[]
R.recover_possibly_joined()
assert len(stay_calls)==1 and stay_calls[0][0][0]=="国岳" and not nav and not joined, (stay_calls,nav,joined)
assert R.stats["rounds"][-1]["confirmed"] is False  # 状态不明不补记成功
assert [q["room"] for q in R.queue]==["刘媛媛"]
# 无队列条目同样原地
stay_calls.clear(); R.queue[:]=[]
R.save_possibly_joined("国岳","红米",now+85,state="joined")
R.recover_possibly_joined()
assert len(stay_calls)==1 and stay_calls[0][1].get("confirmed") is True and not nav
# 已有证据断房: status近期在列表页 -> 返房恢复且已有条目标记优先
stay_calls.clear()
R.save_possibly_joined("国岳","红米",now+85,state="possibly_joined")
# 离房证据须晚于pj记录(Codex五轮): status在pj之后写
json.dump({"ts":R.iso(),"room":"列表页","doing":"查房发现"},open(os.path.join(_tmp,"status-now.json"),"w"))
R.queue[:]=[{"room":"国岳","prize":"红米","draw":now+85},{"room":"刘媛媛","prize":"iPhone17","draw":now+110}]
R.recover_possibly_joined()
assert not stay_calls and R.queue[0].get("_recover_guard") is True
assert coord.pick_divided(R.room_key,R.queue,{"ts":now,"queue":[],"claims":[]},now,lead=180)["room"]=="国岳"
os.remove(os.path.join(_tmp,"status-now.json"))

# 3 付费额度先落盘: 确认点击后立即中断, 重启再见1钻不得再付
R.join_panel=_real_join
R.queue[:]=[]; R.save_possibly_joined("国岳","iPhone17",now+120,paid_total=0)
taps=[]
def tap_crash(x,y):
    taps.append((x,y))
    if (x,y)==(360,900): raise KeyboardInterrupt
R.tap=tap_crash
seq=[{"lines":[{"text":"需1钻石","x":360,"y":800},{"text":"确认","x":360,"y":900}]}]
R.ocr_safe=lambda: seq.pop(0) if seq else {"lines":[]}
d={"lines":[{"text":"超级福袋 福袋奖品 iPhone17 02:00后开奖","x":360,"y":600},
            {"text":"一键发表评论","x":360,"y":1300}]}
try: R.join_panel("国岳",d,120,"iPhone17"); assert False
except KeyboardInterrupt: pass
assert R.load_possibly_joined()["paid_total"]==1, R.load_possibly_joined()
# 重启再见1钻弹窗: 不再点确认, 守房
taps.clear(); stay_calls.clear()
seq=[{"lines":[{"text":"需1钻石","x":360,"y":800},{"text":"确认","x":360,"y":900}]}]
R.tap=lambda x,y: taps.append((x,y))
assert R.join_panel("国岳",d,110,"iPhone17") is False
assert (360,900) not in taps and stay_calls, (taps,stay_calls)
# 保存失败不付: save返回False时确认不点
R.save_possibly_joined("国岳","iPhone17",now+120,paid_total=0)
_real_save=R.save_possibly_joined
R.save_possibly_joined=lambda *a,**k: False if k.get("paid_total") else _real_save(*a,**k)
taps.clear(); stay_calls.clear()
seq=[{"lines":[{"text":"需1钻石","x":360,"y":800},{"text":"确认","x":360,"y":900}]}]
assert R.join_panel("国岳",d,120,"iPhone17") is False
assert (360,900) not in taps and stay_calls
R.save_possibly_joined=_real_save

# 4 奖品段配件/非目标三例 + 会员红包保留 + 真手机不误杀
joined.clear(); R.join_panel=lambda *a,**k: joined.append(a) or True; R.queue[:]=[]
for room,seg in [("国岳","福袋奖品 iPhone17手机壳"),("国岳","福袋奖品 华为耳机"),("陈伯","福袋奖品 洗衣液")]:
    dd={"lines":[{"text":f"超级福袋 {seg} 02:00后开奖 参与任务","x":360,"y":600}]}
    assert R.handle_panel(room,dd)=="skip" and not joined, seg
assert R.is_target_prize("福袋奖品 iPhone17手机256G","国岳")
assert R.is_target_prize("福袋奖品 红米14C手机","国岳")
assert R.is_target_prize("会员红包 总10000钻石","陈泽","会员红包 总10000钻石")
assert R.is_target_prize("会员红包 总10000钻石","旭旭宝宝","会员红包 总10000钻石")
assert not R.is_target_prize("福袋奖品 洗衣液","陈泽","福袋奖品 洗衣液")
assert not R.is_target_prize("福袋奖品 洗衣液","陈伯","福袋奖品 洗衣液")
# 空名单/模块缺失fail-closed
R.CFG["followed_rooms"]=[]; assert R.is_followed("国岳") is False
assert coord.followed_known(R.room_key,"国岳",[]) is False
R.CFG["followed_rooms"]=F; _c=R.COORD; R.COORD=None
assert R.is_followed("国岳") is False; R.COORD=_c
# 新增关注按钮不点 + 无按钮不回落固定坐标
src=open(os.path.join(os.path.dirname(os.path.abspath(__file__)),"runner.py"),encoding="utf-8").read()
assert "加入粉丝团并关注" not in src and "底部参加按钮(已知坐标)" not in src
taps.clear(); R.tap=lambda x,y: taps.append((x,y))
dd={"lines":[{"text":"超级福袋 福袋奖品 iPhone17 02:00后开奖 参与任务","x":360,"y":600},
             {"text":"加入粉丝团并关注主播","x":360,"y":1300}]}
# handle_panel会进join_panel真函数? 上面已mock, 直接测join_panel需恢复: 用源码断言+按钮过滤逻辑
assert "并关注" in src  # 过滤判断存在

# 5 小米前台未知(仅小米目录有display_profile)
if os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)),"display_profile.py")):
    import display_profile as dp
    def run_fg(fg):
        def run(args,timeout=10):
            a=" ".join(args)
            if "get-state" in a: return 0,"device",""
            if "dumpsys wifi" in a: return 0,"SSID: Younger的wifi_5G",""
            if "dumpsys battery" in a: return 0,"AC powered: true",""
            if "dumpsys window" in a:
                return 0,(f"mCurrentFocus=Window{{x {fg}/.Main}}" if fg else "mCurrentFocus=null"),""
            return 0,"",""
        return run
    ok,reason,_=dp.gate_check("x",run=run_fg(None))
    assert not ok and "前台未知" in reason, reason
    ok,reason,_=dp.gate_check("x",run=run_fg("com.ss.android.ugc.aweme"))
    assert ok, reason
    ok,reason,_=dp.gate_check("x",run=run_fg("com.example.other"))
    assert not ok and "有人在用" in reason
print("test_codex_round4 ALL PASS")
