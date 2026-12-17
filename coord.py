# -*- coding: utf-8 -*-
"""双台协同(2026-12-16用户): 华为/小米数据互通分工, 不各抽各的。
共享状态 C:\\fudai-shared\\state.json, 文件锁+原子写+过期判定。纯函数decide可单测。
规则:
1 同批次对方已守: 有其他已知轮->我去别的; 无其他轮->双账号同守。
2 对方发现更近的iPhone/MacBook轮(早>=60秒, 360秒内开奖), 我当前轮更晚:
   两台都去近的(用户例: 小米5分钟/华为3分钟都去华为3分钟那个), 本轮记队列开奖后还能赶。
3 跨台撞时间: 我非iPhone/MacBook, 对方队列/守房有差<180秒iPhone/MacBook -> 让位。
4 对方守房长守: 我巡房发现共享队列; 对方队列空我有队列: 发现上报对方自动导入。
5 对方离线>180秒: 接管其未来队列轮。
6 查房去重: 对方120秒内刚查过的房我跳过(重点三人除外由调用方决定)。
7 刷视频错开: 对方10分钟内到期/正在刷, 我延后15分钟(逾期>20分钟不延)。
"""
import json, os, re, time

SHARED_DIR = r"C:\fudai-shared"
STATE_PATH = os.path.join(SHARED_DIR, "state.json")
LOCK_PATH = os.path.join(SHARED_DIR, "state.lock")
PEER_OFFLINE_S = 180

def _lock():
    os.makedirs(SHARED_DIR, exist_ok=True)
    f = open(LOCK_PATH, "a+")
    try:
        import msvcrt
        for _ in range(50):
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1); return f
            except OSError:
                time.sleep(0.1)
    except ImportError:
        pass
    return f

def _unlock(f):
    try:
        import msvcrt; msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    except Exception:
        pass
    try: f.close()
    except Exception: pass

def read_state():
    try:
        with open(STATE_PATH, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}

def publish(device_id, queue, guard, recent_checks, browse_due_at, doing="", intent=None):
    f = _lock()
    try:
        st = read_state()
        st[device_id] = {"ts": time.time(), "queue": list(queue or []),
                         "guard": guard, "recent_checks": dict(recent_checks or {}),
                         "browse_due_at": browse_due_at, "doing": doing, "intent": intent}
        tmp = STATE_PATH + f".tmp{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(st, fh, ensure_ascii=False)
        os.replace(tmp, STATE_PATH)
    except Exception:
        pass
    finally:
        _unlock(f)

def peer_of(state, device_id):
    for k, v in (state or {}).items():
        if k != device_id and isinstance(v, dict):
            return k, v
    return None, None

def peer_alive(peer, now):
    return bool(peer) and now - peer.get("ts", 0) <= PEER_OFFLINE_S

def _prio(prize):
    return 0 if re.search(r"iPhone|MacBook|苹果\s*(?:1[678]|Duo)", prize or "", re.I) else 1

def _same_batch(room_key, room, draw, other_room, other_draw):
    return room_key(room) == room_key(other_room or "") and abs(draw - (other_draw or 0)) < 90

def decide(room_key, room, prize, draw, my_queue, peer, now):
    """参加前协同判定。返回(action, detail, target_queue_entry或None)
    action: join / skip_other / redirect_near / yield_peer_iphone"""
    if not peer_alive(peer, now):
        return "join", "对方离线/无状态, 独立参加", None
    guard = peer.get("guard") or {}
    intent = peer.get("intent") or {}
    claim = guard or ({"room": intent.get("room"), "prize": intent.get("prize"),
                       "draw_epoch": intent.get("draw_epoch", 0)} if intent.get("room") else {})
    peer_queue = [q for q in peer.get("queue", []) if q.get("draw", 0) > now + 20]
    # 3 跨台撞时间让位
    if _prio(prize) == 1:
        for q in peer_queue + ([{"room": guard.get("room"), "prize": guard.get("prize"),
                                  "draw": guard.get("draw_epoch", 0)}] if guard else []):
            if _prio(q.get("prize")) == 0 and abs(q.get("draw", 0) - draw) < 180 \
               and not _same_batch(room_key, room, draw, q.get("room"), q.get("draw")):
                return "yield_peer_iphone", f"对方有撞时间iPhone/MacBook轮{q.get('room')}, 本轮让位", q
    # 1 同批次对方已守
    if claim and _same_batch(room_key, room, draw, claim.get("room"), claim.get("draw_epoch")):
        others = [q for q in list(my_queue or []) + peer_queue
                  if not _same_batch(room_key, room, draw, q.get("room"), q.get("draw"))
                  and q.get("draw", 0) - now <= 900]
        if others:
            return "skip_other", f"对方已认领/守同批次, 另有{len(others)}轮已知, 我去别的轮", \
                   min(others, key=lambda q: (_prio(q.get("prize")), q["draw"]))
        return "join", "对方已认领/守同批次且无其他已知轮, 双账号同守", None
    # 2 对方更近的高优先轮: 两台都去近的
    if _prio(prize) == 0:
        near = [q for q in peer_queue
                if _prio(q.get("prize")) == 0 and draw - q["draw"] >= 60
                and q["draw"] - now <= 360 and q["draw"] - now > 45
                and not _same_batch(room_key, room, draw, q.get("room"), q.get("draw"))]
        if near:
            q = min(near, key=lambda x: x["draw"])
            return "redirect_near", f"对方发现更近iPhone/MacBook轮{q.get('room')}早{int(draw-q['draw'])}秒, 两台都去近的, 本轮记队列", q
    return "join", "无协同冲突", None

def import_peer_queue(room_key, my_queue, peer, now, takeover=False, seen=None, known=None):
    """共享发现/离线接管: 返回应导入的对方队列条目(去重)。"""
    if not peer:
        return []
    if not takeover and not peer_alive(peer, now):
        return []
    out = []
    for q in peer.get("queue", []):
        if q.get("draw", 0) <= now + (60 if takeover else 20):
            continue
        if known is not None and not known(q.get("room", "")):
            continue  # 本账号未关注该主播: 共享队列返房在列表找不到(2026-12-17孙铱实测浪费41秒), 不导入
        batch = (room_key(q.get("room", "")), int(q["draw"]))
        if seen is not None and batch in seen:
            continue  # already imported/handled once; re-import after miss caused 2026-12-16 tight loop
        if any(room_key(m.get("room", "")) == room_key(q.get("room", ""))
               and abs(m.get("draw", 0) - q["draw"]) < 90 for m in my_queue):
            continue
        out.append({"room": q.get("room"), "prize": q.get("prize"), "draw": q["draw"],
                    "found_at": q.get("found_at"), "shared_from": "peer_takeover" if takeover else "peer"})
        if seen is not None:
            seen.add(batch)
    return out

def peer_recently_checked(room_key, room, peer, now, within=120):
    if not peer_alive(peer, now):
        return False
    for name, ts in (peer.get("recent_checks") or {}).items():
        if room_key(name) == room_key(room) and now - ts < within:
            return True
    return False

def browse_stagger(peer, now, my_due_at):
    """对方5分钟内到期/正在刷且我未逾期>20分钟 -> 延后到对方到期+5分钟(2026-12-17: 原10分钟窗+15分钟延后使小米06:36刷后被推到08:01, 间隔85分钟超70分钟上限; 到期差>5分钟本已错开不延后)。"""
    if not peer_alive(peer, now):
        return None
    if now - my_due_at > 1200:
        return None
    if "刷视频" in (peer.get("doing") or ""):
        return now + 300
    pd = peer.get("browse_due_at") or 0
    if pd and abs(pd - my_due_at) < 300:
        return max(my_due_at, pd) + 300
    return None


def peer_claim(peer):
    """对方当前认领(守房优先, 其次进房/等参加意图), 供开奖前预分工。"""
    if not peer:
        return None
    g = peer.get("guard") or {}
    if g.get("room"):
        return {"room": g.get("room"), "prize": g.get("prize"), "draw": g.get("draw_epoch", 0)}
    i = peer.get("intent") or {}
    if i.get("room") and i.get("draw_epoch"):
        return {"room": i.get("room"), "prize": i.get("prize"), "draw": i.get("draw_epoch", 0)}
    return None
