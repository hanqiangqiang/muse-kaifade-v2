# -*- coding: utf-8 -*-
"""5分钟探活+无响应弹窗单测(2026-12-26华为卡死54分钟)。AST加载。"""
import ast, pathlib, time, unittest
SRC = pathlib.Path(__file__).with_name("runner.py").read_text(encoding="utf-8")
TREE = ast.parse(SRC)

def load(names, ns):
    for node in TREE.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") in names:
            exec(compile(ast.Module([node], []), "runner.py", "exec"), ns)
        if isinstance(node, ast.FunctionDef) and node.name in names:
            exec(compile(ast.Module([node], []), "runner.py", "exec"), ns)
    return ns

class TestPopupKind(unittest.TestCase):
    def setUp(self):
        self.ns = load({"POPUPS","popup_kind"}, {"geo": lambda k: (247,1288)})
    def test_split_ocr_buttons_only(self):
        self.assertEqual(self.ns["popup_kind"]("王一楠 郭小胖 关闭应用 等待"), "应用无响应")
    def test_full_sentence(self):
        self.assertEqual(self.ns["popup_kind"]("抖音无响应。是否将其关闭? 关闭应用 等待"), "应用无响应")
    def test_wait_alone_not_popup(self):
        self.assertIsNone(self.ns["popup_kind"]("任务已完成 等待开奖"))
    def test_close_alone_not_popup(self):
        self.assertIsNone(self.ns["popup_kind"]("关闭应用"))

def make_ns(guarding=False, popup=False):
    calls=[]
    ns={"time":time,"CFG":{"return_lead_s":180},"queue":[],
        "ui_unresolved_streak":[0],"_entry_fail_streak":[0],
        "_last_business_progress":[time.time()],"_last_probe_restart":[0.0],"_last_probe_check":[0.0],
        "alog":lambda *a,**k:None,"_alert":lambda *a,**k:calls.append(("alert",a)),
        "recover_app":lambda r:calls.append(("recover",r)),
        "navigate_to_list":lambda:calls.append(("list",)),
        "guarding_future":lambda:guarding,
        "ocr_safe":lambda:{"lines":[{"text":"关闭应用"},{"text":"等待"}]} if popup else {"lines":[{"text":"正在直播"}]},
        "texts":lambda d:[l["text"] for l in d["lines"]],
        "popup_kind":lambda t:"应用无响应" if "关闭应用" in t else None,
        "close_popup":lambda r,d,allow_back=False:calls.append(("close_popup",r)),
        "load_possibly_joined":lambda:None,
        "is_followed":lambda n:True}
    load({"_READ_OK_RESULTS","note_room_read_result","probe_no_progress"},ns)
    return ns,calls

class TestEntryFail(unittest.TestCase):
    def test_three_entry_fails_restart(self):
        ns,calls=make_ns(); f=ns["note_room_read_result"]
        self.assertFalse(f("富牛牛","ui_unresolved_list"))
        self.assertFalse(f("深夜徐老师","ui_unresolved_list"))
        self.assertTrue(f("王一楠","ui_unresolved_list"))
        self.assertIn(("recover","王一楠"),calls)
    def test_popup_recognized_close_not_recover(self):
        ns,calls=make_ns(popup=True); f=ns["note_room_read_result"]
        for r in ("a","b","c"): f(r,"ui_unresolved_list")
        self.assertIn(("close_popup","c"),calls); self.assertNotIn(("recover","c"),calls)
    def test_success_resets_entry_fail(self):
        ns,calls=make_ns(); f=ns["note_room_read_result"]
        f("a","ui_unresolved_list"); f("b","ui_unresolved_list"); f("c","nobag")
        self.assertEqual(ns["_entry_fail_streak"][0],0)
        f("a","ui_unresolved_list"); f("b","ui_unresolved_list")
        self.assertEqual(calls,[])
    def test_wrong_room_not_counted_and_breaks_streak(self):
        ns,calls=make_ns(); f=ns["note_room_read_result"]
        self.assertFalse(f("a","ui_unresolved"))
        self.assertFalse(f("小小伞叶黄素专场","wrong_room"))
        self.assertEqual(ns["ui_unresolved_streak"][0],0)
        self.assertFalse(f("b","ui_unresolved"))
        self.assertFalse(f("c","wrong_room"))
        self.assertFalse(f("d","ui_unresolved"))
        self.assertFalse(f("e","ui_unresolved"))
        self.assertEqual(calls,[])
    def test_three_true_unresolved_still_restart(self):
        ns,calls=make_ns(); f=ns["note_room_read_result"]
        self.assertFalse(f("a","ui_unresolved"))
        self.assertFalse(f("b","ui_unresolved"))
        self.assertTrue(f("c","ui_unresolved"))
        self.assertIn(("recover","c"),calls)
    def test_guarding_no_restart(self):
        ns,calls=make_ns(guarding=True); f=ns["note_room_read_result"]
        for r in ("a","b","c"): self.assertFalse(f(r,"ui_unresolved_list"))
        self.assertEqual(calls,[])

class TestProbe5Min(unittest.TestCase):
    def test_no_progress_5min_restart(self):
        ns,calls=make_ns(); ns["_last_business_progress"][0]=time.time()-301
        self.assertTrue(ns["probe_no_progress"]([("王一楠",65,500)]))
        self.assertIn(("recover","列表页"),calls)
    def test_recent_progress_no_restart(self):
        ns,calls=make_ns()
        self.assertFalse(ns["probe_no_progress"]([("王一楠",65,500)])); self.assertEqual(calls,[])
    def test_empty_rooms_no_restart(self):
        ns,calls=make_ns(); ns["_last_business_progress"][0]=time.time()-301
        self.assertFalse(ns["probe_no_progress"]([])); self.assertEqual(calls,[])
    def test_legit_wait_check_only_no_restart(self):
        ns,calls=make_ns(); ns["_last_business_progress"][0]=time.time()-301
        self.assertFalse(ns["probe_no_progress"]([("王一楠",65,500)], legit_wait=True))
        self.assertEqual(calls,[])
        self.assertGreater(ns["_last_probe_check"][0],0)
        # 5分钟内不重复检查/强停
        self.assertFalse(ns["probe_no_progress"]([("王一楠",65,500)], legit_wait=True))
        self.assertEqual(calls,[])
    def test_legit_wait_popup_still_restart(self):
        ns,calls=make_ns(popup=True); ns["_last_business_progress"][0]=time.time()-301
        self.assertTrue(ns["probe_no_progress"]([("王一楠",65,500)], legit_wait=True))
        self.assertIn(("close_popup","列表页"),calls)
        self.assertNotIn(("recover","列表页"),calls)
    def test_near_queue_no_restart(self):
        ns,calls=make_ns(); ns["_last_business_progress"][0]=time.time()-301
        ns["queue"][:]=[{"room":"王一楠","draw":time.time()+200}]
        self.assertFalse(ns["probe_no_progress"]([("王一楠",65,500)])); self.assertEqual(calls,[])

if __name__=="__main__":
    unittest.main(verbosity=2)
