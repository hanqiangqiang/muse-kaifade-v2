# -*- coding: utf-8 -*-
"""V7离线回归: 冷却重启保留/list_page不缩短已有冷却/队列轮不被冷却挡/
测试隔离正式room_state。不碰手机。"""
import os, sys, time, tempfile, json, hashlib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import coord
_tmp = tempfile.mkdtemp(prefix='coord-v7-')
coord.SHARED_DIR=_tmp; coord.STATE_PATH=os.path.join(_tmp,'state.json'); coord.LOCK_PATH=os.path.join(_tmp,'state.lock')
import runner as R
R.COORD=coord; now=time.time()
R.STATE_DIR=_tmp; R.LOG_DIR=_tmp; R.SHOT_DIR=_tmp
R.ROOM_STATE_PATH=os.path.join(_tmp,'room_state.json')  # V7隔离正式冷却状态
R.POSSIBLY_JOINED_PATH=os.path.join(_tmp,'pj.json')
R.CFG.update({"mode":"live","join_at_s":180,"return_lead_s":180,"all_prizes":False,
              "followed_rooms":["国岳","孙铱","刘媛媛"]})
R.alog=lambda *a,**k: None

# 正式状态哨兵: 本测试全程不得改动(模拟正式room_state)
formal=os.path.join(_tmp,'formal_room_state.json')
json.dump({"国岳":{"name":"国岳","next_scan_at":now+2700}}, open(formal,'w',encoding='utf-8'))
h0=hashlib.sha256(open(formal,'rb').read()).hexdigest()

# 1 冷却落盘+重启(load)保留
R.room_state.clear(); R.nobag_until.clear()
wait,streak=R.record_non_target("国岳","洗衣凝珠")
assert wait==900 and streak==1, (wait,streak)
saved=json.load(open(R.ROOM_STATE_PATH,encoding='utf-8'))
rk=R.room_key("国岳"); assert saved[rk]["next_scan_at"]>now+800, saved
R.room_state.clear(); R.nobag_until.clear(); R.load_room_state()  # 模拟重启
assert R.room_next_scan("国岳")>now+800, R.room_next_scan("国岳")
assert R.nobag_until.get(rk,0)>now+800

# 2 list_page(complete=False)不得缩短已有45分钟冷却, 取较大值
R.room_state[rk]["next_scan_at"]=time.time()+2700
w,_=R.record_no_icon("国岳", complete=False)
assert R.room_next_scan("国岳")>=time.time()+2690, R.room_next_scan("国岳")
assert w>=2690, w
# 无已有冷却时仍是2分钟复查
R.room_state.pop(R.room_key("孙铱"),None)
w2,_=R.record_no_icon("孙铱", complete=False)
assert 110<=w2<=120, w2

# 3 队列轮不被冷却挡: 国岳冷却中, 到期队列轮仍可选中返房
q={"room":"国岳","prize":"iPhone 17","draw":time.time()+170,"followed_known":True}
assert R.pick_queue([q], time.time(), lead=180) is q

# 4 五份旧测试均隔离ROOM_STATE_PATH(静态检查, 防回归)
here=os.path.dirname(os.path.abspath(__file__))
for t in ('test_codex_round2.py','test_codex_round3.py','test_codex_round4.py',
          'test_codex_round5.py','test_codex_final.py'):
    s=open(os.path.join(here,t),encoding='utf-8').read()
    assert "R.ROOM_STATE_PATH=os.path.join(_tmp,'room_state.json')" in s, t

# 正式哨兵未被改动
assert hashlib.sha256(open(formal,'rb').read()).hexdigest()==h0
print("V7_TEST_OK cooldown_restart=list_page_max=queue_not_blocked=test_isolation")
