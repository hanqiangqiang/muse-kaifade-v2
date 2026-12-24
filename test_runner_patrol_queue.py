# -*- coding: utf-8 -*-
"""Focused regression tests for 2026-12-24 patrol/return/user-queue repair.
Loads selected runner functions via AST so tests do not import the live device runner.
"""
import ast
import json
import os
import pathlib
import re
import tempfile
import threading
import time as real_time
import types
import uuid

SRC_PATH = pathlib.Path(__file__).with_name("runner.py")
SRC = SRC_PATH.read_text(encoding="utf-8")
TREE = ast.parse(SRC)


def load_functions(names, ns):
    for name in names:
        node = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == name)
        exec(compile(ast.Module([node], []), "runner.py", "exec"), ns)


def make_ns(now=2_000_000):
    ns = {
        "re": re, "json": json, "os": os, "Path": pathlib.Path,
        "uuid": uuid, "threading": threading,
        "time": types.SimpleNamespace(time=lambda: now, sleep=lambda s: None),
        "CFG": {"low_value_gate": True, "return_lead_s": 180, "mode": "live"},
        "COORD": None, "COORD_ID": "huawei", "COORD_PEER": [None], "COORD_SHADOW": [],
        "DOUBLE_ROOMS": {"贾乃亮"}, "queue": [], "_BIZ_ALERTED": {},
        "_USER_QUEUE_IMPORT_LOCK": threading.Lock(), "_PATROL_LOG_AT": {},
        "_PATROL_PEER_REFRESH_AT": [0.0],
        "STATE_DIR": ".", "GUARD": None, "stats": {}, "CODE_VER": "edb39b32",
        "DEVICE_LOCK": None,
        "room_key": lambda value: str(value or "").strip(),
        "canon_room": lambda value: str(value or "").strip(),
        "is_double_room": lambda room: "贾乃亮" in str(room or ""),
        "is_low_value_phone": lambda prize: bool(re.search(r"红米|Redmi", str(prize or ""), re.I)),
        "prize_priority": lambda prize, room=None: (0 if re.search(r"iPhone|苹果", str(prize or ""), re.I)
                                                       else 1 if re.search(r"MacBook", str(prize or ""), re.I)
                                                       else 2),
        "alog": lambda *a, **k: None,
        "iso": lambda value=None: str(value),
        "is_followed": lambda room: True,
        "coord_publish": lambda doing="": None,
        "queue_str": lambda: "next",
        "_check_ownership": lambda: None,
        "_state_fault": lambda *a, **k: None,
    }
    load_functions(("xiaomi_low_value_gate", "effective_return_lead", "_peer_has_claimed_round",
                    "queue_patrol_eligibility", "patrol_deadline", "refresh_patrol_peer",
                    "patrol_must_stop", "pick_queue", "known_far_round", "wait_for_patrol_queue"), ns)
    return ns


def test_low_value_lead_boundaries_and_huawei_lead():
    now = 2_000_000
    ns = make_ns(now)
    q = {"room": "琦儿", "prize": "红米Redmi14C", "draw": now + 179, "followed_known": True}
    blocked, nxt, delta = ns["patrol_deadline"]([q], now, 180, peer_claimed_fn=lambda *a: False)
    assert not blocked and nxt is q and delta == 59, (blocked, nxt, delta)

    for remaining, expected_blocked, expected_delta in ((121, False, 1), (120, True, 0), (119, True, -1)):
        q2 = dict(q, draw=now + remaining)
        blocked, nxt, delta = ns["patrol_deadline"]([q2], now, 180, peer_claimed_fn=lambda *a: False)
        assert blocked is expected_blocked and nxt is q2 and delta == expected_delta, (remaining, blocked, delta)

    # Huawei's non-low-value round keeps its configured 180-second lead.
    iphone = {"room": "彩虹夫妇", "prize": "iPhone17", "draw": now + 179, "followed_known": True}
    blocked, nxt, delta = ns["patrol_deadline"]([iphone], now, 180, peer_claimed_fn=lambda *a: False)
    assert blocked and nxt is iphone and delta == -1

    ns["queue"] = [q]
    _must_stop = ns["patrol_must_stop"](peer_claimed_fn=lambda *a: False)
    assert _must_stop[0] is False and _must_stop[1] is q
    ns["queue"] = [dict(q, draw=now + 119)]
    assert ns["patrol_must_stop"](peer_claimed_fn=lambda *a: False)[0] is True
    print("PASS: low-value 179/121/120/119 boundaries; non-low-value 180-second lead")


def test_known_far_round_uses_effective_return_lead():
    now = 2_000_000
    ns = make_ns(now)
    redmi = {"room": "琦儿", "prize": "红米Redmi14C", "draw": now + 179}
    iphone = {"room": "彩虹夫妇", "prize": "iPhone17", "draw": now + 179}
    ns["queue"] = [redmi]
    assert ns["known_far_round"]("琦儿", now) is True
    redmi["draw"] = now + 119
    assert ns["known_far_round"]("琦儿", now) is False
    ns["queue"] = [iphone]
    assert ns["known_far_round"]("彩虹夫妇", now) is False
    print("PASS: same-room patrol de-dup uses per-round effective return lead")


def test_peer_claim_release_and_exceptions():
    now = 2_000_000
    ns = make_ns(now)
    q = {"room": "琦儿", "prize": "红米Redmi14C", "draw": now + 119, "followed_known": True}
    peer = {"owner": "xiaomi"}
    state = {"claimed": True}
    claimed_fn = lambda _rk, _room, _draw, _peer, _now: state["claimed"]

    ns["queue"] = [q]
    blocked, nxt, delta = ns["patrol_deadline"](ns["queue"], now, 180, peer=peer, peer_claimed_fn=claimed_fn)
    assert not blocked and nxt is None and delta is None
    assert ns["queue"] == [q], "peer claim must never delete the local queue item"

    state["claimed"] = False  # peer releases/claim expires; takeover becomes eligible
    blocked, nxt, delta = ns["patrol_deadline"](ns["queue"], now, 180, peer=peer, peer_claimed_fn=claimed_fn)
    assert blocked and nxt is q and delta == -1

    # Named/user reminders preserve the old bypass of peer claims and low-value gate.
    named = dict(q, draw=now + 179, shared_from="user")
    state["claimed"] = True
    blocked, nxt, delta = ns["patrol_deadline"]([named], now, 180, peer=peer, peer_claimed_fn=claimed_fn)
    assert blocked and nxt is named and delta == -1

    double_round = dict(q, room="贾乃亮", draw=now + 100)
    blocked, nxt, delta = ns["patrol_deadline"]([double_round], now, 180,
                                                peer=peer, peer_claimed_fn=claimed_fn)
    assert blocked and nxt is double_round and delta == -20  # 双守只在<=100秒放行

    # Recovery guards keep the pre-existing low-value-gate/lead exception.
    recovery = dict(q, draw=now + 179, _recover_guard=True)
    blocked, nxt, delta = ns["patrol_deadline"]([recovery], now, 180, peer=peer, peer_claimed_fn=claimed_fn)
    assert blocked and nxt is recovery and delta == -1  # picker对续守轮先于peer_claim判断

    retry = dict(iphone_round(now), _claim_retry_at=now + 10)
    assert ns["patrol_deadline"]([retry], now, 180, peer_claimed_fn=lambda *a: False) == (False, None, None)
    not_followed = dict(iphone_round(now), followed_known=False)
    assert ns["patrol_deadline"]([not_followed], now, 180, peer_claimed_fn=lambda *a: False) == (False, None, None)
    print("PASS: peer-claimed round resumes patrol and remains queued; release takeover; user/recovery exceptions; retry/follow filters")


def iphone_round(now):
    return {"room": "彩虹夫妇", "prize": "iPhone17", "draw": now + 180, "followed_known": True}



def test_patrol_refreshes_peer_claim_snapshot():
    now = 2_000_000
    ns = make_ns(now)
    clock = {"now": now}
    ns["time"] = types.SimpleNamespace(time=lambda: clock["now"], sleep=lambda s: None)
    peer = {"ts": now, "claims": [{"room": "琦儿", "draw": now + 119, "protected": True}], "guard": None}
    state = {"peer": peer}
    def peer_of(snapshot, device_id):
        assert device_id == "huawei"
        return "xiaomi", snapshot.get("peer")
    def peer_claimed(_rk, room, draw, fresh_peer, at):
        if not fresh_peer or at - fresh_peer.get("ts", 0) > 120:
            return False
        return any(x.get("room") == room and abs(x.get("draw", 0) - draw) < 90
                   and (x.get("protected") or x.get("draw", 0) > at)
                   for x in fresh_peer.get("claims", []))
    ns["COORD"] = types.SimpleNamespace(read_state=lambda: dict(state), peer_of=peer_of,
                                        peer_claimed=peer_claimed)
    ns["queue"] = [{"room": "琦儿", "prize": "红米Redmi14C", "draw": now + 119,
                    "followed_known": True}]
    assert ns["COORD_PEER"][0] is None
    stopped, nxt = ns["patrol_must_stop"]()
    assert stopped is False and nxt is None
    assert ns["COORD_PEER"][0] is peer, "巡房判断必须读到对方最新认领"

    # Peer releases/expires the claim; after the 1s refresh interval, local patrol can take over.
    state["peer"] = {"ts": now + 2, "claims": [], "guard": None}
    clock["now"] = now + 2
    stopped, nxt = ns["patrol_must_stop"]()
    assert stopped is True and nxt is ns["queue"][0]
    print("PASS: patrol refreshes peer claim/release snapshot before cutoff decisions")

def test_five_minute_gate_and_return_picker():
    now = 2_000_000
    ns = make_ns(now)
    redmi = {"room": "琦儿", "prize": "红米Redmi14C", "draw": now + 119, "followed_known": True}
    for offset, expected in ((300, False), (301, True)):
        top = {"room": "高芋芋", "prize": "iPhone17", "draw": now + offset, "followed_known": True}
        ok, _why, _near = ns["xiaomi_low_value_gate"]("红米Redmi14C", 119, [top], now, "琦儿")
        assert ok is expected, (offset, ok)

    # Effective return lead is capped for Redmi, but not for named/recovery rounds.
    assert ns["pick_queue"]([dict(redmi, draw=now + 121)], now, 180) is None
    assert ns["pick_queue"]([dict(redmi, draw=now + 120)], now, 180)["room"] == "琦儿"
    assert ns["pick_queue"]([dict(redmi, draw=now + 179, shared_from="user")], now, 180)["room"] == "琦儿"
    assert ns["pick_queue"]([dict(redmi, draw=now + 179, _recover_guard=True)], now, 180)["room"] == "琦儿"
    print("PASS: 300-second top-round gate unchanged; low-value return lead 120; named/recovery preserved")


def test_wait_loop_sleeps_and_rechecks_at_most_two_seconds():
    now = 2_000_000

    class FakeTime:
        def __init__(self):
            self.value = now
            self.sleeps = []
        def time(self):
            return self.value
        def sleep(self, seconds):
            assert 0 < seconds <= 2, seconds
            self.sleeps.append(seconds)
            self.value += seconds

    fake = FakeTime()
    ns = make_ns(now)
    ns["time"] = fake
    q = {"room": "琦儿", "prize": "红米Redmi14C", "draw": now + 160, "followed_known": True}
    ns["queue"] = [q]
    counts = {"imports": 0}
    ns["import_user_queue"] = lambda: counts.__setitem__("imports", counts["imports"] + 1)
    # Original function is recompiled after the import stub is installed.
    load_functions(("wait_for_patrol_queue",), ns)
    due = ns["wait_for_patrol_queue"](60)
    assert due is True
    assert counts["imports"] < 100, counts
    assert len(fake.sleeps) < 100, len(fake.sleeps)
    assert max(fake.sleeps) <= 2
    print(f"PASS: 60-second wait used {len(fake.sleeps)} sleeps/{counts['imports']} imports (≤2s polling, <100 calls)")


def test_user_queue_atomic_handoff_and_retry():
    now = real_time.time()
    with tempfile.TemporaryDirectory() as td:
        user_path = os.path.join(td, "user_queue.json")
        queue = []
        saved = {"ok": True}
        writes_after_handoff = {"enabled": True}
        new_item = {"room": "新提醒房", "prize": "iPhone17", "draw": now + 900, "found_at": "new"}

        def replace_and_concurrently_write(src, dst):
            os.replace(src, dst)
            if src == user_path and writes_after_handoff["enabled"]:
                writes_after_handoff["enabled"] = False
                with open(user_path, "w", encoding="utf-8") as f:
                    json.dump([new_item], f, ensure_ascii=False)

        os_ns = types.SimpleNamespace(path=os.path, replace=replace_and_concurrently_write,
                                      exists=os.path.exists, remove=os.remove, basename=os.path.basename)
        ns = {
            "json": json, "os": os_ns, "Path": pathlib.Path, "uuid": uuid,
            "threading": threading, "time": real_time, "STATE_DIR": td,
            "_USER_QUEUE_IMPORT_LOCK": threading.Lock(), "_BIZ_ALERTED": {},
            "queue": queue, "canon_room": lambda x: str(x or "").strip(),
            "is_followed": lambda _room: True, "alog": lambda *a, **k: None,
            "iso": lambda x=None: str(x),
        }
        def save_queue():
            if not saved["ok"]:
                return False
            saved["snapshot"] = [dict(x) for x in queue]
            return True
        ns["save_queue"] = save_queue
        load_functions(("import_user_queue",), ns)

        first_item = {"room": "原提醒房", "prize": "iPhone17", "draw": now + 600, "found_at": "old"}
        with open(user_path, "w", encoding="utf-8") as f:
            json.dump([first_item], f, ensure_ascii=False)
        assert ns["import_user_queue"]() == 1
        assert [q["room"] for q in queue] == ["原提醒房"]
        assert os.path.exists(user_path), "new write after atomic rename must remain at the original path"
        assert ns["import_user_queue"]() == 1
        assert {q["room"] for q in queue} == {"原提醒房", "新提醒房"}
        assert not os.path.exists(user_path)

        # Failed queue persistence leaves the processing snapshot for a later retry.
        fail_item = {"room": "待重试提醒", "prize": "iPhone17", "draw": now + 1200, "found_at": "retry"}
        with open(user_path, "w", encoding="utf-8") as f:
            json.dump([fail_item], f, ensure_ascii=False)
        saved["ok"] = False
        assert ns["import_user_queue"]() == 1
        processing = list(pathlib.Path(td).glob("user_queue.json.processing-*"))
        assert len(processing) == 1 and processing[0].exists()
        saved["ok"] = True
        assert ns["import_user_queue"]() == 0  # already in memory; retry persists then consumes
        assert not list(pathlib.Path(td).glob("user_queue.json.processing-*"))
        assert len([q for q in queue if q["room"] == "待重试提醒"]) == 1
    print("PASS: concurrent new reminder survives handoff; failed save retains snapshot and retries without duplication")


def test_write_status_uses_atomic_commit():
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "status-now.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"old": True}, f)
        ns = {
            "os": os, "json": json, "uuid": uuid, "Path": pathlib.Path,
            "_state_fault": lambda *a, **k: None,
            "STATE_DIR": td, "DEVICE_LOCK": None, "coord_publish": lambda doing="": None,
            "iso": lambda: "2026-12-24T18:00:00+08:00", "GUARD": None,
            "queue_str": lambda: "none", "queue": [], "COORD_SHADOW": [], "stats": {},
            "CFG": {"mode": "live"}, "CODE_VER": "edb39b32",
        }
        load_functions(("_commit", "write_status"), ns)
        ns["write_status"]("房间", "巡房", "状态正常")
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        assert data["room"] == "房间" and data["doing"] == "巡房" and data["code_ver"] == "edb39b32"
        assert not list(pathlib.Path(td).glob("status-now.json.*.tmp"))
        fn = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == "write_status")
        calls = [n.func.id for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
        assert "_commit" in calls and "open" not in calls

        # If atomic replacement fails, existing status remains intact; no truncate fallback.
        fail_path = os.path.join(td, "status-fail.json")
        with open(fail_path, "w", encoding="utf-8") as f:
            json.dump({"old": "intact"}, f)
        def denied_replace(_src, _dst):
            raise PermissionError("simulated sharing violation")
        fail_ns = {
            "os": types.SimpleNamespace(replace=denied_replace, fsync=os.fsync),
            "json": json, "uuid": uuid, "Path": pathlib.Path,
            "_state_fault": lambda *a, **k: None,
        }
        load_functions(("_commit",), fail_ns)
        assert fail_ns["_commit"](fail_path, {"new": True}) is False
        with open(fail_path, encoding="utf-8") as f:
            assert json.load(f) == {"old": "intact"}
        assert not list(pathlib.Path(td).glob("status-fail.json.*.tmp"))
    print("PASS: status-now.json atomic commit; failed replace preserves old complete JSON")


if __name__ == "__main__":
    test_low_value_lead_boundaries_and_huawei_lead()
    test_known_far_round_uses_effective_return_lead()
    test_peer_claim_release_and_exceptions()
    test_patrol_refreshes_peer_claim_snapshot()
    test_five_minute_gate_and_return_picker()
    test_wait_loop_sleeps_and_rechecks_at_most_two_seconds()
    test_user_queue_atomic_handoff_and_retry()
    test_write_status_uses_atomic_commit()
    print("test_runner_patrol_queue PASS")
