"""统一方案12项隔离实施终版。"""
import datetime, json, os, threading, time, uuid, queue as _queue, shutil
try:
    import fcntl
except Exception:
    fcntl=None
TZ=datetime.timezone(datetime.timedelta(hours=8))
EXPECTED_DEVICES=("huawei","xiaomi")
#1巡房:最近目标(含已到期=0),提醒优先
def patrol_sleep_s(now,targets):
    vals=[t-now for t in targets if t]
    if not vals: return 30
    return max(0,min(vals))
def bottom_card_rescroll(card_y,deadline,now,seen): return card_y>1380 and now>=deadline
def patrol_rescroll(swipe_fn,ocr_fn,seen):
    swipe_fn(540,1200,540,700); return ocr_fn()
def patrol_idle_sleep(now,targets,stop_fn,sleep_fn=time.sleep,reminder_fn=None):
    total=patrol_sleep_s(now,targets); slept=0
    while slept<total:
        if stop_fn(): return False
        if reminder_fn and reminder_fn(): return True
        step=min(1,total-slept); sleep_fn(step); slept+=step
    return True
#2认领按原因
def claim_reason_action(reason):
    r=str(reason or "")
    if any(k in r for k in ("expired","guard_active","claim_collision_or_protected","peer_unknown","write_fail","写入失败","protected","peer_claim","peer_join_claim","peer_scan_claim")): return "exit"  # 对方已认领/守同轮: 默认单抽不双守(双守放行已在try_join_claim内判ok), 2026-12-31小米认领失败仍参加双守
    if any(k in r for k in ("lock","timeout")): return "retry"
    return "participate"  # 对端正常同轮
def claim_decision(peer_claimed,remain_s,lock_timeout=False,expired=False,own_guarding=False):
    if expired: return "skip_expired"
    if own_guarding: return "keep_guarding"
    if lock_timeout: return "retry_lock"
    return "participate"
#2账本跨进程文件锁事务
STATES=["pending","submitted","confirmed"]
class LedgerCorrupt(Exception): pass
class _FileLock:
    def __init__(self,path): self.path=path+".lock"; self.f=None
    def __enter__(self):
        self.f=open(self.path,"a+")
        if fcntl: fcntl.flock(self.f,fcntl.LOCK_EX)
        else:
            # Windows msvcrt
            import msvcrt
            while True:
                try: msvcrt.locking(self.f.fileno(),msvcrt.LK_LOCK,1); break
                except OSError: time.sleep(0.05)
        return self
    def __exit__(self,*a):
        try:
            if fcntl: fcntl.flock(self.f,fcntl.LOCK_UN)
            else:
                import msvcrt; msvcrt.locking(self.f.fileno(),msvcrt.LK_UNLCK,1)
        finally: self.f.close()
class RoundLedger:
    def __init__(self,path): self.path=path; self.lock=threading.Lock()
    def _load_locked(self):
        if not os.path.exists(self.path): return {"rounds":[],"ledger":{}}
        try: data=json.load(open(self.path,encoding="utf-8"))
        except Exception as e: raise LedgerCorrupt(str(e))
        if isinstance(data,dict) and "ledger" not in data:
            #旧payconfirm字典结构迁移: {key:{state:unknown_result...}}或{key:state}
            led={}
            for k,v in data.items():
                st=v.get("state") if isinstance(v,dict) else v
                led[k]="submitted" if st in ("unknown_result","submitted_pending_verify","reserved") else (st if st in STATES+["failed"] else "submitted")
            return {"rounds":[],"ledger":led,"migrated_from":"legacy"}
        if not isinstance(data,dict) or not isinstance(data.get("rounds"),list) or not isinstance(data.get("ledger"),dict): raise LedgerCorrupt("bad structure")
        return data
    def _save_locked(self,data):
        tmp=f"{self.path}.tmp{os.getpid()}"
        with open(tmp,"w",encoding="utf-8") as f: json.dump(data,f,ensure_ascii=False); f.flush(); os.fsync(f.fileno())
        os.replace(tmp,self.path)
    def _txn(self,fn):
        with self.lock, _FileLock(self.path):
            data=self._load_locked(); out=fn(data); self._save_locked(data); return out
    def find_or_create_uid(self,host,prize,draw_ts,tol=15):
        if not draw_ts: raise ValueError("draw unknown, not 0")
        def fn(data):
            for r in data["rounds"]:
                if r["host"]==host and r["prize"]==prize and abs(r["draw_ts"]-draw_ts)<=tol: return r["uid"]
            uid=uuid.uuid4().hex; data["rounds"].append({"uid":uid,"host":host,"prize":prize,"draw_ts":draw_ts}); return uid
        return self._txn(fn)
    def claim_once(self,uid,account,task):
        key=f"{uid}|{account}|{task}"
        def fn(data):
            if data["ledger"].get(key) in STATES: return False
            data["ledger"][key]="pending"; return True
        try: return self._txn(fn)
        except LedgerCorrupt: return False
    def set_state(self,uid,account,task,state):
        if state not in STATES+["failed"]: raise ValueError(state)
        key=f"{uid}|{account}|{task}"
        def fn(data):
            cur=data["ledger"].get(key)
            if cur in STATES and state in STATES and STATES.index(state)<STATES.index(cur): raise ValueError("state regress")
            if cur=="confirmed" and state=="failed": raise ValueError("confirmed cannot fail")
            data["ledger"][key]=state; return True
        return self._txn(fn)
def bind_round_uid(item,ledger=None):
    if item.get("round_uid"): return item["round_uid"]
    draw=item.get("draw") or item.get("draw_ts") or item.get("draw_epoch")
    if not draw: item["round_uid"]=None; return None
    if ledger is None: ledger=RoundLedger(os.environ.get("FUDAI_ROUND_LEDGER","round_ledger.json"))
    uid=ledger.find_or_create_uid(item.get("room") or item.get("host"),item.get("prize",""),draw)
    item["round_uid"]=uid; item["draw_ts"]=draw; return uid
#3等图
def icon_complete(stable,last_kind,waited,truncated=False,last_frame_gap_s=None): return stable>=1 and last_kind=="in_room" and waited>=30.0 and not truncated and (last_frame_gap_s is None or last_frame_gap_s<=10.0)
#4进错房
def actual_context(actual_host,prize,draw_ts): return {"room":actual_host,"prize":prize,"draw":draw_ts,"draw_ts":draw_ts,"paid":False,"claimed":False,"round_uid":None}
def actual_eligible(ctx,now=None):
    now=now or time.time(); return bool(ctx.get("room") and ctx.get("draw") and ctx["draw"]>now)
#5小米
def xiaomi_gate(plugged,home_wifi,expired,no_valid_guard,closed_or_legacy_manual,no_stop,backup_ok,no_pending_prize,user_confirmed):
    return all([plugged,home_wifi,expired,no_valid_guard,closed_or_legacy_manual,no_stop,backup_ok,no_pending_prize,user_confirmed])
def xiaomi_archive_legacy(paths,archive_dir,manual_note):
    os.makedirs(archive_dir,exist_ok=True); out=[]
    for p in paths:
        dst=os.path.join(archive_dir,os.path.basename(p)+".legacy_unclosed_manual")
        shutil.copy2(p,dst); out.append(dst)
    with open(os.path.join(archive_dir,"MANUAL.txt"),"w",encoding="utf-8") as f: f.write(manual_note+"\nlegacy_unclosed_manual\n")
    return out
def xiaomi_single_instance_readback(start_fn,readback_fn):
    pid=start_fn(); return pid,readback_fn(pid)
#6核验同新帧两区否定词归属
def verify_text(text,host,comment_zone="",fan_zone=""):
    if host in ("陈泽","陈伯","旭旭宝宝"):
        return "已达成" in comment_zone and "已达成" in fan_zone and "未达成" not in (text+comment_zone+fan_zone)
    return "任务已完成" in text and "等待开奖" in text and "未完成" not in text
def verify_bound(record,host,ocr_fn,reopen_fn=None):
    #ocr_fn返回(text,comment,fan,round_uid)同帧;归属不符不确认
    def check(res):
        if not res: return False
        text,cz,fz,uid=(list(res)+["","","",None])[:4]
        if record.get("round_uid") and uid and uid!=record["round_uid"]: return False
        return verify_text(text or "",host,cz or "",fz or "")
    if check(ocr_fn(record["shot"])): return "confirmed"
    if reopen_fn and check(reopen_fn(record)): return "confirmed"
    return "unknown"
#7供给重叠合并+flush保证
def _merge(intervals):
    out=[]
    for a,b in sorted(intervals):
        if b<=a: continue
        if out and a<=out[-1][1]: out[-1]=(out[-1][0],max(out[-1][1],b))
        else: out.append((a,b))
    return out
def effective_hours(intervals,exclusions):
    total=0
    for a,b in _merge(intervals):
        segs=[(a,b)]
        for x,y in _merge(exclusions):
            nxt=[]
            for s,e in segs:
                if y<=s or x>=e: nxt.append((s,e)); continue
                if s<x: nxt.append((s,x))
                if y<e: nxt.append((y,e))
            segs=nxt
        total+=sum(e-s for s,e in segs)
    return total/3600
class SupplyWriter:
    def __init__(self,path):
        self.path=path; self.q=_queue.Queue(); self.err=None
        self.t=threading.Thread(target=self._run,daemon=True); self.t.start()
    def put(self,rec): self.q.put(rec)
    def _run(self):
        while True:
            batch=[self.q.get()]
            try:
                while not self.q.empty(): batch.append(self.q.get_nowait())
                with open(self.path,"a",encoding="utf-8") as f:
                    for r in batch: f.write(json.dumps(r,ensure_ascii=False)+"\n")
                    f.flush(); os.fsync(f.fileno())
            except Exception as e: self.err=e
            finally:
                for _ in batch: self.q.task_done()
    def flush(self,timeout=10):
        end=time.time()+timeout
        while self.q.unfinished_tasks and time.time()<end: time.sleep(0.01)
        if self.err: raise self.err
        return self.q.unfinished_tasks==0
#8冷却
def no_icon_cooldown_s(consecutive): return 900 if consecutive>=3 else 600 if consecutive==2 else 300  # 2026-12-30用户批准5/10/15封顶
#9截图元数据分类未知保留删前清单
def shot_keep(kind,age_days): return not (kind=="normal" and age_days>14)
def cleanup_shots(root,now=None,manifest_path=None):
    now=now or time.time(); removed=[]
    for dp,_,fs in os.walk(root):
        for fn in fs:
            p=os.path.join(dp,fn)
            if not fn.lower().endswith((".jpg",".jpeg",".png")): continue
            kind="unknown"; meta=p+".json"
            if os.path.exists(meta):
                try: kind=json.load(open(meta,encoding="utf-8")).get("kind","unknown")
                except Exception: kind="unknown"
            else:
                base=os.path.basename(dp)
                kind=base if base in ("normal","success","fault","unresolved") else "unknown"
            age=(now-os.path.getmtime(p))/86400
            if not shot_keep(kind,age): removed.append(p)
    if manifest_path:
        with open(manifest_path,"w",encoding="utf-8") as f: f.write("\n".join(removed))
    for p in removed: os.remove(p)
    return removed
#10看板预期双端
def parse_iso(s):
    try:
        t=datetime.datetime.fromisoformat(s); return t if t.tzinfo else t.replace(tzinfo=TZ)
    except Exception: return None
def parse_ts(ts):
    if isinstance(ts,bool): return None
    if isinstance(ts,(int,float)):
        try: return datetime.datetime.fromtimestamp(ts,tz=TZ)
        except Exception: return None
    return parse_iso(ts) if isinstance(ts,str) else None
def status_age_class(st,now_dt):
    if not isinstance(st,dict): return "missing"
    raw=st.get("ts");
    if raw is None or raw=="": raw=st.get("sourceTs")
    stamp=parse_ts(raw)
    if stamp is None: return "missing"
    age=(now_dt-stamp).total_seconds(); return "ok" if 0<=age<=180 else "stale"
def board_missing(devices_status,now_dt,last_valid=None,expected=EXPECTED_DEVICES):
    devices_status=devices_status or {}
    detail={d:status_age_class(devices_status.get(d),now_dt) for d in expected}
    bad=[d for d,c in detail.items() if c!="ok"]
    if not bad: return None
    out=dict(last_valid or {}); out.update(missing_devices=bad,device_status=detail,stale=True); return out
def board_publish_check(devices_status,now_dt,last_valid=None): return board_missing(devices_status,now_dt,last_valid)
#11停令stopguard实际文件:有效停令文件非空/JSON,空stop.lock不阻断
STOP_FILES=("stop_user.json","stop_maintenance.json","stop")
def stop_active(state_dir):
    for name in STOP_FILES:
        p=os.path.join(state_dir,name)
        if os.path.exists(p) and os.path.getsize(p)>0: return True
    return False
def tap_checked(state_dir,fn,retries=1):
    #锁内复核覆盖重试:每次派发前在文件锁内查停令
    for _ in range(retries):
        with _FileLock(os.path.join(state_dir,"stopguard")):
            if stop_active(state_dir): return {"ok":False,"err":"stop_order"}
            return fn()
    return {"ok":False,"err":"stop_order"}
class StopGate:
    def __init__(self): self.lock=threading.Lock(); self.stopped=False
    def tap(self,fn):
        with self.lock:
            if self.stopped: return False
            fn(); return True
class FileStopGate:
    def __init__(self,state_dir): self.state_dir=state_dir
    def tap(self,fn):
        r=tap_checked(self.state_dir,fn); return bool(r.get("ok")) if isinstance(r,dict) else bool(r)
#12重启
def allow_force_restart(joined,remain,unreadable,rate_limited):
    if joined: return False
    if not rate_limited: return unreadable>=3
    return 0<remain<=50 and unreadable>=3
