import time, json, urllib.request, statistics
WDA="http://127.0.0.1:8100"
def call(method,path,body=None,timeout=45):
    t0=time.time(); data=json.dumps(body).encode() if body is not None else None
    req=urllib.request.Request(WDA+path,data=data,method=method,headers={"Content-Type":"application/json"})
    try:
        with urllib.request.urlopen(req,timeout=timeout) as r:
            v=json.loads(r.read()); return True,round(time.time()-t0,2),v
    except Exception as e:
        return False,round(time.time()-t0,2),f"{type(e).__name__}:{e}"
ok,dt,s=call("POST","/session",{"capabilities":{"alwaysMatch":{"bundleId":"com.apple.Preferences","shouldTerminateApp":False}}})
sid=s.get("value",{}).get("sessionId") if ok else None
print("session",ok,dt,sid,flush=True)
print("settings",call("POST",f"/session/{sid}/appium/settings",{"settings":{"waitForIdleTimeout":0,"animationCoolOffTimeout":0}})[:2],flush=True)
print("launch douyin",call("POST",f"/session/{sid}/wda/apps/launch",{"bundleId":"com.ss.iphone.ugc.Aweme"})[:2],flush=True)
time.sleep(3)
res=[]
for i in range(20):
    x,y=(237,72) if i%2==0 else (330,72)  # 关注/推荐 tab交替
    ok,dt,v=call("POST",f"/session/{sid}/wda/touchAndHold",{"x":x,"y":y,"duration":0.08})
    res.append((ok,dt)); print(i+1,"tap",x,ok,dt,flush=True)
    if not ok:
        print("status after fail",call("GET","/status",timeout=6)[:2],flush=True); break
    time.sleep(1)
oks=[d for o,d in res if o]
print("RESULT taps",len(oks),"/",len(res),"median",statistics.median(oks) if oks else None,"max",max(oks) if oks else None,flush=True)
