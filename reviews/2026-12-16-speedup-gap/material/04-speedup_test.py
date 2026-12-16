# -*- coding: utf-8 -*-
"""实测: 进房后'福袋免费抢/购'字样能否在左上角倒计时出现前点开福袋页面。
只测试不改代码。运行于 Windows, 经 bridge OCR/tap + adb 截图。"""
import json, os, re, subprocess, sys, time, urllib.request, pathlib

ROOT = r"C:\fudai"
SHOT_DIR = r"C:\fudai\speedup-shots"
os.makedirs(SHOT_DIR, exist_ok=True)
DEV = "[IP已隐去]:5555"
ADB = r"C:\platform-tools\adb.exe"

def load_token():
    p = os.path.join(ROOT, "runner", "token.txt")
    if os.path.exists(p):
        return open(p, encoding="utf-8").read().strip()
    s = open(r"C:\fudai-bridge\start-bridge.ps1", encoding="utf-8", errors="ignore").read()
    m = re.search(r"BRIDGE_TOKEN\s*=\s*'([^']+)'", s) or re.search(r'BRIDGE_TOKEN\s*=\s*"([^"]+)"', s)
    return m.group(1) if m else ""
TOKEN = load_token()

def heartbeat():
    p = os.path.join(ROOT, "state", "device_lock.json")
    try:
        lock = json.loads(pathlib.Path(p).read_text(encoding="utf-8"))
        if lock.get("owner") == "speedup-test":
            lock["heartbeat_at"] = time.time()
            lock["lease_expiry"] = time.time() + 3600
            pathlib.Path(p).write_text(json.dumps(lock, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass

def req(path, data=None, timeout=15):
    r = urllib.request.Request("http://127.0.0.1:8765" + path,
        data=json.dumps(data).encode() if data else None,
        headers={"X-Token": TOKEN, "Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=timeout) as f:
        b = f.read()
        return json.loads(b) if b[:1] == b"{" else b

def ocr():
    heartbeat()
    return req("/ocr")

def tap(x, y):
    heartbeat()
    return req("/tap", {"x": int(x), "y": int(y)})

def key(c):
    return req("/key", {"code": c})

def swipe(x1, y1, x2, y2):
    return req("/swipe", {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "ms": 400})

def shot(name):
    p = os.path.join(SHOT_DIR, name)
    try:
        out = subprocess.run([ADB, "-s", DEV, "exec-out", "screencap", "-p"],
                             capture_output=True, timeout=30).stdout
        with open(p, "wb") as f:
            f.write(out)
        return name, len(out)
    except Exception as e:
        return name, str(e)

def texts(d):
    return [l["text"] for l in d.get("lines", [])]

def is_live_list(d):
    tx = texts(d)
    return (any(l["text"] == "正在直播" and l["y"] < 150 for l in d.get("lines", []))
            and not any("我的关注" in t or "隐私设置" in t for t in tx))

def dump(d, limit=40):
    for l in d.get("lines", [])[:limit]:
        print(" ", l["x"], l["y"], l["text"].encode("unicode_escape").decode())

def nav_to_list():
    for attempt in range(6):
        d = ocr()
        tx = texts(d)
        print(f"nav attempt {attempt} lines={len(tx)}")
        if is_live_list(d):
            print("AT_LIST")
            dump(d)
            return d
        hit = [l for l in d["lines"] if l["text"] == "直播" and l["y"] < 220 and l["x"] < 420]
        if hit:
            print("tap 直播", hit[0]["x"], hit[0]["y"]); tap(hit[0]["x"], hit[0]["y"]); time.sleep(3); continue
        hit = [l for l in d["lines"] if l["text"].startswith("直播") and 300 < l["y"] < 460 and l["x"] < 420]
        if hit:
            print("tap 直播中", hit[0]["x"], hit[0]["y"]); tap(hit[0]["x"], hit[0]["y"]); time.sleep(3); continue
        hit = [l for l in d["lines"] if l["text"] == "关注" and 450 < l["y"] < 650]
        if hit:
            print("tap 关注", hit[0]["x"], hit[0]["y"]); tap(hit[0]["x"], hit[0]["y"]); time.sleep(3); continue
        hit = [l for l in d["lines"] if l["text"] == "我" and l["y"] > 1350 and l["x"] > 550]
        if hit:
            print("tap 我", hit[0]["x"], hit[0]["y"]); tap(hit[0]["x"], hit[0]["y"]); time.sleep(3); continue
        print("nav unknown page, back")
        dump(d, 15)
        key(4); time.sleep(2)
    d = ocr()
    print("NAV_FAIL at_list=", is_live_list(d))
    dump(d)
    return d

def list_rooms(d):
    rooms = []
    for l in d.get("lines", []):
        if (l["y"] >= 500 and l["text"] not in ("红包", "卖货") and 2 <= len(l["text"]) <= 12
                and not re.search(r"卖货|直播间|万人|热销|消费券|大促|欢迎|商品|推荐|直播中|正在直播|10万|收官|决赛|来也|大舞台|正在|我的关注|综合排序|全部|已关注|群聊|作品未看|店铺|橱窗|隐私|暂时没有更多|没有更多了|暂无更多", l["text"])):
            ax = 65 if l["x"] < 360 else 405
            rooms.append((l["text"], ax, l["y"], l["x"]))
    return rooms

FREE_RE = re.compile(r"福袋.*免费[抢购]|免费[抢购].*福袋")
CD_RE = re.compile(r"^\d{1,2}[:：]\d{2}$")

def find_free(d):
    return [l for l in d.get("lines", []) if FREE_RE.search(l["text"])]

def find_countdown(d):
    return [l for l in d.get("lines", []) if 150 < l["y"] < 350 and l["x"] < 320
            and ("待参与" in l["text"] or re.search(r"\d{1,2}[:：]\d{2}", l["text"]))]

def find_bag_words(d):
    return [l for l in d.get("lines", []) if ("福袋" in l["text"] or "免费抢" in l["text"] or "免费购" in l["text"])]

def page_stable(d):
    if not d or len(d.get("lines", [])) < 5:
        return False
    txt = " ".join(texts(d))
    if any(k in txt for k in ("加载中", "正在加载", "网络异常", "点击重试")):
        return False
    return any(k in txt for k in ("关注", "粉丝", "直播", "评论", "说点什么", "购物", "福袋", "红包"))

COUPON_KEYS = ("券福利", "立即使用", "开心收下", "0.01元得", "领取直播间优惠券", "抖音月付")
PANEL_KEYS = ("福袋奖品", "一等奖", "参与成功", "去发表评论", "一键发表评论", "任务已完成", "等待开奖", "后开奖", "倒计时")

def classify_after_tap(d):
    txt = " ".join(texts(d))
    if any(k in txt for k in COUPON_KEYS):
        return "coupon"
    if any(k in txt for k in PANEL_KEYS) and "福袋" in txt:
        return "panel"
    if is_live_list(d):
        return "back_to_list"
    return "other_or_no_reaction"

def close_popup_x(d):
    xs = [l for l in d.get("lines", []) if l["text"].strip() in ("X", "x", "×") and l["y"] > 400]
    if xs:
        x = max(xs, key=lambda l: l["y"])
        print("close popup X at", x["x"], x["y"])
        tap(x["x"], x["y"]); time.sleep(2)
        return True
    print("no X found for popup")
    return False

def test_room(tag, room_name, ax, ay):
    """从列表点头像进房, 逐轮截图+OCR, 免费抢先于倒计时出现就点一次。"""
    result = {"tag": tag, "room": room_name, "tap_avatar": [ax, ay]}
    print(f"ENTER {room_name} tap avatar ({ax},{ay})")
    t0 = time.time()
    tap(ax, ay)
    result["t_tap"] = time.strftime("%H:%M:%S", time.localtime(t0))
    first_stable = None; first_free = None; first_cd = None
    tapped_free = False; tap_result = None; panel_prize_text = None
    i = 0
    while time.time() - t0 < 45:
        i += 1
        d = ocr()
        now = time.time() - t0
        nm = "-"
        free = find_free(d); cd = find_countdown(d)
        bag = find_bag_words(d)
        if bag:
            print("  bagwords", [(l["text"].encode("unicode_escape").decode(), l["x"], l["y"]) for l in bag])
        if (cd and first_cd is None and not free) or i == 1:
            nm, sz = shot(f"{tag}-{i:02d}-t{now:.0f}s.png")
        stable = page_stable(d)
        print(f"[{now:5.1f}s] lines={len(d.get('lines',[]))} stable={stable} "
              f"free={[(l['text'].encode('unicode_escape').decode(),l['x'],l['y']) for l in free]} "
              f"cd={[(l['text'],l['x'],l['y']) for l in cd]} shot={nm}")
        if stable and first_stable is None:
            first_stable = now
        if free and first_free is None:
            first_free = (now, free[0]["text"], free[0]["x"], free[0]["y"])
        if cd and first_cd is None:
            first_cd = (now, cd[0]["text"], cd[0]["x"], cd[0]["y"])
        # 免费抢已出现、倒计时还没出现 -> 试探点按一次
        if free and not cd and not tapped_free and stable:
            tapped_free = True
            fx, fy = free[0]["x"], free[0]["y"] - 58
            result["free_tap_at_s"] = round(now, 1)
            result["free_tap_xy"] = [fx, fy]
            print(f"TAP_FREE at ({fx},{fy}) t={now:.1f}s")
            tap(fx, fy)
            time.sleep(2.5)
            d2 = ocr()
            nm2, _ = shot(f"{tag}-aftertap.png")
            tap_result = classify_after_tap(d2)
            result["tap_result"] = tap_result
            result["aftertap_shot"] = nm2
            result["aftertap_text"] = " ".join(texts(d2))[:600]
            print("TAP_RESULT", tap_result)
            dump(d2, 30)
            if tap_result == "coupon":
                close_popup_x(d2)
                d3 = ocr(); shot(f"{tag}-afterclose.png")
                cd3 = find_countdown(d3)
                if cd3 and first_cd is None:
                    first_cd = (time.time() - t0, cd3[0]["text"], cd3[0]["x"], cd3[0]["y"])
            elif tap_result == "panel":
                panel_prize_text = result["aftertap_text"]
                # 关面板(找X, y>400), 再看左上角倒计时是否已出现
                close_popup_x(d2)
                d3 = ocr(); shot(f"{tag}-afterclose.png")
                cd3 = find_countdown(d3)
                result["cd_present_after_panel_close"] = bool(cd3)
                result["cd_after_close"] = [(l["text"], l["x"], l["y"]) for l in cd3]
                if cd3 and first_cd is None:
                    first_cd = (time.time() - t0, cd3[0]["text"], cd3[0]["x"], cd3[0]["y"])
                break
            # 无反应/其他: 继续观察等倒计时出现
        if first_cd is not None and (tapped_free or first_free is not None):
            # 倒计时已出现且已记录免费抢, 可结束观察
            if tapped_free:
                break
        if first_cd is not None and first_free is None and now > 35:
            break
        time.sleep(0.5)
    result["first_stable_s"] = round(first_stable, 1) if first_stable else None
    result["first_free"] = [round(first_free[0], 1), first_free[1], first_free[2], first_free[3]] if first_free else None
    result["first_cd"] = [round(first_cd[0], 1), first_cd[1], first_cd[2], first_cd[3]] if first_cd else None
    if first_free and first_cd:
        result["free_earlier_than_cd_s"] = round(first_cd[0] - first_free[0], 1)
    print("ROOM_RESULT", json.dumps(result, ensure_ascii=True))
    # 退房回列表
    for k in range(3):
        d = ocr()
        if is_live_list(d):
            print("back at list")
            break
        tap(675, 100); time.sleep(2)
    else:
        key(4); time.sleep(2)
        nav_to_list()
    return result

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "nav"
    if cmd == "nav":
        d = nav_to_list()
        print("ROOMS", json.dumps(list_rooms(d), ensure_ascii=True))
        shot("01-list.png")
    elif cmd == "room":
        tag, name, ax, ay = sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5])
        test_room(tag, name, ax, ay)
    elif cmd == "ocr":
        d = ocr(); dump(d)
    elif cmd == "shot":
        print(shot(sys.argv[2]))
