# -*- coding: utf-8 -*-
"""连续3次读不到关闭抖音进程重开单测(2026-12-24用户改定)。AST加载,不导入真机runner。"""
import ast, pathlib, time, types, unittest
SRC = pathlib.Path(__file__).with_name("runner.py").read_text(encoding="utf-8")
TREE = ast.parse(SRC)

def make_ns(guarding=False):
    calls = []
    ns = {
        "time": time, "CFG": {"return_lead_s": 180}, "queue": [],
        "ui_unresolved_streak": [0],
        "alog": lambda *a, **k: None,
        "_alert": lambda *a, **k: calls.append(("alert", a)),
        "recover_app": lambda room: calls.append(("recover", room)),
        "navigate_to_list": lambda: calls.append(("list",)),
        "guarding_future": lambda: guarding,
    }
    for node in TREE.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "_READ_OK_RESULTS":
            exec(compile(ast.Module([node], []), "runner.py", "exec"), ns)
        if isinstance(node, ast.FunctionDef) and node.name == "note_room_read_result":
            exec(compile(ast.Module([node], []), "runner.py", "exec"), ns)
    return ns, calls

class TestUiUnresolvedRestart(unittest.TestCase):
    def test_two_no_trigger_third_triggers(self):
        ns, calls = make_ns(); f = ns["note_room_read_result"]
        self.assertFalse(f("国岳", "ui_unresolved"))
        self.assertFalse(f("董先生", "ui_unresolved"))
        self.assertEqual(calls, [])
        self.assertTrue(f("刘南希", "ui_unresolved"))
        self.assertIn(("recover", "刘南希"), calls)
        self.assertEqual(ns["ui_unresolved_streak"][0], 0)

    def test_success_resets(self):
        ns, calls = make_ns(); f = ns["note_room_read_result"]
        f("国岳", "ui_unresolved"); f("董先生", "ui_unresolved"); f("琦儿", "nobag")
        self.assertEqual(ns["ui_unresolved_streak"][0], 0)
        f("国岳", "ui_unresolved"); f("董先生", "ui_unresolved")
        self.assertEqual(calls, [])

    def test_guarding_no_trigger(self):
        ns, calls = make_ns(guarding=True); f = ns["note_room_read_result"]
        for room in ("国岳", "董先生", "刘南希"):
            self.assertFalse(f(room, "ui_unresolved"))
        self.assertEqual(calls, [])

    def test_near_queue_defers(self):
        ns, calls = make_ns(); f = ns["note_room_read_result"]
        ns["queue"][:] = [{"room": "董先生", "draw": time.time() + 200}]
        for room in ("国岳", "董先生", "刘南希"):
            self.assertFalse(f(room, "ui_unresolved"))
        self.assertEqual(calls, [])
        self.assertEqual(ns["ui_unresolved_streak"][0], 3)

    def test_no_pm_clear(self):
        self.assertNotIn("pm clear", SRC)
        self.assertIn('am", "force-stop', SRC)

if __name__ == "__main__":
    unittest.main(verbosity=2)
