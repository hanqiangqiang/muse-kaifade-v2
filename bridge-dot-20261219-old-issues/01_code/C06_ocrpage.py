import re, json, urllib.request
s=open(r"C:\fudai-bridge\start-bridge.ps1",encoding="utf-8",errors="ignore").read()
tok=re.search(r"BRIDGE_TOKEN\s*=\s*'([^']+)'",s).group(1)
r=urllib.request.Request("http://127.0.0.1:8765/ocr",headers={"X-Token":tok})
d=json.loads(urllib.request.urlopen(r,timeout=40).read())
print(" ".join(l["text"] for l in d.get("lines",[]))[:600])
