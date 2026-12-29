# -*- coding: utf-8 -*-
"""名字不要求一字不差(2026-12-29用户定): 关注郭小胖, 读到郭小/小胖
都算; 防误认: 片段至少2字且至少占关注名一半, 小小101读到小小不算。"""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import coord, entry

FOL = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                  "config.json"), encoding="utf-8"))["followed_rooms"]

def followed(t):
    return coord.followed_known(lambda x: x, t, FOL)

def test_partial_name_hits():
    assert followed("郭小") is True
    assert followed("小胖") is True
    assert followed("郭小29日") is True
    assert followed("小胖29日…") is True

def test_partial_name_no_false_hit():
    assert followed("郭") is False
    assert followed("小小") is False
    assert followed("小小伞叶黄素专场") is False
    assert followed("国岳同款店") is False

def test_full_and_dated_titles():
    assert followed("小小101") is True
    assert followed("郭小胖29日.…") is True
    assert followed("琦儿29号8...") is True
    assert followed("王一楠-29L.") is True
    assert followed("马帅归来|29号9点得.") is True

def test_keyword_name_match():
    assert entry.keyword_name_match("郭小", "郭小胖")
    assert entry.keyword_name_match("小胖", "郭小胖")
    assert not entry.keyword_name_match("小小", "小小101")
    assert not entry.keyword_name_match("小小伞叶黄素专场", "小小101")
    assert entry.keyword_name_match("郭小29日", "郭小胖")

if __name__ == "__main__":
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_"):
            fn(); print(name, "OK")
