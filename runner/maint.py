# -*- coding: utf-8 -*-
"""暂停/恢复统一入口最小版(2026-12-18 C批)。
pause: 队列感知动态截止(守房/返房窗口拒绝普通暂停) -> 禁用watchdog -> 写带task_id/deadline的stop
       -> 等runner退出 -> 建独立超时恢复计划任务(不依赖被禁watchdog)。
resume: 只删task_id匹配的stop -> 启用watchdog -> 唯一启动runner -> 验日志推进。
config-patch: 锁内读最新只patch指定键, 原子替换+读回, 不覆盖整份config。
用法: python maint.py pause [--budget 600] [--force] | resume [--task-id X] [--user] | status
      python maint.py user-stop [--reason X]   # 用户停令: watchdog永不删永不拉回, resume --user才解除
      python maint.py task-start --name 查结果 [--budget 1800] | task-heartbeat | task-end
      # 任务状态: 查结果/收尾核对开始时写, watchdog先认状态不打断; 有期限+心跳, 过期不挡恢复
      python maint.py config-patch '{"followed_rooms":[...]}'
"""
if __name__ == "__main__":
    from config_check import preflight
    preflight(__file__)

import json, os, subprocess, sys, time, datetime, uuid

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
STATE = os.path.join(ROOT, "state"); LOGS = os.path.join(ROOT, "logs")
IS_XM = "xiaomi" in ROOT.lower()
WD_TASK = "FudaiXiaomiWatchdog" if IS_XM else "FudaiWatchdog"
RUN_TASK = "FudaiXiaomiRunner" if IS_XM else "FudaiRunner"

def iso(t=None):
    return datetime.datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds") if t else \
        datetime.datetime.now().astimezone().isoformat(timespec="seconds")

def pause_decision(status, queue, now, budget_s=600, return_lead_s=180):
    """纯函数: 守房中/已进返房窗口/预算越过下一返房时刻 -> 拒绝普通暂停。"""
    guard = (status or {}).get("guard") or {}
    if guard.get("state") == "unknown": return False, "守房结束时间未知，不暂停"
    if guard.get("draw_epoch", 0) > now:
        return False, f"守房中({guard.get('room')} {iso(guard['draw_epoch'])}开奖), 不暂停"
    nxt = min([q["draw"] for q in (queue or []) if q.get("draw", 0) > now], default=None)
    if nxt is not None:
        return_at = nxt - return_lead_s
        if now >= return_at:
            return False, f"已进返房窗口(下一轮{iso(nxt)}开奖), 拒绝普通暂停"
        if now + budget_s > return_at:
            return False, f"预算{budget_s}秒越过下一返房时刻{iso(return_at)}, 拒绝普通暂停"
    return True, "安全空档可暂停"

def merge_config_patch(current, patch, allowed=("followed_rooms",)):
    """纯函数: 只patch允许键, 其余原样保留(防覆盖120等参数)。"""
    out = dict(current or {})
    for k, v in (patch or {}).items():
        if k in allowed:
            out[k] = v
    return out

def _ps(cmd):
    return subprocess.run(["powershell", "-NoProfile", "-Command", cmd],
                          capture_output=True, timeout=60)

def _read_json(path, default=None):
    try:
        return json.load(open(path, encoding="utf-8"))
    except Exception:
        return default

def runner_pids():
    r = subprocess.run(["powershell", "-NoProfile", "-Command",
                        "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
                        "ForEach-Object { \"$($_.ProcessId) $($_.CommandLine)\" }"],
                       capture_output=True, timeout=30)
    out = []
    for line in r.stdout.decode(errors="ignore").splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and parts[0].isdigit():
            cmd = parts[1].replace(chr(92), "/").lower()
            if f"{os.path.basename(ROOT).lower()}/runner/runner.py" in cmd:
                out.append(int(parts[0]))
    return out

def log_mtime():
    p = os.path.join(LOGS, f"actions-{datetime.datetime.now():%Y%m%d}.jsonl")
    try:
        return os.path.getmtime(p)
    except Exception:
        return 0

def controller_available():
    # Task orchestration only. Never seize a device or kill a lock holder.
    from device_lock import read_lock, _acquire_gate, LOCK_PATH
    with _acquire_gate(LOCK_PATH) as entered:
        if not entered:
            return False
        lock = read_lock(LOCK_PATH)
        return lock is None or (not lock.get("_invalid") and lock.get("owner") == "runner")


def pause(budget_s=600, force=False):
    if not controller_available(): return 2
    status = _read_json(os.path.join(STATE, "status-now.json"), {})
    pj = _read_json(os.path.join(STATE, "possibly_joined.json"), {})
    if pj.get("state") == "unknown" or pj.get("draw_epoch", 0) > time.time():
        status = dict(status, guard=pj)
    queue = _read_json(os.path.join(STATE, "queue.json"), [])
    cfg = _read_json(os.path.join(HERE, "config.json"), {})
    ok, reason = pause_decision(status, queue, time.time(), budget_s,
                                cfg.get("return_lead_s", 180))
    print(f"pause_decision ok={ok} {reason} config_version={cfg.get('return_lead_s')}/{cfg.get('join_at_s')}")
    if not ok and not force:
        return 2
    task_id = uuid.uuid4().hex[:12]
    deadline = time.time() + budget_s
    # 2026-12-21用户: 不再靠先禁用watchdog躲开; 写维护类stop+任务状态, watchdog先认状态不打断
    meta = {"kind": "maintenance", "task_id": task_id, "reason": "maint pause", "started_at": iso(),
            "deadline": iso(deadline), "budget_s": budget_s}
    _write_task_state("maint_pause", budget_s, task_id)
    with open(os.path.join(STATE, "stop"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False)
    for _ in range(36):
        if not runner_pids():
            break
        time.sleep(5)
    alive = runner_pids()
    # 独立超时恢复: 一次性计划任务, 不依赖被禁用的watchdog
    when = datetime.datetime.fromtimestamp(deadline).strftime("%H:%M")
    r = subprocess.run(["schtasks", "/create", "/tn", f"FudaiMaintResume-{task_id}",
                        "/tr", f'"{sys.executable}" "{os.path.join(HERE, "maint.py")}" resume --task-id {task_id}',
                        "/sc", "once", "/st", when, "/f"], capture_output=True, timeout=30)
    print(f"paused task_id={task_id} deadline={iso(deadline)} runner_alive={alive} "
          f"auto_resume_task={'ok' if r.returncode == 0 else r.stderr.decode(errors='ignore')[:200]}")
    return 0 if not alive else 3

def _write_task_state(name, budget_s=1800, task_id=None):
    now = time.time()
    state = {"name": name, "task_id": task_id, "started_at": iso(now),
             "heartbeat_at": iso(now), "deadline": iso(now + budget_s), "budget_s": budget_s}
    with open(os.path.join(STATE, "task_state.json"), "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    return state

def task_start(name, budget_s=1800):
    print(f"task_state={_write_task_state(name, budget_s)}")
    return 0

def task_heartbeat():
    path = os.path.join(STATE, "task_state.json")
    state = _read_json(path, None)
    if not state:
        print("no task_state"); return 2
    state["heartbeat_at"] = iso()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    print(f"task_heartbeat={state}")
    return 0

def task_end():
    path = os.path.join(STATE, "task_state.json")
    if os.path.exists(path):
        os.remove(path)
    print("task_state cleared")
    return 0

def user_stop(reason="user stop"):
    meta = {"kind": "user", "reason": reason, "started_at": iso()}
    with open(os.path.join(STATE, "stop"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False)
    print(f"user_stop written {meta}; watchdog永不删永不拉回, resume --user解除")
    return 0

def resume(task_id=None, user=False):
    if not controller_available(): return 2
    stop_path = os.path.join(STATE, "stop")
    meta = _read_json(stop_path, None)
    if isinstance(meta, dict) and meta.get("kind") == "user" and not user:
        print("用户停令在, 普通resume不解除; 用户确认恢复用 resume --user")
        return 2
    if meta and task_id and meta.get("task_id") not in (None, task_id):
        print(f"stop属于新维护{meta.get('task_id')}, 旧恢复任务{task_id}不误删")
        return 2
    if os.path.exists(stop_path):
        os.remove(stop_path)
    task_end()
    _ps(f"Enable-ScheduledTask -TaskName {WD_TASK} | Out-Null")
    before = log_mtime()
    if not runner_pids():
        subprocess.run(["schtasks", "/run", "/tn", RUN_TASK], capture_output=True, timeout=30)
    subprocess.run(["schtasks", "/run", "/tn", WD_TASK], capture_output=True, timeout=30)
    ok = False
    for _ in range(12):
        time.sleep(5)
        if log_mtime() > before and runner_pids():
            ok = True; break
    print(f"resumed task_id={task_id} unique_runner_pids={runner_pids()} log_advancing={ok}")
    return 0 if ok else 3

def config_patch(patch):
    path = os.path.join(HERE, "config.json")
    from config_check import validate
    cur = validate(_read_json(path), ROOT)
    merged = validate(merge_config_patch(cur, patch), ROOT, cur)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    back = _read_json(path, {})
    print(f"config_patch readback return/join={back.get('return_lead_s')}/{back.get('join_at_s')} "
          f"followed={len(back.get('followed_rooms') or [])}")
    return 0

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "pause":
        budget = int(sys.argv[sys.argv.index("--budget") + 1]) if "--budget" in sys.argv else 600
        sys.exit(pause(budget, force="--force" in sys.argv))
    if cmd == "resume":
        tid = sys.argv[sys.argv.index("--task-id") + 1] if "--task-id" in sys.argv else None
        sys.exit(resume(tid, user="--user" in sys.argv))
    if cmd == "user-stop":
        reason = sys.argv[sys.argv.index("--reason") + 1] if "--reason" in sys.argv else "user stop"
        sys.exit(user_stop(reason))
    if cmd == "task-start":
        name = sys.argv[sys.argv.index("--name") + 1] if "--name" in sys.argv else "task"
        budget = int(sys.argv[sys.argv.index("--budget") + 1]) if "--budget" in sys.argv else 1800
        sys.exit(task_start(name, budget))
    if cmd == "task-heartbeat":
        sys.exit(task_heartbeat())
    if cmd == "task-end":
        sys.exit(task_end())
    if cmd == "config-patch":
        sys.exit(config_patch(json.loads(sys.argv[2])))
    print(f"root={ROOT} wd={WD_TASK} run={RUN_TASK} stop={_read_json(os.path.join(STATE,'stop'))} "
          f"runner_pids={runner_pids()}")
