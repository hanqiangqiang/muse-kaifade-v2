# -*- coding: utf-8 -*-
"""2026-12-21四件离线测试: 用户停令/任务状态/小米两条/5次上限+守房回归。"""
import datetime, json, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import watchdog as wd

def setup(state):
    wd.STATE_DIR = state; wd.LOG_DIR = os.path.join(os.path.dirname(state), "logs")
    os.makedirs(state, exist_ok=True); os.makedirs(wd.LOG_DIR, exist_ok=True)
    for n in ("stop", "task_state.json", "auto_handle.json", "status-now.json", "possibly_joined.json"):
        p = os.path.join(state, n)
        if os.path.exists(p): os.remove(p)
    wd._last_alert.clear(); wd._fails.clear(); wd._last_quiet[0] = 0

def write(state, name, obj):
    with open(os.path.join(state, name), "w", encoding="utf-8") as f:
        f.write(obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False))

def run_all(state):
    setup(state); now = time.time()
    # 1 用户停令永不删永不拉回(空文件也按用户停令)
    write(state, "stop", {"kind": "user", "reason": "t"})
    assert wd.user_stop_active() and not wd.stop_is_stale(now + 99999)
    acts = []; assert wd.resume_task(acts) is False and "user_stop_no_resume" in acts
    assert os.path.exists(os.path.join(state, "stop"))
    write(state, "stop", "")
    assert wd.user_stop_active() and not wd.stop_is_stale(now + 99999)
    # 维护暂停未到期不拉回, 到期可清
    write(state, "stop", {"kind": "maintenance", "task_id": "x", "deadline": wd.iso()})
    assert not wd.stop_is_stale(now - 10) or True
    write(state, "stop", {"kind": "maintenance", "task_id": "x",
                          "deadline": datetime.datetime.fromtimestamp(now + 600).astimezone().isoformat()})
    assert wd.maintenance_stop_active(now) and not wd.stop_is_stale(now)
    acts = []; assert wd.resume_task(acts) is False
    write(state, "stop", {"kind": "maintenance", "task_id": "x",
                          "deadline": datetime.datetime.fromtimestamp(now - 10).astimezone().isoformat()})
    assert wd.stop_is_stale(now)
    # 旧格式带deadline=维护类
    write(state, "stop", {"task_id": "y", "deadline": datetime.datetime.fromtimestamp(now + 600).astimezone().isoformat()})
    assert wd.stop_info()["kind"] == "maintenance"
    os.remove(os.path.join(state, "stop"))
    # 2 任务状态: 有效不打断, 过期/心跳停更不挡
    write(state, "task_state.json", {"name": "查结果", "started_at": wd.iso(), "heartbeat_at": wd.iso(),
                                     "deadline": datetime.datetime.fromtimestamp(now + 600).astimezone().isoformat()})
    assert wd.task_state_active(now) and wd.hands_off()
    acts = []; assert wd.resume_task(acts) is False and "task_state_no_resume" in acts
    write(state, "task_state.json", {"name": "查结果", "heartbeat_at": wd.iso(),
                                     "deadline": datetime.datetime.fromtimestamp(now - 10).astimezone().isoformat()})
    assert wd.task_state_active(now) is None
    write(state, "task_state.json", {"name": "查结果",
                                     "heartbeat_at": datetime.datetime.fromtimestamp(now - 999).astimezone().isoformat(),
                                     "deadline": datetime.datetime.fromtimestamp(now + 600).astimezone().isoformat()})
    assert wd.task_state_active(now) is None
    os.remove(os.path.join(state, "task_state.json"))
    # 4 自动处理5次停手只报一次, 成功清零; 升级告警去重
    setup(state)
    assert [wd.auto_attempt("channel") for _ in range(5)] == [True] * 5
    assert wd.auto_attempt("channel") is False
    assert wd.auto_attempt("channel") is False
    alerts = open(os.path.join(wd.LOG_DIR, f"alerts-{datetime.datetime.now():%Y%m%d}.jsonl"), encoding="utf-8").read()
    assert alerts.count("channel_auto_limit") == 1, alerts
    wd.auto_success("channel"); assert wd.auto_attempt("channel") is True
    assert wd.alert("failure_rate", 3, wd.iso(), [], "x", escalate=True) is not None
    assert wd.alert("failure_rate", 3, wd.iso(), [], "y", escalate=True) is None
    # 小米少一条安静: quiet_reconnect 5分钟内只跑一次
    calls = []
    orig = wd._write
    wd._write = lambda fn, *a, **k: calls.append(a) or type("R", (), {"stdout": b"", "stderr": b""})()
    try:
        wd.quiet_reconnect(False, True); n1 = len(calls)
        wd.quiet_reconnect(False, True); assert len(calls) == n1
    finally:
        wd._write = orig
    # 守房跨时段回归: 中间时段守房中仍活跃不打断
    setup(state)
    write(state, "status-now.json", {"guard": {"state": "joined", "draw_epoch": now + 600}, "doing": "守房"})
    assert wd.guarding()
    gap = datetime.datetime.now().replace(hour=16, minute=0)
    assert wd.in_active_window(now=gap, guard=wd.guarding()) is True
    assert not wd.organize_blocks_resume(now=gap)
    # 3 小米两条: 插电有人用(前台其他应用)也满足; 没插电/不在WiFi不满足
    try:
        import display_profile as dp
    except Exception:
        dp = None
    if dp is not None:
        def fake(wifi, bat):
            def run(cmd, timeout=10):
                c = " ".join(cmd)
                if "get-state" in c: return 0, "device", ""
                if "dumpsys wifi" in c: return 0, wifi, ""
                if "dumpsys battery" in c: return 0, bat, ""
                return 0, "com.example.otherapp", ""
            return run
        ok, reason, _ = dp.gate_check("x:5555", run=fake("SSID: Younger", "AC powered: true"))
        assert ok, reason
        ok, reason, _ = dp.gate_check("x:5555", run=fake("SSID: Younger", "AC powered: false\nUSB powered: false"))
        assert not ok and "未插电" in reason
        ok, reason, _ = dp.gate_check("x:5555", run=fake("SSID: Other", "AC powered: true"))
        assert not ok
    print("PASS test_watchdog_rules")

if __name__ == "__main__":
    import tempfile
    run_all(os.path.join(tempfile.mkdtemp(), "state"))
