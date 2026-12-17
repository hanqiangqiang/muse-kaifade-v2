# -*- coding: utf-8 -*-
"""Codex第五轮离线测试: 真实main启动续守(保留alog/write_status)/
重开面板ocr超时守房/核验优先成功位/配件类别/共享队列远期同房跳过。
不碰手机。"""
import os, sys, time, tempfile, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import coord
_tmp = tempfile.mkdtemp(prefix='coord-r5-')
coord.SHARED_DIR=_tmp; coord.STATE_PATH=os.path.join(_tmp,'state.json'); coord.LOCK_PATH=os.path.join(_tmp,'state.lock')
import runner as R
R.COORD=coord; now=time.time()
F=["国岳","刘媛媛","陈三废","陈泽","陈伯","旭旭宝宝","孙坚"]
R.CFG.update({"mode":"live","join_at_s":180,"return_lead_s":180,"all_prizes":False,
              "followed_rooms":F,"run_minutes":0,"browse_interval_s":3600,
              "icon_wait_ordinary_s":30,"icon_wait_focus_s":32,"icon_wait_trio_s":42,
              "icon_wait_extend_s":0})
# 真实 alog/write_status 落临时目录, 不 mock 掩盖启动覆盖问题
R.STATE_DIR=_tmp; R.LOG_DIR=_tmp; R.SHOT_DIR=_tmp
R.ROOM_STATE_PATH=os.path.join(_tmp,'room_state.json')  # V7隔离正式冷却状态, 防测试覆盖
R.POSSIBLY_JOINED_PATH=os.path.join(_tmp,'pj.json')
R.BROWSE_STATE_PATH=os.path.join(_tmp,'browse_state.json')
json.dump({"last_browse_at":now}, open(R.BROWSE_STATE_PATH,'w'))
R.time.sleep=lambda s: None
R.DEVICE_LOCK=None; R.elog=lambda: None; R.health=lambda: {"ok":True}
if hasattr(R,"gate_check"): R.gate_check=lambda: (True,"ok")
if hasattr(R,"apply_display"): R.apply_display=lambda *a,**k: (True,{})
if hasattr(R,"restore_original"): R.restore_original=lambda *a,**k: None
stay_calls=[]; nav=[]; joined=[]
R.stay=lambda *a,**k: stay_calls.append((a,k)) or "未中奖（弹窗读到）"
R.navigate_to_list=lambda *a,**k: nav.append("nav")
R.exit_room=lambda *a,**k: nav.append("exit")
R.join_panel_real=R.join_panel
R.join_panel=lambda *a,**k: joined.append(a) or True
R.check_room=lambda *a,**k: nav.append("check") or "skip"
R.return_to=lambda *a,**k: nav.append("return") or None

def run_main(secs, status_room="国岳", doing="守房等开奖", status_age=5, pj_age=10):
    stay_calls.clear(); nav.clear(); joined.clear(); R.stats["rounds"][:]=[]
    draw=time.time()+secs
    json.dump({"room":"国岳","prize":"红米","draw_epoch":draw,"state":"possibly_joined",
               "saved_at":time.time()-pj_age,"paid_total":0}, open(R.POSSIBLY_JOINED_PATH,'w'))
    json.dump({"ts":R.iso(time.time()-status_age),"room":status_room,"doing":doing,
               "guard":{"room":"国岳","draw_epoch":draw}}, open(os.path.join(_tmp,"status-now.json"),'w'))
    json.dump([{"room":"国岳","prize":"红米","draw":draw},
               {"room":"刘媛媛","prize":"iPhone17","draw":time.time()+110}],
              open(os.path.join(_tmp,"queue.json"),'w'))
    for f in ("runner.lock","stop"):
        p=os.path.join(_tmp,f)
        if os.path.exists(p): os.remove(p)
    R.main()
    return draw

# 1 真实 main(): 启动 alog("通道") 覆盖 status 后仍原地守, 85秒/15秒各守1回列表0
for secs in (85,15):
    run_main(secs)
    assert len(stay_calls)==1 and stay_calls[0][0][0]=="国岳", (secs,stay_calls,nav)
    assert nav==[] and joined==[], (secs,nav,joined)
    assert R.stats["rounds"][-1]["confirmed"] is False  # 状态不明不补记成功
# 通道/汇总/异常类 status 不能证明离房
for room,doing in (("通道","通道断恢复"),("汇总","runner结束"),("查房","执行异常")):
    run_main(85,status_room=room,doing=doing)
    assert len(stay_calls)==1 and nav==[], (room,stay_calls,nav)
# 晚于 pj 的明确离房证据(列表页查房)才转返房恢复
run_main(85,status_room="列表页",doing="查房发现")
assert stay_calls==[] and any(q.get("_recover_guard") for q in R.queue), (stay_calls,R.queue)
# 离房证据早于 pj 记录不算
run_main(85,status_room="列表页",doing="查房发现",status_age=60,pj_age=10)
assert len(stay_calls)==1 and nav==[], (stay_calls,nav)

# 2 普通巡房已点参加, 重开 open_panel 内 ocr 超时 -> 核验未知守房, 回列表0
R.join_panel=R.join_panel_real
stay_calls.clear(); nav.clear(); R.queue[:]=[]
R.save_possibly_joined("陈三废","红米",time.time()+120,paid_total=0)
R.LAST_PANEL_SLOT=(140,235)
taps=[]; R.tap=lambda x,y: taps.append((x,y))
seq=[{"lines":[{"text":"超级福袋 福袋奖品 红米14C手机 02:00后开奖","x":360,"y":600},
               {"text":"X","x":680,"y":700}]},
     {"lines":[{"text":"02:00","x":60,"y":273}]}]
R.ocr_safe=lambda: seq.pop(0) if seq else {"lines":[]}
def ocr_timeout(): raise TimeoutError("ocr timeout")
R.ocr=ocr_timeout
d={"lines":[{"text":"超级福袋 福袋奖品 红米14C手机 02:00后开奖","x":360,"y":600},
            {"text":"一键发表评论","x":360,"y":1300}]}
assert R.join_panel("陈三废",d,120,"红米") is False
assert len(stay_calls)==1 and nav==[], (stay_calls,nav,taps)
assert R.stats["rounds"][-1]["confirmed"] is False

# 3 普通房核验优先本轮刚成功位置 (140,235), 不先点 (60,255)
taps.clear()
R.ocr=lambda: {"lines":[{"text":"超级福袋 福袋奖品 红米14C手机 任务已完成 等待开奖","x":360,"y":600}]}
d2=R.open_panel("陈三废",[{"text":"02:00","x":60,"y":273}],prefer_slot=(140,235))
assert d2 is not None and taps and taps[0]==(140,235), taps

# 4 配件类别先判: 三例不参加, 真机/iPad/MacBook/会员红包正例保留
for seg in ("福袋奖品 iPhone 17 Pro Max 手机壳","福袋奖品 iPad 保护壳","福袋奖品 小米手环",
            "福袋奖品 iPhone17手机壳","福袋奖品 华为耳机","福袋奖品 洗衣液","福袋奖品 小米"):
    assert not R.is_target_prize(seg,"国岳"), seg
for seg in ("福袋奖品 iPhone17手机256G","福袋奖品 iPad Air 平板","福袋奖品 MacBook Pro",
            "福袋奖品 红米14C手机","福袋奖品 华为手机","福袋奖品 小米15手机"):
    assert R.is_target_prize(seg,"国岳"), seg
assert R.is_target_prize("会员红包 总10000钻石","陈泽","会员红包 总10000钻石")
assert R.is_target_prize("会员红包 总10000钻石","旭旭宝宝","会员红包 总10000钻石")
assert not R.is_target_prize("福袋奖品 洗衣液","陈伯","福袋奖品 洗衣液")

# 5 共享队列远期同房跳过普通巡房, 到180秒仍竞争接管, 不设整房长冷却
now=time.time(); R.queue[:]=[]
R.COORD_SHADOW[:]=[{"room":"陈三废姐弟","prize":"红米","draw":now+730,"shadow":True}]
assert R.known_far_round("陈三废姐弟17..",now) is True
assert R.known_far_round("刘媛媛",now) is False
R.COORD_SHADOW[:]=[{"room":"陈三废姐弟","prize":"红米","draw":now+170,"shadow":True}]
assert R.known_far_round("陈三废姐弟",now) is False  # 180秒内正常竞争
R.COORD_SHADOW[:]=[]; R.queue[:]=[{"room":"陈三废","prize":"红米","draw":now+730}]
assert R.known_far_round("陈三废姐弟",now) is True  # 本机队列同规则
print("test_codex_round5 PASS")
