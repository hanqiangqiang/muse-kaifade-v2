#!/usr/bin/env python3
"""对账离线测试: 按不变量生成组合 + 五轮复审反例交叉变形。
不变量: 证据单调性/异常不遮蔽/设备独立/入口位置决定身份/时间严格/输出保密。
--live-fake: Windows隔离假进程实测(临时目录假runner/launcher,不碰手机)。"""
import itertools, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from reconcile import (classify_git, classify_executor, classify_status, parse_ts_age,
                      parse_entry, classify_proc, analyze_procs, proc_evidence, parse_proc_json,
                      _is_query_self, exit_code, overall)
fails = []; checks = 0
def check(name, got, want):
    global checks; checks += 1
    if got != want: fails.append(f"{name}: got {got!r} want {want!r}")
DIRS = [("华为", r"C:\fudai\runner"), ("小米", r"C:\fudai-xiaomi\runner")]
def rec(cmd, name="python.exe", pid=100, ppid=1):
    return {"ProcessId": pid, "ParentProcessId": ppid, "Name": name,
            "CreationDate": "2026-12-22T17:00:00.0000000+08:00",
            "ExecutablePath": r"C:\Python\python.exe", "CommandLine": cmd}
def role(cmd, name="python.exe"): return classify_proc(rec(cmd, name), DIRS)

# Git
check("status失败", classify_git(0, "abc", 128, 0, "abc")[0], "未知")
check("远端未核", classify_git(0, "abc", 0, 0, None)[0], "未知")
check("号不一致", classify_git(0, "abc1234", 0, 0, "abc1234ffff")[0], "异常")
check("真一致", classify_git(0, "abc", 0, 0, "abc")[0], "正常")

# 入口位置决定身份: runner带任意普通参数(含watchdog/查询标记/另一台路径/带空格口令)不消失
for extra in ["", " watchdog.py", " fudai-reconcile-proc-query", r" C:\fudai\runner\runner.py",
              ' --token "demo alpha"', " Get-CimInstance Win32_Process", " reconcile.py"]:
    c = role(r"python C:\fudai-xiaomi\runner\runner.py" + extra)
    check(f"入口身份 extra={extra[:20]}", (c["role"], c["device"]), ("runner", "小米"))
# 参数里的runner不算入口
check("launcher参数不算", role(r"python C:\fudai-xiaomi\runner\launch_runner.py C:\fudai-xiaomi\runner\runner.py")["role"], "launcher")
check("powershell读文件", role(r"powershell -Command Get-Content C:\fudai-xiaomi\runner\runner.py", "powershell.exe")["role"], "other")
check("watchdog入口", role(r"python C:\fudai\runner\watchdog.py reconcile.py")["role"], "watchdog")
# 路径写法
for p, want in [(r"C:/fudai-xiaomi/runner/runner.py", "小米"), (r"C:\FUDAI-XIAOMI\RUNNER\RUNNER.PY", "小米"),
                (r"C:\fudai\runner\..\runner\runner.py", "华为"), (r"C:\fudai\runner\..\..\fudai-xiaomi\runner\runner.py", "小米"),
                (r"C:\fudai-xiaomi\runner\sub\runner.py", "小米")]:
    check(f"路径 {p}", role(f"python {p}")["device"], want)
for p in [r".\runner.py", "runner.py", r"..\fudai-xiaomi\runner\runner.py", r"\\server\share\runner.py", r"C:\FUDAI~1\runner\runner.py"]:
    check(f"归属不明 {p}", role(f"python {p}")["role"], "candidate_unknown")
check("相似前缀不误认华为", role(r"python C:\fudai-xiaomi\runner\runner.py")["device"], "小米")
# Python选项: 受支持表/未知选项/dynamic
for cmd, want in [(r"python -u C:\fudai\runner\runner.py", "runner"),
                  (r"python -uB C:\fudai\runner\runner.py", "runner"),
                  (r"python -X utf8 C:\fudai\runner\runner.py", "runner"),
                  (r"python -Xutf8 -W ignore C:\fudai\runner\runner.py", "runner"),
                  (r"python --check-hash-based-pycs default C:\fudai-xiaomi\runner\runner.py", "runner"),
                  (r"python --check-hash-based-pycs=never C:\fudai\runner\runner.py", "runner"),
                  (r"py -3.12 -u C:\fudai\runner\runner.py", "runner"),
                  (r"python -- C:\fudai\runner\runner.py", "runner"),
                  (r'python -c"print(1)" C:\fudai-xiaomi\runner\runner.py', "candidate_unknown"),
                  (r"python -c print(1)", "candidate_unknown"),
                  (r"python -m runner", "candidate_unknown"),
                  (r"python -", "candidate_unknown"),
                  (r"python --unknown-opt C:\fudai\runner\runner.py", "candidate_unknown"),
                  (r"python -Z C:\fudai\runner\runner.py", "candidate_unknown"),
                  (r"python --check-hash-based-pycs bogus C:\fudai\runner\runner.py", "candidate_unknown"),
                  (r"python -u", "candidate_unknown")]:
    check(f"选项 {cmd[:40]}", role(cmd)["role"], want)
check("引号空格路径", role(r'"C:\Program Files\Python\python.exe" -u "C:\fudai-xiaomi\runner\runner.py"')["device"], "小米")
check("other脚本", role(r"python C:\tools\other.py")["role"], "other")

# 查询自身: 只按真实启动记录, 固定标记不排除
check("自身排除", _is_query_self(rec("powershell x fudai-reconcile-proc-query", "powershell.exe", 555, 999), 555, 999), True)
check("标记伪造不排除", _is_query_self(rec(r"python C:\fudai-xiaomi\runner\runner.py fudai-reconcile-proc-query", "python.exe", 556, 1), 555, 999), False)
check("pid同父不同不排除", _is_query_self(rec("powershell x", "powershell.exe", 555, 1), 555, 999), False)

# 计数: 父子一次启动一个; 两runner重复
parent = rec(r"python C:\fudai-xiaomi\runner\launch_runner.py C:\fudai-xiaomi\runner\runner.py", pid=700)
child = rec(r"python C:\fudai-xiaomi\runner\runner.py", pid=701, ppid=700)
counts, unknown, ev = analyze_procs([parent, child], DIRS)
check("父子只算一个", (counts["小米"], unknown), (1, 0))
counts, unknown, ev = analyze_procs([child, rec(r"python C:\fudai-xiaomi\runner\runner.py", pid=702)], DIRS)
check("两个小米runner", counts["小米"], 2)
check("同台重复异常", classify_executor(None, 2)[0], "异常")

# 证据完整性与异常不遮蔽/单调性: 查询变差不能把异常/未知变正常或计划内
for rc, err, mal in [(1, True, 0), (0, True, 0), (0, False, 1), (-1, True, 0)]:
    complete, _ = proc_evidence(rc, err, [child], mal)
    check(f"不完整 rc={rc} err={err} mal={mal}", complete, False)
    check("已证异常保留", classify_executor("user", 1, 0, complete)[0], "异常")
    check("只看到一个不判计划内", classify_executor("user", 0, 0, complete)[0], "未知")
check("完整空结果", proc_evidence(0, False, [], 0)[0], True)
check("命令行不可读", proc_evidence(0, False, [rec("")], 0)[0], False)
check("停令完整无runner计划内", classify_executor("user", 0, 0, True)[0], "计划内")
check("无停令不判正常", classify_executor(None, 0, 0, True)[0], "未知")
# 设备独立: 小米异常不改变华为判断输入, 华为计划内不掩盖小米异常(汇总异常优先)
check("汇总异常优先", overall({"正常": 12, "异常": 1, "未知": 2, "计划内": 3}), "异常")
check("汇总未知次之", overall({"正常": 12, "异常": 0, "未知": 1, "计划内": 3}), "未知")
check("退出码", (exit_code({"异常": 1}), exit_code({"未知": 1}), exit_code({"正常": 1})), (2, 3, 0))

# 结构化解析: 缺字段计malformed
good = json.dumps([child]); check("json好", parse_proc_json(good), ([child], 0))
bad = json.dumps([{"ProcessId": 1}]); check("json缺字段", parse_proc_json(bad), ([], 1))
check("json截断", parse_proc_json('[{"ProcessId":1,'), ([], 1))
check("json空", parse_proc_json(""), ([], 0))

# 时间严格: 只认+08:00严格格式
from datetime import datetime, timezone, timedelta
now = datetime(2026, 12, 22, 14, 0, 6, tzinfo=timezone(timedelta(hours=8)))
check("合法旧状态", parse_ts_age("2026-12-21T21:07:24+08:00", now) > 600, True)
check("合法小数秒", parse_ts_age("2026-12-22T14:00:05.5+08:00", now), 0.5)
for ts in ["bad", "2026-12-21 21:07:24", "2026-12-22T14:00:06+00:00", "2026-12-22T14:00:06Z",
           "2026-12-22T15:00:00+99:00", "2026-12-22T15:00:00+08:60", "2026-12-22T15:00:00+0860",
           "2026-12-22T15:00:00+08:60:00", "2026-12-22T15:00:00+08:00:60", "2026-13-22T15:00:00+08:00",
           "2026-12-22T25:00:00+08:00", None, ""]:
    check(f"非法时间 {ts}", parse_ts_age(ts, now), None)
check("未来60秒未知", classify_status("user", -60, "a", "a", 0)[0], "未知")
check("未来6秒未知", classify_status("user", -6, "a", "a", 0)[0], "未知")
check("未来5秒容差", classify_status("user", -5, "a", "a", 0)[0], "计划内")
check("停抽旧状态计划内", classify_status("user", 99999, "12df712c", "5f0274a0", 0)[0], "计划内")
check("候选不明旧状态未知", classify_status("user", 99999, "a", "b", 0, 1)[0], "未知")
check("查询不完整旧状态未知", classify_status("user", 99999, "a", "b", 0, 0, False)[0], "未知")

# 输出保密: 假密钥注入, 白名单证据0泄漏
secrets = ["FAKESECRET-alpha-123", "FAKESECRET beta 456", "FAKESECRET-gamma-789"]
procs = [rec(r'python C:\fudai\runner\runner.py --token "FAKESECRET beta 456"'),
         rec(r"python C:\fudai-xiaomi\runner\watchdog.py --password=FAKESECRET-alpha-123"),
         rec(r"python -c FAKESECRET-gamma-789")]
_, _, ev = analyze_procs(procs, DIRS)
blob = json.dumps(ev, ensure_ascii=False)
for s in secrets: check(f"密钥不泄漏 {s[:14]}", s in blob, False)
check("证据无命令行键", "CommandLine" in blob, False)

# 组合生成: 入口×参数干扰×查询完整性, 停令下已识别runner恒异常, 候选恒不计划内
entries = [r"C:\fudai\runner\runner.py", r"C:\fudai-xiaomi\runner\runner.py", r".\runner.py"]
extras = ["", " watchdog.py", " fudai-reconcile-proc-query", r" C:\fudai\runner\runner.py"]
for entry, extra, complete in itertools.product(entries, extras, [True, False]):
    c = role(f"python {entry}{extra}")
    n = 1 if c["role"] == "runner" else 0
    u = 1 if c["role"] == "candidate_unknown" else 0
    cat = classify_executor("user", n, u, complete)[0]
    want = "异常" if n else "未知"
    check(f"组合 {entry} {extra[:12]} complete={complete}", cat, want)

if "--live-fake" in sys.argv:
    # Windows隔离假进程: 临时目录假runner/launcher, 真实进程表采集, 只杀自己spawn的
    import subprocess, tempfile, time
    from reconcile import collect_procs
    tmp = tempfile.mkdtemp(prefix="reconcile-fake-")
    fake_dirs = [("华为", os.path.join(tmp, "huawei")), ("小米", os.path.join(tmp, "xiaomi"))]
    spawned = []
    try:
        for _, d in fake_dirs:
            os.makedirs(d)
            with open(os.path.join(d, "runner.py"), "w") as f: f.write("import time; time.sleep(30)\n")
        with open(os.path.join(fake_dirs[1][1], "launch_runner.py"), "w") as f:
            f.write("import subprocess,sys,time; subprocess.Popen([sys.executable, sys.argv[1]]); time.sleep(30)\n")
        spawned.append(subprocess.Popen([sys.executable, os.path.join(fake_dirs[0][1], "runner.py"), "watchdog.py"]))
        spawned.append(subprocess.Popen([sys.executable, os.path.join(fake_dirs[1][1], "launch_runner.py"),
                                         os.path.join(fake_dirs[1][1], "runner.py")]))
        time.sleep(2)
        rc, errp, records, mal = collect_procs()
        counts, unknown, ev = analyze_procs(records, fake_dirs)
        check("假进程查询完整", proc_evidence(rc, errp, records, mal)[0], True)
        check("假华为runner=1", counts["华为"], 1)
        check("假小米launcher链runner=1", counts["小米"], 1)
        print(f"live-fake counts={counts} unknown_candidates={unknown} records={len(records)}")
    finally:
        for p in spawned:
            try: p.kill()
            except Exception: pass
        # 杀launcher spawn的假runner子进程(按临时目录入口认, 只杀假的)
        try:
            _, _, records, _ = collect_procs()
            for r in records:
                c = classify_proc(r, fake_dirs)
                if c["role"] in ("runner", "launcher"):
                    subprocess.run(["taskkill", "/PID", str(r["ProcessId"]), "/F"], capture_output=True)
        except Exception: pass

if fails:
    print("FAIL"); [print(" -", f) for f in fails]; sys.exit(1)
print(f"test_reconcile all ok ({checks} checks)")
