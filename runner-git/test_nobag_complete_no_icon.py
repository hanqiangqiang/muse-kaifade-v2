# -*- coding: utf-8 -*-
"""完整观察无图标不误记ui_unresolved单测(2026-12-30 09:25误强停)。
AST加载wait_icon/note_room_read_result,不导入真机runner,不碰手机/正式记录。
用法: python test_nobag_complete_no_icon.py [runner.py路径]"""
import ast, pathlib, re, sys, types, unittest

RUNNER = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path(__file__).with_name("runner.py")
SRC = RUNNER.read_text(encoding="utf-8")
TREE = ast.parse(SRC)
sys.argv = sys.argv[:1]


def extract(name, ns):
    for node in TREE.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            exec(compile(ast.Module([node], []), "runner.py", "exec"), ns)
            return ns[name]
    raise AssertionError(name)


class FakeClock:
    def __init__(self):
        self.now = 1000.0
    def time(self):
        return self.now


def make_wait_icon(mode):
    """mode: tail_timeout(先完整帧后末帧超时)/tail_empty(末帧空帧)/
    all_timeout(全程超时)/complete_clean(全程完整帧无图标)"""
    clock = FakeClock()
    good = {"lines": [{"text": "说点什么", "x": 100, "y": 1500}]}
    def frame():
        elapsed = clock.now - 1000.0
        if mode == "all_timeout":
            return None
        if mode == "long_gap" and elapsed >= 2:
            return None
        if mode in ("tail_timeout", "tail_empty") and elapsed >= 25:
            return None if mode == "tail_timeout" else {"lines": []}
        return good
    def region(rect):
        elapsed = clock.now - 1000.0
        if mode == "all_timeout":
            return None
        if mode in ("tail_timeout", "long_gap") and elapsed >= (25 if mode == "tail_timeout" else 2):
            return None
        return {"lines": []}
    ns = {
        "time": clock, "re": re, "CFG": {},
        "ensure_screen_awake": lambda room: None,
        "patrol_must_stop": lambda room: (False, None),
        "batch6_module": lambda: types.SimpleNamespace(icon_wait_s=lambda: 30),
        "batch4_module": lambda: None,
        "ocr_safe": frame, "ocr_region_safe": region,
        "maybe_wake_in_wait": lambda room, streak, tries: (0, False),
        "_patrol_sleep": lambda s: setattr(clock, "now", clock.now + s),
        "is_live_list": lambda d: False,
        "texts": lambda d: [l["text"] for l in d.get("lines", [])],
        "page_stable": lambda d: True,
        "same_host": lambda room, d: True,
        "host_state": lambda room, d: "same",
        "RoomLost": type("RoomLost", (Exception,), {}),
        "popup_kind": lambda s: None,
        "room_frame": lambda room, d: d,
        "close_popup": lambda room, d, context=None: d,
        "geo": lambda k: (240, 320),
        "is_redpacket": lambda room: False,
        "icon_hits": lambda d: [],
        "alog": lambda *a, **k: None,
        "_unified": types.SimpleNamespace(
            icon_complete=lambda stable, kind, waited, truncated=False, last_frame_gap_s=None:
                stable >= 1 and kind == "in_room" and waited >= 30.0 and not truncated
                and (last_frame_gap_s is None or last_frame_gap_s <= 10.0)),
    }
    return extract("wait_icon", ns), good


class TestCompleteNoIcon(unittest.TestCase):
    def test_tail_timeout_keeps_complete_frame(self):
        wait_icon, good = make_wait_icon("tail_timeout")
        hit, d, wm = wait_icon("秦磊", 30)
        self.assertIsNone(hit)
        self.assertTrue(wm["complete"], wm)
        self.assertEqual(wm["reason"], "in_room_no_icon")
        self.assertFalse(wm["ui_unresolved"])
        self.assertIs(d, good)  # 末帧超时不丢完整帧

    def test_tail_empty_keeps_complete_frame(self):
        wait_icon, good = make_wait_icon("tail_empty")
        hit, d, wm = wait_icon("秦磊", 30)
        self.assertTrue(wm["complete"], wm)
        self.assertIs(d, good)

    def test_long_gap_not_complete_no_cooldown(self):
        # 秦磊12:11型: 约29秒盲区不判完整观察, 不记无图标冷却不计强停
        wait_icon, good = make_wait_icon("long_gap")
        hit, d, wm = wait_icon("秦磊", 30)
        self.assertIsNone(hit)
        self.assertFalse(wm["complete"], wm)
        self.assertEqual(wm["reason"], "read_gap_unknown")
        self.assertFalse(wm["ui_unresolved"], wm)

    def test_all_timeout_still_unresolved(self):
        wait_icon, _ = make_wait_icon("all_timeout")
        hit, d, wm = wait_icon("秦磊", 30)
        self.assertIsNone(hit)
        self.assertIsNone(d)
        self.assertFalse(wm["complete"])
        self.assertTrue(wm["ui_unresolved"])

    def test_caller_complete_bypasses_unresolved(self):
        # 调用方: 完整观察时d为空也不能先返回ui_unresolved,
        # 必须落到record_no_icon记nobag冷却
        self.assertIn('if not hit and d is None and not wm.get("complete"):', SRC)
        self.assertIn('if not hit and d is not None and not same_host(room, d):', SRC)
        i = SRC.index('if not hit and d is None and not wm.get("complete"):')
        j = SRC.index('record_no_icon(room, complete=wm.get("complete", True)', i)
        self.assertIn('return "nobag"', SRC[j:j + 2000])

    def test_nobag_clears_unreadable_streak(self):
        ns = {"time": __import__("time"), "CFG": {"return_lead_s": 180},
              "queue": [], "ui_unresolved_streak": [2],
              "alog": lambda *a, **k: None,
              "batch2_module": lambda: None, "batch4_module": lambda: None,
              "_entry_fail_streak": [0], "_last_business_progress": [0],
              "guarding_future": lambda: False}
        for node in TREE.body:
            if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "_READ_OK_RESULTS":
                exec(compile(ast.Module([node], []), "runner.py", "exec"), ns)
        f = extract("note_room_read_result", ns)
        self.assertFalse(f("秦磊", "nobag"))
        self.assertEqual(ns["ui_unresolved_streak"][0], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
