import time, json, urllib.request, subprocess, io
WDA="http://127.0.0.1:8100"
def log(*a): print(time.strftime("%H:%M:%S"),*a,flush=True)
def call(method,path,body=None,timeout=15):
    t0=time.time(); data=json.dumps(body).encode() if body is not None else None
    req=urllib.request.Request(WDA+path,data=data,method=method,headers={"Content-Type":"application/json"})
    try:
        with urllib.request.urlopen(req,timeout=timeout) as r:
            v=json.loads(r.read()); log(method,path,"ok",round(time.time()-t0,2),str(v)[:160]); return v
    except Exception as e:
        log(method,path,"FAIL",round(time.time()-t0,2),type(e).__name__,e); return None
def shot(tag):
    out=r"C:\fudai-iphone\shots\probe-%s.png"%tag
    subprocess.run([r"C:\fudai-iphone\venv\Scripts\python.exe","-m","tidevice","screenshot",out],capture_output=True,timeout=20)
    from PIL import Image
    im=Image.open(out).convert("RGB").resize((414,896)); im.save(r"C:\fudai-iphone\shots\probe-%s.jpg"%tag,quality=85)
    buf=io.BytesIO(); im.save(buf,format="JPEG",quality=88)
    from rapidocr_onnxruntime import RapidOCR
    res,_=RapidOCR()(buf.getvalue()); txt=" ".join(x[1] for x in (res or []))
    log("ocr",tag,txt[:220]); return txt
s=call("POST","/session",{"capabilities":{"alwaysMatch":{"bundleId":"com.apple.Preferences","shouldTerminateApp":False}}},timeout=25)
sid=(s or {}).get("value",{}).get("sessionId"); log("sid",sid)
call("POST",f"/session/{sid}/appium/settings",{"settings":{"waitForIdleTimeout":0,"animationCoolOffTimeout":0}},timeout=10)
call("POST",f"/session/{sid}/wda/apps/launch",{"bundleId":"com.ss.iphone.ugc.Aweme"},timeout=25)
time.sleep(3); shot("p7-feed")
call("POST",f"/session/{sid}/wda/touchAndHold",{"x":237,"y":72,"duration":0.08},timeout=30)
time.sleep(2); shot("p7-follow")
call("GET","/status",timeout=6)
log("done sid",sid)
