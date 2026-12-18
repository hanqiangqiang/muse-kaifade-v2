# -*- coding: utf-8 -*-
"""iPhone11 插上自动操作看门狗: USB 在线 -> 拉起 WDA 代理 + 执行器;
拔掉 -> 停执行器(已参加锁状态落盘保留, 重插后恢复守房, 不导航退房)."""
import json, os, subprocess, sys, time, urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
VENV_PY = os.path.join(BASE, "venv", "Scripts", "python.exe")
OCR_PY = r"C:\llm\ocr-test\venv\Scripts\python.exe"
STATE_F = os.path.join(BASE, "state", "runner-state.json")
LOG_F = os.path.join(BASE, "logs", "watchdog.log")
BUNDLE = "com.facebook.WebDriverAgentRunner.xctrunner.N49YVY4R7Z"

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

def locked():
    try:
        st = json.load(open(STATE_F, encoding="utf-8"))
        return st.get("state") in ("joined", "maybe_joined", "guard") and \
            time.time() < float(st.get("draw_at") or 0) + 10
    except Exception:
        return False

def main():
    proxy = runner = None
    log("watchdog 启动")
    while True:
        present = usb_present()
        if present:
            if not wda_ready() and (proxy is None or proxy.poll() is not None):
                log("iPhone 在线, 拉起 WDA 代理")
                lf = open(os.path.join(BASE, "logs", "wdaproxy.log"), "ab")
                proxy = subprocess.Popen(
                    [VENV_PY, "-m", "tidevice", "wdaproxy", "-B", BUNDLE, "--port", "8100"],
                    stdout=lf, stderr=lf)
                for _ in range(12):
                    time.sleep(3)
                    if wda_ready():
                        break
                log("WDA ready=%s" % wda_ready())
            if wda_ready() and (runner is None or runner.poll() is not None):
                log("拉起执行器 runner.py")
                lf = open(os.path.join(BASE, "logs", "runner.log"), "ab")
                runner = subprocess.Popen([OCR_PY, os.path.join(BASE, "runner.py"), "run"],
                                          stdout=lf, stderr=lf, cwd=BASE)
        else:
            if runner is not None and runner.poll() is None:
                if locked():
                    log("手机拔掉但已参加未开奖: 停执行器, 锁状态保留待重插恢复守房")
                else:
                    log("手机拔掉, 停执行器")
                runner.terminate()
            if proxy is not None and proxy.poll() is None:
                proxy.terminate()
            runner = proxy = None
        time.sleep(10)

if __name__ == "__main__":
    main()
