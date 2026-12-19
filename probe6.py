import time, json, urllib.request, subprocess, io
WDA="http://127.0.0.1:8100"
def log(*a): print(time.strftime("%H:%M:%S"),*a,flush=True)
def call(method,path,body=None,timeout=15):
    t0=time.time(); data=json.dumps(body).encode() if body is not None else None
    req=urllib.request.Request(WDA+path,data=data,method=method,headers={"Content-Type":"application/json"})
    try:
        with urllib.request.urlopen(req,timeout=timeout) as r:
            v=json.loads(r.read()); log(method,path,"ok",round(time.time()-t0,2),str(v)[:200]); return v
    except Exception as e:
        log(method,path,"FAIL",round(time.time()-t0,2),type(e).__name__,e); return None
s=call("POST","/session",{"capabilities":{"alwaysMatch":{"bundleId":"com.apple.Preferences","shouldTerminateApp":False}}},timeout=25)
sid=(s or {}).get("value",{}).get("sessionId"); log("sid",sid)
call("POST",f"/session/{sid}/appium/settings",{"settings":{"waitForIdleTimeout":0,"animationCoolOffTimeout":0}},timeout=10)
time.sleep(2)
call("POST",f"/session/{sid}/wda/touchAndHold",{"x":207,"y":60,"duration":0.08},timeout=90)
call("GET","/status",timeout=6)
log("done")
