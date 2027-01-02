# -*- coding: utf-8 -*-
"""双台协同(2026-12-16用户): 华为/小米数据互通分工, 不各抽各的。
共享状态 C:\\fudai-shared\\state.json, 文件锁+原子写+过期判定。纯函数decide可单测。
规则:
1 同批次对方已守: 有其他已知轮分工, 没别的轮双守(现行口径); 点名轮/贾乃亮<=100秒恒双守。调度同批次<90秒近似, 删除/释放仍精确键/token。
2 对方发现更近的iPhone/MacBook轮(早>=60秒, 360秒内开奖), 我当前轮更晚:
   两台都去近的(用户例: 小米5分钟/华为3分钟都去华为3分钟那个), 本轮记队列开奖后还能赶。
3 跨台撞时间: 我非iPhone/MacBook, 对方队列/守房有差<180秒iPhone/MacBook -> 让位。
4 对方守房长守: 我巡房发现共享队列; 对方队列空我有队列: 发现上报对方自动导入。
5 对方离线>180秒: 接管其未来队列轮。
6 查房去重: 对方120秒内刚查过的房我跳过(重点三人除外由调用方决定)。
7 刷视频错开: 对方10分钟内到期/正在刷, 我延后15分钟(逾期>20分钟不延)。
"""
try:
    import unified as _unified
except Exception:
    _unified=None
import json, os, re, sys, time
import uuid

SHARED_DIR = r"C:\fudai-shared"
STATE_PATH = os.path.join(SHARED_DIR, "state.json")
LOCK_PATH = os.path.join(SHARED_DIR, "state.lock")
PEER_OFFLINE_S = 180
HERE = os.path.dirname(os.path.abspath(__file__))

# --- batch开关: 与runner同名同读法 ---
# runner load_config: 默认batchN_enabled=False, 同目录config.json覆盖, CFG.get现读。
# coord被runner import, 每次调用现读同一config.json, 热切换即回滚; 读失败=关=旧行为。
# batch4=身份三态/精确匹配, batch5=调度排序/共享eligible+peer_claimed,
# batch6=巡房认领看清共享字段+去重120秒。
_MODS = {}
def _raw_config():
    try:
        with open(os.path.join(HERE, "config.json"), encoding="utf-8-sig") as f:
            cfg = json.load(f)
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}

def _batch_enabled(n):
    # Strict boolean only; "false" string is never truthy-on.
    return _raw_config().get("batch%d_enabled" % n, False) is True

def process_status(state_dir=None):
    """Batch0进程回报(coord被runner import, 无独立启动点): 实际路径/
    摘要/启动时间/有效开关; 给state_dir则原子写process-status-coord.json。"""
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    from config_check import process_status as _ps, write_process_status
    files = [os.path.abspath(__file__), "config_check.py"]
    if state_dir:
        return write_process_status(state_dir, "coord", files,
                                    raw_config=_raw_config())
    return _ps("coord", files, raw_config=_raw_config())

def _module(name, batch):
    """开关开且模块在同目录才返回; 关/缺失/导入失败=None, 调用方走旧行为。"""
    if not _batch_enabled(batch):
        return None
    if name not in _MODS:
        try:
            if HERE not in sys.path:
                sys.path.insert(0, HERE)
            _MODS[name] = __import__(name)
        except Exception as exc:
            raise RuntimeError("enabled module unavailable: " + name) from exc
    return _MODS[name]

def _dedup_within(within):
    """6.3: batch6开去重固定120秒(patrol.DEDUP_WITHIN_S), runner传300也压回120;
    关尊重调用方within(旧行为)。"""
    patrol = _module("patrol", 6)
    if patrol is not None:
        return patrol.DEDUP_WITHIN_S
    return within

def _lock(wait=True):
    os.makedirs(SHARED_DIR, exist_ok=True)
    f = open(LOCK_PATH, "a+")
    try:
        import msvcrt
        for _ in range(50 if wait else 1):
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1); return f
            except OSError:
                if wait:
                    time.sleep(0.1)
        f.close(); return None  # 锁超时明确失败, 不许无锁继续写(2026-12-17四家P0-2)
    except ImportError:
        return f  # 非Windows单测环境无msvcrt, 单进程测试可用

def _unlock(f):
    if f is None:
        return
    try:
        import msvcrt; msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    except Exception:
        pass
    try: f.close()
    except Exception: pass

def read_state():
    # 文件不存在=首次运行空状态; 文件存在但损坏/读失败绝不当空状态(Codex三轮:
    # 旧版return{}后认领把损坏文件覆盖成空, 对方认领/守房全丢可重复认领)。
    # 抛错由调用方拒绝认领/发布并保留原文件证据, 不覆盖。
    if not os.path.exists(STATE_PATH):
        return {}
    try:
        with open(STATE_PATH, encoding="utf-8") as fh:
            st = json.load(fh)
    except Exception as e:
        raise ValueError(f"state_corrupt:{e}")
    if not isinstance(st, dict):
        raise ValueError("state_corrupt:not_a_dict")
    return st

def _write_state(st):
    tmp = STATE_PATH + f".tmp{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(st, fh, ensure_ascii=False)
    os.replace(tmp, STATE_PATH)

def _merge_patrol_checks(existing, recent_checks, patrol_checks, device_id, now):
    """6.1共享字段: patrol_checks={房名:{claimed_at,seen_clear_at,deferred_at,
    expired,expired_at,result,device}}认领/看清/暂缓/失效分开记时。
    recent_checks(旧字段, 查房认领时刻)只映射为claimed_at, 不冒充看清;
    已有看清/暂缓记录不被后续普通publish冲掉; 1小时外旧记录清理。"""
    out = {}
    for room, rec in (existing or {}).items():
        if isinstance(rec, dict) and max(
                rec.get("claimed_at") or 0, rec.get("seen_clear_at") or 0,
                rec.get("deferred_at") or 0) > now - 3600:
            out[room] = dict(rec)
    for room, ts in (recent_checks or {}).items():
        rec = out.setdefault(room, {"device": device_id})
        if ts and ts > (rec.get("claimed_at") or 0) and \
                ts > (rec.get("seen_clear_at") or 0):
            rec["claimed_at"] = ts
            rec["expired"] = False
    for room, rec in (patrol_checks or {}).items():
        if not isinstance(rec, dict):
            continue
        cur = out.setdefault(room, {"device": device_id})
        for k in ("claimed_at", "seen_clear_at", "deferred_at",
                  "expired", "expired_at", "result", "device"):
            if rec.get(k) is not None:
                cur[k] = rec[k]
        cur.setdefault("device", device_id)
    return out

def publish(device_id, queue, guard, recent_checks, browse_due_at, doing="", nobag=None, prize_skips=None, patrol_checks=None, now=None):
    now = time.time() if now is None else now
    # Entry status is advisory. Never spend a tap slot waiting to publish it.
    f = _lock(wait=False) if doing == "进房" and _batch_enabled(4) else _lock()
    if f is None:
        return False
    try:
        st = read_state()
        mine = st.get(device_id) or {}
        claims = [c for c in mine.get("claims", [])
                  if c.get("protected") or c.get("draw", 0) > now - 600]
        queue_out = list(queue or [])
        if _module("schedule", 5) is not None:
            # 5批共享字段: 队列条目带eligible三态(未知=None不当未关注)+peer_claimed,
            # 供对方known_rounds组装; peer_claimed按当前共享状态对方认领/守房算。
            _pid, peer = peer_of(st, device_id)
            annotated = []
            for q in queue_out:
                q = dict(q)
                if "eligible" not in q:
                    q["eligible"] = q.get("followed_known")
                q["peer_claimed"] = bool(peer and peer_claimed(
                    lambda r: r, q.get("room"), q.get("draw"), peer, now))
                annotated.append(q)
            queue_out = annotated
        entry = {"ts": now, "queue": queue_out,
                 "guard": guard, "recent_checks": dict(recent_checks or {}),
                 "browse_due_at": browse_due_at, "doing": doing,
                 "claims": claims,
                 "nobag": {k: v for k, v in (nobag or {}).items() if v > now},
                 "prize_skips": {k: v for k, v in (prize_skips or {}).items() if v > now}}
        if _module("patrol", 6) is not None:
            entry["patrol_checks"] = _merge_patrol_checks(
                mine.get("patrol_checks"), recent_checks, patrol_checks,
                device_id, now)
        elif mine.get("patrol_checks"):
            entry["patrol_checks"] = mine["patrol_checks"]
        st[device_id] = entry
        _write_state(st); return True
    except Exception:
        return False
    finally:
        _unlock(f)

def _update_patrol_check(device_id, room_key, room, fields, now=None):
    """batch6开: 原子更新本台patrol_checks一间房(认领/看清/暂缓/失效分开)。
    关: 不写新字段返回False(旧行为只靠publish recent_checks)。"""
    if _module("patrol", 6) is None:
        return False
    now = time.time() if now is None else now
    f = _lock()
    if f is None:
        return False
    try:
        st = read_state()
        me = st.setdefault(device_id, {})
        checks = me.setdefault("patrol_checks", {})
        rec = checks.setdefault(room, {"device": device_id})
        rec.update(fields)
        rec["device"] = device_id
        if fields.get("seen_clear_at"):
            recent = me.setdefault("recent_checks", {})
            recent[room] = fields["seen_clear_at"]
        me["ts"] = now
        _write_state(st)
        return True
    except Exception:
        return False
    finally:
        _unlock(f)

def mark_patrol_claimed(device_id, room_key, room, now=None):
    now = time.time() if now is None else now
    return _update_patrol_check(device_id, room_key, room,
                                {"claimed_at": now, "expired": False}, now)

def mark_patrol_seen_clear(device_id, room_key, room, result="", now=None):
    """对方看清并共享才算本台已看(6.1): seen_clear_at与认领时间分开。"""
    now = time.time() if now is None else now
    return _update_patrol_check(
        device_id, room_key, room,
        {"seen_clear_at": now, "result": result, "expired": False}, now)

def mark_patrol_deferred(device_id, room_key, room, result="", now=None):
    """暂缓不算已看、不挡对方(6.1/6.3)。"""
    now = time.time() if now is None else now
    return _update_patrol_check(
        device_id, room_key, room,
        {"deferred_at": now, "result": result}, now)

def expire_patrol_claim(device_id, room_key, room, now=None):
    """认领失效: 对方回待看, 不算已看。"""
    now = time.time() if now is None else now
    return _update_patrol_check(
        device_id, room_key, room,
        {"expired": True, "expired_at": now}, now)

def peer_patrol_state(room_key, room, peer, now):
    """对方一间房的巡房共享状态, 供runner PatrolChecklist.apply_peer:
    {kind: claimed/seen_clear/deferred/expired/None, claimed_at, seen_clear_at,
     deferred_at, result, claim_expires_at}。无patrol_checks时recent_checks按认领。"""
    base = {"kind": None, "claimed_at": 0, "seen_clear_at": 0,
            "deferred_at": 0, "result": "", "claim_expires_at": 0}
    if not peer:
        return base
    rec = None
    for name, r in (peer.get("patrol_checks") or {}).items():
        if room_key(name) == room_key(room) and isinstance(r, dict):
            rec = r; break
    if rec is None:
        for name, ts in (peer.get("recent_checks") or {}).items():
            if room_key(name) == room_key(room):
                rec = {"claimed_at": ts}; break
    if not rec:
        return base
    claimed = rec.get("claimed_at") or 0
    seen = rec.get("seen_clear_at") or 0
    deferred = rec.get("deferred_at") or 0
    out = dict(base, claimed_at=claimed, seen_clear_at=seen,
               deferred_at=deferred, result=rec.get("result") or "",
               claim_expires_at=claimed + 120 if claimed else 0)
    if seen and seen >= claimed and seen >= deferred:
        # 120秒有效期按看清时刻: 过期看清不算已看, 重回待看
        out["kind"] = "seen_clear" if now - seen < 120 else "stale_seen_clear"
    elif rec.get("expired"):
        out["kind"] = "expired"
    elif deferred and deferred > claimed:
        out["kind"] = "deferred"
    elif claimed:
        out["kind"] = "expired" if now >= claimed + 120 else "claimed"
    return out

def peer_of(state, device_id):
    for k in ("huawei", "xiaomi"):
        v = (state or {}).get(k)
        if k != device_id and isinstance(v, dict):
            return k, v
    return None, None

def peer_alive(peer, now):
    return bool(peer) and now - peer.get("ts", 0) <= PEER_OFFLINE_S

def takeover_min_s(device_id):
    """接手门槛分手机(用户2026-12-21 17:43定, 覆盖60->20秒):
    按接手那台算, 还剩>=门槛才赶过去参加, 不到不赶准备下一轮。
    小米40秒(12-18实测中位参加约23秒), 华为75秒(含确认约75秒)。
    未知设备按华为75保守。"""
    return 40 if str(device_id or "").lower() == "xiaomi" else 75

_ACCESSORY_RE = re.compile(r"(?:iPhone|iPad|MacBook|华为|小米|苹果|红米|Redmi|OPPO|vivo|三星|Samsung|荣耀|一加|OnePlus|真我|realme)[^，。；]{0,24}?(?:手机壳|保护壳|保护套|耳机|手环|充电器|数据线|钢化膜|支架|表带)", re.I)
def _prio(prize):
    # prize_rules内联(不新增模块, 双台少一个落盘依赖): 与runner._ACCESSORY_RE同一正则,
    # 配件段不算iPhone级(iPhone17ProMax手机壳/iPad保护壳/小米手环曾进参加)。
    # 2026-12-21用户定顺序: iPhone(0) > MacBook(1) > 其他手机(2), 与runner.prize_priority一致。
    p = _ACCESSORY_RE.sub("", prize or "")
    if re.search(r"iPhone|苹果\s*(?:1[678]|Duo)", p, re.I): return 0
    if re.search(r"MacBook", p, re.I): return 1
    return 2

def _same_batch(room_key, room, draw, other_room, other_draw):
    """调度层同批次近似: 同房(core变体归一)且开奖差<90秒。
    只用于decide/peer_claimed/pick_divided分工判定; 认领复用/删除/释放
    仍走精确claim_key/token/draw(_change_claim), 不用本函数猜轮。"""
    if not draw or not other_draw:
        return False
    return core_match(room, other_room) and abs(draw - other_draw) < 90

def decide(room_key, room, prize, draw, my_queue, peer, now, can_join=None, double_room=False, user_round=False, my_device=None):
    """参加前协同判定。返回(action, detail, target_queue_entry或None)
    action: join / skip_other / redirect_near / yield_peer_iphone"""
    if not peer_alive(peer, now):
        return "join", "对方离线/无状态, 独立参加", None
    guard = peer.get("guard") or {}
    _sched = _module("schedule", 5)
    if _sched is not None:
        # 统一取有效队列+认领+守房轮(对方只剩认领/守房不漏),
        # 按本账号资格过滤在调用方can_join/eligible三态完成。
        peer_queue = _sched.unified_known_rounds(
            peer.get("queue", []), peer.get("claims", []), guard, now)
    else:
        peer_queue = [q for q in peer.get("queue", []) if q.get("draw", 0) > now + 20]
    # 接手对方未认领轮按本机门槛: 不到门槛不让位/不改道去赶(用户2026-12-21)
    _takeable = [q for q in peer_queue if q.get("draw", 0) - now >= takeover_min_s(my_device)]
    # 3 跨台撞时间让位(Codex四轮: 对方已守/已认领的不同轮是对方在处理,
    # 不是本机取舍, 不得挡本机可参加轮; 16:28华为刘媛媛红米剩123秒被
    # 小米已守陈三废iPhone挡退房, 59秒后重找只剩64秒。本机未关注接不了的
    # 轮同样不挡。只剩对方队列里未认领且本机能接的iPhone轮才让位去接)
    if not user_round and _prio(prize) >= 1:
        for q in _takeable:
            _both = (_sched is not None and _sched.both_feasible(
                {"draw": min(draw, q.get("draw", 0))},
                {"draw": max(draw, q.get("draw", 0))}))
            if _both:
                continue  # 都赶得上先早轮, 不按奖品排序让位
            if _prio(q.get("prize")) < _prio(prize) and abs(q.get("draw", 0) - draw) < 180 \
               and not _same_batch(room_key, room, draw, q.get("room"), q.get("draw")) \
               and not peer_claimed(room_key, q.get("room"), q.get("draw"), peer, now) \
               and (can_join is None or can_join(q.get("room"))):
                return "yield_peer_iphone", f"对方队列有未认领撞时间更高档轮(iPhone>MacBook>其他){q.get('room')}且本机可接, 本轮让位", q
    # 1 同批次对方已守
    if user_round or (double_room and strict_room_key(room) == "贾乃亮" and 0 < draw - now <= 100):
        return "join", "白名单双账号同轮都参加(用户2026-12-18)", None
    if guard and _same_batch(room_key, room, draw, guard.get("room"), guard.get("draw_epoch")):
        if draw - now > 180:
            return ("join" if (_unified.claim_decision(True,draw-now)=="participate" if _unified else True) else "skip"), "统一方案双台都参加,不因对方已守退出", None
        others = [q for q in list(my_queue or []) + peer_queue
                  if not _same_batch(room_key, room, draw, q.get("room"), q.get("draw"))
                  and now + 20 < q.get("draw", 0) <= now + 900]
        if others:
            return "join", "统一方案双台都参加,另有轮也不退出本轮", None
        return "join", "对方已守同批次且无其他已知轮, 双账号同守", None
    # 2 对方更近的高优先轮: 两台都去近的
    if _prio(prize) <= 1:
        near = [q for q in _takeable
                if _prio(q.get("prize")) <= 1 and (_prio(q.get("prize")) <= _prio(prize) or draw - q["draw"] >= 180) and draw - q["draw"] >= 60
                and q["draw"] - now <= 360 and q["draw"] - now > 45
                and not _same_batch(room_key, room, draw, q.get("room"), q["draw"])
                and not peer_claimed(room_key, q.get("room"), q["draw"], peer, now)
                and (can_join is None or can_join(q.get("room")))]
        if near:
            q = min(near, key=lambda x: x["draw"])
            return "redirect_near", f"对方发现更近iPhone/MacBook轮{q.get('room')}早{int(draw-q['draw'])}秒, 两台都去近的, 本轮记队列", q
    return "join", "无协同冲突", None

def shadow_peer_queue(peer, now, followed_rooms=None, room_key=None):
    """对方队列只读影子(2026-12-17四家P0-1): 看得见不进可执行队列。
    batch5开: 条目带eligible三态(传followed_rooms按本账号算, 否则沿用条目
    eligible/followed_known, 都没有=None未知不当未关注)+peer_claimed(对方已认领
    仍挡红米让位, 不剔除)。"""
    if not peer:
        return []
    _sched = _module("schedule", 5)
    if _sched is not None:
        # 有效队列+认领+守房统一供给, 不再过滤剩余20秒内/只剩认领
        out = [dict(q, shadow=True) for q in _sched.unified_known_rounds(
            peer.get("queue", []), peer.get("claims", []),
            peer.get("guard"), now, room_key_fn=room_key)]
    else:
        out = [dict(q, shadow=True) for q in peer.get("queue", []) if q.get("draw", 0) > now + 20]
    if _sched is not None:
        rk = room_key or (lambda r: r)
        for q in out:
            if followed_rooms is not None:
                q["eligible"] = followed_known(rk, q.get("room"), followed_rooms)
            elif "eligible" not in q:
                q["eligible"] = q.get("followed_known")
            q["peer_claimed"] = bool(q.get("peer_claimed") or peer_claimed(
                rk, q.get("room"), q.get("draw"), peer, now))
    return out

def import_peer_queue(room_key, my_queue, peer, now, takeover=False, seen=None, followed_rooms=None, device_id=None):
    """仅离线接管才把对方队列变可执行; 在线共享只进影子, 不复制执行权。"""
    if not peer or not takeover:
        return []
    out = []
    for q in peer.get("queue", []):
        if q.get("draw", 0) - now < takeover_min_s(device_id):
            continue  # 接手门槛分手机: 小米>=40秒/华为>=75秒才接(用户2026-12-21)
        batch = (room_key(q.get("room", "")), int(q["draw"]))
        if seen is not None and batch in seen:
            continue  # already imported/handled once; re-import after miss caused 2026-12-16 tight loop
        if any(room_key(m.get("room", "")) == room_key(q.get("room", ""))
               and abs(m.get("draw", 0) - q["draw"]) < 90 for m in my_queue):
            continue
        fk = followed_known(room_key, q.get("room"), followed_rooms)
        entry = {"room": q.get("room"), "prize": q.get("prize"), "draw": q["draw"],
                 "found_at": q.get("found_at"), "shared_from": "peer_takeover" if takeover else "peer",
                 "followed_known": fk}
        if _module("schedule", 5) is not None:
            entry["eligible"] = fk
            entry["peer_claimed"] = bool(peer_claimed(
                room_key, q.get("room"), q["draw"], peer, now))
        out.append(entry)
        if seen is not None:
            seen.add(batch)
    return out

def peer_recently_checked(room_key, room, peer, now, within=120):
    # 对方离线/归还后仍用查房时间戳去重(2026-12-19双台共享审计), 时间戳有within过期
    if not peer:
        return False
    patrol = _module("patrol", 6)
    if patrol is not None:
        # 6.3: 去重固定120秒(runner传300也压回120), 认领/看清分开算龄,
        # 暂缓不挡, 认领失效不挡。用patrol.PeerDedup统一判定。
        within = patrol.DEDUP_WITHIN_S
        checks = peer.get("patrol_checks") or {}
        dedup = patrol.PeerDedup(within_s=within)
        matched = False
        for name, rec in checks.items():
            if room_key(name) != room_key(room) or not isinstance(rec, dict):
                continue
            matched = True
            key = room_key(room)
            if rec.get("claimed_at"):
                dedup.claim(key, "peer", rec["claimed_at"])
            if rec.get("seen_clear_at"):
                dedup.mark_seen_clear(key, "peer", rec["seen_clear_at"],
                                      rec.get("result") or "")
            if rec.get("deferred_at"):
                dedup.mark_deferred(key, "peer", rec["deferred_at"])
            if rec.get("expired"):
                dedup.expire_claim(key)
        if matched:
            # 认领后暂缓=对方已让出, 不挡(暂缓时刻晚于认领且未看清)
            st = peer_patrol_state(room_key, room, peer, now)
            if st["kind"] in ("deferred", "expired"):
                return False
            return dedup.peer_blocks(room_key(room), "self", now)
        # 无新字段的旧对方: recent_checks按认领时刻, 同样只挡120秒
        for name, ts in (peer.get("recent_checks") or {}).items():
            if room_key(name) == room_key(room) and now - ts < within:
                return True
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

# 参加资格严格键(Codex二轮): room_key前缀归一只做巡房去重/冷却, 不能做关注判定
# (国岳同款店曾被room_key归一成国岳误放行)。这里只剥日期/标点/人数/号数尾巴,
# 核心名+变体后缀放行(刘媛媛海参/贾乃亮早), 同款/旗舰/店类仿冒后缀拦截。
_FOLLOW_ALIAS = {"陈伯全能王": "陈伯", "宜婴红山茶花": "孙铱", "陈三废": "陈三废姐弟", "高眭眭": "高芋芋",
                 "白鸽搬新家了": "张白鸽", "巴图博谷": "巴图", "刘媛媛媛之有物": "刘媛媛",
                 "潮爸老刘间": "潮爸老刘", "潮爸老刘播时间": "潮爸老刘",
                 "潮爸老刘插时间": "潮爸老刘", "潮爸老刘播时": "潮爸老刘"}  # 2026-12-18用户确认变体允许, 实测样本精确别名
_FOLLOW_PREFIX_ALIAS = (("宜婴红山茶花", "孙铱"), ("遥发服装降温", "遥发服装"))
def strict_room_key(name):
    k = re.sub(r"^\d{1,2}月\d{1,2}日?", "", str(name or "").strip())
    k = re.sub(r"\d{1,2}月\d{1,2}.*$", "", k)
    k = re.sub(r"月\d{1,2}日.*$", "", k)  # 深夜徐老师月19日 -> 深夜徐老师
    k = re.sub(r"\d{1,2}日.*$", "", k)    # 郭小胖19日4块多 -> 郭小胖
    k = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", k).lower()
    k = re.sub(r"^\d{3,4}(?=[\u4e00-\u9fff])", "", k)  # 日期前缀变体1218·潮爸老刘, 后续仍须关注名精确匹配防仿冒
    # 受限变体(2026-12-18实测贾乃亮12.18早.): 规范名+日期数字+早/晚 才剥, 任意汉字后缀不剥防仿冒
    k = re.sub(r"^(.+?)(?:\d{1,2}月\d{1,2}日?|\d{3,4}|\d{1,2})(早|晚)$", r"\1", k) if re.search(r"\d(早|晚)$", k) else k
    k = re.sub(r"^(贾乃亮)\d{2,4}$", r"\1", k)  # 贾乃亮12.1...截断读法归一121/1218
    k = re.sub(r"\d+(?:\.\d+)?万$", "", k)
    k = re.sub(r"\d{1,2}号(?:数字|数码|数)?$", "", k)  # 国岳17号数字...截断后缀
    k = re.sub(r"(?<=[\u4e00-\u9fff])\d+$", "", k)
    k = re.sub(r"(?<=[\u4e00-\u9fff])[a-z]{1,2}$", "", k)
    if k in _FOLLOW_ALIAS:
        return _FOLLOW_ALIAS[k]
    for prefix, canon in _FOLLOW_PREFIX_ALIAS:
        if k.startswith(prefix) and re.fullmatch(r"[0-9号月日来]*", k[len(prefix):]):
            return canon
    return k
def _partial_name_match(frag, full):
    """读到关注名一部分也算对上(2026-12-29用户定: 郭小胖读到郭小
    或小胖都可以)。防误认: 片段至少2字、且至少占关注名一半
    (郭小胖3字读到2字算; 小小101共5字读到小小2字不算, 防小小伞
    误认); 单个字永不算。frag/full 均为已归一字符串。"""
    return (len(frag) >= 2 and len(frag) * 2 >= len(full)
            and frag in full)


def _core_suffix_ok(suffix):
    return bool(suffix) and "同款" not in suffix and "旗舰" not in suffix and not suffix.endswith("店")
def _exact_name(name):
    """4.2精确名: 只去首尾空白; 用户确认的精确别名全称归一到规范名
    (别名表是精确映射, 不是名称简化/子串匹配)。"""
    n = str(name or "").strip()
    return _FOLLOW_ALIAS.get(n, n)
def _exact_match(a, b):
    ea, eb = _exact_name(a), _exact_name(b)
    return bool(ea) and ea == eb
def core_match(candidate, target):
    """核心名变体匹配: 一方是另一方核心名+变体后缀(刘媛媛海参/贾乃亮早)即同房;
    同款/旗舰/店类仿冒后缀不匹配(国岳同款店)。关注/重点/双守/返房找房共用。
    2026-12-29实测修复: 列表标题/名片带日期后缀与截断是常态
    (琦儿29号8.../王一楠-29L/马帅归来|29号9点), 精确相等把已关注
    房全筛掉致巡房清单为空。恢复核心名命中: 完整关注名出现在
    标题/名片里即命中(用户规矩: 博主名关键字命中关注名单即对上),
    不简化关注名本身(小小101不被小小伞命中), 同款/旗舰/店仿冒后缀仍拦。"""
    ck = strict_room_key(candidate)
    # target/关注名本身不剥尾巴数字: 小小101剥成小小会被小小伞误命中
    tk = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", _exact_name(target)).lower()
    if not ck or not tk:
        return False
    if ck == tk:
        return True
    if len(tk) >= 2 and ck.startswith(tk):
        return _core_suffix_ok(ck[len(tk):])
    if len(tk) >= 2 and tk in ck:
        # 标题卡: 关注名不在开头(好来&郭小胖)也命中, 后缀仿冒仍拦
        suf = ck.split(tk, 1)[1]
        return not suf or _core_suffix_ok(suf)
    if len(ck) >= 2 and tk.startswith(ck):
        return _core_suffix_ok(tk[len(ck):])
    if _partial_name_match(ck, tk):
        return True
    for full, canon in _FOLLOW_ALIAS.items():
        for a, b in ((ck, tk), (tk, ck)):
            if canon == a and len(full) >= 2 and b.startswith(full) and _core_suffix_ok(b[len(full):]):
                return True
    return any(canon == ck and full.startswith(tk) and len(tk) >= 4
               for full, canon in _FOLLOW_ALIAS.items())
def followed_known(room_key, room, followed_rooms):
    """本账号是否已知关注该主播。followed_rooms为空=名单未知, fail-closed
    返回False不放行(Codex四轮: 空名单曾当不限制); 非空按严格键精确匹配
    (截断名: 读到的名字是关注全称的前缀且>=4字才放行)。
    三态: 名单空/缺失=None资格未知(不当未关注, 调用方hold不继续,
    也不当已关注放行); 非空名单核心名/关键字命中=True(见core_match
    2026-12-29修复说明), 不命中=False。"""
    if not followed_rooms:
        return None
    rk = strict_room_key(room)
    rn = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", _exact_name(room)).lower()
    for name in followed_rooms:
        # 关注名本身不剥尾巴数字(小小101≠小小), 只去标点+精确别名归一
        nk = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", _exact_name(name)).lower()
        if nk and (rk == nk or rn == nk
                   or (len(rn) > len(nk) and rn.startswith(nk)
                       and _core_suffix_ok(rn[len(nk):]))
                   or _partial_name_match(rk, nk)
                   or _partial_name_match(rn, nk)):
            return True
        # 核心名变体放行(2026-12-18): 关注核心名+任意变体后缀(刘媛媛海参/贾乃亮早/
        # 国岳17号数字)即放行; 同款/旗舰/店类仿冒后缀(国岳同款店)仍拦截
        if nk and len(nk) >= 2 and rk.startswith(nk) and _core_suffix_ok(rk[len(nk):]):
            return True
        if nk and len(nk) >= 2 and nk in rn:
            suf = rn.split(nk, 1)[1]
            if not suf or _core_suffix_ok(suf):
                return True
        if any(canon == nk and len(full) >= 2 and rk.startswith(full)
               and _core_suffix_ok(rk[len(full):]) for full, canon in _FOLLOW_ALIAS.items()):
            return True
        # 截断的账号全称(实测队列房名"刘媛媛·媛"): 是已知别名全称的前缀
        if len(rk) >= 4 and any(canon == nk and full.startswith(rk) for full, canon in _FOLLOW_ALIAS.items()):
            return True
    return False

def same_room_strict(candidate, target):
    """列表实际候选与队列目标是否同房(Codex三轮): 点击前那一行严格匹配,
    国岳同款店排在国岳前也不能点。候选截断(候选是目标前缀>=4字)放行;
    核心名+变体后缀放行, 同款/旗舰/店仿冒不放行; 别名全称/截断按严格键归一后相等放行。
    2026-12-29修复: 与core_match同口径, 标题带日期后缀/截断仍认同房,
    仿冒后缀不放行。"""
    if core_match(candidate, target):
        return True
    ck, tk = strict_room_key(candidate), strict_room_key(target)
    if ck and ck == tk:
        return True
    if len(ck) >= 4 and tk.startswith(ck):
        return True
    # 目标是别名全称截断(刘媛媛·媛), 候选是全称(刘媛媛·媛之有物->刘媛媛)
    return any(canon == ck and full.startswith(tk) and len(tk) >= 4
               for full, canon in _FOLLOW_ALIAS.items())

def publish_claim(device_id, room, draw, now=None):
    ok, _detail = try_join_claim(device_id, lambda r: r, room, draw, now=now)
    return ok

def try_scan_claim(device_id, room_key, room, within, now=None, bypass_peer_guard=False):
    """扫描认领按房原子认领(P0-3/P0-4): within秒内同房只许一台查。
    返回(ok, detail dict含owner/peer_age/within_used/reason)。锁失败明确拒绝。
    batch6开: within固定120秒(runner传300压回120), 对方认领/看清共享字段
    同样挡120秒(暂缓/失效不挡), 本台认领同步写patrol_checks.claimed_at。"""
    now = now or time.time(); rk = room_key(room or "")
    within = _dedup_within(within)
    f = _lock()
    if f is None:
        return False, {"reason": "lock_timeout", "owner": None, "peer_age": None, "within_used": within}
    try:
        st = read_state()
        scans = {k: v for k, v in (st.get("scan_claims") or {}).items()
                 if v.get("expires", 0) > now}
        cur = scans.get(rk)
        if cur and cur.get("owner") != device_id:
            return False, {"reason": "peer_scan_claim", "owner": cur.get("owner"),
                           "peer_age": round(now - cur.get("ts", now), 1), "within_used": within}
        # 对方recent_checks也在within内同样拒绝(兼容旧发布)
        peer_id, peer = peer_of(st, device_id)
        if peer_alive(peer, now) and not bypass_peer_guard:
            for cl in peer.get("claims", []):
                if room_key(cl.get("room", "")) == rk and cl.get("draw", 0) > now:
                    return False, {"reason": "peer_join_claim", "owner": peer_id,
                                   "peer_age": round(now - cl.get("ts", now), 1), "within_used": within}
            guard = peer.get("guard") or {}
            if guard and room_key(guard.get("room", "")) == rk:
                return False, {"reason": "peer_guard", "owner": peer_id,
                               "peer_age": round(now - peer.get("ts", now), 1), "within_used": within}
            if _module("patrol", 6) is not None:
                if peer_recently_checked(room_key, room, peer, now, within=within):
                    pst = peer_patrol_state(room_key, room, peer, now)
                    age = now - max(pst["claimed_at"], pst["seen_clear_at"])
                    return False, {"reason": "peer_recent_check", "owner": peer_id,
                                   "peer_age": round(age, 1), "within_used": within}
            else:
                for name, ts in (peer.get("recent_checks") or {}).items():
                    if room_key(name) == rk and now - ts < within:
                        return False, {"reason": "peer_recent_check", "owner": peer_id,
                                       "peer_age": round(now - ts, 1), "within_used": within}
        scans[rk] = {"owner": device_id, "room": room, "ts": now, "expires": now + within}
        st["scan_claims"] = scans
        me = st.get(device_id) or {}; me["ts"] = now; st[device_id] = me
        if _module("patrol", 6) is not None:
            checks = me.setdefault("patrol_checks", {})
            rec = checks.setdefault(room, {"device": device_id})
            rec.update({"claimed_at": now, "expired": False, "device": device_id})
        _write_state(st)
        return True, {"reason": "claimed", "owner": device_id, "peer_age": None, "within_used": within}
    except Exception as e:
        return False, {"reason": f"claim_error:{e}", "owner": None, "peer_age": None, "within_used": within}
    finally:
        _unlock(f)

def try_join_claim(device_id, room_key, room, draw, now=None, prefer_peer=False, account=None, allow_double=False, user_round=False, double_decided=False):
    """参加认领按(轮次,账号)原子认领(P0-3): 同账号同轮唯一; 默认单抽。
    双守放行: 用户点名/贾乃亮<=100秒, 或decide已判定对方守同批次且无其他
    已知轮(double_decided, 现行没别的轮双守口径; 单独allow_double不算)。
    复用只认原始开奖值。
    返回(ok, detail)。锁/读/写失败一律不算认领成功。"""
    now = now or time.time(); account = account or device_id
    f = _lock()
    if f is None:
        return False, {"reason": "lock_timeout", "owner": None, "peer_age": None}
    try:
        st = read_state()
        peer_id, peer = peer_of(st, device_id)
        peer_age = round(now - peer.get("ts", now), 1) if peer else None
        if draw <= now:
            return False, {"reason": "expired"}
        allow_double = allow_double and (user_round or double_decided or
                        (strict_room_key(room) == "贾乃亮" and draw - now <= 100))
        joins = {k: v for k, v in (st.get("join_claims") or {}).items()
                 if v.get("protected") or v.get("draw", 0) > now - 600}
        key = f"{room_key(room or '')}|{int(draw)}|{account}"
        old = joins.get(key)
        if old is None:
            # dot132: return claim draw .896 vs join .267 cross a second
            # boundary -> int keys differ, old key残留. Reuse own same
            # room/account claim within 90s under its original key.
            for _k, _v in joins.items():
                if (_v.get("owner") == device_id and _v.get("account") == account
                        and strict_room_key(_v.get("room")) == strict_room_key(room)
                        and abs(float(_v.get("draw") or 0) - float(draw)) <= 90
                        and _v.get("claim_token")):
                    old = _v; key = _k; break
        # 2026-12-29漏轮修: 返房认领与参加认领同台同轮, 页面倒计时重算
        # 开奖差几秒(<=90)是同一轮, 复用自己认领不算撞车; 自己protected
        # 同样复用。旧逻辑要求开奖浮点逐字相等, 小小101 20:31被自己挡下。
        if old and (old.get("claim_key") != key or old.get("owner") != device_id or old.get("account") != account
                    or not old.get("claim_token")
                    or abs(float(old.get("draw") or 0) - float(draw)) > 90
                    or strict_room_key(old.get("room")) != strict_room_key(room)):
            return False, {"reason": "claim_collision_or_protected"}
        for _k, other in joins.items():
            if old and _k == key:
                continue  # 自己本轮认领不挡自己参加
            if strict_room_key(other.get("room")) != strict_room_key(room):
                continue
            if other.get("protected") and (other.get("owner") == device_id or other.get("unknown")):
                return False, {"reason": "guard_active"}
            if other.get("owner") != device_id and not allow_double and (
                    abs((other.get("draw") or 0) - draw) < 90
                    and (other.get("protected") or other.get("draw", 0) > now)):
                return False, {"reason": "peer_claim"}
        guard = (peer or {}).get("guard") or {}
        if guard.get("state") == "unknown" and strict_room_key(guard.get("room")) == strict_room_key(room):
            return False, {"reason": "peer_unknown"}
        if peer_alive(peer, now) and not allow_double:
            # 对方刚进同房巡查(<60秒, 还没来得及参加认领): 我不重复返房, 保留队列稍后重试
            _sc = (st.get("scan_claims") or {}).get(room_key(room or ""))
            if _sc and _sc.get("owner") not in (None, device_id) and _sc.get("expires", 0) > now and now - _sc.get("ts", now) < 60:
                return False, {"reason": "peer_scan_claim", "owner": _sc.get("owner"), "peer_age": peer_age}
            if peer_claimed(room_key, room, draw, peer, now):
                return False, {"reason": "peer_join_claim_or_guard", "owner": peer_id, "peer_age": peer_age}
        token = old["claim_token"] if old else uuid.uuid4().hex
        # 复用保留原始开奖值, 释放/保护时与存档逐字对得上
        detail = {"claim_key": key, "claim_draw": old.get("draw", draw) if old else draw, "claim_token": token,
                  "account": account, "owner": device_id, "peer_age": peer_age}
        if old:
            return True, dict(detail, reason="reuse")
        joins[key] = dict(detail, room=room, draw=draw, ts=now)
        st["join_claims"] = joins
        me = st.setdefault(device_id, {})
        me.setdefault("claims", []).append(dict(joins[key]))
        me["ts"] = now
        _write_state(st)
        return True, dict(detail, reason="claimed")
    except Exception as e:
        return False, {"reason": f"claim_error:{e}", "owner": None, "peer_age": None}
    finally:
        _unlock(f)

def protect_join_claim(device_id, room_key, room, claim, guard_draw):
    return _change_claim(device_id, room_key, room, claim, "protect", guard_draw)

def release_join_claim(device_id, room_key, room, claim, reason="attempt_end", now=None):
    if reason not in ("attempt_end", "exception", "draw_cleanup", "result_popup"):
        return False
    return _change_claim(device_id, room_key, room, claim, reason, now=now)

def _change_claim(device_id, room_key, room, claim, op, guard_draw=0, now=None):
    """锁内比较键、代次、原开奖、账户、持有者。镜像不能单独授权删除。"""
    if not isinstance(claim, dict) or not claim.get("claim_token") or not claim.get("claim_key"):
        return False
    now = time.time() if now is None else now
    f = _lock()
    if f is None: return False
    try:
        st = read_state()
        me = st.get(device_id) or {}
        key = claim["claim_key"]
        v = (st.get("join_claims") or {}).get(key)
        def matches(x):
            return (x.get("owner") == device_id == claim.get("owner")
                    and x.get("account") == claim.get("account")
                    and x.get("claim_key") == key and x.get("claim_token") == claim["claim_token"]
                    and x.get("draw") == claim.get("claim_draw")
                    and strict_room_key(x.get("room")) == strict_room_key(room))
        if not v or not matches(v): return False
        mirrors = me.get("claims", [])
        if op == "protect":
            for x in [v] + [x for x in mirrors if matches(x)]:
                x.update(protected=True, unknown=not guard_draw, guard_draw=guard_draw)
        else:
            g = me.get("guard") or {}
            if g and strict_room_key(g.get("room")) == strict_room_key(room):
                gc = g.get("claim") or {}
                if not gc.get("claim_key") or gc.get("claim_key") == key:
                    return False
            if op in ("draw_cleanup", "result_popup"):
                if not v.get("protected"): return False
                if op == "result_popup" and claim.get("result_round") != v["claim_token"]: return False
                if op == "draw_cleanup" and (not v.get("guard_draw") or v["guard_draw"] > now):
                    return False
            elif v.get("protected"):
                return False
            del st["join_claims"][key]
            me["claims"] = [x for x in mirrors if not matches(x)]
        _write_state(st)
        return True
    except Exception:
        return False
    finally:
        _unlock(f)

def try_claim(device_id, room_key, room, draw, now=None, prefer_peer=False):
    ok, _d = try_join_claim(device_id, room_key, room, draw, now=now, prefer_peer=prefer_peer)
    return ok

def peer_claimed(room_key, room, draw, peer, now):
    """对方已认领/已守同批次(调度近似: 同房开奖差<90秒)。
    对方unknown守房无开奖值可比, 同房仍挡; 已过期非protected认领不挡。
    本函数只做分工判定, 不授权删除任何认领。"""
    if not peer_alive(peer, now):
        return False
    guard = peer.get("guard") or {}
    if guard and core_match(room, guard.get("room")) and (
            guard.get("state") == "unknown"
            or (guard.get("draw_epoch", 0) > now
                and _same_batch(room_key, room, draw, guard.get("room"), guard.get("draw_epoch")))):
        return True
    return any(_same_batch(room_key, room, draw, c.get("room"), c.get("draw"))
               and (c.get("protected") or c.get("draw", 0) > now)
               for c in peer.get("claims", []))

def pick_divided(room_key, qs, peer, now, lead=300, prio=None, double_rooms=()):
    """撞时间分工选轮: 到返房时间的轮里, 对方已认领/已守的同批次让给对方,
    我选差<180秒的未认领轮; 返房路径双守仅点名/贾乃亮, 已进房decide没别的轮双守。未关注的共享轮
    (followed_known=False)不选(列表找不到, 2026-12-17孙铱/宜婴实测)。
    batch5开: 排序改schedule口径(用户提醒最高优先, 撞<180只能选一才按奖品档序,
    够两轮先开奖早的), 档序用schedule.prize_tier(删主播名提级, prio回调不再用);
    对方已认领的顶级轮仍挡低档轮出发(认领不解除阻挡), 明确无资格(eligible/
    followed_known=False)不挡, 资格未知(None)仍挡。"""
    schedule = _module("schedule", 5)
    if schedule is not None:
        def prio(q):
            tier = schedule.prize_tier(q.get("prize"))
            return 99 if tier is None else tier
    else:
        prio = prio or (lambda q: _prio(q.get("prize")))
    # 只选已到返房时间的轮(Codex二轮: 175秒普通轮 vs 345秒iPhone轮曾选345
    # 再在return_to空等/认领自拦丢轮); 认领被拒的轮20秒内不重选, 先巡别的房
    def _eff_lead(q):
        # 到期按每轮有效提前量: 设备lead不变(华为180/小米120),
        # 低价值手机上限120, 观看任务/点名/续守保留原提前量。
        # 调用方会把尚未到期近轮一并传入作撞轮上下文, 不能因此
        # 把低价值轮提前到180秒就出发(2027-01-02刘南希/陈三废)。
        if q.get("watch_required_min"):
            return max(lead, float(q["watch_required_min"]) * 60 + 90)
        if q.get("shared_from") == "user" or q.get("_recover_guard"):
            return lead
        if schedule is not None and schedule.is_low_value_phone(q.get("prize")):
            return min(lead, 120)
        return lead
    due = [q for q in qs if q["draw"] - now <= _eff_lead(q)
           and q.get("followed_known") is not False
           and q.get("_claim_retry_at", 0) <= now]
    if not due:
        return None
    # 重启续守轮优先于一切(Codex三轮: 已参加剩85秒被另一轮iPhone抢走):
    rec = [q for q in due if q.get("_recover_guard")]
    if rec:
        return min(rec, key=lambda q: q["draw"])
    # 出发前一次决定撞时间(Codex三轮: 175秒红米先选、进房后conflict_top才拦白跑):
    # 队列里有差<180秒更高档轮(iPhone>MacBook>其他, 哪怕还没到返房时间)就不出发去低档轮,
    # 等优先轮到期直接去它; 期间主循环巡别的房, 不房外干等
    # 挡路的优先轮必须本机真能接(Codex四轮): 对方已守/已认领或本机未关注
    # 的iPhone轮不算本机取舍, 不挡本机可参加轮
    def _eligible(q):
        return q.get("eligible", q.get("followed_known"))
    def _blocks(o, q):
        return (o is not q and prio(o) < prio(q)
                and abs(o["draw"] - q["draw"]) < 180
                and not (schedule is not None and schedule.both_feasible(
                    {"draw": min(o["draw"], q["draw"])},
                    {"draw": max(o["draw"], q["draw"])}))
                and _eligible(o) is not False
                and (schedule is not None or
                     not peer_claimed(room_key, o.get("room"), o["draw"],
                                      peer, now))
                and not _same_batch(room_key, q.get("room"), q["draw"],
                                    o.get("room"), o["draw"]))
    # 有效阻挡者: 已被更高档淘汰者不得连锁挡低档(Codex复审)
    _effective = []
    for q in sorted(qs, key=lambda x: (prio(x), x["draw"])):
        if _eligible(q) is False:
            continue
        if any(_blocks(o, q) for o in _effective):
            continue
        _effective.append(q)
    due = [q for q in due if q.get("shared_from") == "user" or not any(
        _blocks(o, q) for o in _effective)]
    if not due:
        return None
    earliest = min(due, key=lambda q: q["draw"])
    cands = [q for q in due if abs(q["draw"] - earliest["draw"]) < 180]
    free = [q for q in cands
            if not peer_claimed(room_key, q.get("room"), q["draw"], peer, now)
            or (strict_room_key(q.get("room")) in double_rooms and q["draw"] - now <= 100)
            or q.get("shared_from") == "user"]  # 用户点名轮双台可同抽, 不被对方认领挡(2026-12-19)
    if not free:
        return None  # 对方已认领/已守全部到期轮: 不重复返房, 巡未覆盖房, 条目保留待释放接管
    if schedule is not None:
        # 用户最高优先; 最早两轮差<180才算只能选一按档序, 否则先开奖早的
        # 先判都赶得上(pick_next_round内both_feasible), 只能选一才档序
        picked = schedule.pick_next_round(free, now, only_one=None)
        if picked is not None:
            return picked
    return min(free, key=lambda q: (prio(q), q["draw"]))


def peer_nobag_until(room_key, room, peer, now):
    """对方无图标退避共享(E批秦磊): 对方退避期内不进房查房; 已知队列返房不受影响(调用方只在巡房候选处查)。"""
    if not peer:  # 离线后nobag到期时间戳仍有效, 到期自动失效
        return 0
    return float((peer.get("nobag") or {}).get(room_key(room or ""), 0) or 0)

def peer_prize_skip_until(room_key, room, peer, now):
    """对方发现奖品明确变不抽产品(电瓶车等)的本时段跳过到期时间;
    对方离线后时间戳仍有效, 到期自动失效, 下个时段重新巡(2026-12-19用户)。"""
    if not peer:
        return 0
    return float((peer.get("prize_skips") or {}).get(room_key(room or ""), 0) or 0)


def acquire_browse(device_id, now):
    """Separate OS lock held for one browse operation. A crash releases it."""
    import msvcrt
    os.makedirs(SHARED_DIR, exist_ok=True)
    file = open(os.path.join(SHARED_DIR,"browse.lock"),"a+b")
    try:
        file.seek(0)
        msvcrt.locking(file.fileno(),msvcrt.LK_NBLCK,1)
        _,peer=peer_of(read_state(),device_id)
        if peer_alive(peer,now) and "刷视频" in str(peer.get("doing","")):
            file.close()
            return None
        return file
    except (OSError,ValueError,TypeError):
        file.close()
        return None
