# -*- coding: utf-8 -*-
import subprocess, shutil, os, time, json, sys
def run(cmd, cwd=None, check=True):
    r=subprocess.run(cmd,cwd=cwd,capture_output=True,text=True,encoding='utf-8',errors='ignore',timeout=300)
    print('+',' '.join(cmd),'rc',r.returncode)
    if r.stdout.strip(): print(r.stdout.strip()[-2000:])
    if r.stderr.strip(): print('ERR',r.stderr.strip()[-2000:])
    if check and r.returncode: raise SystemExit(f'failed {cmd}')
    return r
# final safe check
for p in (r'C:\fudai\state\status-now.json',r'C:\fudai-xiaomi\state\status-now.json'):
    s=json.load(open(p,encoding='utf-8'))
    pj=os.path.exists(os.path.join(os.path.dirname(p),'possibly_joined.json'))
    qmin=min([q['draw']-time.time() for q in s['queue']],default=9999)
    print('safe',p,'guard',bool(s['guard']),'pj',pj,'queue_min_s',round(qmin),'doing',s['doing'])
    if s['guard'] or pj or (0<qmin<240): raise SystemExit('not safe gap')
for t in ('FudaiRunner','FudaiWatchdog','FudaiXiaomiRunner','FudaiXiaomiWatchdog'):
    run(['powershell','-NoProfile','-Command',f'Stop-ScheduledTask -TaskName {t} -ErrorAction SilentlyContinue'])
time.sleep(2)
# kill exact runner/watchdog python processes only
ps=r"""Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -match 'C:\\fudai(-xiaomi)?\\runner\\(runner|watchdog|launch_runner)\.py' } | ForEach-Object { Write-Output ("kill "+$_.ProcessId+" "+$_.CommandLine); Stop-Process -Id $_.ProcessId -Force }"""
run(['powershell','-NoProfile','-Command',ps])
time.sleep(2)
for root in (r'C:\fudai',r'C:\fudai-xiaomi'):
    stage=os.path.join(root,'runner','stage-r5'); dst=os.path.join(root,'runner')
    for f in os.listdir(stage):
        if f.endswith('.py'):
            shutil.copy2(os.path.join(stage,f),os.path.join(dst,f)); print('copy',root,f)
    for t in ('test_codex_round5.py','test_codex_round4.py','test_codex_round3.py','test_codex_round2.py','test_coord.py','test_coord_patrol.py','test_join_decision.py'):
        if os.path.exists(os.path.join(dst,t)):
            run([sys.executable,t],cwd=dst)
    if root.endswith('xiaomi'):
        run([sys.executable,'test_display_profile.py'],cwd=dst)
    run(['git','add','runner.py','test_codex_round5.py','test_codex_round4.py','test_join_decision.py'],cwd=dst)
    r=run(['git','status','--porcelain','--','runner.py','test_codex_round5.py','test_codex_round4.py','test_join_decision.py'],cwd=dst)
    if r.stdout.strip():
        run(['git','-c','user.name=muse','-c','user.email=muse@local','commit','-m','codex round5: status snapshot recover, reopen ocr unknown stay, verify prefer slot, accessory category, shadow far round skip'],cwd=dst)
    run(['git','log','--oneline','-1'],cwd=dst)
for t in ('FudaiWatchdog','FudaiXiaomiWatchdog','FudaiRunner','FudaiXiaomiRunner'):
    run(['powershell','-NoProfile','-Command',f'Start-ScheduledTask -TaskName {t}'])
print('deploy done',time.strftime('%H:%M:%S'))
