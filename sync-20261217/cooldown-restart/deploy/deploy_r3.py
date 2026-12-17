import json,os,shutil,subprocess,time,datetime
def log(*a): print(datetime.datetime.now().isoformat(timespec='seconds'),*a,flush=True)
def status(root):
    try: return json.load(open(os.path.join(root,'state','status-now.json'),encoding='utf-8'))
    except Exception: return {}
def pj(root):
    try: return json.load(open(os.path.join(root,'state','possibly_joined.json'),encoding='utf-8'))
    except Exception: return {}
def safe():
    now=time.time(); out=[]
    for root in (r'C:\fudai',r'C:\fudai-xiaomi'):
        st=status(root); q=[x.get('draw',0) for x in st.get('queue',[])]
        nxt=min(q)-now if q else 9999
        ok=(not st.get('guard')) and nxt>420 and pj(root).get('draw_epoch',0)<now and st.get('doing') not in ('守房等开奖','参加','返房参加')
        out.append((root,st.get('doing'),st.get('room'),round(nxt),bool(st.get('guard')),ok))
    return all(x[-1] for x in out),out
for i in range(120):
    ok,info=safe(); log('safe?',ok,info)
    if ok: break
    time.sleep(15)
else: raise SystemExit('no safe gap')
for root,task in ((r'C:\fudai','FudaiRunner'),(r'C:\fudai-xiaomi','FudaiXiaomiRunner')):
    open(os.path.join(root,'state','stop'),'w').write('codex-round3 deploy')
    # kill runner pid from lock precisely
    try:
        pid=int(open(os.path.join(root,'state','runner.lock')).read().strip())
        subprocess.run(['taskkill','/PID',str(pid),'/F'],capture_output=True); log(root,'killed runner',pid)
    except Exception as e: log(root,'kill err',e)
time.sleep(3)
for root in (r'C:\fudai',r'C:\fudai-xiaomi'):
    rd=os.path.join(root,'runner'); stage=os.path.join(rd,'stage-r3')
    for f in ('runner.py','coord.py','config.json','test_codex_round3.py','test_codex_round2.py'):
        shutil.copy2(os.path.join(stage,f),os.path.join(rd,f))
    subprocess.run(['python','test_codex_round3.py'],cwd=rd,check=True)
    subprocess.run(['python','test_codex_round2.py'],cwd=rd,check=True)
    subprocess.run(['python','test_coord.py'],cwd=rd,check=True)
    subprocess.run(['git','add','runner.py','coord.py','config.json','test_codex_round3.py','test_codex_round2.py'],cwd=rd,check=True)
    subprocess.run(['git','-c','user.name=muse','-c','user.email=muse@local','commit','-m','codex round3: strict list candidate, recover guard, verify unknown, departure conflict, corrupt state, icon reason, wait 30/32/42'],cwd=rd)
    log(root,subprocess.run(['git','log','--oneline','-1'],cwd=rd,capture_output=True,text=True).stdout.strip())
for root,task in ((r'C:\fudai','FudaiRunner'),(r'C:\fudai-xiaomi','FudaiXiaomiRunner')):
    try: os.remove(os.path.join(root,'state','stop'))
    except Exception: pass
    subprocess.run(['powershell','-NoProfile','-Command',f'Start-ScheduledTask {task}'],capture_output=True)
    log(root,'started',task)
time.sleep(20)
for root in (r'C:\fudai',r'C:\fudai-xiaomi'):
    st=status(root); log(root,'status',st.get('ts'),st.get('code_ver'),st.get('doing'),st.get('room'),st.get('mode'))
log('DEPLOY_DONE')
