# -*- coding: utf-8 -*-
"""iPhone11 插上自动操作看门狗(合并版 2026-12-18):
USB在线 -> 拉起WDA代理(单实例)+唯一执行器 runner/iphone_runner.py;
拔掉 -> 停执行器+代理(已参加锁pj落盘保留, 重插恢复守房不导航)。
两级锁: pj未开奖时不杀/不重启执行器接管(除拔线); 操作者锁活着不重复拉。
计划任务 FudaiIphoneWatchdog 开机登录自启。"""
import ctypes, datetime, json, os, subprocess, sys, time, urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
VENV_PY = os.path.join(BASE, "venv", "Scripts", "python.exe")
SYS_PY = r"C:\Users\18501\AppData\Local\Programs\Python\Python312\python.exe"
RUNNER = os.path.join(BASE, "runner", "iphone_runner.py")
STATE = os.path.join(BASE, "state")
LOG_F = os.path.join(BASE, "logs", "watchdog.log")
BUNDLE = "com.facebook.WebDriverAgentRunner.xctrunner.N49YVY4R7Z"

def in_organize_window(now=None):
    """2026-12-19用户: 03:00-08:00整理阶段不拉起执行器抽奖, 已参加守房(pj锁)除外。"""
    start, end = 180, 480
    try:
        c = json.load(open(os.path.join(BASE, "config.json"), encoding="utf-8"))
        for key, _d in (("organize_start", 180), ("organize_end", 480)):
            h, m = str(c.get(key, "")).split(":")
            if key == "organize_start": start = int(h) * 60 + int(m)
            else: end = int(h) * 60 + int(m)
    except Exception:
        pass
    if start == end:
        return False
    now = now or datetime.datetime.now(); cur = now.hour * 60 + now.minute
    return start <= cur < end if start < end else (cur >= start or cur < end)

def log(msg):
    os.makedirs(os.path.dirname(LOG_F), exist_ok=True)
    line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line, flush=True)
    with open(LOG_F, "a", encoding="utf-8") as f:
        f.write(line + "\n")

def usb_present():
    try:
        r = subprocess.run([VENV_PY, "-m", "tidevice", "list"],
                           capture_output=True, text=True, timeout=20)
        return "iPhone 11" in r.stdout or "00008030" in r.stdout
    except Exception as e:
        log("tidevice list 失败 %r" % e)
        return False

def wda_ready():
    try:
        with urllib.request.urlopen("http://127.0.0.1:8100/status", timeout=5) as r:
            return bool(json.loads(r.read()).get("value", {}).get("ready"))
    except Exception:
        return False

def pid_alive(pid):
    try:
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
        if h:
            ctypes.windll.kernel32.CloseHandle(h); return True
    except Exception:
        pass
    return False

def operator_alive():
    try:
        lk = json.load(open(os.path.join(STATE, "operator-lock.json"), encoding="utf-8"))
        pid = int(lk.get("pid") or 0)
        if not pid_alive(pid):
            return False
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
            f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"],
            capture_output=True, text=True, timeout=20)
        return "iphone_runner" in (r.stdout or "")
    except Exception:
        return False

def pj_locked():
    """二级锁: 已参加/状态不明未开奖。"""
    try:
        pj = json.load(open(os.path.join(STATE, "possibly_joined.json"), encoding="utf-8"))
        return pj.get("draw_epoch", 0) > time.time()
    except Exception:
        return False

def proxy_running():
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
            "(Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'tidevice wdaproxy' }).Count"],
            capture_output=True, text=True, timeout=20)
        return int((r.stdout or "0").strip().splitlines()[-1]) > 0
    except Exception:
        return False

def main():
    proxy = runner = None
    _organize_logged = False
    log("watchdog 合并版启动 pid=%d" % os.getpid())
    while True:
        try:
            present = usb_present()
            stop = os.path.exists(os.path.join(STATE, "stop"))
            if present and not stop and in_organize_window() and not pj_locked():
                if not _organize_logged:
                    _organize_logged = True
                    log("整理阶段(03:00-08:00)不拉起执行器抽奖, 已运行执行器自行待命, 08:00自动恢复")
            elif present and not stop:
                _organize_logged = False
                if not wda_ready() and (proxy is None or proxy.poll() is not None) \
                        and not pj_locked() and not proxy_running():
                    log("iPhone在线, 拉起WDA代理")
                    lf = open(os.path.join(BASE, "logs", "wdaproxy-watchdog.log"), "ab")
                    proxy = subprocess.Popen(
                        [VENV_PY, "-m", "tidevice", "wdaproxy", "-B", BUNDLE, "--port", "8100"],
                        stdout=lf, stderr=lf)
                    for _ in range(15):
                        time.sleep(3)
                        if wda_ready():
                            break
                    log("WDA ready=%s" % wda_ready())
                if wda_ready() and (runner is None or runner.poll() is not None):
                    if operator_alive():
                        log("操作者锁仍活着, 不重复拉执行器")
                    else:
                        log("拉起唯一执行器 runner/iphone_runner.py")
                        lf = open(os.path.join(BASE, "logs", "runner.log"), "ab")
                        runner = subprocess.Popen([SYS_PY, RUNNER],
                                                  stdout=lf, stderr=lf, cwd=BASE)
            elif not present:
                if runner is not None and runner.poll() is None:
                    log("手机拔掉%s, 停执行器" % ("(已参加未开奖, pj锁保留待重插恢复守房)" if pj_locked() else ""))
                    runner.terminate()
                if proxy is not None and proxy.poll() is None:
                    proxy.terminate()
                runner = proxy = None
            elif stop and runner is not None and runner.poll() is None and not pj_locked():
                log("stop文件存在且未守房, 停执行器")
                runner.terminate(); runner = None
        except Exception as e:
            log("watchdog异常 %r" % e)
        time.sleep(10)

if __name__ == "__main__":
    main()
