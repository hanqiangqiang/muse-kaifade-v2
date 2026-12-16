# -*- coding: utf-8 -*-
"""息屏唤醒桩测: 息屏→唤醒→继续 / 亮屏不误唤醒 / 锁屏停手 / 状态读不到不乱按键。"""
import importlib.util, os, sys, tempfile

os.chdir(tempfile.mkdtemp())
spec = importlib.util.spec_from_file_location(
    "runner", os.path.join(os.path.dirname(os.path.abspath(__file__)), "runner.py"))
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)

logs, keys = [], []
r.alog = lambda room, action, result, t0=None, **kw: logs.append((room, action, result))
r.time.sleep = lambda s: None

class FakeRun:
    def __init__(self): self.calls = []
    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        class R: stdout = b""; stderr = b""
        return R()

# parse_wakefulness 纯函数
assert r.parse_wakefulness("  mWakefulness=Awake\nDisplay Power: state=ON") == "awake"
assert r.parse_wakefulness("  mWakefulness=Asleep\nDisplay Power: state=OFF") == "asleep"
assert r.parse_wakefulness("  mWakefulness=Dozing") == "asleep"
assert r.parse_wakefulness("Display Power: state=OFF") == "asleep"
assert r.parse_wakefulness("") is None and r.parse_wakefulness("garbage") is None

# is_lock_screen
assert r.is_lock_screen({"lines": [{"text": "请输入密码", "x": 1, "y": 1}]})
assert not r.is_lock_screen({"lines": [{"text": "正在直播", "x": 1, "y": 1}]})
assert not r.is_lock_screen(None)

# 1) 亮屏: 不按键直接True
fake = FakeRun(); r.subprocess.run = fake
r.screen_state = lambda: "awake"
assert r.ensure_screen_awake() is True and fake.calls == [], fake.calls

# 2) 息屏→224唤醒→读屏有画面: True, 只按一次224
fake = FakeRun(); r.subprocess.run = fake
states = iter(["asleep", "awake", "awake"])
r.screen_state = lambda: next(states)
r.ocr_safe = lambda: {"lines": [{"text": "正在直播", "x": 1, "y": 1}]}
assert r.ensure_screen_awake() is True
assert len(fake.calls) == 1 and fake.calls[0][-2:] == ["keyevent", "224"], fake.calls

# 3) 息屏→唤醒后锁屏密码页: False, 不上滑不输入
fake = FakeRun(); r.subprocess.run = fake
states = iter(["asleep", "awake"])
r.screen_state = lambda: next(states)
r.ocr_safe = lambda: {"lines": [{"text": "输入密码", "x": 1, "y": 1}]}
assert r.ensure_screen_awake() is False
assert len(fake.calls) == 1, fake.calls  # 只有224, 无swipe

# 4) 状态读不到: False且不按键
fake = FakeRun(); r.subprocess.run = fake
r.screen_state = lambda: None
assert r.ensure_screen_awake() is False and fake.calls == []

# 5) 唤醒后亮屏但读屏空→上滑一次→有画面: True
fake = FakeRun(); r.subprocess.run = fake
states = iter(["asleep", "awake", "awake", "awake"])
r.screen_state = lambda: next(states)
ocrs = iter([{"lines": []}, {"lines": [{"text": "关注", "x": 1, "y": 1}]}])
r.ocr_safe = lambda: next(ocrs)
assert r.ensure_screen_awake() is True
assert any("swipe" in c for c in fake.calls), fake.calls

# 6) 两次唤醒仍息屏: False
fake = FakeRun(); r.subprocess.run = fake
r.screen_state = lambda: "asleep"
r.ocr_safe = lambda: {"lines": []}
assert r.ensure_screen_awake() is False
assert len([c for c in fake.calls if "224" in c]) == 2, fake.calls

print("ALL PASS, logs:")
for x in logs: print(" ", x)

# --- 刷视频前台校验桩测 ---
def page(*lines):
    return {"lines": [{"text": t, "x": x, "y": y} for t, x, y in lines]}

desktop = page(("8:53", 100, 60), ("12月16日星期三", 200, 120), ("小艺建议", 200, 300),
               ("华为视频", 100, 600), ("音乐", 300, 600), ("VMALL", 500, 600),
               ("华为商城", 100, 800), ("应用市场", 300, 800), ("畅连", 500, 800))
douyin = page(("关注", 200, 100), ("推荐", 360, 100), ("商城", 500, 100),
              ("3.4万", 600, 900), ("首页", 80, 1450), ("朋友", 240, 1450),
              ("消息", 480, 1450), ("我", 640, 1450))
assert not r.is_douyin_page(desktop) and not r.is_douyin_recommend_page(desktop)
assert r.is_douyin_page(douyin) and r.is_douyin_recommend_page(douyin)
live_list = page(("正在直播", 200, 100), ("推荐", 360, 100), ("首页", 80, 1450), ("消息", 480, 1450))
assert not r.is_douyin_recommend_page(live_list)

saved = []
r.save_last_browse_at = lambda ts=None: saved.append(ts)
r.navigate_to_list = lambda: {}
r.tap = lambda x, y: None
r.key = lambda c: None
r.foreground_pkg = lambda: "com.huawei.android.launcher"

# 桌面页: browse_one不记刷成、不更新browse_state
r.ocr = lambda: desktop
assert r.browse_one() is False and saved == [], saved

# 抖音推荐页: 记刷成并更新
r.foreground_pkg = lambda: r.DOUYIN_PKG
r.ocr = lambda: douyin
r.ocr_safe = lambda: douyin
assert r.browse_one() is True and len(saved) == 1, saved
print("BROWSE TESTS PASS")

# --- 等图标途中息屏唤醒桩测(2026-12-16) ---
# A) 连续空2次+息屏: 唤醒一次
wakes=[]
r.screen_state=lambda:"asleep"
r.ensure_screen_awake=lambda room="x": wakes.append(room) or True
r.ocr_safe=lambda:{"lines":[{"text":"正在直播","x":1,"y":1}]}
assert r.maybe_wake_in_wait("房",2,0)==(1,False) and wakes==["房"]
# B) 亮屏: 不唤醒
wakes.clear(); r.screen_state=lambda:"awake"
assert r.maybe_wake_in_wait("房",5,0)==(0,False) and wakes==[]
# C) 空1次不查不唤醒; 状态读不到不唤醒
assert r.maybe_wake_in_wait("房",1,0)==(0,False)
r.screen_state=lambda:None
assert r.maybe_wake_in_wait("房",3,0)==(0,False) and wakes==[]
# D) 唤醒后锁屏: lock_stop
r.screen_state=lambda:"asleep"
r.ocr_safe=lambda:{"lines":[{"text":"输入密码","x":1,"y":1}]}
assert r.maybe_wake_in_wait("房",2,0)==(1,True)
# E) 已唤醒2次: 不再唤醒防死循环
wakes.clear()
assert r.maybe_wake_in_wait("房",9,2)==(2,False) and wakes==[]
print("WAIT WAKE TESTS PASS")
