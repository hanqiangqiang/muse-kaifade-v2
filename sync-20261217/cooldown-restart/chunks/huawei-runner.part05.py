# huawei runner.py part 5/5 (redacted copy, concat in order = ../huawei/runner.py)
  # 只抽已关注名单(2026-12-17用户)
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
                    swipe(360, 500, 360, 1300); time.sleep(2)
                    swipe(360, 500, 360, 1300); time.sleep(2)
                    swipe(360, 500, 360, 1300); time.sleep(5)
                    swipes = 0; last_list_sig = None; continue
                if swipes < 6:
                    last_list_sig = sig
                    alog("列表页", "查房", "本屏无新房间，上滑查更多")
                    swipe(360, 1200, 360, 500); time.sleep(3); swipes += 1; continue
                if queue:
                    wait_s = max(0, min(60, queue[0]["draw"] - time.time() - CFG["return_lead_s"]))
                    alog("列表页", "查房", f"无新房间，队列下一轮{queue_str()}，等{wait_s:.0f}秒")
                    time.sleep(wait_s + 1); swipes = 0
                    navigate_to_list(); continue
                alog("列表页", "查房", "无新房间，回顶部等30秒刷新")
                swipe(360, 500, 360, 1300); time.sleep(3); swipe(360, 500, 360, 1300)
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
    finally:
        alog("汇总", "runner结束", f"mode={CFG.get('mode')} 参加成功{stats['joined']}轮 发现{stats['discovered']} "
             f"参加时剩余{stats['join_remaining']} 守房{stats['stay_secs']} 错过{stats['missed']} 轮次{stats['rounds']}")
        elog()
        if DEVICE_LOCK is not None:
            DEVICE_LOCK.release()
        try: os.remove(lock)
        except Exception: pass

if __name__ == "__main__":
    main()
