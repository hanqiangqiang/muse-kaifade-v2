# huawei runner.py part 4/5 (redacted copy, concat in order = ../huawei/runner.py)
) == prize and abs(q["draw"] - (time.time() + secs)) < 90 for q in queue):
            queue.append({"room": room, "prize": prize, "draw": time.time() + secs, "found_at": iso()})
            queue.sort(key=lambda q: q["draw"]); save_queue()
        return "readonly"
    _allow_double = [False]
    # 双台协同判定(参加前): 同批次分工/更近iPhone两台都去/跨台撞时间让位
    if COORD is not None and CFG.get("mode") == "live":
        try:
            coord_sync()
            _act, _detail, _tq = COORD.decide(room_key, room, prize, time.time() + secs,
                                              queue, COORD_PEER[0], time.time(),
                                              can_join=is_followed)
            if _act != "join":
                alog(room, "协同", f"{_act}: {_detail} 本轮{prize}剩余{secs}秒",
                     countdown_s=secs, prize=prize, draw_at=drawt)
                if _act == "redirect_near":
                    _draw = time.time() + secs
                    if not any(room_key(q.get("room", "")) == room_key(room) and abs(q["draw"] - _draw) < 90 for q in queue):
                        queue.append({"room": room, "prize": prize, "draw": _draw, "found_at": iso()})
                    if _tq and not any(room_key(q.get("room", "")) == room_key(_tq.get("room", "")) and abs(q["draw"] - _tq["draw"]) < 90 for q in queue):
                        queue.append({"room": _tq["room"], "prize": _tq.get("prize"), "draw": _tq["draw"],
                                      "found_at": iso(), "shared_from": "peer_near"})
                    queue.sort(key=lambda q: q["draw"]); save_queue()
                return "skip"
            elif "双账号同守" in _detail:
                _allow_double[0] = True
                alog(room, "协同", _detail, countdown_s=secs, prize=prize)
        except Exception as _e:
            alog(room, "协同", f"协同判定异常不阻断参加: {_e}")
    if COORD is not None and hasattr(COORD, "try_join_claim"):  # 同任务重复认领由coord复用, 不自拦(Codex二轮)
        _ok, _cd = COORD.try_join_claim(COORD_ID, room_key, room, time.time() + secs,
                                        prefer_peer=(COORD_ID == "xiaomi"), account=COORD_ID, allow_double=_allow_double[0])
        alog(room, "协同", f"claim_attempt join result={_ok} reason={_cd.get('reason')} owner={_cd.get('owner')} peer_age={_cd.get('peer_age')}",
             countdown_s=secs, prize=prize, draw_at=drawt)
        if not _ok:
            return "skip"
        coord_publish("参加认领", force=True)
    cq = None if is_redpacket(room) else conflict_top(queue, time.time() + secs, prize, room, peer=COORD_PEER[0])
    if cq:
        alog(room, "跳过", f"撞时间让位: 本轮{prize}开奖{drawt}与队列{cq['room']} {cq.get('prize')}开奖差<180秒, 优先iPhone/MacBook不参加本轮",
             countdown_s=secs, prize=prize, draw_at=drawt)
        _release_claim(room, time.time() + secs)
        return "skip"
    if secs > CFG["join_at_s"]:
        # 未参加不房内干等(Codex P1 165秒空等): 记队列离开巡未覆盖, 临近返房
        _draw = time.time() + secs
        if not any(room_key(q.get("room","")) == room_key(room) and abs(q["draw"] - _draw) < 90 for q in queue):
            queue.append({"room": room, "prize": prize, "draw": _draw, "found_at": iso()})
            queue.sort(key=lambda q: q["draw"]); save_queue()
        alog(room, "查房发现", f"剩余{secs}秒>{CFG['join_at_s']}记队列离开巡房, 不房内干等")
        _release_claim(room, _draw)
        return "queued"
    _joined = join_panel(room, d, secs, prize)
    if not _joined:
        _release_claim(room, time.time() + secs)  # 已点参加时pj守卫会拦住释放
    return "joined" if _joined else "fail"

def icon_wait_for(room):
    # 2026-12-15四家汇总普通30/重点32/三人42; 2026-12-17华为渲染变慢(config改42/42/50),
    # 小米图标中位约9秒保持30/32/42。读到福袋卡片未渲染倒计时时wait_icon延长到65秒。
    if is_redpacket(room): return int(CFG.get("icon_wait_trio_s", 42))
    if is_focus(room): return int(CFG.get("icon_wait_focus_s", 32))
    return int(CFG.get("icon_wait_ordinary_s", 30))

def check_room(room, ax, ay, claimed=False):
    # 所有进房入口先扫描认领(P0-4); return_to已参加认领时claimed=True不重复拦
    if COORD is not None and not claimed and hasattr(COORD, "try_scan_claim"):
        _within = 120 if is_focus(room) else 300
        _ok, _cd = COORD.try_scan_claim(COORD_ID, room_key, room, _within)
        alog(room, "协同", f"claim_attempt scan result={_ok} reason={_cd.get('reason')} owner={_cd.get('owner')} peer_age={_cd.get('peer_age')} within_used={_cd.get('within_used')}")
        if not _ok:
            return "skip_claimed"
    COORD_RECENT[room] = time.time(); coord_publish("查房认领", force=True)
    write_status(room, "进房查福袋", "见记录")
    t0 = time.time(); tap(ax, ay); time.sleep(3)
    alog(room, "进房", f"点头像圈({ax},{ay})", t0, tap={"x": ax, "y": ay})
    hit, d, wm = wait_icon(room, icon_wait_for(room))
    if not hit:
        wait_s, streak = record_no_icon(room, complete=wm.get("complete", True))
        if not wm.get("complete", True):
            alog(room, "跳过", f"等图标原因={wm.get('reason','unknown')}, 不计无图标次数, 2分钟后复查")
            exit_room(room); return "ui_unresolved"
        kind = ("重点房有产出退避5/10/20/30分钟" if is_focus(room) and is_productive_focus(room)
                else "重点房零产出退避10/30/60分钟" if is_focus(room) else "普通房无图标冷却")
        alog(room, "跳过", f"完整观察无福袋图标(连续{streak}次), {kind}, {wait_s//60}分钟后再查")
        exit_room(room); return "nobag"
    record_icon_found(room)
    d = open_panel(room, hit)
    if d is None:
        panelfail_streak[0] += 1
        alog(room, "点图标", f"福袋页面连续打开失败{panelfail_streak[0]}次")
        if panelfail_streak[0] >= 2:
            # 房内点按连续失效(09:19-09:24三房全败): 强停重开抖音自愈, 不空转
            panelfail_streak[0] = 0
            recover_app(room); navigate_to_list(); return "panelfail"
        exit_room(room); return "panelfail"
    panelfail_streak[0] = 0
    r = handle_panel(room, d)
    coord_publish("守房变化" if r == "joined" else "查房结束", force=True)
    if r == "joined":
        # 开奖后退房前读下一轮真实倒计时记队列(2026-12-17孙铱下一轮没记录教训):
        # 不推算, 读到才记; 队列有240秒内轮次则不耽误返房。最多连读2轮。
        for _next in range(2):
            if any(q["draw"] - time.time() < 240 for q in queue):
                break
            visited_at.pop(room_key(room), None)
            time.sleep(3)
            hit2, _d2, _wm2 = wait_icon(room, icon_wait_for(room))
            if not hit2:
                alog(room, "查房发现", f"开奖后等{icon_wait_for(room)}秒未见下一轮图标, 不推算, 退房巡房")
                break
            d2 = open_panel(room, hit2)
            if d2 is None:
                break
            r2 = handle_panel(room, d2)
            alog(room, "查房发现", f"开奖后下一轮读取结果{r2}")
            if r2 != "joined":
                break
        exit_room(room); return "joined"
    key(4); time.sleep(1); exit_room(room); return r

def find_in_list(room, deadline=None):
    # 先回顶部再往下找(2026-12-14 12:25: 列表已滚到下面, 彩虹在顶部,
    # 旧逻辑先往下翻4屏再回顶部, 白耗约50秒); deadline到了放弃, 不拖死队列
    def past(): return deadline is not None and time.time() > deadline
    swipe(360, 500, 360, 1300); time.sleep(2)
    if past(): return None
    swipe(360, 500, 360, 1300); time.sleep(2)
    for i in range(4):
        if past(): return None
        rooms, d = list_rooms()
        for name, ax, ay in rooms:
            # 截断房名匹配(2026-12-15 20:13实测: 队列植然方适霸气回归, 列表只读到植然方适霸气...,
            # 子串匹配失败找房76秒记错过, 靠同批第二个房名才参加上; room_key前缀归一可同键)
            # 列表实际候选严格匹配(Codex三轮): 国岳同款店在国岳前行也不点仿冒行
            if COORD is not None and hasattr(COORD, "same_room_strict"):
                if COORD.same_room_strict(name, room) and is_followed(name): return ax, ay
            elif room_key(name) == room_key(room): return ax, ay
        if past(): return None
        swipe(360, 1200, 360, 500); time.sleep(3)
    return None

def scan_for_trio():
    """往下翻最多4屏找陈泽/陈伯/旭旭宝宝, 找到没刚查过的立刻进房;
    没找到回顶部。只在trio_scan_due时调用, 守房中主循环走不到这里。"""
    t0 = time.time()
    swipe(360, 500, 360, 1300); time.sleep(2)
    swipe(360, 500, 360, 1300); time.sleep(2)
    seen = []
    for i in range(4):
        rooms, d = list_rooms()
        seen += [r[0] for r in rooms]
        for name, ax, ay in rooms:
            if is_redpacket(name) and is_followed(name) and ay <= 1380 and time.time() - visited_at.get(room_key(name), 0) >= 120 \
                    and room_next_scan(name) <= time.time():
                alog(name, "查房发现", f"翻屏第{i+1}屏找到三人重点房, 立刻进房(左会员红包右福袋优先点右)")
                visited_at[room_key(name)] = time.time()
                r = check_room(name, ax, ay)
                alog(name, "查房结果", r)
                if r == "joined":
                    return name
                # 没守房就继续翻找其余三人, 不首命中就结束整轮扫描
        swipe(360, 1200, 360, 500); time.sleep(3)
    alog("列表页", "查房", f"翻屏4屏未见陈泽/陈伯/旭旭宝宝(共读到{len(seen)}个房名), 回顶部继续查房, 15分钟后再翻", t0)
    navigate_to_list()
    return None

def return_to(q):
    room = q["room"]
    if not is_followed(room):
        alog(room, "协同", "队列房本账号未关注, 不返房参加(只抽已关注名单, 2026-12-17用户)")
        stats["missed"].append(room); return
    if q.get("followed_known") is False:
        alog(room, "协同", "共享轮本账号未关注该主播, 列表找不到不返房找, 交已关注的对方守(2026-12-17孙铱/宜婴实测)")
        return
    if q["draw"] - time.time() > CFG["return_lead_s"]:
        return "retain"  # 未到返房时间不认领不空等, 主循环巡房(Codex二轮: 原先认领后retain, 重选时自拦丢轮)
    if COORD is not None and hasattr(COORD, "try_join_claim"):
        _ok, _cd = COORD.try_join_claim(COORD_ID, room_key, room, q["draw"],
                                        prefer_peer=(COORD_ID == "xiaomi"), account=COORD_ID)
        alog(room, "协同", f"claim_attempt return_to result={_ok} reason={_cd.get('reason')} owner={_cd.get('owner')} peer_age={_cd.get('peer_age')}")
        if not _ok:
            return "skip_claimed"
        coord_publish("返房认领", force=True)
    write_status(room, "返房参加", "队列到时")
    alog(room, "返房", f"开始找房，剩余{int(q['draw'] - time.time())}秒")
    # 找房总时限: 开奖前40秒还没找到就放弃本轮, 主循环立刻取队列下一轮,
    # 不许一轮找房拖死后面撞时间的轮次(2026-12-14 12:29两轮一起过期)
    coords = find_in_list(room, deadline=q["draw"] - 40)
    if not coords:
        # find_in_list只翻4屏约37秒就返回, 远未到deadline(开奖前40秒); 列表会重排/刷新,
        # 2026-12-15 19:17澳版阴购剩余252秒被记错过, 10秒后房间就出现在列表里。
        # 剩余>140秒且没重试过就保留队列再找一次(queue_return_done封顶重试1次, 防拖死撞时间轮次)。
        remaining = q["draw"] - time.time()
        if remaining > 140 and q.get("_return_retries", 0) < 1:
            alog(room, "返房", f"列表4屏未找到房间但剩余{int(remaining)}秒, 保留队列再找一次")
            _release_claim(room, q["draw"]); return "retain"
        alog(room, "返房", "列表未找到房间或找房超时，记错过继续队列"); stats["missed"].append(room)
        _release_claim(room, q["draw"]); return
    if q["draw"] - time.time() < 35:
        alog(room, "返房", f"剩余{int(q['draw']-time.time())}秒太紧，仍尝试进房")
    for attempt in range(2):
        r = check_room(room, coords[0], coords[1], claimed=True)
        remaining = q["draw"] - time.time()
        if r not in ("nobag", "ui_unresolved", "retry_queue"):
            # 读到别的批次被跳过/面板失败但队列目标轮还远: 保留条目重返一次, 不许吃掉
            if r in ("skip", "fail", "panelfail") and remaining > 120:
                alog(room, "返房", f"本趟结果{r}但队列目标轮还剩{int(remaining)}秒, 保留队列重返一次")
                _release_claim(room, q["draw"]); return "retain"
            if r != "joined":
                _release_claim(room, q["draw"])
            return
        # 页面稳定没图标不盲目重进; 页面异常/等更早批次后没读到面板/剩余很足才重进一次
        if attempt == 0 and (r in ("ui_unresolved", "retry_queue") and remaining > 60 or remaining > CFG["join_at_s"] + 60):
            alog(room, "返房", f"{'页面异常' if r=='ui_unresolved' else '等更早批次后重读' if r=='retry_queue' else '剩余时间很足'}，退房重进一次（剩余{int(remaining)}秒）")
            c2 = find_in_list(room, deadline=q["draw"] - 40)
            if c2: coords = c2
            continue
        break
    if q["draw"] - time.time() > 120:
        alog(room, "返房", "本趟未参加但队列目标轮还远, 保留队列重返一次")
        _release_claim(room, q["draw"]); return "retain"
    alog(room, "返房", "图标未出现且不满足重进条件，记错过去下一间"); stats["missed"].append(room)
    _release_claim(room, q["draw"])

PAY_KEYS = ["立即支付", "放弃支付", "继续支付", "实付", "收银台", "确认付款", "立即抢购"]
DESKTOP_KEYS = ("小艺建议", "VMALL", "华为商城", "华为视频", "应用市场", "畅连")
def is_douyin_page(d):
    """纯函数可单测: 抖音页面特征(底部首页+朋友/消息导航)且不是华为桌面/登录页。
    2026-12-16 08:53实测: 逾期补刷停在华为桌面(小艺建议/华为视频/VMALL),
    旧判定只排除直播列表/登录/支付, 桌面被误记刷成并更新browse_state。"""
    if not d: return False
    tx = " ".join(texts(d))
    if any(k in tx for k in DESKTOP_KEYS): return False
    if is_login_page(d): return False
    return "首页" in tx and ("朋友" in tx or "消息" in tx)

def is_douyin_recommend_page(d):
    """抖音主页推荐页: 抖音页面特征+推荐字样, 且不在直播列表。"""
    if not is_douyin_page(d): return False
    tx = " ".join(texts(d))
    return "推荐" in tx and "正在直播" not in tx

def browse_one():
    """抽满1小时刷1个主页推荐短视频(2026-12-13 18:15用户定): 只看不点赞不评论, 偶尔看评论区; 守房中不调用, 开奖后由主循环执行"""
    t0 = time.time(); watched = False
    try:
        for attempt in range(6):  # 2026-12-15实测: 直播间->列表->关注->我 需3次返回才见首页, 3次不够
            d = ocr(); tx = texts(d); alltxt = " ".join(tx)
            if any(k in alltxt for k in PAY_KEYS):
                key(4); time.sleep(1); continue
            hit = [l for l in d["lines"] if l["text"].strip() == "推荐" and l["y"] < 250]
            if hit and "编辑主页" not in alltxt:
                tap(hit[0]["x"], hit[0]["y"]); time.sleep(2); break
            hit = [l for l in d["lines"] if l["text"].strip() == "首页" and l["y"] > 1300]
            if hit:
                tap(hit[0]["x"], hit[0]["y"]); time.sleep(1.5); continue
            key(4); time.sleep(2)
        d = ocr(); alltxt = " ".join(texts(d))
        watched = False
        if any(k in alltxt for k in PAY_KEYS):
            key(4); time.sleep(2)
            alog("主页推荐", "刷视频", "遇支付页已返回，不刷", t0)
        elif "正在直播" in alltxt:
            alog("主页推荐", "刷视频", "未切到推荐页(仍在直播列表)，不假装刷过，回列表继续抽", t0)
        elif is_login_page(d):
            # 2026-12-15 12:12实测: 登录页被误记刷过并更新计时, 逾期被掩盖
            alog("主页推荐", "刷视频", "停在登录页，未刷成，不更新上次刷视频时间", t0)
        elif not is_douyin_recommend_page(d):
            # 2026-12-16 08:53实测: 停在华为桌面被误记刷成; 不在抖音推荐页不记刷成,
            # 逾期状态保留, 主循环10分钟后安全空档补刷
            alog("主页推荐", "刷视频", f"不在抖音主页推荐页(前台={foreground_pkg()})，未刷成，不更新上次刷视频时间；页面:{alltxt[:100]}", t0)
        else:
            dwell = random.uniform(18, 30)
            alog("主页推荐", "刷视频", f"刷1个推荐短视频约{dwell:.0f}秒，只看不点赞不评论；页面:{alltxt[:100]}", t0)
            time.sleep(dwell)
            d2 = ocr_safe()
            if d2 is not None and not is_douyin_page(d2):
                alog("主页推荐", "刷视频", "刷完复核不在抖音页面，未记刷成，不更新上次刷视频时间", t0)
            else:
                watched = True
                save_last_browse_at()  # 2026-12-15 21:56刷完回列表识图502崩溃,计时未落盘;确认在抖音页后立刻落盘
            if watched and random.random() < 0.25:
                d = ocr(); alltxt = " ".join(texts(d))
                if "首页" in alltxt and not any(k in alltxt for k in PAY_KEYS):
                    tap(665, 1040); time.sleep(random.uniform(4, 7))
                    alog("主页推荐", "刷视频", "偶尔看一次评论区，只看不评论")
                    key(4); time.sleep(2)
    except Exception as e:
        # 已刷完(watched=True)后异常不抹掉已刷事实;未刷成保持False
        alog("主页推荐", "刷视频", f"异常 {e}，回列表继续抽", t0)
    try:
        d = navigate_to_list()
    except Exception as e:
        # 2026-12-15 21:57:53实测:手机掉线后回列表ocr 502未捕获,整个runner崩溃退出
        d = None
        alog("主页推荐", "刷视频", f"刷完回列表异常 {e}，主循环继续恢复", t0)
    alog("主页推荐", "刷视频", f"刷完回直播列表{'成功' if d is not None else '未确认，主循环继续恢复'}", t0)
    return watched

def _load_status_snapshot():
    try:
        return json.load(open(os.path.join(STATE_DIR, "status-now.json"), encoding="utf-8"))
    except Exception:
        return None
def _explicit_leave_evidence(st, pj):
    """只有晚于可能参加记录的明确离房证据才转返房(Codex五轮): 启动alog
    ("通道")先覆盖status-now房间, 旧判定把"通道"当不在该房误判断房;
    "通道"/汇总/异常日志均不能证明离房。明确证据=status快照在pj之后
    显示已在列表查房, 或已在别的真实房进房/守房/返房, 或守别的轮。"""
    if not st or not pj:
        return False
    try:
        ts = datetime.datetime.fromisoformat(st.get("ts", "")).timestamp()
    except Exception:
        return False
    if time.time() - ts >= 180:
        return False
    if pj.get("saved_at") and ts <= float(pj["saved_at"]) - 1:  # status ts只到秒, 容1秒截断
        return False
    room = st.get("room") or ""
    if room and room_key(room) == room_key(pj.get("room", "")):
        return False
    guard = st.get("guard") or {}
    if guard.get("room") and room_key(guard["room"]) != room_key(pj.get("room", "")) \
            and guard.get("draw_epoch", 0) > time.time():
        return True
    if room == "列表页" and st.get("doing") in ("查房", "查房发现"):
        return True
    if room in ("通道", "汇总", "查房", "主页推荐", "协同", "队列", "列表页"):
        return False
    return st.get("doing") in ("进房查福袋", "守房等开奖", "返房参加", "进房", "点图标", "参加", "确认")
def recover_possibly_joined(status_snapshot=None):
    """重启最先处理守房(Codex四轮): 已参加/可能已参加未开奖默认原地续守,
    不进普通返房队列、不导航回列表、不重复参加, 状态不明不补记成功。
    只有已有证据断房(status-now近期显示不在该房)才单独走返房恢复,
    且已有队列条目也要标_recover_guard(原版同批次条目已在队列时不标,
    pick会选走另一轮iPhone)。"""
    pj = load_possibly_joined()
    if not pj:
        return
    if pj.get("draw_epoch", 0) <= time.time():
        alog(pj.get("room", "?"), "守房", "重启读回可能已参加但开奖已过, 记待查查通知, 清除状态")
        clear_possibly_joined(); return
    room = pj.get("room", "?")
    # 用启动日志之前的原快照判定, 不读已被alog("通道")覆盖的status(Codex五轮)
    disconnected = _explicit_leave_evidence(
        status_snapshot if status_snapshot is not None else _load_status_snapshot(), pj)
    if disconnected:
        alog(room, "守房", f"重启读回可能已参加({pj.get('state')})且状态证据不在该房, 优先返房续守到开奖")
        hit = [q for q in queue if room_key(q.get("room", "")) == room_key(room)
               and abs(q["draw"] - pj["draw_epoch"]) < 90]
        if hit:
            hit[0]["_recover_guard"] = True
        else:
            queue.append({"room": room, "prize": pj.get("prize", ""), "draw": pj["draw_epoch"],
                          "found_at": iso(), "_recover_guard": True,
                          "paid_total": pj.get("paid_total", 0)})
        queue.sort(key=lambda q: q["draw"]); save_queue(); return
    queue[:] = [q for q in queue if not (room_key(q.get("room", "")) == room_key(room)
                                          and abs(q["draw"] - pj["draw_epoch"]) < 90)]
    save_queue()
    alog(room, "守房", f"重启读回可能已参加({pj.get('state')}), 原地续守到开奖, 不导航不退房不重复参加")
    try:
        res = stay(room, pj["draw_epoch"], pj.get("prize", ""),
                   confirmed=pj.get("state") == "joined")
        stats["rounds"].append({"room": room, "prize": pj.get("prize", ""),
                                 "draw_at": iso(pj["draw_epoch"]), "join_remaining": None,
                                 "result": res, "confirmed": pj.get("state") == "joined"})
    except Exception as e:
        alog(room, "守房", f"原地续守异常 {e}, 状态保留记待查")

def main():
    global CFG
    _status_snapshot = _load_status_snapshot()  # 首次启动日志前保存原快照供恢复(Codex五轮)
    lock = os.path.join(STATE_DIR, "runner.lock")
    if os.path.exists(lock):
        try:
            pid = int(open(lock).read().strip())
            r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, timeout=10)
            if str(pid).encode() in r.stdout:
                print("another runner running pid", pid); return
        except Exception:
            pass
    open(lock, "w").write(str(os.getpid()))
    if os.path.exists(os.path.join(STATE_DIR, "stop")):
        alog("通道", "跳过", "stop文件存在(停抽/刷视频), runner不启动live")
        try: os.remove(lock)
        except Exception: pass
        return
    load_queue(); load_room_state()
    if DEVICE_LOCK is not None:
        ok, reason = DEVICE_LOCK.acquire(wait_s=180)
        clog("device_lock", f"runner acquire ok={ok} {reason}")
        if not ok:
            alog("通道", "跳过", f"设备被其他程序占用({reason}), runner不启动防双写")
            try: os.remove(lock)
            except Exception: pass
            return
    elog()
    h = health()
    eff = {k: CFG.get(k) for k in ("mode", "run_minutes", "max_joins", "all_prizes", "join_at_s", "return_lead_s", "icon_wait_s", "skip_rooms", "focus_rooms", "device", "browse_interval_s")}
    eff["icon_wait"] = {"ordinary": CFG.get("icon_wait_ordinary_s", 30), "focus": CFG.get("icon_wait_focus_s", 32), "trio": CFG.get("icon_wait_trio_s", 42), "extend": CFG.get("icon_wait_extend_s", 65)}
    eff["focus_backoff_min"] = {"productive": [5, 10, 20, 30], "zero": [10, 30, 60], "qier_max_per_hour": 1}
    eff["non_target_cooldown_min"] = [15, 30, 45]
    clog("runner_start", f"effective_config={eff} health={h} queue={queue_str()}")
    alog("通道", "通道断恢复", f"runner启动 effective_config={eff} health={h} 队列:{queue_str()}")
    if CFG.get("mode") == "live" and not h.get("ok"):
        alog("通道", "跳过", f"手机/识图health不通, 不启动live health={h}")
        try: os.remove(lock)
        except Exception: pass
        return
    recover_possibly_joined(_status_snapshot)
    deadline = time.time() + CFG.get("run_minutes", 10) * 60
    # 2026-12-14用户: 全天持续抽, 不再按黄金时段段尾停机
    stop_file = os.path.join(STATE_DIR, "stop")
    swipes = 0
    last_list_sig = None
    last_trio_scan = 0
    _last_browse = load_last_browse_at()
    next_browse_at = next_browse_time(_last_browse, time.time(), CFG.get("browse_interval_s", 3600))
    if browse_due(_last_browse, time.time(), CFG.get("browse_interval_s", 3600)):
        alog("主页推荐", "刷视频", "重启读回上次刷视频已逾期, 安全空档补刷1个(守房/临近队列不打断)")
    try:
        while time.time() < deadline and not os.path.exists(stop_file):
            if DEVICE_LOCK is not None and DEVICE_LOCK.held:
                DEVICE_LOCK.heartbeat(guard_state=GUARD)
            CFG = load_config()
            if CFG.get("mode") == "live" and stats["joined"] >= CFG.get("max_joins", 3):
                alog("汇总", "达到max_joins", f"已参加{stats['joined']}轮，停止验证")
                break
            queue[:] = [q for q in queue if q["draw"] > time.time() + 20]
            save_queue()
            COORD_BROWSE_DUE[0] = next_browse_at
            coord_sync(); coord_publish()
            q = (COORD.pick_divided(room_key, queue, COORD_PEER[0], time.time(), CFG["return_lead_s"], prio=lambda x: prize_priority(x.get("prize"), x.get("room")) if COORD_ID == "huawei" else prize_priority(x.get("prize"))) if COORD is not None and hasattr(COORD, "pick_divided") else pick_queue(queue, time.time(), CFG["return_lead_s"]))
            if q:
                if q is not queue[0]:
                    alog(q["room"], "队列取舍", f"撞时间优先iPhone/MacBook: 先返{q['room']} {q.get('prize')}, {queue[0]['room']} {queue[0].get('prize')}让位")
                # 2026-12-15 13:23/13:25实测: 先remove落盘再返房, 进程死在返房途中
                # 陈三废13:24:52与植然iPad13:27:01两轮从队列消失再也回不来。
                # 返房完成前保留队列条目(崩溃重启load_queue能读回重返), 完成后才删。
                _return_ok = True; _ret = None
                try:
                    _ret = return_to(q); _return_ok = _ret != "retain"
                except Exception as e:
                    _return_ok = False
                    alog(q["room"], "执行异常", f"{e}\n{traceback.format_exc()[-500:]}")
                    # 2026-12-17 13:08 Liu round: return_to OCR timeout bypassed _release_claim,
                    # stale claim blocked peer till draw (double miss). Release on exception too;
                    # possibly-joined/guard same batch is still blocked inside _release_claim/coord.
                    _release_claim(q["room"], q["draw"])
                finally:
                    if _ret == "skip_claimed" and q["draw"] - time.time() > 60:
                        # 认领被拒不是任务完成(Codex二轮: 原版删条目丢轮): 保留条目,
                        # 20秒后重试, 对方释放/失败后可合法接管; 期间先巡别的房
                        q["_claim_retry_at"] = time.time() + 20
                        alog(q["room"], "协同", "认领被拒保留队列条目, 20秒后重试接管, 先巡别的房")
                    elif queue_return_done(q, time.time(), _return_ok):
                        if q in queue:
                            queue.remove(q)
                            COORD_SEEN.add((room_key(q.get("room", "")), int(q.get("draw", 0))))  # 本轮已处理完, 影子轮不重复生成同批次
                    else:
                        q["_return_retries"] = q.get("_return_retries", 0) + 1
                        alog(q["room"], "返房", "返房异常保留队列条目, 下一轮重返一次不丢轮")
                    save_queue()
                continue
            if time.time() >= next_browse_at and not GUARD and (not queue or min(x["draw"] for x in queue) - time.time() > 300):
                if COORD is not None:
                    _stag = COORD.browse_stagger(COORD_PEER[0], time.time(), next_browse_at)
                    if _stag:
                        alog("主页推荐", "协同", f"刷视频与对方错开, 延后到{iso(_stag)}")
                        next_browse_at = _stag; continue
                # 抽满1小时刷1个视频; 守房不打断, 队列临近开奖延后; 刷成功才更新落盘时间
                try:
                    _browsed = browse_one()
                except Exception as e:
                    _browsed = False
                    alog("主页推荐", "刷视频", f"刷视频执行异常 {e}，不崩溃，稍后补刷")
                if _browsed:
                    save_last_browse_at()
                    next_browse_at = time.time() + CFG.get("browse_interval_s", 3600)
                else:
                    next_browse_at = time.time() + 600  # 失败不更新, 10分钟后安全空档再补
                    alog("主页推荐", "刷视频", "本次没刷成, 不更新上次刷视频时间, 稍后补刷")
                continue
            try:
                rooms, d = list_rooms()
            except Exception as e:
                alog("查房", "执行异常", str(e))
                h = health(); clog("health_after_ocr_fail", str(h))
                if not h.get("ok"):
                    adb_reconnect(); time.sleep(5)
                else:
                    time.sleep(10)
                continue
            if any("你关注的人暂未开播" in t for t in texts(d)):
                # 空列表也不能绕过三人翻屏(2026-12-17 01:20翻屏后01:24列表变空,
                # 旧分支在翻屏检查前continue, 22-02每15分钟翻屏被无限推迟):
                # 到期先翻4屏核实不是空页卡住/三人在下面, 再等刷新
                if trio_scan_due(now_dt().hour, last_trio_scan, time.time(),
                                   queue[0]["draw"] if queue else None):
                    last_trio_scan = time.time()
                    try:
                        scan_for_trio()
                    except Exception as e:
                        alog("列表页", "执行异常", f"空列表翻屏找三人异常 {e}\n{traceback.format_exc()[-500:]}")
                        try: navigate_to_list()
                        except Exception: pass
                    continue
                alog("列表页", "查房", "正在直播列表为空，等60秒刷新")
                time.sleep(60); navigate_to_list(); continue
            if not is_live_list(d):
                alog("列表页", "查房", "未在列表页，回列表")
                if navigate_to_list() is None:
                    time.sleep(10)
                continue
            A = CFG["a_rooms"]
            rooms = [r for r in rooms if not is_pseudo_room(r[0]) and len(r[0]) >= 2 and "没有更多" not in r[0]]
            if trio_all_present([r[0] for r in rooms]):
                last_trio_scan = time.time()  # 三人都在当前屏才不用翻屏; 缺任何一个仍按时往下翻找
            elif trio_scan_due(now_dt().hour, last_trio_scan, time.time(),
                               queue[0]["draw"] if queue else None):
                last_trio_scan = time.time()
                try:
                    scan_for_trio()
                except Exception as e:
                    alog("列表页", "执行异常", f"翻屏找三人异常 {e}\n{traceback.format_exc()[-500:]}")
                    try: navigate_to_list()
                    except Exception: pass
                continue
            FOCUS_ORDER = ["陈泽", "陈伯", "旭旭宝宝", "彩虹夫妇", "琦儿", "陈三废", "高芋芋", "秦磊", "国岳", "潮爸老刘", "刘媛媛", "孙铱", "孙坚", "巴图"]
            def _ord(name):
                fi = next((i for i, a in enumerate(FOCUS_ORDER) if a in name), 50)
                ai = next((i for i, a in enumerate(A) if a in name), 99)
                return (fi, ai)
            if focus_window():
                rooms = sorted(rooms, key=lambda r: (0 if is_redpacket(r[0]) else 1, _ord(r[0])))
            else:
                rooms = sorted(rooms, key=lambda r: (0 if is_focus(r[0]) else 1, _ord(r[0])))
            cand = None; bottom_focus = None
            for name, ax, ay in rooms:
                if (any(s in name for s in skip_set) and not is_focus(name)) or "正在" in name: continue
                if not is_followed(name): continue