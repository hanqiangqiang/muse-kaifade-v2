#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""巡房重复日志节流候选（2026-12-20 Gemini 三件之二，未部署）。

背景（原始日志实测）：2026-12-19 23 时 actions 共 48,810 行，其中
「队列X距返房时刻N秒, 不新开巡房等M秒返房」同秒同文重复额外
47,719 行，集中在 23:15/23:19-20/23:31-32/23:45-46/23:55-56
几个分钟内以约 180 行/秒刷出。其余小时约 500 行。

设计：
- alog 写入前先问 throttle：同一 (room, action, 归一化 result) 在
  窗口内只放行第一条，后续只计数；窗口到期或 flush 时补一条
  摘要（action=日志节流摘要，带 suppressed 次数、首末时间、样例原文），
  计数不丢、高频本身可见，不掩盖报错。
- 归一化只把 result 里的数字串换成 #（倒计时秒数变化不算新消息）；
  含异常/告警/失败/错误/超时字样的消息窗口缩短到 error_window_s，
  且归一化保留数字（不同错误码/秒数算不同消息），摘要照常补发。
- 节流只决定「写不写 actions 日志和 stdout」，不决定业务动作；
  调用方对被节流的调用仍应更新 status 心跳（见 alog-patch.md），
  避免状态停更被探活误报。
- 纯内存状态：进程重启后计数清零，重启前未补发的摘要会丢；
  因此窗口不宜太长（默认 60 秒），且 alog 在关键动作
  （参加/确认/守房/返房/告警）前应先 flush 补摘要。
"""
import re
import time

ERROR_WORDS = ("异常", "告警", "失败", "错误", "超时", "error", "fail")
# 关键证据动作永不节流：参加/确认/开奖/返房/用户提醒/告警逐条留痕。
NEVER_THROTTLE = {"参加", "确认", "守房/开奖", "返房", "用户提醒",
                  "业务告警", "参加决策", "队列取舍", "轮次汇总",
                  "参加成功截图", "守房截图未确认"}
_DIGITS = re.compile(r"\d+(?:\.\d+)?")


def _is_error(action, result):
    text = f"{action} {result}".lower()
    return any(w in text for w in ERROR_WORDS)


def make_key(room, action, result):
    result = str(result)
    if _is_error(action, result):
        return (room, action, result)
    return (room, action, _DIGITS.sub("#", result))


class LogThrottle:
    def __init__(self, window_s=60.0, error_window_s=10.0, clock=time.time):
        self.window_s = float(window_s)
        self.error_window_s = float(error_window_s)
        self.clock = clock
        self._seen = {}  # key -> {first,last,count,sample_room,sample_action,sample_result,error}

    def _window(self, error):
        return self.error_window_s if error else self.window_s

    def _summary(self, key, st):
        return {
            "room": st["sample_room"],
            "action": "日志节流摘要",
            "result": (
                f"同类日志节流: {st['sample_action']}「{st['sample_result']}」"
                f"窗口内重复 {st['count']} 次未逐条记录"
            ),
            "suppressed": st["count"],
            "first_ts": st["first"],
            "last_ts": st["last"],
            "sample_action": st["sample_action"],
            "sample_result": st["sample_result"],
            "error_class": st["error"],
        }

    def check(self, room, action, result, now=None):
        """返回 (emit, summaries)：emit=本条是否逐条写日志；
        summaries=已到期需先补发的摘要列表（调用方逐条写入）。"""
        now = self.clock() if now is None else now
        summaries = self._expire(now)
        if action in NEVER_THROTTLE:
            return True, summaries
        error = _is_error(action, result)
        key = make_key(room, action, result)
        st = self._seen.get(key)
        if st is not None and now - st["first"] < self._window(error):
            st["count"] += 1
            st["last"] = now
            return False, summaries
        if st is not None:  # 已到期但 _expire 未清（同 key 续上新窗口）
            if st["count"]:
                summaries.append(self._summary(key, st))
            del self._seen[key]
        self._seen[key] = {
            "first": now, "last": now, "count": 0,
            "sample_room": room, "sample_action": action,
            "sample_result": str(result), "error": error,
        }
        return True, summaries

    def _expire(self, now):
        out = []
        for key, st in list(self._seen.items()):
            if now - st["first"] >= self._window(st["error"]):
                if st["count"]:
                    out.append(self._summary(key, st))
                del self._seen[key]
        return out

    def flush(self, now=None):
        """补发全部未发摘要（关键动作前/进程退出前调用）。"""
        now = self.clock() if now is None else now
        out = [self._summary(k, st) for k, st in self._seen.items() if st["count"]]
        self._seen.clear()
        return out
