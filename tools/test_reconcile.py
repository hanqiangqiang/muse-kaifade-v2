#!/usr/bin/env python3
"""对账测试: 预期由案例标签/独立规则表给出, 不由被测分类器反推。
覆盖第五次复审33条(七类) + 已通过项回归。--live-fake: Windows隔离假进程,
假进程识别与整机查询完整性分开报, 只清理自己预登记的PID及其子进程。"""
import io, itertools, json, os, sys
from contextlib import redirect_stdout, redirect_stderr
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from reconcile import (classify_git, classify_executor, classify_status, parse_ts_age,
                      parse_entry, classify_proc, analyze_procs, proc_evidence, parse_proc_output,
                      validate_record, safe_ts, safe_code_ver, safe_kind, render_md,
                      _is_query_self, exit_code, overall)
fails = []; checks = 0
def check(name, got, want):
    global checks; checks += 1
    if got != want: fails.append(f"{name}: got {got!r} want {want!r}")
DIRS = [("华为", r"C:\fudai\runner"), ("小米", r"C:\fudai-xiaomi\runner")]
def rec(cmd, name="python.exe", pid=100, ppid=1, creation="2026-12-22T17:00:00.0000000+08:00"):
    return {"ProcessId": pid, "ParentProcessId": ppid, "Name": name, "CreationDate": creation,
            "ExecutablePath": r"C:\Python\python.exe", "CommandLine": cmd}
def role(cmd, name="python.exe"): return classify_proc(rec(cmd, name), DIRS)
def cats(findings): return sorted(c for c, _ in findings)
HEAD = "a" * 40; OTHER = "b" * 40

# Git独立发现项: 异常不被未知遮蔽(19,20)
check("19脏+远端失败", cats(classify_git(0, HEAD, 0, 3, None)), ["异常", "未知"])
check("20号不同+status失败", cats(classify_git(0, HEAD, 128, None, OTHER)), ["异常", "未知"])
check("status失败", cats(classify_git(0, HEAD, 128, None, HEAD)), ["未知"])
check("远端未核", cats(classify_git(0, HEAD, 0, 0, None)), ["未知"])
check("真一致", cats(classify_git(0, HEAD, 0, 0, HEAD)), ["正常"])
check("脏", cats(classify_git(0, HEAD, 0, 1, HEAD)), ["异常"])
check("head坏", cats(classify_git(1, "", 0, 0, HEAD)), ["未知"])

# 入口位置决定身份(回归): 参数干扰不改变入口
for extra in ["", " watchdog.py", " fudai-reconcile-proc-query", r" C:\fudai\runner\runner.py",
              ' --token "demo alpha"', " Get-CimInstance Win32_Process", " reconcile.py"]:
    c = role(r"python C:\fudai-xiaomi\runner\runner.py" + extra)
    check(f"入口身份 {extra[:16]}", (c["role"], c["device"]), ("runner", "小米"))
check("launcher参数不算", role(r"python C:\fudai-xiaomi\runner\launch_runner.py C:\fudai-xiaomi\runner\runner.py")["role"], "launcher")
check("powershell读文件", role(r"powershell -Command Get-Content C:\fudai-xiaomi\runner\runner.py", "powershell.exe")["role"], "other")
check("watchdog入口", role(r"python C:\fudai\runner\watchdog.py reconcile.py")["role"], "watchdog")
# 路径: 末尾点按Windows文件身份(1), 尾空格未知(2)
check("1 runner.py.末尾点", (role(r"python C:\fudai-xiaomi\runner\runner.py.")["role"],
      role(r"python C:\fudai-xiaomi\runner\runner.py.")["device"]), ("runner", "小米"))
check("2 runner.py尾空格", role('python "C:\\fudai-xiaomi\\runner\\runner.py "')["role"], "candidate_unknown")
for p, want in [(r"C:/fudai-xiaomi/runner/runner.py", "小米"), (r"C:\FUDAI-XIAOMI\RUNNER\RUNNER.PY", "小米"),
                (r"C:\fudai\runner\..\runner\runner.py", "华为"),
                (r"C:\fudai\runner\..\..\fudai-xiaomi\runner\runner.py", "小米"),
                (r"C:\fudai-xiaomi\runner\sub\runner.py", "小米")]:
    check(f"路径 {p}", role(f"python {p}")["device"], want)
for p in [r".\runner.py", "runner.py", r"..\fudai-xiaomi\runner\runner.py",
          r"\\server\share\runner.py", r"C:\FUDAI~1\runner\runner.py"]:
    check(f"归属不明 {p}", role(f"python {p}")["role"], "candidate_unknown")
# 选项完整匹配(5,6): 本机Python3.12.10实测=never不支持, 空格形式支持
for cmd, want in [(r"python -u C:\fudai\runner\runner.py", "runner"),
                  (r"python -uB C:\fudai\runner\runner.py", "runner"),
                  (r"python -X utf8 C:\fudai\runner\runner.py", "runner"),
                  (r"python --check-hash-based-pycs default C:\fudai-xiaomi\runner\runner.py", "runner"),
                  (r"python --check-hash-based-pycs never C:\fudai\runner\runner.py", "runner"),
                  (r"python --check-hash-based-pycs=never C:\fudai\runner\runner.py", "candidate_unknown"),
                  (r"python --check-hash-based-pycs-extra default C:\fudai\runner\runner.py", "candidate_unknown"),
                  (r"python --check-hash-based-pycs bogus C:\fudai\runner\runner.py", "candidate_unknown"),
                  (r"py -3.12 -u C:\fudai\runner\runner.py", "py_launcher"),
                  (r"python -- C:\fudai\runner\runner.py", "runner"),
                  (r'python -c"print(1)" C:\fudai-xiaomi\runner\runner.py', "candidate_unknown"),
                  (r"python -m runner", "candidate_unknown"),
                  (r"python --unknown-opt C:\fudai\runner\runner.py", "candidate_unknown"),
                  (r"python -Z C:\fudai\runner\runner.py", "candidate_unknown"),
                  (r"python -u", "candidate_unknown")]:
    check(f"选项 {cmd[:44]}", role(cmd)["role"], want)
check("引号空格路径", role(r'"C:\Program Files\Python\python.exe" -u "C:\fudai-xiaomi\runner\runner.py"')["device"], "小米")
check("other脚本", role(r"python C:\tools\other.py")["role"], "other")

# 查询自身只按启动记录(回归)
check("自身排除", _is_query_self(rec("powershell x", "powershell.exe", 555, 999), 555, 999), True)
check("标记伪造不排除", _is_query_self(rec(r"python C:\fudai-xiaomi\runner\runner.py fudai-reconcile-proc-query", "python.exe", 556, 1), 555, 999), False)

# 计数: launcher父子(回归)/py父子只算1(3)/同key去重(4)/冲突未知
parent = rec(r"python C:\fudai-xiaomi\runner\launch_runner.py C:\fudai-xiaomi\runner\runner.py", pid=700)
child = rec(r"python C:\fudai-xiaomi\runner\runner.py", pid=701, ppid=700)
counts, unknown, summaries, extra, self_n = analyze_procs([parent, child], DIRS)
check("launcher父子只算一个", (counts["小米"], unknown, len(summaries)), (1, 0, 2))
py_parent = rec(r"py -3.12 C:\fudai-xiaomi\runner\runner.py", name="py.exe", pid=710)
py_child = rec(r"python C:\fudai-xiaomi\runner\runner.py", pid=711, ppid=710)
counts, unknown, summaries, extra, _ = analyze_procs([py_parent, py_child], DIRS)
check("3 py父子只算一个", (counts["小米"], unknown), (1, 0))
counts, unknown, summaries, extra, _ = analyze_procs([py_parent], DIRS)
check("3 py无子进程未知不判零", (counts["小米"], unknown), (0, 1))
counts, unknown, summaries, extra, _ = analyze_procs([child, dict(child)], DIRS)
check("4 同PID同创建时间去重", (counts["小米"], len(summaries), summaries[1]["role"]), (1, 2, "duplicate"))
conflict = dict(child); conflict["CommandLine"] = r"python C:\fudai\runner\runner.py"
counts, unknown, summaries, extra, _ = analyze_procs([child, conflict], DIRS)
check("4 同key冲突未知", ("PROCESS_IDENTITY_CONFLICT" in extra, counts["小米"]), (True, 1))
counts, unknown, summaries, extra, _ = analyze_procs(
    [child, rec(r"python C:\fudai-xiaomi\runner\runner.py", pid=702)], DIRS)
check("两个小米runner", counts["小米"], 2)
check("同台重复异常", cats(classify_executor(None, 2)), ["异常"])

# 查询完整性(7-14): 空/[]/只查自己/截断保留/字段值校验
check("7 空文本", parse_proc_output(""), ([], ["PROCESS_QUERY_EMPTY_UNPROVEN"]))
check("8 空数组", parse_proc_output("[]"), ([], ["PROCESS_QUERY_EMPTY_UNPROVEN"]))
self_rec = rec("powershell -Command query", "powershell.exe", 555, 999)
counts, unknown, summaries, extra, self_n = analyze_procs([self_rec], DIRS, 555, 999)
check("9 只查自己不完整", proc_evidence(0, False, [self_rec], [], self_n)[0], False)
line = lambda o: json.dumps(o)
proto = "\n".join(['{"_begin":true}', line(child), '{"_end":true,"count":1}'])
records, reasons = parse_proc_output(proto)
check("协议完整", (len(records), reasons), (1, []))
trunc = "\n".join(['{"_begin":true}', line(child), '{"ProcessId": 702, "Parent'])
records, reasons = parse_proc_output(trunc)
counts, unknown, summaries, extra, _ = analyze_procs(records, DIRS)
check("10 截断保留完整记录", (counts["小米"], len(summaries), bool(reasons)), (1, 2, True))
check("10 截断不完整", proc_evidence(0, False, records, reasons + extra)[0], False)
check("10 停令异常保留+未知", cats(classify_executor("user", counts["小米"], unknown, False)), ["异常", "未知"])
arr_trunc = "[" + json.dumps(child) + ',{"ProcessId":702,'
records, reasons = parse_proc_output(arr_trunc)
check("10 数组截断保留前缀", (len(records), records[0]["ProcessId"], reasons), (1, 701, ["PROCESS_QUERY_TRUNCATED"]))
for name, mutate in [("11 CreationDate null", {"CreationDate": None}),
                     ("12 ExecutablePath null", {"ExecutablePath": None}),
                     ("12 ExecutablePath空", {"ExecutablePath": ""}),
                     ("13 PID布尔", {"ProcessId": True}),
                     ("13 父PID负数", {"ParentProcessId": -1}),
                     ("14 CommandLine数字", {"CommandLine": 123}),
                     ("14 CommandLine空", {"CommandLine": ""}),
                     ("Name空", {"Name": ""})]:
    bad = dict(child); bad.update(mutate)
    check(name + "校验", bool(validate_record(bad)), True)
    counts, unknown, summaries, extra, _ = analyze_procs([bad], DIRS)
    check(name + "不完整不计数", (counts["小米"], proc_evidence(0, False, [bad], extra)[0]), (0, False))
check("缺end不完整", bool(parse_proc_output('{"_begin":true}\n' + line(child))[1]), True)
check("计数不符不完整", bool(parse_proc_output(proto.replace('"count":1', '"count":2'))[1]), True)
for rc, err in [(1, True), (0, True), (-1, True)]:
    complete, _ = proc_evidence(rc, err, [child], [])
    check(f"查询带错不完整 rc={rc}", complete, False)
    check("已证异常保留", cats(classify_executor("user", 1, 0, complete)), ["异常", "未知"])
check("停令完整无runner计划内", cats(classify_executor("user", 0, 0, True)), ["计划内"])
check("无停令不判正常", cats(classify_executor(None, 0, 0, True)), ["未知"])
check("汇总异常优先", overall({"正常": 12, "异常": 1, "未知": 2, "计划内": 3}), "异常")
check("退出码", (exit_code({"异常": 1}), exit_code({"未知": 1}), exit_code({"正常": 1})), (2, 3, 0))

# 状态时间(15-18): code_ver格式/ts不strip/过期未知/精度
from datetime import datetime, timezone, timedelta
now = datetime(2026, 12, 22, 14, 0, 6, tzinfo=timezone(timedelta(hours=8)))
check("合法小数秒", parse_ts_age("2026-12-22T14:00:05.5+08:00", now), 0.5)
for ts in ["bad", "2026-12-22T14:00:06+08:00 ", " 2026-12-22T14:00:06+08:00",
           "2026-12-22T15:00:00+99:00", "2026-12-22T15:00:00+0860",
           "2026-12-22T15:00:00+08:60:00", "2026-12-22T15:00:00+08:00:60", None, "", 123]:
    check(f"16 非法时间 {ts!r}", parse_ts_age(ts, now), None)
check("15 code_ver空未知", cats(classify_status("user", 10, "", "5f0274a0", 0)), ["未知"])
check("15 code_ver坏格式未知", cats(classify_status("user", 10, "XYZ", "5f0274a0", 0)), ["未知"])
check("17 过期未知+停抽计划内分开", cats(classify_status("user", 99999, "12df712c", "5f0274a0", 0)), ["未知", "计划内"])
check("17 非停抽过期未知不异常", "异常" in cats(classify_status(None, 99999, "5f0274a0", "5f0274a0", 1)), False)
f = classify_status("user", -5.000001, "5f0274a0", "5f0274a0", 0)
check("18 快5.000001未知", cats(f), ["未知"])
check("18 提示精度", "5.000001" in f[0][1], True)
check("未来5秒容差内", cats(classify_status("user", -5, "5f0274a0", "5f0274a0", 0)), ["计划内"])
f = classify_status(None, 600.5, "5f0274a0", "5f0274a0", 1)
check("18 过期提示精度", any("600.5" in d for _, d in f), True)

# 脱敏(21-25,29): 假密钥注入五字段, 扫JSON/MD/stdout/stderr全部输出
secrets = [f"FAKESECRET-{i}-xyz" for i in range(6)]
procs = [rec(r'python C:\fudai\runner\runner.py --token "FAKESECRET-0-xyz"'),
         rec("python C:\\fudai-xiaomi\\runner\\FAKESECRET-1-xyz.py", pid=801),
         rec(r"python C:\fudai\runner\watchdog.py", pid=802, creation="FAKESECRET-2-xyz")]
counts, unknown, summaries, extra, _ = analyze_procs(procs, DIRS)
items = []
for cat, detail in classify_status("user", None, secrets[3], "5f0274a0", 0):
    items.append({"category": cat, "item": "状态", "detail": f"ts={safe_ts(secrets[4])} " + detail})
items.append({"category": "未知", "item": "停令", "detail": f"kind={safe_kind(secrets[5])}"})
result = {"generated_at": "2026-12-22T20:00:00+08:00",
          "summary": {"正常": 0, "异常": 0, "未知": len(items), "计划内": 0},
          "overall": "未知", "items": items,
          "process_evidence": {"records_total": len(procs), "summaries_total": len(summaries),
                               "process_summaries": summaries}}
out_io, err_io = io.StringIO(), io.StringIO()
with redirect_stdout(out_io), redirect_stderr(err_io):
    print(json.dumps(result["summary"], ensure_ascii=False))
blob = json.dumps(result, ensure_ascii=False) + render_md(result) + out_io.getvalue() + err_io.getvalue()
for i, s in enumerate(secrets):
    check(f"29 假密钥{i}全输出0泄漏", s in blob, False)
check("31 摘要总数对记录总数", (len(summaries), result["process_evidence"]["records_total"]), (3, 3))
check("证据无命令行", "CommandLine" in blob, False)

# 组合: 预期来自标签表(独立), 入口×干扰×完整性
cases = [(r"C:\fudai\runner\runner.py", "runner", "华为"),
         (r"C:\fudai-xiaomi\runner\runner.py", "runner", "小米"),
         (r".\runner.py", "candidate_unknown", None),
         (r"C:\fudai-xiaomi\runner\launch_runner.py", "launcher", "小米"),
         (r"C:\tools\other.py", "other", None)]
extras = ["", " watchdog.py", " fudai-reconcile-proc-query", r" C:\fudai\runner\runner.py"]
for (entry, want_role, want_dev), extra, complete in itertools.product(cases, extras, [True, False]):
    c = role(f"python {entry}{extra}")
    check(f"组合角色 {entry} {extra[:12]}", (c["role"], c["device"]), (want_role, want_dev))
    n = 1 if want_role == "runner" else 0
    u = 1 if want_role == "candidate_unknown" else 0
    want_cat = "异常" if n else ("未知" if (u or not complete) else "计划内")
    check(f"组合汇总 {entry} complete={complete}", want_cat in cats(classify_executor("user", n, u, complete)), True)

if "--live-fake" in sys.argv:
    import subprocess, tempfile, time
    from reconcile import collect_procs
    tmp = tempfile.mkdtemp(prefix="reconcile-fake-")
    fake_dirs = [("华为", os.path.join(tmp, "huawei")), ("小米", os.path.join(tmp, "xiaomi"))]
    registered = []  # 预登记自己spawn的PID
    def spawn(args):
        p = subprocess.Popen(args); registered.append(p.pid); return p
    def collect_and_check(phase, want_counts, want_unknown_min=0):
        time.sleep(2)
        rc, errp, records, reasons, qpid = collect_procs()
        counts, unknown, summaries, extra, self_n = analyze_procs(records, fake_dirs, qpid, os.getpid())
        complete, detail = proc_evidence(rc, errp, records, reasons + extra, self_n)
        # 假进程识别与整机完整性分开报; 只验识别, 完整性如实打印不冒充通过
        print(f"live-fake[{phase}] identification counts={counts} unknown={unknown} "
              f"whole_machine_complete={complete} ({detail})")
        check(f"假进程识别[{phase}]", counts, want_counts)
        check(f"假进程未知下限[{phase}]", unknown >= want_unknown_min, True)
        return records
    def cleanup(records):
        # 只杀预登记PID及其直接子进程(父PID命中预登记)
        targets = list(registered)
        for r in records:
            if isinstance(r, dict) and r.get("ParentProcessId") in registered:
                targets.append(r.get("ProcessId"))
        for pid in targets:
            if isinstance(pid, int):
                subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
        registered.clear(); time.sleep(1)
    try:
        for _, d in fake_dirs:
            os.makedirs(d)
            with open(os.path.join(d, "runner.py"), "w") as f: f.write("import time; time.sleep(30)\n")
        with open(os.path.join(fake_dirs[1][1], "launch_runner.py"), "w") as f:
            f.write("import subprocess,sys,time; subprocess.Popen([sys.executable, sys.argv[1]]); time.sleep(30)\n")
        # 阶段1: 华为runner.py.末尾点(1) + 小米launcher链
        spawn([sys.executable, os.path.join(fake_dirs[0][1], "runner.py") + ".", "watchdog.py"])
        spawn([sys.executable, os.path.join(fake_dirs[1][1], "launch_runner.py"),
               os.path.join(fake_dirs[1][1], "runner.py")])
        cleanup(collect_and_check("dot+launcher", {"华为": 1, "小米": 1}))
        # 阶段2: py父子链(3) + 尾空格候选不明(2)
        spawn(["py", "-3.12", os.path.join(fake_dirs[1][1], "runner.py")])
        spawn([sys.executable, os.path.join(fake_dirs[0][1], "runner.py") + " "])
        cleanup(collect_and_check("py+trailing-space", {"华为": 0, "小米": 1}, want_unknown_min=1))
    finally:
        try:
            _, _, records, _, _ = collect_procs(); cleanup(records)
        except Exception: pass

if fails:
    print("FAIL"); [print(" -", f) for f in fails]; sys.exit(1)
print(f"test_reconcile all ok ({checks} checks)")
