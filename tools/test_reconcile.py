#!/usr/bin/env python3
"""对账误绿反例离线测试（2026-12-22 Codex审查报告第二节情景）。旧版这些情景判正常，新版必须改判。"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from reconcile import classify_git, classify_executor, classify_status, parse_procs, device_runner_count, unknown_runner_count, exit_code
fails = []
def check(name, got, want):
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
procs = parse_procs(["24900|2026|powershell Get-CimInstance Win32_Process runner.py",
                     "111|2026|python C:\\fudai\\runner\\runner.py",
                     "222|2026|python C:\\fudai-xiaomi\\runner\\watchdog.py"])
check("排除查询自身", len(procs), 2)
check("华为runner计数", device_runner_count(procs, r"C:\fudai\runner"), 1)
check("小米runner计数", device_runner_count(procs, r"C:\fudai-xiaomi\runner"), 0)

# 复审反例: 路径写法/归属不明/未来时间/bad时间/查询失败
fwd = parse_procs([r"333|2026|python C:/fudai-xiaomi/runner/runner.py"])
check("正斜杠小米计数", device_runner_count(fwd, r"C:\fudai-xiaomi\runner"), 1)
rel = parse_procs([r"444|2026|python .\runner.py"])
check("相对路径归属不明", unknown_runner_count(rel, [r"C:\fudai\runner", r"C:\fudai-xiaomi\runner"]), 1)
check("归属不明停令下判未知", classify_executor("user", 0, 1)[0], "未知")
check("已识别停令下仍异常", classify_executor("user", 1, 1)[0], "异常")
check("状态时间未来15分钟", classify_status(None, -900, "5f0274a0", "5f0274a0", 1)[0], "未知")
check("停抽bad时间", classify_status("user", None, "12df712c", "5f0274a0", 0)[0], "未知")
check("进程查询失败状态未知", classify_status("user", 99999, "12df712c", "5f0274a0", None)[0], "未知")
check("查询失败退出码非0", exit_code({"正常":12,"异常":0,"未知":3,"计划内":3}) != 0, True)
check("全绿退出码0", exit_code({"正常":12,"异常":0,"未知":0,"计划内":6}), 0)
check("有异常退出码2", exit_code({"正常":12,"异常":1,"未知":0,"计划内":5}), 2)
keep = parse_procs([r"555|2026|python C:\fudai\runner\runner.py reconcile.py"])
check("过滤不过宽", len(keep), 1)
if fails:
    print("FAIL"); [print(" -", f) for f in fails]; sys.exit(1)
print("test_reconcile all ok (31 checks)")
