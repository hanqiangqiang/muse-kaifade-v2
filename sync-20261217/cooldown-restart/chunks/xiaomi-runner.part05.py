# xiaomi runner.py part 5/5 (redacted copy, concat in order = ../xiaomi/runner.py)
stag = COORD.browse_stagger(COORD_PEER[0], time.time(), next_browse_at)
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
                    alog("通道","停抽","Windows与小米局域网adb断开, 停抽归还, 等Windows重新连通授权后再由watchdog启动")
                    _exit_reason="health_fail"
                    return
                else:
                    time.sleep(10)
                continue
            if any("你关注的人暂未开播" in t for t in texts(d)):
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
                # 小米关注少, 列表下方是推荐服装店(2026-12-16实测连进随机店浪费):
                # 巡房只进重点房/已知主播名单, 随机推荐房不进; 队列返房走find_in_list不受此限
                if not (is_focus(name) or is_followed(name) or any(a in name for a in A)): continue  # 已关注孙铱普通巡房不跳过(Codex P1)
                if (any(s in name for s in skip_set) and not is_focus(name)) or "正在" in name: continue
                if not is_followed(name): continue  # 只抽已关注名单(2026-12-17用户)
                if room_next_scan(name) > time.time(): continue  # 双轨退避/非目标冷却, 重点房不绕过
                if COORD is not None and COORD.peer_recently_checked(room_key, name, COORD_PEER[0], time.time(), within=120 if is_focus(name) else 300):
                    continue  # 协同查房去重: 对方120秒内刚查过, 我去别的房
                if known_far_round(name, time.time()): continue  # 本机/对方共享已知远期同房不重复进(Codex五轮)
                cd = 120 if is_focus(name) else (240 if (focus_window() and is_redpacket(name)) else (420 if any(a in name for a in A) else 600))
                if time.time() - visited_at.get(room_key(name), 0) < cd: continue
                if ay > 1380:
                    # 到期重点房卡在列表最底行(2026-12-15琦儿y=1429全天被跳过, 每小时查1次逾期3小时):
                    # 记下稍后上滑把它带到可点区域, 不许一直选低优先级房把它饿死
                    if is_focus(name) and bottom_focus is None:
                        bottom_focus = (name, ax, ay)
                    continue
                cand = (name, ax, ay); break
            if bottom_focus and (cand is None or _ord(bottom_focus[0]) < _ord(cand[0])) \
                    and (not queue or min(x["draw"] for x in queue) - time.time() > 420) \
                    and time.time() - _last_focus_scroll.get(room_key(bottom_focus[0]), 0) > 600:
                _last_focus_scroll[room_key(bottom_focus[0])] = time.time()
                alog(bottom_focus[0], "查房", f"到期重点房在列表最底行y={bottom_focus[2]}点不到, 上滑带到可点区域再查(不一直跳过)")
                swipe(360, 1150, 360, 750); time.sleep(3); continue
            if not cand:
                # 列表底部(2026-12-15 01:26-01:38实测空转12分钟): 读到暂时没有更多了,
                # 或上滑后房间一模一样=已到底, 立刻回顶部下拉刷新重新查房,
                # 不再反复上滑同一屏6次+等30秒
                sig = tuple(r[0] for r in rooms)
                at_bottom = any(k in t for t in texts(d)
                                for k in ("暂时没有更多", "没有更多了", "暂无更多"))
                if at_bottom or (swipes > 0 and sig == last_list_sig):
                    alog("列表页", "查房", "列表已到底，回顶部刷新重新查房")
                    scroll_to_top(); swipe(360, 500, 360, 1300); time.sleep(5)
                    swipes = 0; last_list_sig = None; continue
                if swipes < 1:
                    # 小米关注主播在顶部2屏, 再往下是推荐服装店(2026-12-16实测),
                    # 只上滑1屏, 不翻进推荐区浪费约45秒/轮
                    last_list_sig = sig
                    alog("列表页", "查房", "本屏无新房间，上滑查更多")
                    swipe(360, 1200, 360, 500); time.sleep(3); swipes += 1; continue
                if queue:
                    wait_s = max(0, min(60, queue[0]["draw"] - time.time() - CFG["return_lead_s"]))
                    alog("列表页", "查房", f"无新房间，队列下一轮{queue_str()}，回顶部等{wait_s:.0f}秒")
                    # 等队列前先回顶部再清swipes(2026-12-16小米实测: 只清计数不回顶,
                    # 每等60秒再上滑一屏, 越翻越深进服装店区, 返房前还要花约40秒爬回顶部)
                    scroll_to_top()
                    wait_s = max(0, min(60, queue[0]["draw"] - time.time() - CFG["return_lead_s"]))
                    time.sleep(wait_s + 1); swipes = 0
                    navigate_to_list(); continue
                alog("列表页", "查房", "无新房间，回顶部等30秒刷新")
                scroll_to_top()
                time.sleep(27); navigate_to_list(); swipes = 0; continue
            name, ax, ay = cand
            visited_at[room_key(name)] = time.time()
            try:
                r = check_room(name, ax, ay)
                alog(name, "查房结果", r)
                if r == "skip_claimed":
                    visited_at.pop(room_key(name), None)  # 对方在查, 我没进房不占查房间隔
                if r == "panelfail" and is_focus(name):
                    # 重点房福袋页没打开不是查完了: 清120秒查房间隔立刻重进,
                    # 否则图标倒计时<2分钟时整轮被间隔挡掉(2026-12-17 01:07陈伯实测)
                    visited_at.pop(room_key(name), None)
            except Exception as e:
                alog(name, "执行异常", f"{e}\n{traceback.format_exc()[-500:]}")
                try: navigate_to_list()
                except Exception: pass
    except Exception:
        _exit_reason="crash"
        raise
    else:
        if _exit_reason == "crash_or_unknown":
            _exit_reason="deadline_or_stop_file"
    finally:
        # 停抽/拔电/归还恢复原版(2026-12-16用户): 明确停抽或四条件失效才恢复;
        # 通道/程序瞬时故障且四条件仍满足时留抽奖配置等watchdog拉起续抽, 不来回切。
        # 正在等开奖时restore_original自己会跳过, 开奖后watchdog按条件失效恢复。
        try:
            if _exit_reason.startswith("gate_fail") or _exit_reason in ("max_joins", "deadline_or_stop_file"):
                restore_original(f"runner结束 {_exit_reason}")
            else:
                _gok2,_greason2=gate_check()
                if not _gok2:
                    restore_original(f"runner结束 {_exit_reason} 且四条件失效: {_greason2}")
                else:
                    alog("通道","显示配置",f"runner结束 {_exit_reason} 但四条件仍满足, 暂留抽奖配置等拉起续抽")
        except Exception as _e:
            alog("通道","显示配置",f"退出恢复原版异常 {_e}, 期望配置已落盘待watchdog重试")
        alog("汇总", "runner结束", f"mode={CFG.get('mode')} 参加成功{stats['joined']}轮 发现{stats['discovered']} "
             f"参加时剩余{stats['join_remaining']} 守房{stats['stay_secs']} 错过{stats['missed']} 轮次{stats['rounds']}")
        elog()
        _cleanup_locks(lock)

if __name__ == "__main__":
    main()
