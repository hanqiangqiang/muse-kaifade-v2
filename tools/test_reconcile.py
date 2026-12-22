#!/usr/bin/env python3
"""对账测试: 预期由案例标签/独立规则表给出, 不由被测分类器反推。
覆盖第五次复审33条(七类) + 已通过项回归。--live-fake: Windows隔离假进程,
假进程逐实例验, 识别与整机完整性分开报, 清理只杀预登记PID。"""
import io, itertools, json, os, sys
from contextlib import redirect_stdout, redirect_stderr
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from reconcile import (classify_git, classify_executor, classify_status, parse_ts_age, main, parse_git_status,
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
            "ExecutablePath": "C:/Python/" + name, "CommandLine": cmd}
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
                (r"C:\fudai-xiaomi\runner\sub\runner.py", None)]:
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
counts, unknown, summaries, extra, self_n, _other = analyze_procs([parent, child], DIRS)
check("launcher父子只算一个", (counts["小米"], unknown, len(summaries)), (1, 0, 2))
py_parent = rec(r"py -3.12 C:\fudai-xiaomi\runner\runner.py", name="py.exe", pid=710)
py_child = rec(r"python C:\fudai-xiaomi\runner\runner.py", pid=711, ppid=710)
counts, unknown, summaries, extra, _, _other = analyze_procs([py_parent, py_child], DIRS)
check("3 py父子只算一个", (counts["小米"], unknown), (1, 0))
counts, unknown, summaries, extra, _, _other = analyze_procs([py_parent], DIRS)
check("3 py无子进程未知不判零", (counts["小米"], unknown), (0, 1))
counts, unknown, summaries, extra, _, _other = analyze_procs([child, dict(child)], DIRS)
check("4 同PID同创建时间去重", (counts["小米"], len(summaries), summaries[1]["role"]), (1, 2, "duplicate"))
conflict = dict(child); conflict["CommandLine"] = r"python C:\fudai\runner\runner.py"
counts, unknown, summaries, extra, _, _other = analyze_procs([child, conflict], DIRS)
check("4 同key冲突未知不选第一条", ("PROCESS_IDENTITY_CONFLICT" in extra, counts["小米"], unknown), (True, 0, 1))
counts, unknown, summaries, extra, _, _other = analyze_procs(
    [child, rec(r"python C:\fudai-xiaomi\runner\runner.py", pid=702)], DIRS)
check("两个小米runner", counts["小米"], 2)
check("同台重复异常", cats(classify_executor(None, 2)), ["异常"])

# 查询完整性(7-14): 空/[]/只查自己/截断保留/字段值校验
check("7 空文本", parse_proc_output(""), ([], ["PROCESS_QUERY_EMPTY_UNPROVEN"]))
check("8 空数组", parse_proc_output("[]"), ([], ["PROCESS_QUERY_EMPTY_UNPROVEN"]))
self_rec = rec("powershell -Command query", "powershell.exe", 555, 999)
counts, unknown, summaries, extra, self_n, _other = analyze_procs([self_rec], DIRS, 555, 999)
check("9 只查自己不完整", proc_evidence(0, False, [self_rec], [], self_n)[0], False)
line = lambda o: json.dumps(o)
proto = "\n".join(['{"_begin":true}', line(child), '{"_end":true,"count":1}'])
records, reasons = parse_proc_output(proto)
check("协议完整", (len(records), reasons), (1, []))
trunc = "\n".join(['{"_begin":true}', line(child), '{"ProcessId": 702, "Parent'])
records, reasons = parse_proc_output(trunc)
counts, unknown, summaries, extra, _, _other = analyze_procs(records, DIRS)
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
    counts, unknown, summaries, extra, _, _other = analyze_procs([bad], DIRS)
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
counts, unknown, summaries, extra, _, _other = analyze_procs(procs, DIRS)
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


# --- 第六次复审六组 ---
# 1 特殊文件名/venv/py链证据
for entry in [r"C:\fudai\runner\runner.py .", r"C:\fudai\runner\runner.py. .", r"C:\fudai\runner\runner.py  "]:
    check(f"特殊文件名未知 {entry}", role(f'python "{entry}"')["role"], "candidate_unknown")
venv_parent = rec(r"python C:\fudai\runner\runner.py", pid=720)
venv_parent["ExecutablePath"] = r"C:\fudai\venv\Scripts\python.exe"
venv_child = rec(r"python C:\fudai\runner\runner.py", pid=721, ppid=720,
                 creation="2026-12-22T17:00:01.0000000+08:00")
counts, unknown, summaries, extra, _, _other = analyze_procs([venv_parent, venv_child], DIRS)
check("venv链只算一次", (counts["华为"], unknown), (1, 0))
indep_child = rec(r"python C:\fudai\runner\runner.py", pid=722, ppid=720,
                  creation="2026-12-22T17:00:01.0000000+08:00")
counts, unknown, summaries, extra, _, _other = analyze_procs(
    [rec(r"python C:\fudai\runner\runner.py", pid=720), indep_child], DIRS)
check("独立父子runner不盲合并", counts["华为"], 2)
py_x = rec(r"py -3.12 C:\fudai-xiaomi\runner\runner.py", name="py.exe", pid=77)
hw_child = rec(r"python C:\fudai\runner\runner.py", pid=78, ppid=77,
               creation="2026-12-22T17:00:01.0000000+08:00")
counts, unknown, summaries, extra, _, _other = analyze_procs([py_x, hw_child], DIRS)
check("py父子设备不一致不闭环", (counts["华为"], counts["小米"], unknown), (1, 0, 1))
py_late = rec(r"py -3.12 C:\fudai-xiaomi\runner\runner.py", name="py.exe", pid=79,
              creation="2026-12-22T17:00:05.0000000+08:00")
early_child = rec(r"python C:\fudai-xiaomi\runner\runner.py", pid=80, ppid=79)
counts, unknown, summaries, extra, _, _other = analyze_procs([py_late, early_child], DIRS)
check("子早于父不配对", unknown, 1)
# 2 顺序无关: 全排列结果一致
conf_a = rec(r"python C:\tools\other.py", pid=89)
conf_b = rec(r"python C:\fudai-xiaomi\runner\runner.py", pid=89)
conf_c = rec(r"python C:\fudai\runner\runner.py", pid=89)
indep = rec(r"python C:\fudai-xiaomi\runner\runner.py", pid=90)
for group in [(conf_a, conf_b), (conf_b, conf_c), (conf_a, conf_b, indep)]:
    results = set()
    for perm in itertools.permutations(group):
        c2, u2, s2, e2, _, _o = analyze_procs(list(perm), DIRS)
        results.add((tuple(sorted(c2.items())), u2, tuple(e2)))
    check(f"顺序无关 {len(group)}条", len(results), 1)
eq_time = dict(child); eq_time["CreationDate"] = "2026-12-22T17:00:00+08:00"
counts, unknown, summaries, extra, _, _other = analyze_procs([child, eq_time], DIRS)
check("等价创建时间去重", (counts["小米"], unknown), (1, 0))
self_conf = rec("powershell x", "powershell.exe", 555, 999)
counts, unknown, summaries, extra, self_n, _other = analyze_procs(
    [self_conf, rec(r"python C:\fudai\runner\runner.py", pid=555, ppid=999)], DIRS, 555, 999)
check("查询自身冲突不静默排除", ("PROCESS_IDENTITY_CONFLICT" in extra, self_n), (True, 0))
# 3 字段/协议严格
check("code_ver尾换行未知", cats(classify_status("user", 10, "5f0274a0\n", "5f0274a0", 0)), ["未知"])
for name, mutate in [("Name空格", {"Name": " "}), ("Name尾空格", {"Name": "python.exe "}),
                     ("ExePath空格", {"ExecutablePath": " "}), ("PID越界", {"ProcessId": 4294967296}),
                     ("父PID越界", {"ParentProcessId": 4294967296}),
                     ("名称路径矛盾", {"ExecutablePath": r"C:\Windows\powershell.exe"}),
                     ("偏移+14:59", {"CreationDate": "2026-12-22T17:00:00+14:59"})]:
    bad = dict(child); bad.update(mutate)
    check(name + "校验", bool(validate_record(bad)), True)
for name, text in [("count布尔", '{"_begin":true}\n' + line(child) + '\n{"_end":true,"count":true}'),
                   ("count浮点", '{"_begin":true}\n' + line(child) + '\n{"_end":true,"count":1.0}'),
                   ("起止倒序", '{"_end":true,"count":0}\n{"_begin":true}'),
                   ("重复begin", '{"_begin":true}\n{"_begin":true}\n' + line(child) + '\n{"_end":true,"count":1}'),
                   ("end后记录", proto + "\n" + line(child)),
                   ("记录混_begin", '{"_begin":true}\n{"_begin":true,"ProcessId":1}\n{"_end":true,"count":1}')]:
    records, reasons = parse_proc_output(text)
    check(name + "不完整", bool(reasons), True)
check("powershellX不排除", _is_query_self(rec("x", "powershellX", 555, 999), 555, 999), False)
# 4 坏回包不泄漏不中断
for evil in ["FAKESECRET-EVIL-1", ["FAKESECRET-EVIL-2"], None, 42]:
    text = "\n".join(['{"_begin":true}', line(child),
                       json.dumps({"_malformed": evil}), '{"_end":true,"count":2}'])
    records, reasons = parse_proc_output(text)
    counts, unknown, summaries, extra, _, _other = analyze_procs(records, DIRS)
    blob2 = json.dumps(summaries) + json.dumps(extra) + json.dumps(reasons)
    check(f"坏回包固定原因 {type(evil).__name__}", ("FAKESECRET" in blob2, counts["小米"]), (False, 1))
# 5 Git部分返回
check("git脏行+rc1保留异常", parse_git_status(" M x\0", 1, False), (1, False))
check("git空+stderr不完整", parse_git_status("", 0, True), (None, False))
check("git干净完整", parse_git_status("", 0, False), (0, True))
check("git残片不猜", parse_git_status(" M x", 0, False), (None, False))
check("git异常未知并存", cats(classify_git(0, HEAD, 1, 1, HEAD, False)), ["异常", "未知"])
# --- 第七次复审六组 ---
# 1 坏记录不抹已证异常: 不可哈希字段/缺字段旁注入
hw_runner = rec(r"python C:\fudai\runner\runner.py", pid=910)
for name, mutate in [("CommandLine列表", {"CommandLine": ["x"]}),
                     ("ExecutablePath对象", {"ExecutablePath": {"a": 1}}),
                     ("ParentProcessId列表", {"ParentProcessId": [1]})]:
    bad = rec(r"python C:\tools\other.py", pid=911); bad.update(mutate)
    counts, unknown, summaries, extra, _, _o = analyze_procs([hw_runner, bad], DIRS)
    check(f"坏记录不抹报警[{name}]", (counts["华为"], bool(extra), len(summaries)), (1, True, 2))
# 同身份合法+坏: 保留事实+未知, 排列不变
xm = rec(r"python C:\fudai-xiaomi\runner\runner.py", pid=12)
xm_bool = dict(xm); xm_bool["ParentProcessId"] = True
xm_float = dict(xm); xm_float["ParentProcessId"] = 1.0
for group in [(xm, xm_bool), (xm, xm_float), (xm, xm_bool, hw_runner)]:
    results = set()
    for perm in itertools.permutations(group):
        c2, u2, s2, e2, _, _o = analyze_procs(list(perm), DIRS)
        results.add((tuple(sorted(c2.items())), u2, tuple(e2)))
    check(f"合法加坏排列不变{len(group)}条", len(results), 1)
counts, unknown, summaries, extra, _, _o = analyze_procs([xm_bool, xm], DIRS)
check("布尔父PID不抹小米报警", (counts["小米"], "INVALID_PARENT_PID" in extra), (1, True))
# 同PID两创建时间父身份歧义: 排列不变+未知
p_ordinary = rec(r"python C:\tools\other.py", pid=11, creation="2026-12-22T19:00:00+08:00")
p_venv = rec(r"python C:\fudai\runner\runner.py", pid=11, creation="2026-12-22T20:00:00+08:00")
p_venv["ExecutablePath"] = r"C:\fudai\venv\Scripts\python.exe"
kid15 = rec(r"python C:\fudai\runner\runner.py", pid=15, ppid=11, creation="2026-12-22T20:00:00+08:00")
results = set()
for perm in itertools.permutations([p_ordinary, p_venv, kid15]):
    c2, u2, s2, e2, _, _o = analyze_procs(list(perm), DIRS)
    results.add((tuple(sorted(c2.items())), u2, tuple(e2)))
check("父PID歧义排列不变", len(results), 1)
check("父PID歧义未知", any("VENV_CHAIN_UNPROVEN" in e for e in [r[2] for r in results]), True)
# 3 重复自身/count键/重复键不误报没跑
dup_self = "\n".join(['{"_begin":true}', line(self_rec), line(self_rec), '{"_end":true,"count":2}'])
records, reasons = parse_proc_output(dup_self)
counts, unknown, summaries, extra, self_n, other_n = analyze_procs(records, DIRS, 555, 999)
check("重复自身不完整", (self_n, other_n, proc_evidence(0, False, records, reasons + extra, self_n, other_n)[0]),
      (1, 0, False))
count_rec = dict(child); count_rec["count"] = 1
records, reasons = parse_proc_output("\n".join(['{"_begin":true}', line(count_rec), '{"_end":true,"count":1}']))
check("记录混count键不完整", bool(reasons), True)
records, reasons = parse_proc_output('{"_begin":true}\n' + line(child) + '\n{"_end":true,"count":false,"count":1}')
check("重复count键不完整", bool(reasons), True)
# 4 launcher归属/入口全对/venv多孩子与外层单独
check("相对launcher候选不明", role(r"python .\launch_runner.py")["role"], "candidate_unknown")
check("UNC launcher候选不明", role(r"python \\server\share\launch_runner.py")["role"], "candidate_unknown")
check("子目录runner候选不明", role(r"python C:\fudai-xiaomi\runner\sub\runner.py")["role"], "candidate_unknown")
launch_x = rec(r"python C:\fudai-xiaomi\runner\launch_runner.py C:\fudai\runner\runner.py", pid=920)
kid_x = rec(r"python C:\fudai-xiaomi\runner\runner.py", pid=921, ppid=920,
            creation="2026-12-22T17:00:01+08:00")
counts, unknown, summaries, extra, _, _o = analyze_procs([launch_x, kid_x], DIRS)
check("launcher目标不一致不闭环", (counts["小米"], "LAUNCHER_CHILD_UNPROVEN" in extra), (1, True))
py_sub = rec(r"py -3.12 C:\fudai-xiaomi\runner\runner.py", name="py.exe", pid=922)
kid_sub = rec(r"python C:\fudai-xiaomi\runner\sub\runner.py", pid=923, ppid=922,
              creation="2026-12-22T17:00:01+08:00")
counts, unknown, summaries, extra, _, _o = analyze_procs([py_sub, kid_sub], DIRS)
check("py子入口不一致不闭环", "PY_LAUNCHER_CHILD_UNPROVEN" in extra, True)
venv2_parent = rec(r"python C:\fudai\runner\runner.py", pid=930)
venv2_parent["ExecutablePath"] = r"C:\fudai\venv\Scripts\python.exe"
kid_a = rec(r"python C:\fudai\runner\runner.py", pid=931, ppid=930, creation="2026-12-22T17:00:01+08:00")
kid_b = rec(r"python C:\fudai\runner\runner.py extra", pid=932, ppid=930, creation="2026-12-22T17:00:02+08:00")
counts, unknown, summaries, extra, _, _o = analyze_procs([venv2_parent, kid_a, kid_b], DIRS)
check("venv两孩子不吞", (counts["华为"], "VENV_CHAIN_UNPROVEN" in extra), (2, True))
counts, unknown, summaries, extra, _, _o = analyze_procs([venv2_parent], DIRS)
check("venv外层单独未知不计", (counts["华为"], unknown), (0, 1))
substr_parent = rec(r"python C:\fudai\runner\runner.py", pid=940)
substr_parent["ExecutablePath"] = r"C:\myvenv\python.exe"
kid_c = rec(r"python C:\fudai\runner\runner.py", pid=941, ppid=940, creation="2026-12-22T17:00:01+08:00")
counts, unknown, summaries, extra, _, _o = analyze_procs([substr_parent, kid_c], DIRS)
check("venv子串仅候选下界加未知", (counts["华为"], "VENV_CHAIN_UNPROVEN" in extra), (1, True))
# 5 Git重命名/状态码/超时部分输出
check("git重命名缺原路径", parse_git_status("R  new\0", 0, False), (None, False))
check("git重命名完整", parse_git_status("R  new\0old\0", 0, False), (1, True))
check("git无效状态码", parse_git_status("ZZ x\0", 0, False), (None, False))
check("git完整加截断重命名", parse_git_status(" M x\0R  new\0", 0, False), (1, False))
from reconcile import run as _run
rc_t, out_t, err_t = _run([sys.executable, "-u", "-c",
                           "import time;print(' M x',end='',flush=True);time.sleep(5)"], timeout=1)
check("git超时保留部分输出", (rc_t, out_t, err_t), (-1, " M x", True))

# 6 完整入口main: 干净基线+单注入+具体原因+负对照
import hashlib, tempfile
def run_main(proc_builder, git_status=("", 0, False), head_err=False, remote_err=False,
             collect_fn=None, code_ver=None):
    tmp = tempfile.mkdtemp(prefix="recon-main-")
    devices = []
    for dev in ("华为", "小米"):
        rdir = os.path.join(tmp, dev, "runner"); os.makedirs(rdir)
        for fn in ("runner.py", "coord.py", "watchdog.py", "maint.py", "device_lock.py"):
            with open(os.path.join(rdir, fn), "w") as f: f.write("# fake\n")
        stop = os.path.join(tmp, dev, "stop"); status = os.path.join(tmp, dev, "status.json")
        with open(stop, "w") as f: f.write('{"kind":"user"}')
        disk_ver = hashlib.sha256(b"# fake\n").hexdigest()[:8]
        with open(status, "w") as f:
            json.dump({"ts": "2026-12-22T13:59:30+08:00",
                       "code_ver": code_ver if code_ver is not None else disk_ver}, f)
        devices.append((dev, rdir, stop, status))
    def fake_run(cmd, cwd=None):
        if "rev-parse" in cmd: return 0, HEAD + "\n", head_err
        if "status" in cmd: return git_status[1], git_status[0], git_status[2]
        return 0, HEAD + "\trefs/heads/main\n", remote_err
    proc_records = proc_builder(devices) if callable(proc_builder) else proc_builder
    out_path = os.path.join(tmp, "result.json")
    buf, ebuf = io.StringIO(), io.StringIO()
    with redirect_stdout(buf), redirect_stderr(ebuf):
        code = main(["--out", out_path], deps={
            "now": now, "git_dirs": [("正式仓克隆", tmp, "main")], "devices": devices,
            "run": fake_run,
            "collect_procs": collect_fn or (lambda: (0, False, proc_records, [], 424242))})
    result = json.load(open(out_path, encoding="utf-8"))
    md = open(os.path.splitext(out_path)[0] + ".md", encoding="utf-8").read()
    return code, result, md, buf.getvalue(), ebuf.getvalue()
def dev_runner(devices, dev="小米", pid=7001):
    rdir = [d[1] for d in devices if d[0] == dev][0]
    entry = os.path.join(rdir, "runner.py")
    return rec(f'python "{entry}"', pid=pid)
def item_cats(result, item):
    return sorted(i["category"] for i in result["items"] if i["item"] == item)
# 干净基线: 无runner完整查询 -> 退出0, 无异常无未知
code, result, md, so, se = run_main(lambda d: [rec(r"python C:\tools\other.py", pid=7000)])
check("main干净基线退出0", (code, result["summary"]["异常"], result["summary"]["未知"]), (0, 0, 0))
# 单注入小米runner: 异常必须来自小米执行器停令项, 不是Git
code, result, md, so, se = run_main(lambda d: [dev_runner(d)])
check("main停令runner具体异常", (code, item_cats(result, "小米执行器进程")), (2, ["异常"]))
check("main异常非Git触发", item_cats(result, "正式仓克隆"), ["正常"])
# 负对照: 移除runner异常消失(基线已证); 候选不明只未知
code, result, md, so, se = run_main(lambda d: [rec(r"python .\runner.py", pid=7002)])
check("main负对照候选只未知", (code, result["summary"]["异常"]), (3, 0))
# 坏记录旁注入不抹main报警
def with_bad(devices):
    bad = rec(r"python C:\tools\other.py", pid=7003); bad["CommandLine"] = ["FAKESECRET-BAD"]
    return [dev_runner(devices), bad]
code, result, md, so, se = run_main(with_bad)
blob4 = json.dumps(result, ensure_ascii=False) + md + so + se
check("main坏记录不抹报警", (code, item_cats(result, "小米执行器进程")), (2, ["异常", "未知"]))
check("main坏记录假密钥0泄漏", "FAKESECRET" in blob4, False)
# boom_collect真执行
boom_calls = []
def boom_collect():
    boom_calls.append(1); raise RuntimeError("FAKESECRET-BOOM")
code, result, md, so, se = run_main([], collect_fn=boom_collect)
blob5 = json.dumps(result, ensure_ascii=False) + md + so + se
check("main boom_collect真执行不中断", (boom_calls, code, result["summary"]["未知"] >= 1), ([1], 3, True))
check("main boom假密钥0泄漏", "FAKESECRET" in blob5, False)
# Git单命令带错/抛错不丢已证改动
code, result, md, so, se = run_main(lambda d: [rec(r"python C:\tools\other.py", pid=7000)],
                                    git_status=(" M x\0", 0, False), remote_err=True)
check("main远端带错保留改动异常", (code, item_cats(result, "正式仓克隆")), (2, ["异常", "未知"]))
code, result, md, so, se = run_main(lambda d: [rec(r"python C:\tools\other.py", pid=7000)],
                                    git_status=("", 0, False), head_err=True)
check("main HEAD带错未知", (code, item_cats(result, "正式仓克隆")), (3, ["未知"]))
# 版本尾换行单注入未知
code, result, md, so, se = run_main(lambda d: [rec(r"python C:\tools\other.py", pid=7000)],
                                    code_ver="5f0274a0\n")
check("main版本尾换行未知", (code, result["summary"]["异常"]), (3, 0))


if "--live-fake" in sys.argv:
    import subprocess, tempfile, time
    from reconcile import collect_procs, _creation_instant
    tmp = tempfile.mkdtemp(prefix="reconcile-fake-")
    fake_dirs = [("华为", os.path.join(tmp, "huawei")), ("小米", os.path.join(tmp, "xiaomi"))]
    registered = {}  # pid -> {"proc": Popen或None, "creation": 登记时创建时间}
    def spawn(args):
        p = subprocess.Popen(args); registered[p.pid] = {"proc": p, "creation": None}; return p
    def register_child(pid):
        registered[pid] = {"proc": None, "creation": None}
    def snapshot_creations():
        _, _, records, _, _ = collect_procs()
        by_pid = {r.get("ProcessId"): r for r in records if isinstance(r, dict)}
        for pid, info in registered.items():
            if info["creation"] is None and pid in by_pid:
                info["creation"] = by_pid[pid].get("CreationDate")
        return by_pid
    def collect():
        time.sleep(2)
        rc, errp, records, reasons, qpid = collect_procs()
        counts, unknown, summaries, extra, self_n, other_n = analyze_procs(records, fake_dirs, qpid, os.getpid())
        complete, detail = proc_evidence(rc, errp, records, reasons + extra, self_n, other_n)
        print(f"live-fake identification counts={counts} unknown={unknown} "
              f"whole_machine_complete={complete} ({detail})")
        return records, counts, unknown, summaries
    def check_instance(summaries, pid, want_role, want_device, label):
        mine = [x for x in summaries if x["pid"] == pid]
        check(f"假进程逐实例[{label}]", [(x["role"], x["device"]) for x in mine], [(want_role, want_device)])
    def cleanup():
        # 只处理登记表: 有句柄用句柄; 无句柄清理前复核PID+创建时间,
        # 身份变化/不可核不杀且测试失败; 不按父PID扩大范围
        try:
            _, _, records, _, _ = collect_procs()
            by_pid = {r.get("ProcessId"): r for r in records if isinstance(r, dict)}
        except Exception:
            by_pid = {}
        for pid, info in list(registered.items()):
            proc = info["proc"]
            if proc is not None:
                if proc.poll() is None: proc.terminate()
                try: proc.wait(timeout=5)
                except Exception: proc.kill()
            elif pid in by_pid:
                now_creation = by_pid[pid].get("CreationDate")
                if info["creation"] is None or _creation_instant(now_creation) != _creation_instant(info["creation"]):
                    fails.append(f"假进程清理身份不一致不杀 pid={pid}")
                else:
                    subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
        registered.clear(); time.sleep(1)
    try:
        for _, d in fake_dirs:
            os.makedirs(d)
            with open(os.path.join(d, "runner.py"), "w") as f:
                f.write("import os,sys,time;"
                        "open(sys.argv[1],'w').write(str(os.getpid())) if len(sys.argv)>1 else None;"
                        "time.sleep(30)\n")
        with open(os.path.join(fake_dirs[1][1], "launch_runner.py"), "w") as f:
            f.write("import subprocess,sys,time,os;"
                    "p=subprocess.Popen([sys.executable, sys.argv[1]]);"
                    "open(sys.argv[2],'w').write(str(p.pid)); time.sleep(30)\n")
        # 阶段1: 华为runner.py. + 小米launcher链(子PID经文件登记)
        p_dot = spawn([sys.executable, os.path.join(fake_dirs[0][1], "runner.py") + ".", os.path.join(tmp, "dot.pid")])
        pid_file = os.path.join(tmp, "child.pid")
        p_launch = spawn([sys.executable, os.path.join(fake_dirs[1][1], "launch_runner.py"),
                          os.path.join(fake_dirs[1][1], "runner.py"), pid_file])
        time.sleep(2)
        child_pid = int(open(pid_file).read().strip()); register_child(child_pid)
        snapshot_creations()
        records, counts, unknown, summaries = collect()
        check_instance(summaries, p_dot.pid, "runner", "华为", "末尾点")
        check_instance(summaries, p_launch.pid, "launcher", "小米", "launcher")
        check_instance(summaries, child_pid, "runner", "小米", "launcher子")
        check("假进程计数[dot+launcher]", counts, {"华为": 1, "小米": 1})
        cleanup()
        # 阶段2: py链(子PID自报文件登记) + 混合后缀候选不明
        py_pid_file = os.path.join(tmp, "py-child.pid")
        p_py = spawn(["py", "-3.12", os.path.join(fake_dirs[1][1], "runner.py"), py_pid_file])
        p_mix = spawn([sys.executable, os.path.join(fake_dirs[0][1], "runner.py") + " ."])
        time.sleep(2)
        py_child_pid = int(open(py_pid_file).read().strip()); register_child(py_child_pid)
        snapshot_creations()
        records, counts, unknown, summaries = collect()
        check_instance(summaries, p_py.pid, "py_launcher", "小米", "py父")
        check_instance(summaries, py_child_pid, "runner", "小米", "py子")
        check_instance(summaries, p_mix.pid, "candidate_unknown", None, "混合后缀")
        check("假进程计数[py+混合后缀]", counts, {"华为": 0, "小米": 1})
        check("混合后缀未知不判零", unknown >= 1, True)
        cleanup()
        # 阶段3: venv链(创建失败则如实打印跳过, 不冒充通过)
        venv_dir = os.path.join(tmp, "venv")
        r = subprocess.run([sys.executable, "-m", "venv", "--without-pip", venv_dir],
                           capture_output=True, timeout=120)
        venv_py = os.path.join(venv_dir, "Scripts", "python.exe")
        if r.returncode == 0 and os.path.exists(venv_py):
            venv_pid_file = os.path.join(tmp, "venv-child.pid")
            p_venv = spawn([venv_py, os.path.join(fake_dirs[0][1], "runner.py"), venv_pid_file])
            time.sleep(2)
            venv_child_pid = int(open(venv_pid_file).read().strip()); register_child(venv_child_pid)
            snapshot_creations()
            records, counts, unknown, summaries = collect()
            check_instance(summaries, p_venv.pid, "venv_launcher", "华为", "venv外层")
            check_instance(summaries, venv_child_pid, "runner", "华为", "venv子")
            check("venv链只算一次", counts["华为"], 1)
            cleanup()
        else:
            print("live-fake venv creation failed, skipped (not counted as pass)")
    finally:
        cleanup()


if fails:
    print("FAIL"); [print(" -", f) for f in fails]; sys.exit(1)
print(f"test_reconcile all ok ({checks} checks)")
