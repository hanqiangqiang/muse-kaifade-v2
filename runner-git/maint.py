# -*- coding: utf-8 -*-
"""暂停/恢复统一入口最小版(2026-12-18 C批)。
pause: 队列感知动态截止(守房/返房窗口拒绝普通暂停) -> 禁用watchdog -> 写带task_id/deadline的stop
       -> 等runner退出 -> 建独立超时恢复计划任务(不依赖被禁watchdog)。
resume: 只删task_id匹配的stop -> 启用watchdog -> 唯一启动runner -> 验日志推进。
config-patch: 锁内读最新只patch指定键, 原子替换+读回, 不覆盖整份config。
用法: python maint.py pause [--budget 600] [--force] | resume [--task-id X] [--user] | status
      python maint.py user-stop [--reason X]   # 用户停令: watchdog永不删永不拉回, resume --user才解除
      # batch2_enabled开(2.1双文件): user-stop须给期限口径, 没说清不写文件先问用户:
      #   --duration-s N | --condition 今晚不抽 | --explicit-resume |
      #   --generic-pause --phone-clear --next-golden-epoch EPOCH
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

# --- batch2 (2.1 停令双文件): 开关与runner同名同读法 ---
# runner load_config: 默认batch2_enabled=False, HERE/config.json覆盖, CFG.get现读。
# maint是独立进程, 每次调用现读同一config.json, 热切换即回滚; 读失败=关=旧单文件行为。
_B2_MOD = None
def _raw_config():
    try:
        with open(os.path.join(HERE, "config.json"), encoding="utf-8-sig") as f:
            cfg = json.load(f)
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}

def _batch_enabled(n):
    """Strict boolean: only JSON true is on; "false"/"true"/1 are off
    (and reported by _switch_errors), never truthy-coerced."""
    value = _raw_config().get("batch%d_enabled" % n, False)
    return value is True

def _switch_errors():
    try:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        from config_check import strict_switches
        return strict_switches(_raw_config())[1]
    except Exception as exc:
        return ["config_check_unavailable:%s" % type(exc).__name__]

def _stopguard():
    """batch2开: stopguard模块; 开而缺件/开关非法=报警并阻断危险动作,
    绝不静默回旧单文件逻辑。关=None走旧行为。"""
    global _B2_MOD
    raw = _raw_config()
    if not _batch_enabled(2):
        if "batch2_enabled" in raw and type(raw.get("batch2_enabled")) is not bool:
            print(f"开关配置非法 batch2_enabled={raw.get('batch2_enabled')!r} "
                  f"非布尔, 按关处理并报警, 不执行停令写动作")
            raise RuntimeError("batch2 switch not boolean")
        if any(os.path.exists(os.path.join(STATE, f))
               for f in ("stop_user.json", "stop_maintenance.json")):
            raise RuntimeError("legacy rollback not prepared")
        return None
    errors = [e for e in _switch_errors() if e.startswith("batch2_enabled:")]
    if errors:
        print(f"开关依赖非法 {errors}, 阻断停令动作并报警")
        raise RuntimeError("batch2 switch invalid: %s" % errors)
    if _B2_MOD is None:
        try:
            if HERE not in sys.path:
                sys.path.insert(0, HERE)
            import stopguard as _m
            _B2_MOD = _m
        except Exception as exc:
            print(f"batch2已开但stopguard缺失/导入失败 {exc}, "
                  f"阻断停令动作并报警, 不回旧逻辑")
            raise RuntimeError("batch2 enabled but stopguard missing")
    return _B2_MOD

def process_status():
    """Batch0进程回报: 实际路径/摘要/启动时间/有效开关。"""
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    from config_check import write_process_status
    return write_process_status(
        STATE, "maint", [os.path.abspath(__file__), "stopguard.py",
                         "config_check.py", "batch012.py"],
        raw_config=_raw_config())

def _read_stop_state(mod, now=None):
    """stopguard.read_stop_files返回user/maint/legacy键, evaluate要*_raw, 在此显式映射。
    返回(state, ev): state={user,maint,legacy}文件内容(str|None), ev=evaluate_stop_state结果。"""
    raw = mod.read_stop_files(STATE)
    state = {"user": raw.get("user"), "maint": raw.get("maint"),
             "legacy": raw.get("legacy")}
    ev = mod.evaluate_stop_state(user_raw=state["user"], maint_raw=state["maint"],
                                 legacy_raw=state["legacy"], now=now)
    return state, ev

def _migrate_legacy(mod, state):
    """旧单文件stop迁移进双文件状态: legacy按kind物化到对应双文件(双文件已有则以双文件为准),
    legacy内容保留在state里, 落盘确认后才删旧文件。损坏legacy不迁移不删(默认不拉起+记录)。"""
    out = dict(state)
    if out.get("legacy") is None:
        return out
    parsed = mod.parse_stop_content(out["legacy"], "legacy")
    if parsed["corrupt"]:
        return out
    key = "user" if parsed["kind"] == "user" else "maint"
    if out.get(key) is None:
        out[key] = parsed["meta"]
    return out

def _atomic_write(path, content):
    tmp = path + ".tmp%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        if isinstance(content, str):
            f.write(content)
        else:
            json.dump(content, f, ensure_ascii=False)
        f.flush(); os.fsync(f.fileno())
    os.replace(tmp, path)

def _execute_stop_plan(mod, state):
    """执行plan_stop_file_writes: 先写/删双文件并读回核对, 确认后才删旧单文件stop。
    损坏的legacy永不删(证据+默认不拉起); 双文件里另一类停令原样保留不覆盖。"""
    plan = mod.plan_stop_file_writes(state)
    legacy_corrupt = False
    if state.get("legacy") is not None:
        legacy_corrupt = mod.parse_stop_content(state["legacy"], "legacy")["corrupt"]
    for w in plan:
        if w["action"] == "delete_after_dual_write_confirmed":
            continue
        path = os.path.join(STATE, w["file"])
        if w["action"] == "write":
            _atomic_write(path, w["content"])
            back = open(path, encoding="utf-8").read()
            want = w["content"] if isinstance(w["content"], str) else \
                json.dumps(w["content"], ensure_ascii=False)
            if json.loads(back) != json.loads(want):
                raise IOError("stop file readback mismatch: %s" % w["file"])
        elif w["action"] == "delete" and os.path.exists(path):
            os.remove(path)
    for w in plan:
        if w["action"] == "delete_after_dual_write_confirmed" and not legacy_corrupt:
            path = os.path.join(STATE, w["file"])
            if os.path.exists(path):
                os.remove(path)
    return plan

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


def pause(budget_s=600, force=False, now=None):
    if not controller_available(): return 2
    now = time.time() if now is None else now
    status = _read_json(os.path.join(STATE, "status-now.json"), {})
    pj = _read_json(os.path.join(STATE, "possibly_joined.json"), {})
    if pj.get("state") == "unknown" or pj.get("draw_epoch", 0) > now:
        status = dict(status, guard=pj)
    queue = _read_json(os.path.join(STATE, "queue.json"), [])
    cfg = _read_json(os.path.join(HERE, "config.json"), {})
    ok, reason = pause_decision(status, queue, now, budget_s,
                                cfg.get("return_lead_s", 180))
    _mod0 = _stopguard()
    if _mod0 is not None and ok:
        # 守房统一最保守: 开奖已过但未满10秒/收尾无证据/记录损坏或缺
        # 字段都拒普通暂停(旧pause_decision只看未来开奖)。
        _guards = [g for g in (pj, status.get("guard")) if g]
        _pj_path = os.path.join(STATE, "possibly_joined.json")
        _load_err = False
        if os.path.exists(_pj_path):
            try:
                with open(_pj_path, encoding="utf-8") as fh:
                    data = json.load(fh)
                _load_err = not isinstance(data, dict) or not data
            except Exception:
                _load_err = True
        _gdec = _mod0.guard_protection(guards=_guards,
                                       load_error=_load_err, now=now)
        if _gdec["protected"]:
            ok, reason = False, "守房保护中不普通暂停:%s" % _gdec["reason"]
    print(f"pause_decision ok={ok} {reason} config_version={cfg.get('return_lead_s')}/{cfg.get('join_at_s')}")
    if not ok and not force:
        return 2
    task_id = uuid.uuid4().hex[:12]
    deadline = now + budget_s
    # 2026-12-21用户: 不再靠先禁用watchdog躲开; 写维护类stop+任务状态, watchdog先认状态不打断
    meta = {"kind": "maintenance", "task_id": task_id, "reason": "maint pause", "started_at": iso(now),
            "deadline": iso(deadline), "budget_s": budget_s}
    _write_task_state("maint_pause", budget_s, task_id, now=now)
    mod = _stopguard()
    if mod is not None:
        # 2.1双文件共锁事务: 锁内重读, 只写stop_maintenance.json;
        # 此前任何时刻新写的用户停令都不会被旧计划删除。
        _res = mod.locked_stop_update(STATE, "maintenance", "write",
                                      meta=meta, now=now)
        if _res["evaluation"]["user_active"]:
            print("用户停令同时在, 维护暂停与之并存, 维护解除不解除用户停令")
    else:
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

def _write_task_state(name, budget_s=1800, task_id=None, now=None):
    now = time.time() if now is None else now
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

def user_stop(reason="user stop", duration_s=None, condition=None,
              generic_pause=False, phone_clear=False, next_golden_epoch=None,
              now=None):
    now = time.time() if now is None else now
    mod = _stopguard()
    if mod is not None:
        # 2.1: 先定停令期限口径, 没说清(ask_user)不写文件先问用户, 不猜时长。
        scope = mod.decide_user_stop_scope(
            duration_s=duration_s, condition=condition,
            generic_pause=generic_pause, phone_clear=phone_clear,
            next_golden_epoch=next_golden_epoch, now=now)
        if scope["action"] == "ask_user":
            print(f"user_stop scope unclear, ask user first, no stop file written: {scope}")
            return 2
        meta = {"kind": "user", "reason": reason, "started_at": iso(now),
                "scope": scope["action"], "scope_reason": scope["reason"]}
        if scope.get("deadline"):
            meta["deadline"] = iso(scope["deadline"])
        if scope.get("condition"):
            meta["condition"] = scope["condition"]
        # 共锁事务只写stop_user.json, 不碰维护暂停。
        mod.locked_stop_update(STATE, "user", "write", meta=meta, now=now)
        print(f"user_stop written stop_user.json {meta}; watchdog永不删永不拉回, resume --user解除")
        return 0
    meta = {"kind": "user", "reason": reason, "started_at": iso(now)}
    with open(os.path.join(STATE, "stop"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False)
    print(f"user_stop written {meta}; watchdog永不删永不拉回, resume --user解除")
    return 0

def _launch_runner(task_id=None):
    """解除停令后的拉起段(旧resume尾段原样): 启用watchdog -> 唯一启动runner -> 验日志推进。"""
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

def resume(task_id=None, user=False, now=None):
    if not controller_available(): return 2
    now = time.time() if now is None else now
    mod = _stopguard()
    if mod is not None:
        # 2.1双文件: 维护解除只删本任务维护暂停, 用户停令还在就不拉起;
        # 用户解除只删用户停令, 维护暂停还在同样不拉起; 损坏默认不拉起不删。
        _state, ev = _read_stop_state(mod, now=now)
        if ev["corrupt"]:
            print(f"停令文件损坏, 默认不拉起并记录: {ev['reason']} blocking={ev['blocking_kind']}")
            return 2
        if user:
            _res = mod.locked_stop_update(STATE, "user", "clear", now=now)
            if not _res["ok"]:
                print(f"用户停令解除被拒: {_res['reason']}")
                return 2
            ev2 = _res["evaluation"]
            if not ev2["can_launch"]:
                print(f"用户停令已解除, 但{ev2['blocking_kind']}停令仍在, 不拉起")
                return 2
            task_end()
            return _launch_runner(task_id)
        # 按精确任务号解除; 缺task_id不放行(锁内复核)。
        _res = mod.locked_stop_update(STATE, "maintenance", "clear",
                                      task_id=task_id, now=now)
        if not _res["ok"]:
            print(f"维护恢复被拒: {_res['reason']}")
            return 2
        task_end()
        if not _res["evaluation"]["can_launch"]:
            print("维护暂停已解除, 但用户停令仍在, 不拉起; 用户确认恢复用 resume --user")
            return 2
        return _launch_runner(task_id)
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
    return _launch_runner(task_id)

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
    try:
        process_status()
    except Exception:
        pass
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "pause":
        budget = int(sys.argv[sys.argv.index("--budget") + 1]) if "--budget" in sys.argv else 600
        sys.exit(pause(budget, force="--force" in sys.argv))
    if cmd == "resume":
        tid = sys.argv[sys.argv.index("--task-id") + 1] if "--task-id" in sys.argv else None
        sys.exit(resume(tid, user="--user" in sys.argv))
    if cmd == "user-stop":
        reason = sys.argv[sys.argv.index("--reason") + 1] if "--reason" in sys.argv else "user stop"
        def _arg(flag, cast=str):
            return cast(sys.argv[sys.argv.index(flag) + 1]) if flag in sys.argv else None
        sys.exit(user_stop(
            reason,
            duration_s=_arg("--duration-s", float),
            condition=_arg("--condition") or
                ("explicit_user_resume" if "--explicit-resume" in sys.argv else None),
            generic_pause="--generic-pause" in sys.argv,
            phone_clear="--phone-clear" in sys.argv,
            next_golden_epoch=_arg("--next-golden-epoch", float)))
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
    _mod = _stopguard()
    if _mod is not None:
        _state, _ev = _read_stop_state(_mod)
        print(f"root={ROOT} wd={WD_TASK} run={RUN_TASK} batch2=on can_launch={_ev['can_launch']} "
              f"blocking={_ev['blocking_kind']} user_active={_ev['user_active']} "
              f"maintenance_active={_ev['maintenance_active']} corrupt={_ev['corrupt']} "
              f"runner_pids={runner_pids()}")
    else:
        print(f"root={ROOT} wd={WD_TASK} run={RUN_TASK} stop={_read_json(os.path.join(STATE,'stop'))} "
              f"runner_pids={runner_pids()}")
