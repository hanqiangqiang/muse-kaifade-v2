#!/usr/bin/env python3
"""对账误绿反例离线测试（2026-12-22 Codex审查报告第二节情景）。旧版这些情景判正常，新版必须改判。"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from reconcile import classify_git, classify_executor, classify_status, parse_procs, device_runner_count, unknown_runner_count, exit_code, proc_evidence, parse_ts_age, relevant_procs, sanitize_line, QUERY_MARKER
fails = []; checks = 0
def check(name, got, want):
    global checks; checks += 1
    if got != want: fails.append(f"{name}: got {got} want {want}")
# Git: 查询失败/远端未核不得正常
check("status查询失败128", classify_git(0, "abc", 128, 0, "abc")[0], "未知")
check("远端未核", classify_git(0, "abc", 0, 0, None)[0], "未知")
check("HEAD查询失败", classify_git(128, "", 0, 0, "abc")[0], "未知")
check("完整号不一致", classify_git(0, "abc1234", 0, 0, "abc1234ffff")[0], "异常")
check("有未提交", classify_git(0, "abc", 0, 2, "abc")[0], "异常")
check("真一致", classify_git(0, "abc", 0, 0, "abc")[0], "正常")
# 执行器: 停令下运行异常; 一台停令不掩盖另一台(逐台调用)
check("停令下1个runner", classify_executor("user", 1)[0], "异常")
check("停令下2个runner", classify_executor("user", 2)[0], "异常")
check("停令下无runner", classify_executor("user", 0)[0], "计划内")
check("无停令无runner", classify_executor(None, 0)[0], "未知")
check("无停令有runner", classify_executor(None, 1)[0], "未知")
check("维护停令", classify_executor("maintenance", 0)[0], "异常")
# 状态: 过期/错版
check("运行中错版", classify_status(None, 10, "12df712c", "5f0274a0", 1)[0], "异常")
check("运行中过期", classify_status(None, 99999, "5f0274a0", "5f0274a0", 1)[0], "异常")
check("停抽旧状态", classify_status("user", 99999, "12df712c", "5f0274a0", 0)[0], "计划内")
check("运行中新鲜一致但证据不足", classify_status(None, 10, "5f0274a0", "5f0274a0", 1)[0], "未知")
check("版本读不到", classify_status(None, 10, None, "5f0274a0", 1)[0], "未知")
# 查询进程自身不算
procs = parse_procs([r"24900|powershell.exe|2026|powershell -Command Get-CimInstance Win32_Process runner\.py # " + QUERY_MARKER,
                     r"111|python.exe|2026|python C:\fudai\runner\runner.py",
                     r"222|python.exe|2026|python C:\fudai-xiaomi\runner\watchdog.py"])
check("排除查询自身", len(procs), 2)
check("华为runner计数", device_runner_count(procs, r"C:\fudai\runner"), 1)
check("小米runner计数", device_runner_count(procs, r"C:\fudai-xiaomi\runner"), 0)

# 复审反例: 路径写法/归属不明/未来时间/bad时间/查询失败
fwd = parse_procs([r"333|python.exe|2026|python C:/fudai-xiaomi/runner/runner.py"])
check("正斜杠小米计数", device_runner_count(fwd, r"C:\fudai-xiaomi\runner"), 1)
rel = parse_procs([r"444|python.exe|2026|python .\runner.py"])
check("相对路径归属不明", unknown_runner_count(rel, [r"C:\fudai\runner", r"C:\fudai-xiaomi\runner"]), 1)
check("归属不明停令下判未知", classify_executor("user", 0, 1)[0], "未知")
check("已识别停令下仍异常", classify_executor("user", 1, 1)[0], "异常")
check("状态时间未来15分钟", classify_status(None, -900, "5f0274a0", "5f0274a0", 1)[0], "未知")
check("停抽bad时间", classify_status("user", None, "12df712c", "5f0274a0", 0)[0], "未知")
check("进程查询失败状态未知", classify_status("user", 99999, "12df712c", "5f0274a0", None)[0], "未知")
check("查询失败退出码非0", exit_code({"正常":12,"异常":0,"未知":3,"计划内":3}) != 0, True)
check("全绿退出码0", exit_code({"正常":12,"异常":0,"未知":0,"计划内":6}), 0)
check("有异常退出码2", exit_code({"正常":12,"异常":1,"未知":0,"计划内":5}), 2)
keep = parse_procs([r"555|python.exe|2026|python C:\fudai\runner\runner.py reconcile.py"])
check("过滤不过宽", len(keep), 1)
# 第二次复审反例: watchdog字样/Get-CimInstance参数/部分返回带错/仅查询自身/归属不明时旧状态/时区
wd = parse_procs([r"666|python.exe|2026|python C:\fudai-xiaomi\runner\runner.py watchdog.py"])
check("带watchdog字样仍认执行器", device_runner_count(wd, r"C:\fudai-xiaomi\runner"), 1)
gc = parse_procs([r"667|python.exe|2026|python C:\fudai-xiaomi\runner\runner.py Get-CimInstance Win32_Process"])
check("带查询词参数不删行", len(gc), 1)
check("带查询词仍认执行器", device_runner_count(gc, r"C:\fudai-xiaomi\runner"), 1)
selfq = parse_procs([r"668|powershell.exe|2026|powershell -Command Get-CimInstance Win32_Process runner\.py watchdog\.py # " + QUERY_MARKER])
check("查询自身按标记排除", len(selfq), 0)
otherps = parse_procs([r"671|powershell.exe|2026|powershell -Command Get-CimInstance Win32_Process"])
check("无标记的powershell查询不排除", len(otherps), 1)
launch = parse_procs([r"669|python.exe|2026|python C:\fudai-xiaomi\runner\launch_runner.py"])
check("launch_runner不算执行器", device_runner_count(launch, r"C:\fudai-xiaomi\runner"), 0)
check("返回0带错误证据不完整", proc_evidence(0, "some error", wd)[0], False)
check("仅查询自身证据不完整", proc_evidence(0, "", [])[0], False)
check("命令行不可读证据不完整", proc_evidence(0, "", [r"670|python.exe|2026|"])[0], False)
check("证据完整", proc_evidence(0, "", wd)[0], True)
check("证据不完整执行器未知", classify_executor("user", 0, 0, False)[0], "未知")
check("证据不完整已识别仍异常", classify_executor("user", 1, 0, False)[0], "异常")
check("归属不明旧状态不判计划内", classify_status("user", 99999, "12df712c", "5f0274a0", 0, 1)[0], "未知")
check("证据不完整旧状态不判计划内", classify_status("user", 99999, "12df712c", "5f0274a0", 0, 0, False)[0], "未知")
from datetime import datetime, timezone, timedelta
now = datetime(2026,12,22,14,0,6,tzinfo=timezone(timedelta(hours=8)))
check("带时区未来时间", parse_ts_age("2026-12-22T06:15:06+00:00", now) < -60, True)
check("北京时间旧状态", parse_ts_age("2026-12-21 21:07:24", now) > 600, True)
check("bad时间None", parse_ts_age("bad", now), None)

# 第三次复审反例: 父子重复计数/整行关键词/返回码1丢记录/快60秒/非法时区
parent = r"700|python.exe|2026|python C:\fudai-xiaomi\runner\launch_runner.py C:\fudai-xiaomi\runner\runner.py"
child = r"701|python.exe|2026|python C:\fudai-xiaomi\runner\runner.py"
check("小米父子只算一个", device_runner_count(parse_procs([parent, child]), r"C:\fudai-xiaomi\runner"), 1)
check("启动器单独不算执行器", device_runner_count([parent], r"C:\fudai-xiaomi\runner"), 0)
psread = r"702|powershell.exe|2026|powershell -Command Get-Content C:\fudai-xiaomi\runner\runner.py"
check("powershell读文件不算执行器", device_runner_count([psread], r"C:\fudai-xiaomi\runner"), 0)
twodev = r"703|python.exe|2026|python C:\fudai-xiaomi\runner\runner.py C:\fudai\runner\runner.py"
check("一行两台只算脚本所属台小米", device_runner_count([twodev], r"C:\fudai-xiaomi\runner"), 1)
check("一行两台不算华为", device_runner_count([twodev], r"C:\fudai\runner"), 0)
wdrec = parse_procs([r"704|python.exe|2026|python watchdog.py reconcile.py"])
check("watchdog带reconcile参数不删行", len(wdrec), 1)
check("watchdog是相关进程", len(relevant_procs(wdrec)), 1)
check("无关python不算相关", len(relevant_procs([r"705|python.exe|2026|python other.py"])), 0)
quoted = r'706|python.exe|2026|"C:\Python\python.exe" -u "C:\fudai-xiaomi\runner\runner.py"'
check("带引号和-u仍认执行器", device_runner_count([quoted], r"C:\fudai-xiaomi\runner"), 1)
check("返回码1证据不完整", proc_evidence(1, "err", [child])[0], False)
check("返回码1已识别停令下仍异常", classify_executor("user", device_runner_count(parse_procs([child]), r"C:\fudai-xiaomi\runner"), 0, proc_evidence(1, "err", [child])[0])[0], "异常")
check("快60秒判未知", classify_status("user", -60, "a", "b", 0)[0], "未知")
check("快6秒判未知", classify_status("user", -6, "a", "b", 0)[0], "未知")
check("快5秒容差内", classify_status("user", -5, "a", "a", 0)[0], "计划内")
check("非法时区+99", parse_ts_age("2026-12-22 15:00:00+99:00", now), None)
check("非法时区+08:60", parse_ts_age("2026-12-22 15:00:00+08:60", now), None)
check("证据脱敏口令", "abc123" in sanitize_line("python bridge.py --token abc123"), False)
if fails:
    print("FAIL"); [print(" -", f) for f in fails]; sys.exit(1)
print(f"test_reconcile all ok ({checks} checks)")
