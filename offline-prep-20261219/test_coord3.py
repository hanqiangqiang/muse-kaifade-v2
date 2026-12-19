import importlib.util, os, tempfile, time, sys
def load(name,path):
    spec=importlib.util.spec_from_file_location(name,path); m=importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m
base=os.path.expanduser("~/workspace/iphone-wda-prep/offline-prep-20261219/")
old=load("old",base+"coord_win.py"); new=load("new",base+"coord_3device_patched.py")
now=time.time()
st={"huawei":{"ts":now,"guard":None,"queue":[],"claims":[]},
    "xiaomi":{"ts":now,"guard":{"room":"陈泽","draw_epoch":now+300},"queue":[],"claims":[]},
    "iphone":{"ts":now,"guard":None,"queue":[],"claims":[]}}
print("old peer_of(huawei)=",old.peer_of(st,"huawei")[0])
print("new peers_of(huawei)=",[k for k,_ in new.peers_of(st,"huawei")])
rk=lambda r:r
peer=new.merged_peer(st,"iphone",now)
act,detail,_=new.decide(rk,"陈泽","iPhone 17",now+300,[{"room":"国岳","draw":now+400,"prize":"iPhone 17"}],peer,now)
print("decide iphone vs xiaomi guard:",act,detail)
d=tempfile.mkdtemp(); new.SHARED_DIR=d; new.STATE_PATH=os.path.join(d,"state.json"); new.LOCK_PATH=os.path.join(d,"state.lock")
print("scan iphone",new.try_scan_claim("iphone",rk,"国岳",120,now=now))
print("scan huawei same blocked",new.try_scan_claim("huawei",rk,"国岳",120,now=now+1))
print("join xiaomi",new.try_join_claim("xiaomi",rk,"彩虹夫妇",now+300,now=now))
print("join iphone same batch blocked",new.try_join_claim("iphone",rk,"彩虹夫妇",now+310,now=now+1))
print("join iphone diff ok",new.try_join_claim("iphone",rk,"高芋芋",now+300,now=now+2))
ok = act=="skip_other" and [k for k,_ in new.peers_of(st,"huawei")]==["xiaomi","iphone"]
print("COORD3", "PASS" if ok else "FAIL"); sys.exit(0 if ok else 1)
