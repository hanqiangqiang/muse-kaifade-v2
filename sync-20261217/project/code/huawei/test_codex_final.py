# -*- coding: utf-8 -*-
"""收尾离线测试: 已点参加后各通信异常统一守房出口 + 部署进程匹配。
动作计数: 守房1 回列表0 退房0 不重复点参加; 未点异常不误守。不碰手机。"""
import os, sys, time, tempfile, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import coord
_tmp = tempfile.mkdtemp(prefix='coord-final-')
coord.SHARED_DIR=_tmp; coord.STATE_PATH=os.path.join(_tmp,'state.json'); coord.LOCK_PATH=os.path.join(_tmp,'state.lock')
import runner as R
import deploy_final as D
R.COORD=coord
R.CFG.update({"mode":"live","join_at_s":180,"return_lead_s":180,"all_prizes":False,
              "followed_rooms":["国岳","陈三废","陈泽"],
              "icon_wait_ordinary_s":30,"icon_wait_focus_s":32,"icon_wait_trio_s":42,
              "icon_wait_extend_s":0})
R.STATE_DIR=_tmp; R.LOG_DIR=_tmp; R.SHOT_DIR=_tmp
R.ROOM_STATE_PATH=os.path.join(_tmp,'room_state.json')  # V7隔离正式冷却状态, 防测试覆盖
R.POSSIBLY_JOINED_PATH=os.path.join(_tmp,'pj.json')
R.time.sleep=lambda s: None
R.DEVICE_LOCK=None
stay=[]; nav=[]; taps=[]; REAL_STAY=R.stay
R.stay=lambda *a,**k: stay.append((a,k)) or "未中奖（弹窗读到）"
R.navigate_to_list=lambda *a,**k: nav.append("nav")
R.exit_room=lambda *a,**k: nav.append("exit")
R.key=lambda c: nav.append(f"key{c}")
PANEL={"lines":[{"text":"超级福袋 福袋奖品 红米14C手机 02:00后开奖","x":360,"y":600},
                {"text":"一键发表评论","x":360,"y":1300}]}

def reset():
    stay.clear(); nav.clear(); taps.clear(); R.stats["rounds"][:]=[]; R.queue[:]=[]
    for f in (R.POSSIBLY_JOINED_PATH, R.POSSIBLY_JOINED_PATH+".bak"):
        if os.path.exists(f): os.remove(f)

def check(label, expect_stay=1):
    assert len(stay)==expect_stay, (label,stay,nav,taps)
    assert nav==[], (label,nav)
    if expect_stay:
        assert R.stats["rounds"][-1]["confirmed"] is False, (label,R.stats["rounds"])  # 不补记成功
    print(label, "stay",len(stay),"nav",len(nav),"taps",len(taps))

# 1 点参加 tap 本身抛错(bridge超时/adb断): 点击前pj已落盘 -> 守房, 只点1次
reset()
def tap_boom(x,y): taps.append((x,y)); raise TimeoutError("bridge timeout")
R.tap=tap_boom
assert R.join_panel("国岳",dict(PANEL),120,"红米") is False
check("tap_join_boom"); assert len(taps)==1

# 2 点参加成功后读屏异常(ocr_safe None, 既有路径) -> 守房
reset(); R.tap=lambda x,y: taps.append((x,y)); R.ocr_safe=lambda: None
assert R.join_panel("国岳",dict(PANEL),120,"红米") is False
check("ocr_after_click_none")

# 3 核验关面板 tap 抛错 -> 守房 (参加tap1 + 关面板tap1, 不重复点参加)
reset(); n=[0]
def tap_second_boom(x,y):
    taps.append((x,y)); n[0]+=1
    if n[0]==2: raise ConnectionError("adb disconnected")
R.tap=tap_second_boom
R.ocr_safe=lambda: {"lines":[{"text":"超级福袋 福袋奖品 红米14C手机","x":360,"y":600},
                             {"text":"X","x":680,"y":700}]}
assert R.join_panel("国岳",dict(PANEL),120,"红米") is False
check("verify_close_tap_boom"); assert taps[0]==(360,1300) and len(taps)==2

# 4 核验重开 open_panel 内 ocr 抛错(502/超时) -> 守房
reset(); R.tap=lambda x,y: taps.append((x,y)); R.LAST_PANEL_SLOT=(140,235)
seq=[{"lines":[{"text":"超级福袋 福袋奖品 红米14C手机","x":360,"y":600},{"text":"X","x":680,"y":700}]},
     {"lines":[{"text":"02:00","x":60,"y":273}]}]
R.ocr_safe=lambda: seq.pop(0) if seq else {"lines":[]}
def ocr_502(): raise RuntimeError("HTTP 502")
R.ocr=ocr_502
assert R.join_panel("国岳",dict(PANEL),120,"红米") is False
check("reopen_ocr_502")

# 5 评论发送 tap 抛错 -> 守房
reset(); n=[0]
def tap_send_boom(x,y):
    taps.append((x,y)); n[0]+=1
    if n[0]==2: raise TimeoutError("tap send timeout")
R.tap=tap_send_boom
R.ocr_safe=lambda: {"lines":[{"text":"发送","x":650,"y":1200}]}
d={"lines":[{"text":"超级福袋 福袋奖品 红米14C手机 02:00后开奖","x":360,"y":600},
            {"text":"去发表评论","x":360,"y":1300}]}
assert R.join_panel("国岳",d,120,"红米") is False
check("comment_send_tap_boom")

# 6 付费确认 tap 抛错(1钻内) -> 守房, 不重复付
reset(); n=[0]
def tap_pay_boom(x,y):
    taps.append((x,y)); n[0]+=1
    if n[0]==2: raise ConnectionError("bridge reset")
R.tap=tap_pay_boom
R.ocr_safe=lambda: {"lines":[{"text":"超级福袋 福袋奖品 红米14C手机 1钻石","x":360,"y":600},
                             {"text":"确认","x":500,"y":900}]}
assert R.join_panel("国岳",dict(PANEL),120,"红米") is False
check("pay_confirm_tap_boom")
pj=R.load_possibly_joined(); assert pj.get("paid_total")==1, pj  # 额度已落盘不重复付

# 7 stay 内开奖后关结果弹窗 tap 抛错: 真实 stay 不外抛, 记未中奖
reset()
# 直接测 stay 本体: draw已过, ocr读到未中奖, close_popup抛错
R.write_status=lambda *a,**k: None; R.shot=lambda *a,**k: None
R.ensure_screen_awake=lambda *a,**k: None
R.ocr_safe=lambda: {"lines":[{"text":"未中奖","x":360,"y":600}]}
def close_boom(room,d): raise TimeoutError("close popup timeout")
R.close_popup=close_boom
res=REAL_STAY("国岳", time.time()-30, "红米")
assert res=="未中奖（弹窗读到）", res
src=open(os.path.join(os.path.dirname(os.path.abspath(__file__)),'runner.py'),encoding='utf-8').read()
assert src.count('开奖后关结果弹窗异常')==2  # stay+stay_unknown
print("stay_close_popup_boom stay_result",res,"nav",len(nav))

# 8 未点参加异常不误守: 无pj, 面板数据异常上抛, stay0
reset(); R.tap=lambda x,y: taps.append((x,y))
try:
    R.join_panel("国岳",{"lines":None},120,"红米"); raise AssertionError("should raise")
except Exception:
    pass
check("unclicked_exception_no_stay", expect_stay=0); assert taps==[]

# 9 部署进程匹配: 正/反斜杠、大小写、引号; 其他进程不误匹配
pos=[("python.exe", r"C:\Python312\python.exe C:/fudai\runner\runner.py"),
     ("python.exe", r'"C:\Python312\python.exe" C:\fudai\runner\runner.py'),
     ("PYTHON.EXE", r"python.exe C:\FUDAI\RUNNER\RUNNER.PY"),
     ("pythonw.exe", r"pythonw.exe c:/fudai-xiaomi/runner/watchdog.py"),
     ("python.exe", r"python.exe C:\fudai-xiaomi\runner\launch_runner.py")]
neg=[("python.exe", r"python.exe C:\fudai\runner\runner_patrol_new.py"),
     ("python.exe", r"python.exe C:\fudai\check1.py"),
     ("python.exe", r"python.exe C:\other\runner\runner.py"),
     ("notepad.exe", r"notepad.exe C:\fudai\runner\runner.py"),
     ("python.exe", r"python.exe C:\fudai\runner\test_codex_final.py"),
     ("python.exe", "")]
for name,cmd in pos: assert D.is_runner_process(name,cmd), (name,cmd)
for name,cmd in neg: assert not D.is_runner_process(name,cmd), (name,cmd)
# 只停华为时不匹配小米
assert not D.is_runner_process("python.exe", r"python.exe C:\fudai-xiaomi\runner\runner.py", roots=(r"c:\fudai",))
assert D.is_runner_process("python.exe", r"python.exe C:/fudai\runner\runner.py", roots=(r"c:\fudai",))
print("deploy_match pos",len(pos),"neg",len(neg))
print("test_codex_final PASS")
