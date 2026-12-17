# xiaomi runner.py part 3/5 (redacted copy, concat in order = ../xiaomi/runner.py)
d.get("ocr_ms"), shot_ms=d.get("shot_ms"))
        wrong_panel = is_redpacket(room) and \
            not any(k in txt for k in ("去发表评论", "人已参加", "超级福袋")) and \
            (any(k in txt for k in ("需1钻", "随机开奖", "可抢红包", "送人气票")) or
             ("陈伯" in room and ("会员红包" in txt or "送你会员" in txt)))
        if wrong_panel:
            # 陈伯三个图标只有一个是福袋, 其余是会员满减券/人气红包页;
            # 误开就关掉换下一个, 不把红包页当福袋页, 也不让下一次点按被关页消耗
            # (2026-12-14 23:05: 先点红包页未认出, 点福袋图标那一下只关了红包页)。
            # 陈泽/旭旭会员红包含iPhone, 会员页不在此关; 人气红包页三人房都关。
            alog(room, "点图标", f"({cx},{cy})打开的是红包页不是福袋页，关掉换下一个图标", t0)
            # 实测点上方空白关不掉, 返回键关页不退房(2026-12-14 22:58)
            key(4); time.sleep(3); d2 = ocr_safe()
            if d2 is None or is_live_list(d2):
                return None
            fresh = icon_candidates(icon_hits(d2))
            merged = []
            for c in fresh + cands:
                if all(abs(c[0] - tx) >= 40 for tx, _ in tried) and \
                        all(abs(c[0] - u[0]) >= 40 for u in merged):
                    merged.append(c)
            cands = merged
            continue
        if ok:
            globals()["LAST_PANEL_SLOT"] = (cx, cy)
            return d
        # 未打开: 用本次读屏复核图标位置, 下一次换边
        fresh = icon_candidates(icon_hits(d))
        merged = []
        for c in fresh + cands:
            if all(abs(c[0] - tx) >= 40 for tx, _ in tried) and \
                    all(abs(c[0] - u[0]) >= 40 for u in merged):
                merged.append(c)
        cands = merged
    return None

def diamond_fee(txt):
    """参加付费钻石数: 奖池"总10000钻石"/满减券"满N钻减N钻"不是参加费, 先剔除再找。
    2026-12-15 21:10-21:12陈泽三连误判总10000钻石为付费>1, 整轮丢掉。"""
    t = re.sub(r"总\s*\d+\s*钻(?:石)?", "", txt or "")
    t = re.sub(r"满\s*\d+\s*钻\s*减\s*\d+\s*钻", "", t)
    ms = [int(x) for x in re.findall(r"(\d+)\s*钻(?:石)?", t)]
    return max(ms) if ms else None  # 同屏1钻+5钻取最大, 超1停(Codex P0)

def find_cd(d):
    """倒计时只认 MM:SS后开奖/倒计时；价格数字不当倒计时"""
    txt, _ = panel(d)
    # 旭旭宝宝会员红包实测(2026-12-15 21:07): "2分31秒后开奖"形态, MM:SS正则读不到被跳过
    m = re.search(r"(\d{1,2})\s*分\s*(\d{1,2})\s*秒\s*后\s*开奖", txt)
    if m:
        v = int(m.group(1)) * 60 + int(m.group(2))
        if 0 < v <= 1200: return v
    m = re.search(r"(?<![\d:：])(\d{1,2})\s*[:：]\s*(\d{2})[\s）)]{0,3}(?:后开奖|倒计时)", txt)  # OCR实测"02：20 ）后开奖"秒与后开奖间有空格括号(2026-12-17 08:41琦儿漏轮)
    if m:
        v = int(m.group(1)) * 60 + int(m.group(2))
        if 0 < v <= 1200: return v
    # 陈伯福袋页实测(2026-12-14 22:53截图): "08:40 价值26499元的苹果Duo2TB 1个福袋 倒计时",
    # 奖品名夹在倒计时数字与"倒计时"之间, 相邻正则读不到。页面下半部(y>700)有"倒计时"
    # 且有MM:SS时认该MM:SS, 图标区/聊天区的时间不算。
    low = " ".join(l["text"] for l in d.get("lines", []) if l["y"] > 700)
    if "倒计时" in low:
        m = re.search(r"(?<![\d:：])(\d{1,2})\s*[:：]\s*(\d{2})(?!\d)", low)
        if m:
            v = int(m.group(1)) * 60 + int(m.group(2))
            if 0 < v <= 1200: return v
    return None  # 只认“MM:SS后开奖/倒计时”，其余数字一律不当倒计时

def prize_of(txt):
    txt = ocr_fix(txt)
    m = re.search(r"(iPhone\s*\d*\s*(?:Pro|Max)?|iPad[^\s]*|MacBook[^\s]*|苹果\s*(?:Duo|1[678])[^\s]*)", txt, re.I)
    return m.group(1) if m else txt[:40]

REDPACKET = {"陈伯", "陈泽", "旭旭宝宝"}

def shot(room):
    t0 = time.time()
    safe_room = re.sub(r'[<>:"/\\|?*]', "_", room)
    fn = os.path.join(SHOT_DIR, f"{safe_room}-{now_dt().strftime('%H%M%S')}.png")
    try:
        b = _req("/shot", timeout=15)
        if isinstance(b, bytes) and len(b) > 50000 and b[:4] == b"\x89PNG":
            open(fn, "wb").write(b)
            alog(room, "参加成功截图", f"{fn} {len(b)}字节 有效PNG", t0)
            return fn
        alog(room, "参加成功截图", f"截图无效 {len(b) if isinstance(b, bytes) else type(b)}", t0)
    except Exception as e:
        alog(room, "参加成功截图", f"失败 {e}", t0)
    return None

def stay(room, draw_epoch, prize="", confirmed=False):
    global GUARD
    t0 = time.time()
    GUARD = {"room": room, "draw_epoch": draw_epoch, "prize": prize, "state": "joined" if confirmed else "unconfirmed"}
    write_status(room, "守房等开奖", "参加成功" if confirmed else "已点参加未确认守房")
    shot(room)
    end = draw_epoch + 8  # 先等到开奖+8, 下面再轮询到+30读结果弹窗
    while time.time() < end:
        write_status(room, "守房等开奖", "参加成功" if confirmed else "已点参加未确认守房")
        ensure_screen_awake(room)  # 守房中息屏只唤醒不退房, 亮屏不按键
        time.sleep(min(20, max(1, end - time.time())))
    d = ocr_safe(); txt = " ".join(texts(d)) if d else ""
    for _ in range(4):
        if "中奖" in txt: break
        time.sleep(5); d = ocr_safe(); txt = " ".join(texts(d)) if d else ""
    if "未中奖" in txt:
        res = "未中奖（弹窗读到）"
        try: close_popup(room, d)  # 结果弹窗点X, 不点我知道了(会开商品页)
        except Exception as e: alog(room, "守房/开奖", f"开奖后关结果弹窗异常{e}, 已开奖记未中奖不退房重进")
    elif "中奖" in txt:
        res = f"弹窗含中奖字样需核实：{txt[:160]}"
    else:
        res = "开奖弹窗未读到结果，记待查"
    stay_s = int(time.time() - t0)
    GUARD = None; clear_possibly_joined()
    stats["stay_secs"].append(stay_s)
    alog(room, "守房/开奖", res, t0, prize=prize, draw_at=iso(draw_epoch))
    return res

JOIN_KEYS = ["一键发表评论", "去发表评论",  # 新增关注按钮不点(Codex四轮: 只抽已关注, 不擅自关注)
             "一键参与", "参与抽奖", "立即参与", "加入粉丝团", "点亮粉丝灯牌",
             "点亮粉丝团", "加入粉丝团并点亮", "点亮灯牌", "点亮粉丝团灯牌"]
FAN_KEYS = ["加入粉丝团", "点亮粉丝团", "点亮粉丝灯牌", "点亮灯牌", "加入购物粉丝团"]

COMMENT_KEYS = ["一键发表评论", "去发表评论", "发送评论", "发表评论"]
def btn_kind(text):
    if any(k in text for k in FAN_KEYS): return "fan"
    if any(k in text for k in COMMENT_KEYS): return "comment"
    return "other"
def panel_pending_tasks(panel_txt, line_texts):
    """核验面板待办(纯函数): 粉丝团/评论按钮还在且未见已达成才算待办。
    2026-12-15样本"加入购物粉丝团 已达成/发送评论:.. 已达成"不是待办;
    已达成个数少于任务个数时保守记待办, 靠clicked_kinds只补没点过的那种。"""
    txt = panel_txt or ""
    tasks = []
    if any(any(k in t for k in FAN_KEYS) for t in line_texts): tasks.append("fan")
    if any(any(k in t for k in COMMENT_KEYS) for t in line_texts): tasks.append("comment")
    if "fan" in tasks and any(k in txt for k in ("已加入粉丝团", "已点亮", "粉丝团任务已完成")):
        tasks.remove("fan")
    if tasks and txt.count("已达成") >= len(tasks):
        tasks = []
    if any("参与抽奖" in t for t in line_texts):
        tasks.append("other")
    return tasks
def choose_join_btn(btn, clicked_kinds, secs=None):
    """选参加按钮(纯函数): 首次粉丝团优先; 之后只点没点过的任务种类,
    只剩已点过的粉丝团/评论按钮时返回None, 禁止重复点充当参加
    (2026-12-16陈伯23:04/旭旭宝宝23:32只点粉丝团、评论未完成)。"""
    if not btn: return None
    groups = {k: [l for l in btn if btn_kind(l["text"]) == k] for k in ("fan", "comment", "other")}
    # 剩余<70秒先发评论(实际参加入口), 粉丝团后补: 陈伯23:04剩余35秒先点粉丝团,
    # 核验完已过开奖, 评论没发上。时间够仍粉丝团优先(用户定)。
    order = ("comment", "fan", "other") if (clicked_kinds or (secs and secs < 70)) else ("fan", "comment", "other")
    for k in order:
        if groups[k] and k not in clicked_kinds:
            return max(groups[k], key=lambda l: l["y"])
    return None
def reopen_panel_verify(room, d):
    """参加后核验(2026-12-17用户重申): 每次点参加后必须再点开福袋核验,
    不是只读还开着的面板。先关面板(OCR到的面板X, 无X点图标收起),
    再点图标重开读状态; 重开失败回退参加后读屏并记明, 不盲点。"""
    t0 = time.time()
    xs = [l for l in d.get("lines", []) if l["text"].strip() in ("X", "x", "×")
          and l["x"] > 550 and l["y"] > 300]
    hits = icon_hits(d)
    if xs:
        x = max(xs, key=lambda l: l["y"]); tap(x["x"], x["y"])
    elif LAST_PANEL_SLOT:
        # 三人房三槽位(59/144/229)只有一个是福袋: 关面板点刚才打开的同一槽位,
        # 不用通用右图标优先, 免得点到优惠券/人气红包图标
        tap(LAST_PANEL_SLOT[0], LAST_PANEL_SLOT[1])
    elif hits:
        cx, cy = icon_candidates(hits)[0]; tap(cx, cy)
    else:
        # 没重开面板绝不记成功(Codex三轮): 沿用核验未知守房, 不追加读屏
        alog(room, "确认", "再点开核验: 未定位到关闭入口, 未重开面板, 核验未知守房不记成功", t0)
        return None
    time.sleep(2); d2 = ocr_safe()
    if d2 is None:
        alog(room, "确认", "再点开核验: 关面板后读屏失败, 状态不明冻结不拿旧画面确认", t0)
        return None
    # 三人会员面板文字是参与条件/未达成/去发表评论, 不是超级福袋/福袋奖品;
    # 只认旧关键词会把未关掉的会员面板当已关, 再点图标把面板点关后乱试槽位
    _open_keys = ("超级福袋", "福袋奖品", "任务已完成", "等待开奖",
                  "参与条件", "去发表评论", "会员红包", "人已参加", "未达成")
    if any(k in panel(d2)[0] for k in _open_keys):
        # 关一次没关掉: 再关一次(X或同一槽位), 还开着就强制重读核验, 不乱点其他槽位
        xs2 = [l for l in d2.get("lines", []) if l["text"].strip() in ("X", "x", "×")
               and l["x"] > 550 and l["y"] > 300]
        if xs2:
            x = max(xs2, key=lambda l: l["y"]); tap(x["x"], x["y"])
        elif LAST_PANEL_SLOT:
            tap(LAST_PANEL_SLOT[0], LAST_PANEL_SLOT[1])
        time.sleep(2); d3 = ocr_safe()
        if d3 is not None and not any(k in panel(d3)[0] for k in _open_keys):
            d2 = d3
        else:
            alog(room, "确认", "再点开核验: 两次关不掉面板, 未重开, 核验未知守房不记成功", t0)
            return None
    hits2 = icon_hits(d2)
    try:
        d_open = open_panel(room, hits2, prefer_slot=LAST_PANEL_SLOT) if (hits2 or LAST_PANEL_SLOT) else None
    except Exception as e:  # 重开内ocr超时别抛到外层回列表(Codex五轮): 核验未知守房, 不重试
        alog(room, "确认", f"再点开核验: 重开异常{e}, 核验未知守房不记成功不退房", t0)
        return None
    if d_open is not None:
        alog(room, "确认", f"再点开核验读到：{panel(d_open)[0][:240]}", t0)
        return d_open
    alog(room, "确认", "再点开核验: 重开面板失败, 状态不明冻结不拿旧画面确认", t0)
    return None
def join_confirmed(panel_txt, full_txt, line_texts):
    """参加确认门(纯函数可单测): 只看任务已完成/等待开奖/任务完成且无参与抽奖/去发表评论等待办。
    粉丝团按钮存在本身不再否决已完成状态: 2026-12-15 10:47彩虹夫妇/11:06潮爸老刘两轮
    页面已读到"任务已完成等待开奖"+"加入购物粉丝团 已达成", 旧门把FAN_KEYS当未完成标志误记未确认。
    参加流程里该点的加入粉丝团照常先点(上方attempt逻辑不变), 这里只改确认判定。"""
    if ("已参与" in full_txt or "参与成功" in full_txt) and not panel_pending_tasks(panel_txt, line_texts):
        return True
    done = any(k in panel_txt for k in ("任务已完成", "等待开奖", "任务完成"))
    if done and not panel_pending_tasks(panel_txt, line_texts):
        return True
    # 三人会员面板形态: 参与条件 发送评论:点点关注 未达成/已达成 点亮粉丝团 未达成/已达成,
    # 没有任务已完成/等待开奖字样; 全部已达成且无未达成、无待办即参加成功
    if ("未达成" not in panel_txt and panel_txt.count("已达成") >= 1
            and ("参与条件" in panel_txt or "人已参加" in panel_txt)
            and not panel_pending_tasks(panel_txt, line_texts)):
        return True
    return False
def is_redpacket(room): return any(r in room for r in REDPACKET)
def focus_window():
    h = now_dt().hour
    return h >= 23 or h < 2  # 23:00-01:30重点盯陈伯/旭旭宝宝/陈泽

def trio_all_present(room_names):
    """三人是否都在当前屏。只在三人齐了才不用翻屏: 2026-12-14晚陈伯在首屏时
    旧逻辑每轮重置翻屏计时, 陈泽/旭旭宝宝整晚没被往下翻找过(翻屏记录01:30才首次出现)。"""
    return all(any(t in name for name in room_names) for t in REDPACKET)

def trio_scan_due(hour, last_scan, now, queue_next_draw=None):
    """三人翻屏查找时机(纯函数可单测): 22:00-02:00每15分钟一次;
    队列下一轮10分钟内开奖不扫, 不拖返房。首屏没有三人不等于没开播,
    只看当前一屏会把下面几屏的三人落下(2026-12-14 22:25用户强调别落下)。"""
    if not (hour >= 22 or hour < 2):
        return False
    if now - last_scan < 900:
        return False
    if queue_next_draw is not None and queue_next_draw - now <= 600:
        return False
    return True

def join_decision(secs, join_at_s=180, return_lead_s=300):
    """参加决策纯函数(可单测): >300记队列绝不点, 181-300留在房内等, 25-180参加, <25太紧不点(2026-12-15四家汇总: 队列提前300秒返房)"""
    if secs is None: return "unknown"
    if secs > return_lead_s: return "queue"
    if secs > join_at_s: return "wait"
    if secs >= 25: return "join"
    return "too_late"

def anchored_secs(secs2, anchor_draw, now, tol=45):
    """重读倒计时只能微调参加时已锚定的开奖时间, 大幅偏离判定误读并按锚点算剩余。
    2026-12-15 14:02陈三废iPhone17实测: 参加时剩余176秒(开奖14:05:08), 确认重读
    误读成1秒无条件覆盖, 守房提前结束14:03:19退房, 开奖前约102秒离开资格失效。
    返回(剩余秒, 是否误读)。"""
    if not secs2:
        return (max(1, round(anchor_draw - now)) if anchor_draw else secs2), False
    if anchor_draw and abs((now + secs2) - anchor_draw) > tol:
        return max(1, round(anchor_draw - now)), True
    return secs2, False

def _release_claim(room, draw):
    """明确没点参加才释放认领让对方接管; 可能已参加(pj未开奖同批次)绝不释放。"""
    if COORD is None or not hasattr(COORD, "release_join_claim"):
        return
    pj = load_possibly_joined()
    if pj and pj.get("draw_epoch", 0) > time.time() and room_key(pj.get("room", "")) == room_key(room) and abs(pj["draw_epoch"] - draw) < 90:
        return
    if COORD.release_join_claim(COORD_ID, room_key, room, draw):
        alog(room, "协同", f"claim_release {iso(draw)}开奖轮明确未点参加, 释放认领待对方接管")
def _join_panel_inner(room, d, secs, prize):
    clicked_draw = None
    clicked_kinds = set()
    _pj = load_possibly_joined() or {}
    paid_total = _pj.get("paid_total", 0) if abs(float(_pj.get("draw_epoch") or 0) - (time.time() + (secs or 0))) < 180 else 0  # 重启续守保留已付额度不重复付(Codex三轮)
    for attempt in range(3):  # 点参加->再点开核验->有待办补点->再核验; 状态不明冻结不盲重
        alog(room, "参加决策", f"第{attempt+1}次 剩余{secs}秒 决策={join_decision(secs, CFG['join_at_s'], CFG['return_lead_s'])} join_at={CFG['join_at_s']} return_lead={CFG['return_lead_s']}", countdown_s=secs, prize=prize)
        if attempt > 0 and secs and secs > CFG["join_at_s"]:
            # 面板已翻到下一轮(剩余>180): 绝不再点, 否则未确认会锁房9分钟(08:20实测550秒)
            alog(room, "参加", f"面板已翻下一轮剩余{secs}秒>{CFG['join_at_s']}，停止点击记队列，不锁房")
            draw = time.time() + secs
            if not any(room_key(q.get("room","")) == room_key(room) and q.get("prize") == prize and abs(q["draw"] - draw) < 90 for q in queue):
                queue.append({"room": room, "prize": prize, "draw": draw, "found_at": iso()})
                queue.sort(key=lambda q: q["draw"]); save_queue()
            if clicked_draw and clicked_draw > time.time():
                res = stay(room, clicked_draw, prize)
                stats["rounds"].append({"room": room, "prize": prize, "draw_at": iso(clicked_draw),
                                         "join_remaining": None, "result": res, "confirmed": False})
            return False
        btn = find(d, JOIN_KEYS)
        # 评论按钮常写"发送评论"不在JOIN_KEYS里: 底部评论行一并纳入候选,
        # 否则面板只有粉丝团按钮被读到, 第二次又点粉丝团(陈伯/旭旭宝宝实测)
        for l in d.get("lines", []):
            if l["y"] > 1100 and "评论" in l["text"] and l not in btn:
                btn.append(l)
        if attempt > 0 and clicked_draw and not btn:
            alog(room, "参加", "首次已点状态不明, 冻结不盲重, 留房守到开奖")
            res = stay(room, clicked_draw, prize)
            stats["rounds"].append({"room": room, "prize": prize, "draw_at": iso(clicked_draw),
                                     "join_remaining": None, "result": res, "confirmed": False})
            return False
        btn = [b for b in btn if "并关注" not in b["text"] and "关注主播" not in b["text"]]  # 新增关注按钮不点, 无按钮不回落固定坐标(Codex四轮)
        # 粉丝团任务优先(2026-12-13 22:09用户定), 但每种任务只点一次:
        # 核验后只剩已点过的按钮就不重复点, 状态不明守房(choose_join_btn)
        chosen = choose_join_btn(btn, clicked_kinds, secs)
        if btn and chosen is None:
            alog(room, "参加", f"核验后只剩已点过的{sorted(clicked_kinds)}按钮, 不重复点, 状态不明留房守到开奖")
            if clicked_draw:
                res = stay(room, clicked_draw, prize)
                stats["rounds"].append({"room": room, "prize": prize, "draw_at": iso(clicked_draw),
                                         "join_remaining": None, "result": res, "confirmed": False})
            return False
        btn = [chosen] if chosen else []
        if not btn:
            if clicked_draw:
                alog(room, "参加", "已点参加未确认、面板无按钮，状态不明，留房守到开奖不退房")
                res = stay(room, clicked_draw, prize)
                stats["rounds"].append({"room": room, "prize": prize, "draw_at": iso(clicked_draw),
                                         "join_remaining": None, "result": res, "confirmed": False})
                return False
            alog(room, "参加", "面板无参加按钮，状态不明"); return False
        # payment guard: diamond amount >1 -> stop
        txt, _ = panel(d)
        dm = diamond_fee(txt)
        if dm is not None and dm + paid_total > 1 and "任务已完成" not in txt:
            alog(room, "参加", f"付费{dm}钻石超过1钻石，停下不付：{txt[:150]}")
            if clicked_draw:  # 已点参加补任务超1钻绝不退房(Codex P0)
                res = stay(room, clicked_draw, prize)
                stats["rounds"].append({"room": room, "prize": prize, "draw_at": iso(clicked_draw),
                                         "join_remaining": None, "result": res, "confirmed": False})
            return False
        t0 = time.time(); delay = random.uniform(2, 4); time.sleep(delay)
        clicked_draw = time.time() + secs
        if not clicked_kinds and not save_possibly_joined(room, prize, clicked_draw):
            alog(room, "参加", "可能已参加状态落盘失败, 不点参加防崩溃丢状态")
            return False
        if clicked_kinds:
            save_possibly_joined(room, prize, clicked_draw)  # 已点过补任务: 落盘失败也绝不退房
        click_secs = secs
        tap(btn[0]["x"], btn[0]["y"]); clicked_kinds.add(btn_kind(btn[0]["text"]))
        alog(room, "参加", f"第{attempt+1}次延迟{delay:.1f}秒点{btn[0]['text']}({btn[0]['x']},{btn[0]['y']})参加时剩余约{secs}秒",
             t0, tap={"x": btn[0]["x"], "y": btn[0]["y"]}, countdown_s=secs, prize=prize)
        time.sleep(3); d = ocr_safe()
        if d is None:  # 点击后读屏异常绝不回列表(Codex三轮): 状态不明守房
            alog(room, "参加", "点击后读屏异常, 状态不明留房守到开奖不退房")
            res = stay(room, clicked_draw, prize)
            stats["rounds"].append({"room": room, "prize": prize, "draw_at": iso(clicked_draw), "join_remaining": None, "result": res, "confirmed": False})
            return False
        txt2, _ = panel(d)
        # 去发表评论形态(陈伯实测): 点按钮弹出评论框(预设"点点关注"), 还要点发送才算参加
        snd = [l for l in d.get("lines", []) if l["text"].strip() == "发送"]
        if snd and btn_kind(btn[0]["text"]) == "comment":
            tap(snd[0]["x"], snd[0]["y"]); time.sleep(3); d = ocr_safe() or d; txt2, _ = panel(d)
            alog(room, "参加", f"去发表评论后点发送({snd[0]['x']},{snd[0]['y']})")
        # diamond confirm dialog: <=1 pay, >1 stop
        dm = diamond_fee(txt2)
        if dm is not None and "任务已完成" not in txt2:
            if dm + paid_total > 1:
                alog(room, "参加", f"付费确认{dm}钻石累计{dm + paid_total}超过1，停下不付；已点参加可能已参加，留房守到开奖")
                res = stay(room, clicked_draw, prize)
                stats["rounds"].append({"room": room, "prize": prize, "draw_at": iso(clicked_draw),
                                         "join_remaining": None, "result": res, "confirmed": False})
                return False
            cbtn = find(d, ["确认", "支付", "点亮"])
            if cbtn:
                # 额度先落盘再点确认(Codex四轮: 原点完才存, 确认后立即中断
                # 重启再见1钻弹窗会再付); 保存失败不付, 已点参加继续守房
                if not save_possibly_joined(room, prize, clicked_draw, paid_total=paid_total + dm):
                    alog(room, "参加", f"付费额度落盘失败, 不点确认不付; 已点参加可能已参加, 留房守到开奖")
                    res = stay(room, clicked_draw, prize)
                    stats["rounds"].append({"room": room, "prize": prize, "draw_at": iso(clicked_draw),
                                             "join_remaining": None, "result": res, "confirmed": False})
                    return False
                paid_total += dm
                tap(cbtn[0]["x"], cbtn[0]["y"]); time.sleep(3); d = ocr_safe() or d; txt2, _ = panel(d)
                alog(room, "参加", f"付费{dm}钻石已确认(额度已先落盘), 本轮累计{paid_total}钻")
        # 每次点参加后必须再点开福袋核验(2026-12-17用户重申), 面板开着也要关掉重开
        d = reopen_panel_verify(room, d)
        if d is None:
            alog(room, "确认", "核验重开失败, 状态不明冻结守房不确认成功")
            res = stay(room, clicked_draw, prize)
            stats["rounds"].append({"room": room, "prize": prize, "draw_at": iso(clicked_draw),
                                     "join_remaining": None, "result": res, "confirmed": False})
            return False
        txt2, _ = panel(d)
        secs2 = find_cd(d)
        secs, cd_bad = anchored_secs(secs2, clicked_draw, time.time())
        if cd_bad:
            alog(room, "确认", f"确认重读倒计时{secs2}秒与参加时开奖时间{iso(clicked_draw)}差超过45秒, 判定误读, 按参加时倒计时剩余{secs}秒守房不提前退房", countdown_s=secs, prize=prize)
        full2 = " ".join(texts(d))  # 确认看全屏: 图标区(y150-350)可能显示已参与/等待开奖, panel只取y>350会漏
        if join_confirmed(txt2, full2, texts(d)):
            draw_epoch = time.time() + secs
            save_possibly_joined(room, prize, draw_epoch, state="joined", paid_total=paid_total)
            stats["joined"] += 1; stats["join_remaining"].append(click_secs)  # 参加时剩余非核验时(Codex统计失真)
            alog(room, "确认", f"参加成功 {prize}，参加时剩余约{secs}秒，真实开奖{iso(draw_epoch)}，守房到开奖",
                 countdown_s=secs, prize=prize, draw_at=iso(draw_epoch))
            for q in list(queue):
                if q["draw"] < draw_epoch + 90 and abs(q["draw"] - draw_epoch) > 90:
                    stats["missed"].append(q["room"])
                    alog(q["room"], "错过", "守房撞时间，记错过"); queue.remove(q)
                elif abs(q["draw"] - draw_epoch) <= 90 and room_key(q.get("room","")) == room_key(room):
                    queue.remove(q)  # 同房同批次重复队列(OCR变体), 不是错过; 他房同时间不删, 留给撞时间记错过
            save_queue()
            res = stay(room, draw_epoch, prize, confirmed=True)
            stats["rounds"].append({"room": room, "prize": prize, "draw_at": iso(draw_epoch),
                                     "join_remaining": click_secs, "result": res, "confirmed": True})
            alog(room, "轮次汇总", f"{prize} 开奖{iso(draw_epoch)} 参加时剩余{secs}秒 结果:{res}",
                 prize=prize, draw_at=iso(draw_epoch), countdown_s=secs)
            return True
        alog(room, "确认", f"第{attempt+1}次再点开核验未确认, 待办{panel_pending_tasks(txt2, texts(d))}(全屏)：{full2[:300]}")
        if secs and secs < 20: break
    if "陈泽" in room and secs and secs > 40:
        # 陈泽一键评论失灵可手动输入评论(用户规则, 其余房不手动输入)
        try:
            d = ocr(); inp = find(d, ["说点什么", "发条评论", "写评论", "发表评论"])
            if inp:
                tap(inp[0]["x"], inp[0]["y"]); time.sleep(2)
                subprocess.run(["adb", "-s", CFG["device"], "shell", "input", "text", "666"],
                               capture_output=True, timeout=10)
                time.sleep(1); d = ocr(); snd = find(d, ["发送"])
                if snd:
                    tap(snd[0]["x"], snd[0]["y"]); time.sleep(3)
                    alog(room, "参加", "陈泽一键失灵, 已手动输入评论发送, 再点图标确认")
                    hit, d2, _wm = wait_icon(room, 32)
                    if hit:
                        d3 = open_panel(room, hit)
                        if d3 is not None:
                            t3, _ = panel(d3); s3 = find_cd(d3)
                            if ("任务已完成" in t3 or "等待开奖" in t3) and s3:
                                return "joined" == handle_panel(room, d3)
        except Exception as e:
            alog(room, "参加", f"陈泽手动评论异常 {e}")
    if clicked_draw:
        # 已点参加无法排除已参加: 绝不退房让位(四家P0), 守到开奖
        alog(room, "参加", "已点参加多次未确认，状态不明，留房守到开奖不退房")
        res = stay(room, clicked_draw, prize)
        stats["rounds"].append({"room": room, "prize": prize, "draw_at": iso(clicked_draw),
                                 "join_remaining": None, "result": res, "confirmed": False})
        return False
    stats["missed"].append(room)
    return False

def join_panel(room, d, secs, prize):
    """统一异常出口(2026-12-17收尾): 已点参加/可能已参加(点击前已落盘
    possibly_joined)之后任何通信异常(点参加/发送/付费确认tap抛错、核验关/重开
    tap抛错、读屏/ocr超时502、bridge/adb断、stay内异常)一律接到核验未知/
    状态不明守房: 守到开奖、零回列表、零退房、不补记成功、不重复点参加。
    未点参加(无未过期pj)异常保持原样上抛, 不误守。"""
    try:
        return _join_panel_inner(room, d, secs, prize)
    except Exception as e:
        pj = load_possibly_joined() or {}
        draw = pj.get("draw_epoch") or 0
        if not draw or draw <= time.time() or room_key(pj.get("room", "")) != room_key(room):
            raise
        alog(room, "参加", f"已点参加后通信异常{e}, 统一出口状态不明守房到开奖不退房不回列表不重复点")
        res = stay(room, draw, pj.get("prize", prize), confirmed=pj.get("state") == "joined")
        stats["rounds"].append({"room": room, "prize": pj.get("prize", prize),
                                 "draw_at": iso(draw), "join_remaining": None,
                                 "result": res, "confirmed": pj.get("state") == "joined"})
        return pj.get("state") == "joined"

def prize_segment(txt):
    """只看福袋奖品段，避免直播间 overlay 的 iPhone 字样误判（如拍立得轮）"""
    i = txt.find("福袋奖品")
    if i < 0: return txt
    seg = txt[i:i + 260]
    for cut in ("参与任务", "完成任务抽取", "加入粉丝团", "发送评论"):
        j = seg.find(cut, 10)
        if j > 0: seg = seg[:j]
    return seg

def stay_unknown(room, prize, max_s=1800):
    """已参加/可能已参加但倒计时未读到: 绝不自动退房(2026-12-15四家汇总, 改掉旧40分钟自动释放)。
    10/25/40分钟只告警升级, 继续守到读到倒计时转stay或开奖结果弹窗。"""
    t0 = time.time()
    global GUARD
    GUARD = {"room": room, "draw_epoch": time.time() + max_s, "prize": prize, "state": "unknown"}
    save_possibly_joined(room, prize, GUARD["draw_epoch"], state="unknown")
    alog(room, "守房", "已参加但倒计时未读到，留房轮询不退房(状态不明绝不自动退房)")
    warned = set()
    while True:
        elapsed = time.time() - t0
        for mark, label in ((600, "10分钟告警"), (1500, "25分钟升级告警"), (2400, "40分钟重大异常告警")):
            if elapsed >= mark and mark not in warned:
                warned.add(mark)
                alog(room, "守房", f"状态不明守房{label}: 仍未读到倒计时/结果, 继续守房不退房", t0, prize=prize)
                GUARD = {"room": room, "draw_epoch": time.time() + 600, "prize": prize, "state": "unknown"}
                write_status(room, "守房等开奖", f"状态不明{label}继续守房")
        time.sleep(15)
        if DEVICE_LOCK is not None and DEVICE_LOCK.held:
            DEVICE_LOCK.heartbeat(guard_state=GUARD)
        d = ocr_safe()
        if d is None: continue
        secs = find_cd(d)
        if secs:
            return stay(room, time.time() + secs, prize)
        txt = " ".join(texts(d))
        if "未中奖" in txt:
            try: close_popup(room, d)
            except Exception as e: alog(room, "守房/开奖", f"开奖后关结果弹窗异常{e}, 已开奖记未中奖")
            GUARD = None; clear_possibly_joined()
            alog(room, "守房/开奖", "未中奖（弹窗读到）", t0, prize=prize)
            return "未中奖（弹窗读到）"
        if "中奖" in txt and "未中奖" not in txt:
            GUARD = None; clear_possibly_joined()
            alog(room, "守房/开奖", f"弹窗含中奖字样需核实：{txt[:160]}", t0, prize=prize)
            return "弹窗含中奖字样需核实"

def handle_panel(room, d, _retry=0):
    if not is_followed(room):  # 参加函数入口守名单, 仿冒/未关注不进参加(Codex三轮)
        alog(room, "跳过", "本账号未关注, 只抽已关注, 面板不参加"); return "skip"
    t0 = time.time(); txt, _ = panel(d); secs = find_cd(d)
    seg = ocr_fix(prize_segment(txt))
    prize = prize_of(seg)
    drawt = iso(time.time() + secs) if secs else "未读到"
    alog(room, "读奖品倒计时", f"{txt[:150]}；倒计时约{secs}秒，真实开奖{drawt}，决策={join_decision(secs, CFG['join_at_s'], CFG['return_lead_s'])}", t0,
         countdown_s=secs, prize=prize, draw_at=drawt if secs else None,
         ocr_ms=d.get("ocr_ms"), shot_ms=d.get("shot_ms"))
    if ("任务已完成" in txt or "等待开奖" in txt) and not find(d, ["参与抽奖", "一键发表评论", "去发表评论"]) and not panel_pending_tasks(txt, texts(d)):
        if CFG.get("mode") == "live" and secs:
            res = stay(room, time.time() + secs, prize, confirmed=True)
            stats["rounds"].append({"room": room, "prize": prize, "draw_at": iso(time.time() + secs),
                                     "join_remaining": None, "result": res, "confirmed": True})
            return "joined"
        if CFG.get("mode") == "live":
            res = stay_unknown(room, prize)
            stats["rounds"].append({"room": room, "prize": prize, "draw_at": None,
                                     "join_remaining": None, "result": res, "confirmed": False})
            return "joined"
        return "already"
    is_target = is_target_prize(seg, room, txt)
    if is_target:
        record_target_prize(room, prize)
    if not CFG.get("all_prizes") and not is_target:
        if False:  # 整房放行已删(Codex四轮): 会员红包只在is_target_prize认标记, 陈伯洗衣液等非目标照常跳过
            pass
        elif "福袋奖品" not in txt and secs is None:
            alog(room, "跳过", "奖品段未明确读到(识图不确定), 不启动非目标冷却"); return "fail"
        else:
            qt = queued_target_after(queue, room, time.time(), secs, CFG["return_lead_s"]) if _retry == 0 else None
            if qt:
                alog(room, "跳过", f"非目标奖品{prize}剩余{secs}秒, 同房队列目标轮{qt.get('prize')} {iso(qt['draw'])}开奖在后, 不上冷却, 等本批开奖后重读面板")
                time.sleep(secs + 6); d2 = ocr_safe()
                if d2 is not None and "超级福袋" in panel(d2)[0]:
                    return handle_panel(room, d2, _retry=1)
                alog(room, "返房", "等更早非目标批次开奖后面板未读到, 保留队列目标轮重试进房")
                return "retry_queue"
            wait_s, streak = record_non_target(room, prize)
            alog(room, "跳过", f"非目标奖品