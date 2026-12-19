import time, json, urllib.request, subprocess, os, io, sys
WDA="http://127.0.0.1:8100"
def log(*a): print(time.strftime("%H:%M:%S"),*a,flush=True)
def call(method,path,body=None,timeout=15):
    t0=time.time(); data=json.dumps(body).encode() if body is not None else None
    req=urllib.request.Request(WDA+path,data=data,method=method,headers={"Content-Type":"application/json"})
    try:
        with urllib.request.urlopen(req,timeout=timeout) as r:
            v=json.loads(r.read()); log(method,path,"ok",round(time.time()-t0,2),"s",str(v)[:160]); return v
    except Exception as e:
        log(method,path,"FAIL",round(time.time()-t0,2),"s",type(e).__name__,e); return None
def shot(tag):
    t0=time.time(); out=r"C:\fudai-iphone\shots\probe-%s.png"%tag
    r=subprocess.run([r"C:\fudai-iphone\venv\Scripts\python.exe","-m","tidevice","screenshot",out],capture_output=True,timeout=20)
    sz=os.path.getsize(out) if os.path.exists(out) else 0
    log("tidevice-shot",tag,"rc",r.returncode,"size",sz,round(time.time()-t0,2),"s",r.stderr.decode(errors="ignore")[-200:])
    if sz>10000:
        from PIL import Image
        im=Image.open(out).convert("RGB").resize((414,896))
        im.save(r"C:\fudai-iphone\shots\probe-%s.jpg"%tag,quality=85)
        buf=io.BytesIO(); im.save(buf,format="JPEG",quality=88)
        from rapidocr_onnxruntime import RapidOCR
        t1=time.time(); res,_=RapidOCR()(buf.getvalue())
        txt=" ".join(x[1] for x in (res or []))
        log("ocr",tag,round(time.time()-t1,2),"s",txt[:220])
        return txt
    return ""
log("probe start")
call("GET","/status",timeout=8)
shot("before")
s=call("POST","/session",{"capabilities":{"alwaysMatch":{"bundleId":"com.apple.Preferences","shouldTerminateApp":False,"waitForQuiescence":False}}},timeout=18)
sid=(s or {}).get("sessionId") or (s or {}).get("value",{}).get("sessionId")
log("sid",sid)
if sid:
    call("POST",f"/session/{sid}/appium/settings",{"settings":{"waitForQuiescence":False}},timeout=10)
    shot("aftersession")
    call("POST",f"/session/{sid}/wda/apps/launch",{"bundleId":"com.ss.iphone.ugc.Aweme"},timeout=25)
    time.sleep(3); txt=shot("afterlaunch")
    if "关注" in txt:
        # tap 关注 tab fixed coord via touchAndHold
        call("POST",f"/session/{sid}/wda/touchAndHold",{"x":237,"y":72,"duration":0.08},timeout=15)
        time.sleep(2); shot("afterfollowtap")
log("probe done")
