# -*- coding: utf-8 -*-
"""2026-12-25空档修: 底部购物粉丝团按钮 + 连续3计数清零 + 同轮去重。
样本: 小米高芋芋/遥发服装0/2点任务行(119,1252)没点底部按钮;
华为12:14 queued/fail没清零+房名对不上算读不到误关抖音。
AST加载纯函数, 不导入真机runner。"""
import ast, pathlib, re, time, unittest
SRC = pathlib.Path(__file__).with_name("runner.py").read_text(encoding="utf-8")
TREE = ast.parse(SRC)

def load(names, ns):
    for node in TREE.body:
        if isinstance(node, ast.FunctionDef) and node.name in names:
            exec(compile(ast.Module([node], []), "runner.py", "exec"), ns)
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") in names:
            exec(compile(ast.Module([node], []), "runner.py", "exec"), ns)
    return ns

def panel_stub(d):
    rows = d["lines"]
    return " ".join(r["text"] for r in rows), rows

class TestShopFan(unittest.TestCase):
    def setUp(self):
        self.ns = load({"task_buttons", "choose_join_btn", "btn_kind",
                        "join_button_kind", "FAN_KEYS", "COMMENT_KEYS", "JOIN_KEYS"},
                       {"re": re, "panel": panel_stub})
    def lines(self, fan_done=False, comment_btn=False):
        rows = [
            {"text": "参与任务抽奖 (0/2)", "x": 200, "y": 1180},
            {"text": "加入购物粉丝团", "x": 119, "y": 1252},
            {"text": "已达成" if fan_done else "未达成", "x": 620, "y": 1252},
            {"text": "发送评论：圣诞节快乐", "x": 200, "y": 1320},
            {"text": "已达成" if fan_done else "未达成", "x": 620, "y": 1320},
            {"text": "加入购物粉丝团并关注主播", "x": 360, "y": 1400},
        ]
        if comment_btn:
            rows.append({"text": "一键发表评论", "x": 360, "y": 1400})
        return {"lines": rows}
    def test_bottom_shop_button_chosen_not_task_row(self):
        btn = self.ns["task_buttons"](self.lines())
        kinds = [self.ns["join_button_kind"](b) for b in btn]
        self.assertIn("fan_shop", kinds)
        self.assertNotIn(1252, [b["y"] for b in btn])  # 任务行不在候选
        chosen = self.ns["choose_join_btn"](btn, set(), secs=92)
        self.assertEqual(chosen["text"], "加入购物粉丝团并关注主播")
        self.assertEqual(chosen["y"], 1400)
    def test_shop_first_even_when_secs_low_and_after_task_row_clicked(self):
        btn = self.ns["task_buttons"](self.lines(comment_btn=True))
        for clicked in (set(), {"fan"}):
            chosen = self.ns["choose_join_btn"](btn, clicked, secs=50)
            self.assertEqual(self.ns["join_button_kind"](chosen), "fan_shop")
    def test_after_shop_clicked_choose_comment(self):
        btn = self.ns["task_buttons"](self.lines(comment_btn=True))
        chosen = self.ns["choose_join_btn"](btn, {"fan_shop", "fan"}, secs=70)
        self.assertEqual(self.ns["join_button_kind"](chosen), "comment")
    def test_fan_paid_bottom_still_recognized(self):
        d = {"lines": [
            {"text": "点亮粉丝团", "x": 150, "y": 1250},
            {"text": "未达成", "x": 620, "y": 1250},
            {"text": "发送评论：点点关注", "x": 200, "y": 1320},
            {"text": "未达成", "x": 620, "y": 1320},
            {"text": "加入粉丝团（1钻石）", "x": 360, "y": 1400},
        ]}
        btn = self.ns["task_buttons"](d)
        self.assertIn("fan_paid", [self.ns["join_button_kind"](b) for b in btn])

class TestStreakReset(unittest.TestCase):
    def make(self):
        calls = []
        ns = load({"note_room_read_result", "_READ_OK_RESULTS"},
                  {"time": time, "CFG": {"return_lead_s": 180}, "queue": [],
                   "ui_unresolved_streak": [0], "alog": lambda *a, **k: None,
                   "_alert": lambda *a, **k: calls.append("alert"),
                   "recover_app": lambda room: calls.append("recover"),
                   "navigate_to_list": lambda: calls.append("list"),
                   "guarding_future": lambda: False})
        return ns, calls
    def test_queued_and_fail_reset(self):
        # 华为12:06读不到1, 12:08参加未确认fail, 12:11记队列queued
        ns, calls = self.make(); f = ns["note_room_read_result"]
        f("广东夫妇", "ui_unresolved")
        self.assertEqual(ns["ui_unresolved_streak"][0], 1)
        f("高芋芋", "fail")
        self.assertEqual(ns["ui_unresolved_streak"][0], 0)
        f("广东夫妇", "ui_unresolved"); f("高芋芋", "queued")
        self.assertEqual(ns["ui_unresolved_streak"][0], 0)
        self.assertEqual(calls, [])
    def test_list_name_mismatch_not_unreadable(self):
        ns, calls = self.make(); f = ns["note_room_read_result"]
        f("广东夫妇", "ui_unresolved")
        f("朱瓜瓜25号8...", "ui_unresolved_list")
        f("朱瓜瓜25号8...", "ui_unresolved_list")
        self.assertEqual(ns["ui_unresolved_streak"][0], 0)
        self.assertEqual(calls, [])
    def test_three_real_unreadable_still_restarts(self):
        ns, calls = self.make(); f = ns["note_room_read_result"]
        for room in ("国岳", "董先生", "刘南希"):
            f(room, "ui_unresolved")
        self.assertIn("recover", calls)
    def test_neutral_results_neither_count_nor_reset(self):
        ns, calls = self.make(); f = ns["note_room_read_result"]
        f("国岳", "ui_unresolved"); f("董先生", "skip_claimed")
        self.assertEqual(ns["ui_unresolved_streak"][0], 1)

class TestDedupe(unittest.TestCase):
    def setUp(self):
        self.ns = load({"room_key", "dedupe_queue_entries", "ROOM_ALIAS",
                        "ROOM_PREFIX_ALIAS"},
                       {"re": re, "ocr_fix": lambda s: s})
    def test_room_key_variants_same(self):
        rk = self.ns["room_key"]
        self.assertEqual(rk("朱瓜瓜25号"), rk("朱瓜瓜25号8..."))
        self.assertEqual(rk("孙铱15号"), rk("孙铱"))
    def test_queue_dedupe_same_round(self):
        q = [{"room": "朱瓜瓜25号", "prize": "iPad", "draw": 1000},
             {"room": "朱瓜瓜25号8...", "prize": "iPad", "draw": 1002},
             {"room": "朱瓜瓜25号", "prize": "iPad", "draw": 2000},
             {"room": "高芋芋", "prize": "红米", "draw": 1001}]
        out = self.ns["dedupe_queue_entries"](q)
        self.assertEqual(len(out), 3)
    def test_queue_dedupe_user_entry_wins(self):
        q = [{"room": "朱瓜瓜25号", "draw": 1000},
             {"room": "朱瓜瓜25号8...", "draw": 1002, "shared_from": "user"}]
        out = self.ns["dedupe_queue_entries"](q)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].get("shared_from"), "user")

if __name__ == "__main__":
    unittest.main(verbosity=2)
