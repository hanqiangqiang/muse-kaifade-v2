# -*- coding: utf-8 -*-
"""Browse recommend feed like a real user. No like/comment/follow. Logged."""
if __name__ == "__main__":
    from config_check import preflight
    preflight(__file__)

import json, time, random, datetime, os, re, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = "http://127.0.0.1:8765"
def _token():
    t = os.environ.get("BRIDGE_TOKEN")
    if t: return t
    p = os.path.join(ROOT, "runner", "token.txt")
    if os.path.exists(p): return open(p, encoding="utf-8").read().strip()
    s = open(r"C:\fudai-bridge\start-bridge.ps1", encoding="utf-8", errors="ignore").read()
    m = re.search(r"BRIDGE_TOKEN\s*=\s*'([^']+)'", s) or re.search(r'BRIDGE_TOKEN\s*=\s*"([^"]+)"', s)
    return m.group(1) if m else ""
TOKEN = ""
LOG = os.path.join(ROOT, "logs", f"browse-{datetime.datetime.now():%Y%m%d}.jsonl")
STOP = os.path.join(ROOT, "state", "browse-stop")
import sys as _sys; _sys.path.insert(0, os.path.join(ROOT, "runner"))
try:
    from device_lock import DeviceLock, guard_block, LockLost
except Exception:
    DeviceLock = None
LOCK = DeviceLock("browse") if DeviceLock else None
def _sleep_hb(sec):
    end = time.time() + sec
    while time.time() < end:
        if LOCK.heartbeat() is False: raise LockLost("browse")
        time.sleep(min(4, max(0, end - time.time())))
END = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))) + datetime.timedelta(hours=12)

def iso():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(timespec="seconds")

def log(action, result="", dwell_s=None):
    row = {"ts": iso(), "action": action, "result": result, "dwell_s": dwell_s}
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")

def req(path, data=None, timeout=40):
    if data is not None:
        return LOCK.perform(_request, path, data, timeout)
    return _request(path, data, timeout)


def _request(path, data, timeout):
    r = urllib.request.Request(BASE + path,
        data=json.dumps(data).encode() if data else None,
        headers={"X-Token": TOKEN, "Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=timeout) as f:
        b = f.read()
        return json.loads(b) if b[:1] == b"{" else b

def tap(x, y): return req("/tap", {"x": int(x), "y": int(y)})
def key(c): return req("/key", {"code": c})
def swipe(x1, y1, x2, y2, ms): return req("/swipe", {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "ms": ms})
def ocr():
    try: return req("/ocr")
    except Exception as e:
        log("ocr_fail", str(e)); return None

def texts(d):
    return " ".join(l["text"] for l in (d or {}).get("lines", []))

PAY_KEYS = ["立即支付", "放弃支付", "继续支付", "实付", "收银台", "确认付款",
            "找亲友帮忙付", "立即抢购", "确定放弃最佳优惠", "更多团购"]
def exit_payment(d, t):
    """Payment/group-buy page: tap 放弃支付 if present else Back. Never pay."""
    for l in (d or {}).get("lines", []):
        if "放弃支付" in l["text"]:
            tap(l["x"], l["y"]); log("exit_payment_tap_abandon", f'{l["x"]},{l["y"]}')
            time.sleep(2.0); return
    key(4); log("exit_payment_back", t[:120]); time.sleep(2.0)

def goto_feed():
    for attempt in range(3):
        d = ocr(); t = texts(d)
        log("goto_feed_check", t[:200])
        if any(k in t for k in PAY_KEYS):
            exit_payment(d, t); continue
        if "推荐" in t and "编辑主页" not in t:
            for l in (d or {}).get("lines", []):
                if l["text"].strip() == "推荐" and l["y"] < 250:
                    tap(l["x"], l["y"]); log("tap_推荐", f'{l["x"]},{l["y"]}')
                    time.sleep(random.uniform(1.5, 2.5)); break
            return True
        # tap 首页 from OCR coords (bottom nav), fallback fixed
        tapped = False
        for l in (d or {}).get("lines", []):
            if l["text"].strip() == "首页" and l["y"] > 1300:
                tap(l["x"], l["y"]); log("tap_首页", f'{l["x"]},{l["y"]}')
                tapped = True; break
        if not tapped:
            key(4); log("back_key", f"attempt{attempt}")
        time.sleep(random.uniform(2.0, 3.5))
    return False

def main():
    global BASE, TOKEN
    if LOCK is None: return
    from config_check import validate
    with open(os.path.join(ROOT,"runner","config.json"),encoding="utf-8-sig") as f:
        profile = validate(json.load(f), ROOT)
    BASE = profile["bridge"]
    TOKEN = _token()
    if not TOKEN: return
    blocked, reason = guard_block() if DeviceLock else (False, "")
    if blocked:
        log("browse_deferred_guard", reason); return
    if LOCK is not None:
        ok, reason = LOCK.acquire(wait_s=180)
        log("device_lock", f"browse acquire ok={ok} {reason}")
        if not ok: return
    try:
        _main_locked()
    finally:
        if LOCK is not None: LOCK.release()
def _main_locked():
    log("browse_start", "recommend feed, no like/comment/follow")
    goto_feed()
    n = 0
    while datetime.datetime.now(END.tzinfo) < END and not os.path.exists(STOP):
        n += 1
        dwell = round(random.choice([random.uniform(3, 8), random.uniform(6, 15),
                                     random.uniform(10, 25), random.uniform(20, 40)]), 1)
        _sleep_hb(dwell)
        if os.path.exists(STOP): break
        # occasionally open comments
        if random.random() < 0.12:
            d = ocr(); t = texts(d)
            if any(k in t for k in PAY_KEYS) or "首页" not in t:
                log("comment_tap_skipped_not_feed", t[:120]); exit_payment(d, t) if any(k in t for k in PAY_KEYS) else goto_feed(); continue
            tap(random.randint(650, 675), random.randint(1020, 1060))
            cd = round(random.uniform(3, 9), 1)
            log("open_comments", f"video#{n}", cd)
            _sleep_hb(cd)
            if random.random() < 0.5:
                swipe(360, 1100, 360, 700, random.randint(300, 500))
                log("scroll_comments", f"video#{n}")
                time.sleep(random.uniform(2, 6))
            key(4); log("close_comments", f"video#{n}")
            time.sleep(random.uniform(0.8, 2.0))
            continue
        x = random.randint(290, 430)
        swipe(x, random.randint(1050, 1200), x + random.randint(-30, 30),
              random.randint(380, 520), random.randint(240, 460))
        log("swipe_next", f"video#{n}", dwell)
        if n % 4 == 0:
            d = ocr(); t = texts(d)
            log("feed_check", t[:200])
            if any(k in t for k in PAY_KEYS):
                exit_payment(d, t); goto_feed()
            elif "福袋" in t or "正在直播" in t:
                key(4); log("exit_live_room", "")
                time.sleep(1.5); goto_feed()
            elif "首页" not in t and "推荐" not in t:
                goto_feed()
    log("browse_end", f"videos={n}")

if __name__ == "__main__":
    try: main()
    except LockLost: log("DEVICE_LOCK_LOST")
