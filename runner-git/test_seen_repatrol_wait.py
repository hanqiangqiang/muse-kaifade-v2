# -*- coding: utf-8 -*-
"""Regression: seen rooms must re-patrol, not sleep until cooldown expiry.

2027-01-02 20:22 incident: patrol round started 20:14:58, seen=2
(彩虹夫妇/唐艺), deferred=1 (刘南希 non_iphone_this_hour until 21:00).
wait_cooldown full sleep was 2275s, bypassing the 600s round-stale
refresh and missing the ~20:35/20:50 rounds. Fix caps the wait at the
round-stale point when seen>0; seen=0 (all cooldown) keeps dot142
full sleep.
"""
import ast
import pathlib

SRC = pathlib.Path(__file__).with_name("runner.py").read_text(encoding="utf-8")
TREE = ast.parse(SRC)
NS = {}
for _name in ("_all_cooldown_wait_s", "_seen_repatrol_wait_s"):
    _node = next(n for n in TREE.body
                 if isinstance(n, ast.FunctionDef) and n.name == _name)
    exec(compile(ast.Module([_node], []), "runner.py", "exec"), NS)

cap = NS["_seen_repatrol_wait_s"]
full = NS["_all_cooldown_wait_s"]


def test_incident_seen2_deferred_to_hour():
    started = 1798892098.935352          # 20:14:58 round start
    now = started + 426                  # 20:22:04 wait start
    wait = full(1798894800.0, now, [])   # cooldown until 21:00
    assert wait > 2200
    assert cap(wait, 2, started, now) == 174.0   # wake at stale point


def test_all_cooldown_keeps_full_sleep():
    started = 1798892098.935352
    now = started + 426
    wait = full(1798894800.0, now, [])
    assert cap(wait, 0, started, now) == wait


def test_stale_passed_caps_60_not_tight_loop():
    started = 1798892098.935352
    assert cap(2275.0, 2, started, started + 900) == 60.0


def test_short_cooldown_unchanged_and_queue_bound_first():
    started = 1798892098.935352
    now = started + 426
    assert cap(30.0, 2, started, now) == 30.0
    # queue return bound is applied by _all_cooldown_wait_s before cap
    assert full(1798894800.0, now, [now + 300]) == 120.0


if __name__ == "__main__":
    test_incident_seen2_deferred_to_hour()
    test_all_cooldown_keeps_full_sleep()
    test_stale_passed_caps_60_not_tight_loop()
    test_short_cooldown_unchanged_and_queue_bound_first()
    print("PASS test_seen_repatrol_wait")
