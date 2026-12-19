import importlib.util, sys, types, time, json, os, tempfile
# import patched runner with stubbed dirs: ROOT is C:\... on linux becomes relative dir, acceptable in tmp cwd
os.chdir(tempfile.mkdtemp())
spec=importlib.util.spec_from_file_location("r", os.path.expanduser("~/workspace/iphone-wda-prep/offline-prep-20261219/iphone_runner_patched.py"))
r=importlib.util.module_from_spec(spec); spec.loader.exec_module(r)
res=[]
def check(name,cond): res.append((name,bool(cond))); print(name, "PASS" if cond else "FAIL")
# 1 launch timeout=45 captured
calls=[]
r.wda.sid="s1"; r.GUARD=None; r.CANDIDATE=None
orig=r.wda.call
r.wda.call=lambda m,p,b=None,timeout=20: calls.append((p,timeout)) or {}
r.wda.launch(); check("launch timeout45", calls[-1][1]==45)
# 2 swipe timeout: no actions fallback
calls.clear()
def boom(m,p,b=None,timeout=20):
    calls.append(p)
    if "drag" in p: raise TimeoutError("timed out")
    return {}
r.wda.call=boom; r.wda.wait_ready=lambda secs=60: True
try: r.wda.swipe(1,2,3,4)
except TimeoutError: pass
check("swipe timeout no fallback actions", not any("actions" in c for c in calls))
# 3 ensure_session launch fail retains sid bundle None
c=r.WDAClient()
seq=[{"sessionId":"sx"}, {}, Exception("timed out")]
def fake(m,p,b=None,timeout=20):
    v=seq.pop(0)
    if isinstance(v,Exception): raise v
    return v
c.call=fake
try: c.ensure_session()
except Exception: pass
check("ensure launch fail sid retained bundle None", c.sid=="sx" and c.bundle is None)
# 4 enter_room tap exception clears CANDIDATE
r.wda.tap=lambda x,y: (_ for _ in ()).throw(TimeoutError("timed out"))
r.alog=lambda *a,**k: None
out=r.enter_room("陈泽",100,{"ts":time.time(),"frame_id":1})
check("enter_room tap exc candidate cleared", out is None and r.CANDIDATE is None)
# 5 goto launch fail + wait_ready False exits, sid not abandoned
r.wda.sid="keep"; r.wda.launch=lambda: (_ for _ in ()).throw(TimeoutError("timed out"))
r.wda.wait_ready=lambda secs=60: False
out=r.goto_follow_feed()
check("goto wait_ready fail exit sid kept", out is None and r.wda.sid=="keep")
# 6 dashboard shot kwargs
kw={}
r.wda.screenshot_png=lambda: b"\x89PNG"+b"x"*60000
r.alog=lambda room,act,result,t0=None,**k: kw.update(k)
fn=r.shot_success("陈泽",True,draw_epoch=1700000000,prize="iPhone 17")
check("shot alog shot/draw_at/confirmed", kw.get("shot")==fn and kw.get("draw_at") and kw.get("confirmed") is True)
print("TOTAL", sum(v for _,v in res), "/", len(res))
sys.exit(0 if all(v for _,v in res) else 1)
