import time, json, urllib.request, subprocess, os, io
WDA="http://127.0.0.1:8100"
def log(*a): print(time.strftime("%H:%M:%S"),*a,flush=True)
def call(method,path,body=None,timeout=15):
    t0=time.time(); data=json.dumps(body).encode() if body is not None else None
    req=urllib.request.Request(WDA+path,data=data,method=method,headers={"Content-Type":"application/json"})
    try:
        with urllib.request.urlopen(req,timeout=timeout) as r:
            v=json.loads(r.read()); log(method,path[-40:],"ok",round(time.time()-t0,2),"s",str(v)[:120]); return v
    except Exception as e:
        log(method,path[-40:],"FAIL",round(time.time()-t0,2),"s",type(e).__name__,e); return None
def shot(tag):
    out=r"C:\fudai-iphone\shots\probe-%s.png"%tag
    subprocess.run([r"C:\fudai-iphone\venv\Scripts\python.exe","-m","tidevice","screenshot",out],capture_output=True,timeout=20)
    from PIL import Image
    im=Image.open(out).convert("RGB").resize((414,896)); im.save(r"C:\fudai-iphone\shots\probe-%s.jpg"%tag,quality=85)
    buf=io.BytesIO(); im.save(buf,format="JPEG",quality=88)
    from rapidocr_onnxruntime import RapidOCR
    res,_=RapidOCR()(buf.getvalue()); txt=" ".join(x[1] for x in (res or []))
    log("ocr",tag,txt[:200]); return txt
s=call("POST","/session",{"capabilities":{"alwaysMatch":{"bundleId":"com.apple.Preferences","shouldTerminateApp":False,"waitForQuiescence":False}}},timeout=18)
sid=(s or {}).get("value",{}).get("sessionId"); log("sid",sid)
call("POST",f"/session/{sid}/appium/settings",{"settings":{"waitForQuiescence":False}},timeout=10)
call("POST",f"/session/{sid}/wda/apps/launch",{"bundleId":"com.ss.iphone.ugc.Aweme"},timeout=25)
time.sleep(3); shot("tap-before")
# W3C actions tap on 关注 tab 237,72
steps=[{"type":"pointerMove","duration":0,"x":237,"y":72},{"type":"pointerDown","button":0},{"type":"pause","duration":80},{"type":"pointerUp","button":0}]
call("POST",f"/session/{sid}/actions",{"actions":[{"type":"pointer","id":"f1","parameters":{"pointerType":"touch"},"actions":steps}]},timeout=15)
time.sleep(2); shot("tap-actions")
log("done")
