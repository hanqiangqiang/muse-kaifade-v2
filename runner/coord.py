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

def publish(device_id, queue, guard, recent_checks, browse_due_at, doing="", nobag=None, prize_skips=None):
    f = _lock()
    if f is None:
        return False
    try:
        st = read_state()
        claims = [c for c in (st.get(device_id) or {}).get("claims", [])
                  if c.get("draw", 0) > time.time() - 600]
        st[device_id] = {"ts": time.time(), "queue": list(queue or []),
                         "guard": guard, "recent_checks": dict(recent_checks or {}),
                         "browse_due_at": browse_due_at, "doing": doing,
                         "claims": claims,
                         "nobag": {k: v for k, v in (nobag or {}).items() if v > time.time()},
                         "prize_skips": {k: v for k, v in (prize_skips or {}).items() if v > time.time()}}
        _write_state(st); return True
    except Exception:
        return False
    finally:
        _unlock(f)

def peer_of(state, device_id):
    for k in ("huawei", "xiaomi"):
        v = (state or {}).get(k)
        if k != device_id and isinstance(v, dict):
            return k, v
    return None, None

def peer_alive(peer, now):
    return bool(peer) and now - peer.get("ts", 0) <= PEER_OFFLINE_S

def _prio(prize):
    # 配件段不算iPhone级(Codex四轮: iPhone17手机壳曾按iPhone优先挡别的轮)
    p = re.sub(r"(?:iPhone\s*\d*\s*(?:Pro|Max)?|华为|小米|苹果|红米|Redmi)\s*(?:手机壳|保护壳|耳机|充电器|数据线|钢化膜|支架)", "", prize or "", flags=re.I)
    return 0 if re.search(r"iPhone|MacBook|苹果\s*(?:1[678]|Duo)", p, re.I) else 1

def _same_batch(room_key, room, draw, other_room, other_draw):
    return room_key(room) == room_key(other_room or "") and abs(draw - (other_draw or 0)) < 90

def decide(room_key, room, prize, draw, my_queue, peer, now, can_join=None, double_room=False):
    """参加前协同判定。返回(action, detail, target_queue_entry或None)
    action: join / skip_other / redirect_near / yield_peer_iphone"""
    if not peer_alive(peer, now):
        return "join", "对方离线/无状态, 独立参加", None
    guard = peer.get("guard") or {}
    peer_queue = [q for q in peer.get("queue", []) if q.get("draw", 0) > now + 20]
    # 3 跨台撞时间让位(Codex四轮: 对方已守/已认领的不同轮是对方在处理,
    # 不是本机取舍, 不得挡本机可参加轮; 16:28华为刘媛媛红米剩123秒被
    # 小米已守陈三废iPhone挡退房, 59秒后重找只剩64秒。本机未关注接不了的
    # 轮同样不挡。只剩对方队列里未认领且本机能接的iPhone轮才让位去接)
    if _prio(prize) == 1:
        for q in peer_queue:
            if _prio(q.get("prize")) == 0 and abs(q.get("draw", 0) - draw) < 180 \
               and not _same_batch(room_key, room, draw, q.get("room"), q.get("draw")) \
               and not peer_claimed(room_key, q.get("room"), q.get("draw"), peer, now) \
               and (can_join is None or can_join(q.get("room"))):
                return "yield_peer_iphone", f"对方队列有未认领撞时间iPhone/MacBook轮{q.get('room')}且本机可接, 本轮让位", q
    # 1 同批次对方已守
    if double_room and draw - now <= 100:
        return "join", "指定双账号房剩余100秒内双账号同轮都参加(用户2026-12-18)", None
    if guard and _same_batch(room_key, room, draw, guard.get("room"), guard.get("draw_epoch")):
        if draw - now > 180:
            return "skip_other", "对方已守同批次且开奖>180秒, 等待窗口去巡未覆盖房", None
        others = [q for q in list(my_queue or []) + peer_queue
                  if not _same_batch(room_key, room, draw, q.get("room"), q.get("draw"))
                  and q.get("draw", 0) - now <= 900]
        if others:
            return "skip_other", f"对方已守同批次, 另有{len(others)}轮已知, 我去别的轮", \
                   min(others, key=lambda q: (_prio(q.get("prize")), q["draw"]))
        return "join", "对方已守同批次且无其他已知轮, 双账号同守", None
    # 2 对方更近的高优先轮: 两台都去近的
    if _prio(prize) == 0:
        near = [q for q in peer_queue
                if _prio(q.get("prize")) == 0 and draw - q["draw"] >= 60
                and q["draw"] - now <= 360 and q["draw"] - now > 45
                and not _same_batch(room_key, room, draw, q.get("room"), q["draw"])
                and not peer_claimed(room_key, q.get("room"), q["draw"], peer, now)
                and (can_join is None or can_join(q.get("room")))]
        if near:
            q = min(near, key=lambda x: x["draw"])
            return "redirect_near", f"对方发现更近iPhone/MacBook轮{q.get('room')}早{int(draw-q['draw'])}秒, 两台都去近的, 本轮记队列", q
    return "join", "无协同冲突", None

def shadow_peer_queue(peer, now):
    """对方队列只读影子(2026-12-17四家P0-1): 看得见不进可执行队列。"""
    if not peer:
        return []
    return [dict(q, shadow=True) for q in peer.get("queue", []) if q.get("draw", 0) > now + 20]

def import_peer_queue(room_key, my_queue, peer, now, takeover=False, seen=None, followed_rooms=None):
    """仅离线接管才把对方队列变可执行; 在线共享只进影子, 不复制执行权。"""
    if not peer or not takeover:
        return []
    out = []
    for q in peer.get("queue", []):
        if q.get("draw", 0) <= now + 20:  # 接管门槛与影子生成一致(原60秒丢归还后临近轮)
            continue
        batch = (room_key(q.get("room", "")), int(q["draw"]))
        if seen is not None and batch in seen:
            continue  # already imported/handled once; re-import after miss caused 2026-12-16 tight loop
        if any(room_key(m.get("room", "")) == room_key(q.get("room", ""))
               and abs(m.get("draw", 0) - q["draw"]) < 90 for m in my_queue):
            continue
        out.append({"room": q.get("room"), "prize": q.get("prize"), "draw": q["draw"],
                    "found_at": q.get("found_at"), "shared_from": "peer_takeover" if takeover else "peer",
                    "followed_known": followed_known(room_key, q.get("room"), followed_rooms)})
        if seen is not None:
            seen.add(batch)
    return out

def peer_recently_checked(room_key, room, peer, now, within=120):
    # 对方离线/归还后仍用查房时间戳去重(2026-12-19双台共享审计), 时间戳有within过期
    if not peer:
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
def _core_suffix_ok(suffix):
    return bool(suffix) and "同款" not in suffix and "旗舰" not in suffix and not suffix.endswith("店")
def core_match(candidate, target):
    """核心名变体匹配: 一方是另一方核心名+变体后缀(刘媛媛海参/贾乃亮早)即同房;
    同款/旗舰/店类仿冒后缀不匹配(国岳同款店)。关注/重点/双守/返房找房共用。"""
    ck, tk = strict_room_key(candidate), strict_room_key(target)
    if not ck or not tk:
        return False
    if ck == tk:
        return True
    if len(tk) >= 2 and ck.startswith(tk):
        return _core_suffix_ok(ck[len(tk):])
    if len(ck) >= 2 and tk.startswith(ck):
        return _core_suffix_ok(tk[len(ck):])
    for full, canon in _FOLLOW_ALIAS.items():
        for a, b in ((ck, tk), (tk, ck)):
            if canon == a and len(full) >= 2 and b.startswith(full) and _core_suffix_ok(b[len(full):]):
                return True
    return any(canon == ck and full.startswith(tk) and len(tk) >= 4
               for full, canon in _FOLLOW_ALIAS.items())
def followed_known(room_key, room, followed_rooms):
    """本账号是否已知关注该主播。followed_rooms为空=名单未知, fail-closed
    返回False不放行(Codex四轮: 空名单曾当不限制); 非空按严格键精确匹配
    (截断名: 读到的名字是关注全称的前缀且>=4字才放行)。"""
    if not followed_rooms:
        return False
    rk = strict_room_key(room)
    for name in followed_rooms:
        nk = strict_room_key(name)
        if nk and (rk == nk or (len(rk) >= 4 and nk.startswith(rk))):
            return True
        # 核心名变体放行(2026-12-18): 关注核心名+任意变体后缀(刘媛媛海参/贾乃亮早/
        # 国岳17号数字)即放行; 同款/旗舰/店类仿冒后缀(国岳同款店)仍拦截
        if nk and len(nk) >= 2 and rk.startswith(nk) and _core_suffix_ok(rk[len(nk):]):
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
    核心名+变体后缀放行, 同款/旗舰/店仿冒不放行; 别名全称/截断按严格键归一后相等放行。"""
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
    返回(ok, detail dict含owner/peer_age/within_used/reason)。锁失败明确拒绝。"""
    now = now or time.time(); rk = room_key(room or "")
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
            for name, ts in (peer.get("recent_checks") or {}).items():
                if room_key(name) == rk and now - ts < within:
                    return False, {"reason": "peer_recent_check", "owner": peer_id,
                                   "peer_age": round(now - ts, 1), "within_used": within}
        scans[rk] = {"owner": device_id, "room": room, "ts": now, "expires": now + within}
        st["scan_claims"] = scans
        me = st.get(device_id) or {}; me["ts"] = now; st[device_id] = me
        _write_state(st)
        return True, {"reason": "claimed", "owner": device_id, "peer_age": None, "within_used": within}
    except Exception as e:
        return False, {"reason": f"claim_error:{e}", "owner": None, "peer_age": None, "within_used": within}
    finally:
        _unlock(f)

def try_join_claim(device_id, room_key, room, draw, now=None, prefer_peer=False, account=None, allow_double=False):
    """参加认领按(轮次,账号)原子认领(P0-3): 同账号同轮唯一; 默认单抽
    对方已认领/已守则拒绝, 双守由decide无其他轮时放行后以allow_double调用。
    返回(ok, detail)。锁/读/写失败一律不算认领成功。"""
    now = now or time.time(); account = account or device_id
    f = _lock()
    if f is None:
        return False, {"reason": "lock_timeout", "owner": None, "peer_age": None}
    try:
        st = read_state()
        peer_id, peer = peer_of(st, device_id)
        peer_age = round(now - peer.get("ts", now), 1) if peer else None
        joins = {k: v for k, v in (st.get("join_claims") or {}).items()
                 if v.get("draw", 0) > now - 600}
        # 同一任务同一账号重复认领=持有者复用(Codex二轮: return_to认领后
        # handle_panel再认领曾被already_claimed拒绝, 正常参加被自己拦住)
        if any(v.get("account") == account and _same_batch(room_key, room, draw, v.get("room"), v.get("draw")) for v in joins.values()):
            return True, {"reason": "already_claimed_same_account_reuse", "owner": device_id, "peer_age": peer_age}
        if peer_alive(peer, now) and not allow_double:
            # 对方刚进同房巡查(<60秒, 还没来得及参加认领): 我不重复返房, 保留队列稍后重试
            _sc = (st.get("scan_claims") or {}).get(room_key(room or ""))
            if _sc and _sc.get("owner") not in (None, device_id) and _sc.get("expires", 0) > now and now - _sc.get("ts", now) < 60:
                return False, {"reason": "peer_scan_claim", "owner": _sc.get("owner"), "peer_age": peer_age}
            if peer_claimed(room_key, room, draw, peer, now):
                return False, {"reason": "peer_join_claim_or_guard", "owner": peer_id, "peer_age": peer_age}
            # prefer_peer/huawei_first_queue已删(Codex二轮真机12:03: 小米已在房内
            # 读到面板被华为队列同轮挡住, 华为随后无图标双漏): 先到先认领,
            # 对方已认领/已守由peer_claimed拦, 不再按设备优先级空等
        key = f"{room_key(room or '')}|{int(draw)}|{account}"
        joins[key] = {"owner": device_id, "account": account, "room": room,
                      "draw": draw, "ts": now}
        st["join_claims"] = joins
        me = st.get(device_id) or {}
        claims = [x for x in me.get("claims", []) if x.get("draw", 0) > now - 600]
        if not any(_same_batch(room_key, room, draw, x.get("room"), x.get("draw")) for x in claims):
            claims.append({"room": room, "draw": draw, "ts": now, "account": account})
        me["claims"] = claims; me["ts"] = now; st[device_id] = me
        _write_state(st)
        return True, {"reason": "claimed", "owner": device_id, "peer_age": peer_age}
    except Exception as e:
        return False, {"reason": f"claim_error:{e}", "owner": None, "peer_age": None}
    finally:
        _unlock(f)

def release_join_claim(device_id, room_key, room, draw, now=None):
    """明确没点参加(找房失败/主动放弃)立即释放认领, 对方才能接管(Codex二轮:
    原版无释放, 无效认领占任务到过期致双漏)。已守房同批次绝不释放。"""
    now = now or time.time()
    f = _lock()
    if f is None:
        return False
    try:
        st = read_state()
        me = st.get(device_id) or {}
        guard = me.get("guard") or {}
        if guard and _same_batch(room_key, room, draw, guard.get("room"), guard.get("draw_epoch")) and guard.get("draw_epoch", 0) > now:
            return False
        if draw <= now:
            return False  # 已过开奖旧批次不释放, 防误删同房新认领(2026-12-19合批)
        # 只删开奖时刻接近(<=45秒)的本机认领: 同房新一轮认领(draw差更大)保留;
        # 没删到任何认领返回False, 上层不记"明确未点参加"误报日志
        def _mine(v):
            return (v.get("owner") == device_id
                    and room_key(v.get("room") or "") == room_key(room or "")
                    and abs((v.get("draw") or 0) - draw) <= 45)
        _before = len(st.get("join_claims") or {})
        joins = {k: v for k, v in (st.get("join_claims") or {}).items() if not _mine(v)}
        st["join_claims"] = joins
        _claims_before = len(me.get("claims", []))
        me["claims"] = [x for x in me.get("claims", [])
                        if not (room_key(x.get("room") or "") == room_key(room or "")
                                and abs((x.get("draw") or 0) - draw) <= 45)]
        deleted = (_before - len(joins)) + (_claims_before - len(me["claims"]))
        if not deleted:
            return False
        me["ts"] = now; st[device_id] = me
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
    """对方已认领/已守同批次(开奖差<90秒同房)。"""
    if not peer_alive(peer, now):
        return False
    guard = peer.get("guard") or {}
    if guard and _same_batch(room_key, room, draw, guard.get("room"), guard.get("draw_epoch")):
        return True
    return any(_same_batch(room_key, room, draw, c.get("room"), c.get("draw"))
               for c in peer.get("claims", []) if now - c.get("ts", 0) < 900)

def pick_divided(room_key, qs, peer, now, lead=300, prio=None, double_rooms=()):
    """撞时间分工选轮: 到返房时间的轮里, 对方已认领/已守的同批次让给对方,
    我选差<180秒的未认领轮; 无替代轮才双守。未关注的共享轮
    (followed_known=False)不选(列表找不到, 2026-12-17孙铱/宜婴实测)。"""
    prio = prio or (lambda q: _prio(q.get("prize")))
    # 只选已到返房时间的轮(Codex二轮: 175秒普通轮 vs 345秒iPhone轮曾选345
    # 再在return_to空等/认领自拦丢轮); 认领被拒的轮20秒内不重选, 先巡别的房
    due = [q for q in qs if q["draw"] - now <= lead
           and q.get("followed_known") is not False
           and q.get("_claim_retry_at", 0) <= now]
    if not due:
        return None
    # 重启续守轮优先于一切(Codex三轮: 已参加剩85秒被另一轮iPhone抢走):
    rec = [q for q in due if q.get("_recover_guard")]
    if rec:
        return min(rec, key=lambda q: q["draw"])
    # 出发前一次决定撞时间(Codex三轮: 175秒红米先选、进房后conflict_top才拦白跑):
    # 队列里有差<180秒iPhone/MacBook轮(哪怕还没到返房时间)就不出发去非优先轮,
    # 等优先轮到期直接去它; 期间主循环巡别的房, 不房外干等
    # 挡路的优先轮必须本机真能接(Codex四轮): 对方已守/已认领或本机未关注
    # 的iPhone轮不算本机取舍, 不挡本机可参加轮
    due = [q for q in due if prio(q) == 0 or not any(
        o is not q and prio(o) == 0 and abs(o["draw"] - q["draw"]) < 180
        and o.get("followed_known") is not False
        and not peer_claimed(room_key, o.get("room"), o["draw"], peer, now)
        and not _same_batch(room_key, q.get("room"), q["draw"], o.get("room"), o["draw"])
        for o in qs)]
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
