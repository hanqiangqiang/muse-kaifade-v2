# -*- coding: utf-8 -*-
"""三种拉起抖音方式各20次统计(插回后在Windows跑, 现在不运行)。
方式A 现行: 绑设置建会话+launch抖音(timeout45)
方式B 复用会话: 已有sid只launch抖音(timeout45)
方式C go-ios: ios.exe launch <bundle> (需先 ios list 认设备; 命令以 go-ios v1.3.2 --help 实测为准, 脚本先打印help核对)
每轮记录: 成功(截图识字含首页/关注/推荐)/失败类型/耗时; 轮间回主屏等3秒; 任一方式连续3次挂死(status不通>60s)停该方式记卡点, 不弃在途会话重建。
用法(Windows): python launch20_test.py --method A|B|C --n 20 --out launch20-A.jsonl
前置: stop文件在则拒绝运行(防与runner撞车); 单操作方锁同runner。
"""
import argparse, json, time, urllib.request, subprocess, os, sys
WDA="http://127.0.0.1:8100"; DOUYIN="com.ss.iphone.ugc.Aweme"
def call(m,p,b=None,timeout=45):
    data=json.dumps(b).encode() if b is not None else None
    req=urllib.request.Request(WDA+p,data=data,method=m,headers={"Content-Type":"application/json"})
    with urllib.request.urlopen(req,timeout=timeout) as r: return json.loads(r.read())
def status():
    try: return call("GET","/status",timeout=8).get("value",{}).get("ready") is True
    except Exception: return False
def wait_ready(secs=60):
    end=time.time()+secs
    while time.time()<end:
        if status(): return True
        time.sleep(3)
    return False
def new_session():
    s=call("POST","/session",{"capabilities":{"alwaysMatch":{"bundleId":"com.apple.Preferences","shouldTerminateApp":False,"waitForQuiescence":False}}},timeout=45)
    sid=s.get("sessionId") or s.get("value",{}).get("sessionId")
    try: call("POST",f"/session/{sid}/appium/settings",{"settings":{"waitForIdleTimeout":0,"animationCoolOffTimeout":0}},timeout=10)
    except Exception: pass
    return sid
def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--method",required=True,choices="ABC")
    ap.add_argument("--n",type=int,default=20); ap.add_argument("--out",default="launch20.jsonl")
    ap.add_argument("--goios",default=r"C:\fudai-iphone\tools\go-ios\ios.exe")
    a=ap.parse_args()
    if os.path.exists(r"C:\fudai-iphone\state\stop"):
        print("REFUSE stop文件存在, 先确认单操作方再删stop"); sys.exit(2)
    sid=None; hangs=0
    if a.method=="C":
        print(subprocess.run([a.goios,"--help"],capture_output=True,text=True,timeout=30).stdout[:2000])
    for i in range(a.n):
        t0=time.time(); ok=False; err=""
        try:
            if a.method=="A":
                sid=new_session(); call("POST",f"/session/{sid}/wda/apps/launch",{"bundleId":DOUYIN},timeout=45)
            elif a.method=="B":
                if not sid: sid=new_session()
                call("POST",f"/session/{sid}/wda/apps/launch",{"bundleId":DOUYIN},timeout=45)
            else:
                r=subprocess.run([a.goios,"launch",DOUYIN],capture_output=True,text=True,timeout=45)
                if r.returncode!=0: raise RuntimeError((r.stdout+r.stderr)[:300])
            ok=True; hangs=0
        except Exception as e:
            err=f"{type(e).__name__}: {e}"[:300]
            if not wait_ready(60):
                hangs+=1; err+=" | status60s未恢复"
            if hangs>=3:
                rec={"i":i,"method":a.method,"ok":False,"err":err,"dur_s":round(time.time()-t0,2),"stop":"连续3次挂死停该方式"}
                open(a.out,"a",encoding="utf-8").write(json.dumps(rec,ensure_ascii=False)+"\n"); print(rec); break
        rec={"i":i,"method":a.method,"ok":ok,"err":err,"dur_s":round(time.time()-t0,2),
             "note":"ok仅=launch返回成功, 须截图识字确认在抖音内才算真成功(上层核)"}
        open(a.out,"a",encoding="utf-8").write(json.dumps(rec,ensure_ascii=False)+"\n"); print(rec)
        time.sleep(3)
if __name__=="__main__": main()
