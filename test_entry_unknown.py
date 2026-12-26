# -*- coding: utf-8 -*-
"""进房加载帧unknown回归(2026-12-26晚间华为真坏漏轮)。
点后0.8秒读屏,OCR约2.7秒,读到的是加载帧(2-6行unknown);
旧逻辑复读一次就过3秒格直接放弃,房间其实已加载好被退回列表。
修法: unknown在12秒内只复读不盲点,直到entered/list/wrong。"""
import ast, pathlib, re, unittest
SRC = pathlib.Path(__file__).with_name("runner.py").read_text(encoding="utf-8")
TREE = ast.parse(SRC)

def load(names, ns):
    for node in TREE.body:
        if isinstance(node, ast.FunctionDef) and node.name in names:
            exec(compile(ast.Module([node], []), "runner.py", "exec"), ns)
    return ns

def frame(*texts):
    return {"lines": [{"text": t, "x": 100, "y": 100 + i * 50, "score": 1.0}
                      for i, t in enumerate(texts)]}

class FakeClock:
    def __init__(self): self.t = 1000.0
    def time(self): return self.t
    def advance(self, s): self.t += s

def make_ns(frames):
    clock = FakeClock(); taps = []; seq = list(frames)
    def ocr_safe(deadline=None):
        clock.advance(2.7)  # 华为实测OCR中位2.677秒
        return seq.pop(0) if seq else frame("8:40")
    ns = {"re": re, "time": clock,
          "texts": lambda d: [l["text"] for l in d.get("lines", [])],
          "is_live_list": lambda d: any(l["text"] == "正在直播" for l in d.get("lines", [])),
          "is_drawer": lambda d: False, "is_lock_screen": lambda d: False,
          "is_login_page": lambda d: False,
          "host_state": lambda room, d: "same",
          "geo": lambda k: 160,
          "tap": lambda x, y, deadline=None: taps.append((x, y)),
          "alog": lambda *a, **k: None,
          "_patrol_sleep": lambda s, deadline=None: clock.advance(s),
          "ocr_safe": ocr_safe,
          "room_key": lambda n: n}
    load({"page_stable", "_entry_frame_state", "try_enter_room"}, ns)
    return ns, taps, clock

LOADING = frame("8:40", "彩虹夫妇...", "3720", "X", "681万本场点赞")
ENTERED = frame("陈泽", "56.1万本场点赞", "02:31", "07:11", "说点什么...", "加入了直播间")
LIST = {"lines": [{"text": "正在直播", "x": 359, "y": 94, "score": 1.0},
                  {"text": "陈泽", "x": 118, "y": 579, "score": 1.0},
                  {"text": "王一楠-26...", "x": 502, "y": 579, "score": 1.0}]}

class TestPageStable(unittest.TestCase):
    def test_benchang_dianzan_is_room(self):
        ns, _, _ = make_ns([])
        self.assertTrue(ns["page_stable"](LOADING))
    def test_list_not_stable(self):
        ns, _, _ = make_ns([])
        self.assertFalse(ns["page_stable"](LIST))

class TestTryEnter(unittest.TestCase):
    def test_unknown_loading_then_entered_no_abandon_at_slot(self):
        # 加载帧unknown两次(跨过3秒格)后进房: 不放弃、不盲点第二下
        ns, taps, clock = make_ns([frame("8:40"), frame("8:40"), ENTERED])
        state, d = ns["try_enter_room"]("陈泽", 65, 700)
        self.assertEqual(state, "entered")
        self.assertEqual(len(taps), 1)
    def test_unknown_until_deadline_bounded(self):
        ns, taps, clock = make_ns([frame("8:40")] * 20)
        state, d = ns["try_enter_room"]("陈泽", 65, 700)
        self.assertEqual(state, "unknown")
        self.assertEqual(len(taps), 1)
        self.assertLessEqual(clock.t - 1000.0, 29)
    def test_list_still_retaps(self):
        ns, taps, clock = make_ns([LIST, ENTERED])
        state, d = ns["try_enter_room"]("陈泽", 65, 700)
        self.assertEqual(state, "entered")
        self.assertGreaterEqual(len(taps), 2)

if __name__ == "__main__":
    unittest.main(verbosity=2)
