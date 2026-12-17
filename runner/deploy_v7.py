# -*- coding: utf-8 -*-
"""部署脚本V7(2026-12-17冷却重启丢失修复): 进程匹配兼容正/反斜杠与大小写, 精确匹配
python.exe + 完整脚本路径 token, 按 PID 逐个停, 禁模糊批量杀。
华为安全空档才重启; 小米只更新文件不启动(拔电归还中不抢手机)。"""
import subprocess, shutil, os, time, json, sys, re, hashlib
sys.stdout.reconfigure(encoding='utf-8', errors='replace')
sys.stderr.reconfigure(encoding='utf-8', errors='replace')

SCRIPTS = ("runner.py", "watchdog.py", "launch_runner.py")
ROOTS = (r"c:\fudai", r"c:\fudai-xiaomi")

def is_runner_process(name, cmdline, roots=ROOTS, scripts=SCRIPTS):
    """纯函数可单测: 进程名须 python/pythonw(.exe), 命令行中须有一个完整
    token 恰为 <root>\\runner\\<script>(正反斜杠/大小写/引号不敏感)。"""
    if (name or "").strip().lower() not in ("python.exe", "pythonw.exe", "python", "pythonw"):
        return False
    norm = (cmdline or "").replace("/", "\\").lower()
    tokens = [t.strip('"\'') for t in re.split(r'\s+', norm) if t.strip('"\'')]
    want = {f"{r}\\runner\\{s}" for r in roots for s in scripts}
    return any(t in want for t in tokens)

def run(cmd, cwd=None, check=True):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                       encoding='utf-8', errors='ignore', timeout=300)
    print('+', ' '.join(cmd), 'rc', r.returncode)
    if r.stdout.strip(): print(r.stdout.strip()[-3000:])
    if r.stderr.strip(): print('ERR', r.stderr.strip()[-1000:])
    if check and r.returncode: raise SystemExit(f'failed {cmd}')
    return r

def room_state_hash(root):
    """正式room_state(+bak)哈希; 测试前后必须不变(V7防测试覆盖冷却)。"""
    h=hashlib.sha256()
    for suf in ('', '.bak'):
        p=os.path.join(root,'state','room_state.json'+suf)
        h.update(suf.encode())
        h.update(open(p,'rb').read() if os.path.exists(p) else b'<missing>')
    return h.hexdigest()

def list_processes():
    ps = ("Get-CimInstance Win32_Process | Select-Object ProcessId,Name,CommandLine "
          "| ConvertTo-Json -Compress")
    r = subprocess.run(['powershell','-NoProfile','-Command',ps],capture_output=True,text=True,encoding='utf-8',errors='ignore',timeout=60)
    data = json.loads(r.stdout[r.stdout.index('['):]) if '[' in r.stdout else []
    return data if isinstance(data, list) else [data]

def kill_exact(roots):
    for p in list_processes():
        if is_runner_process(p.get('Name'), p.get('CommandLine') or '', roots=roots):
            print('kill exact pid', p['ProcessId'], p.get('Name'), p.get('CommandLine'))
            run(['powershell', '-NoProfile', '-Command',
                 f"Stop-Process -Id {int(p['ProcessId'])} -Force -ErrorAction SilentlyContinue"])

def main():
    # 华为安全空档: 未守房、无pj、队列无240秒内轮次、不在房等图标
    s = json.load(open(r'C:\fudai\state\status-now.json', encoding='utf-8'))
    pj = os.path.exists(r'C:\fudai\state\possibly_joined.json')
    qmin = min([q['draw'] - time.time() for q in s.get('queue', [])], default=9999)
    print('huawei safe-check guard', bool(s.get('guard')), 'pj', pj,
          'queue_min_s', round(qmin), 'doing', s.get('doing'), 'ts', s.get('ts'))
    if s.get('guard') or pj or (0 < qmin < 240) or s.get('doing') in ('等图标', '进房查福袋', '守房等开奖', '返房参加'):
        raise SystemExit('huawei not safe gap, abort (no change)')
    # 只停华为任务/进程; 小米 runner 本就未跑, 不停其 watchdog、不启动小米
    for t in ('FudaiRunner', 'FudaiWatchdog'):
        run(['powershell', '-NoProfile', '-Command',
             f'Stop-ScheduledTask -TaskName {t} -ErrorAction SilentlyContinue'])
    time.sleep(2)
    kill_exact((r'c:\fudai',))
    time.sleep(2)
    try:
     for root in (r'C:\fudai', r'C:\fudai-xiaomi'):
         stage = os.path.join(root, 'runner', 'stage-v7'); dst = os.path.join(root, 'runner')
         for f in sorted(os.listdir(stage)):
             if f.endswith('.py'):
                 shutil.copy2(os.path.join(stage, f), os.path.join(dst, f)); print('copy', root, f)
         _rs_before = room_state_hash(root)
         print('room_state hash before tests', root, _rs_before[:16])
         for t in ('test_codex_v7.py', 'test_codex_final.py', 'test_codex_round5.py', 'test_codex_round4.py',
                   'test_codex_round3.py', 'test_codex_round2.py', 'test_coord.py',
                   'test_coord_patrol.py', 'test_join_decision.py'):
             if os.path.exists(os.path.join(dst, t)):
                 run([sys.executable, t], cwd=dst)
         if root.endswith('xiaomi'):
             run([sys.executable, 'test_display_profile.py'], cwd=dst)
         _rs_after = room_state_hash(root)
         print('room_state hash after tests', root, _rs_after[:16])
         if _rs_after != _rs_before:
             raise SystemExit(f'FORMAL room_state changed by tests {root}: {_rs_before[:16]} -> {_rs_after[:16]}')
         _files = ['runner.py', 'test_codex_round2.py', 'test_codex_round3.py',
                   'test_codex_round4.py', 'test_codex_round5.py', 'test_codex_final.py',
                   'test_codex_v7.py', 'deploy_v7.py']
         run(['git', 'add'] + _files, cwd=dst)
         r = run(['git', 'status', '--porcelain', '--'] + _files, cwd=dst)
         if r.stdout.strip():
             run(['git', '-c', 'user.name=muse', '-c', 'user.email=muse@local', 'commit', '-m',
                  'V7: cooldown restart loss fix - test room_state isolation, list_page keep longer cooldown, deploy hash check'], cwd=dst)
         run(['git', 'log', '--oneline', '-1'], cwd=dst)
    finally:
        for t in ('FudaiWatchdog', 'FudaiRunner'):
            run(['powershell', '-NoProfile', '-Command', f'Start-ScheduledTask -TaskName {t}'], check=False)
    print('deploy done (xiaomi files only, not started)', time.strftime('%Y-%m-%d %H:%M:%S'))

if __name__ == '__main__':
    main()
