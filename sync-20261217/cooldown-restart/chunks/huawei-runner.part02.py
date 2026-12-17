# huawei runner.py part 2/5 (redacted copy, concat in order = ../huawei/runner.py)
                                "shot_ms": d.get("shot_ms"), "ocr_ms": d.get("ocr_ms")})
            return d
        except Exception as e:
            last = e; time.sleep(2)
    clog("ocr_fail", str(last))
    raise last
def ocr_safe():
    try: return ocr()
    except Exception: return None
def ocr_region(region):
    """裁剪识图(2026-12-17提速): 只截左上角图标区轮询, 图标一弹出立刻点。"""
    return _req(f"/ocr?region={region[0]},{region[1]},{region[2]},{region[3]}")
def ocr_region_safe(region):
    try: return ocr_region(region)
    except Exception: return None
def tap(x, y): return _req("/tap", {"x": int(x), "y": int(y)})
def key(c): return _req("/key", {"code": c})
def swipe(x1, y1, x2, y2): return _req("/swipe", {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "ms": 400})
def texts(d): return [l["text"] for l in d.get("lines", [])]
def find(d, keys): return [l for l in d.get("lines", []) if any(k in l["text"] for k in keys)]
def panel(d):
    lines = [l for l in d.get("lines", []) if l["y"] > 350]
    return " ".join(l["text"] for l in lines), lines

# 弹窗清单(实测, 2026-12-14罗列): 一般按X取消, 绝不点领取/支付/开心收下/立即使用/抽/抢。
# 福袋面板、粉丝团任务、会员红包(三人组)是参加入口, 不在此关。更新/权限弹窗未实测, 不编造关键词。
POPUPS = [
    # 隐私指引(2026-12-15 11:39实测): 强停重开后弹"个人信息保护指引",
    # 不同意(361,1015)/同意(360,1104); 不处理则回列表全被挡、反复强停打转。
    # 必须精确匹配"同意"整行, 子串匹配会误点"不同意"。
    ("隐私指引", ("个人信息保护指引",), (360, 1104)),
    # 系统无响应(2026-12-14 13:49实测): "抖音无响应。是否将其关闭?" 关闭应用(247,1288)/等待(216,1383)
    # 不处理则回列表点按全被弹窗挡住, 原地打转16分钟; 必须点关闭应用重开, 绝不点等待
    ("应用无响应", ("无响应。是否将其关闭", "无响应，是否将其关闭", "无响应,是否将其关闭"), (247, 1288)),
    ("支付/团购", ("放弃支付", "立即支付", "确认付款", "收银台"), None),
    ("优惠券", ("券福利", "立即使用", "开心收下", "0.01元得", "领取直播间优惠券", "抖音月付"), (360, 1159)),
    ("转盘", ("新用户专享抽奖福利", "恭喜抽到特等奖"), (50, 650)),
    ("小窗提示", ("开启小窗", "继续等待福袋"), None),  # 点"暂时不用"
    ("会员页", ("专属会员", "充值并支付"), None),      # 点"我知道了", 绝不充值
    ("开奖结果", ("未中奖，好运在路上",), (360, 1149)),  # 点X, 不点"我知道了"(会开商品页)
]
def popup_kind(txt):
    for kind, keys, _ in POPUPS:
        if kind == "应用无响应" and "关闭应用" not in txt: continue  # 防聊天文字误判
        if any(k in txt for k in keys): return kind
    return None

def close_popup(room, d, allow_back=False):
    """读屏有弹窗就按X关掉, 关完复读确认。返回新读屏; 无弹窗返回None。
    返回键在直播间会退房(09:43实测), 默认不用, 只有allow_back(列表/刷视频)才用。"""
    txt = " ".join(texts(d)); kind = popup_kind(txt)
    if not kind: return None
    t0 = time.time()
    if kind == "应用无响应":
        btn = find(d, ["关闭应用"])
        if btn: tap(btn[0]["x"], btn[0]["y"])
        else: tap(247, 1288)  # 13:49实测坐标兜底
        time.sleep(3)
        # 关闭后重开抖音, 后续navigate_to_list走我→关注→直播中回列表
        try:
            subprocess.run(["adb", "-s", CFG["device"], "shell", "monkey", "-p", "com.ss.android.ugc.aweme",
                            "-c", "android.intent.category.LAUNCHER", "1"],
                           capture_output=True, timeout=20)
        except Exception as e:
            alog(room, "关弹窗", f"应用无响应点关闭应用后重开抖音失败 {e}", t0)
            return ocr_safe() or d
        time.sleep(8)
        d2 = ocr_safe()
        gone = d2 is not None and popup_kind(" ".join(texts(d2))) != kind
        alog(room, "关弹窗", f"应用无响应点关闭应用重开抖音{'成功' if gone else '未确认'}, 不点等待", t0)
        return d2 if d2 is not None else d
    if kind == "支付/团购":
        btn = find(d, ["放弃支付", "确定放弃"])
        if btn: tap(btn[0]["x"], btn[0]["y"])
        elif allow_back: key(4)
        else:
            alog(room, "关弹窗", "支付页无放弃支付且在房内不用返回键, 不点支付", t0); return d
    elif kind == "隐私指引":
        btn = [l for l in d.get("lines", []) if l["text"].strip() == "同意"]
        if btn: tap(btn[0]["x"], btn[0]["y"])
        else: tap(360, 1104)  # 11:47实测坐标兜底
    elif kind in ("小窗提示", "会员页"):
        btn = find(d, ["暂时不用"] if kind == "小窗提示" else ["我知道了"])
        if btn: tap(btn[0]["x"], btn[0]["y"])
        elif allow_back: key(4)
        else: return d
    else:
        xs = [l for l in d.get("lines", []) if l["text"].strip() in ("X", "x", "×") and l["y"] > 400]
        if xs:
            x = max(xs, key=lambda l: l["y"]); tap(x["x"], x["y"])
        else:
            fx, fy = dict((k, v) for k, _, v in POPUPS)[kind]; tap(fx, fy)
    time.sleep(2); d2 = ocr_safe()
    gone = d2 is not None and popup_kind(" ".join(texts(d2))) != kind
    if not gone and allow_back:
        key(4); time.sleep(2); d2 = ocr_safe()
        gone = d2 is not None and popup_kind(" ".join(texts(d2))) != kind
    _how = "点同意关闭" if kind == "隐私指引" else "按X关闭"
    alog(room, "关弹窗", f"{kind}弹窗{_how}{'成功' if gone else '未确认关掉'}, 不领取不支付", t0)
    return d2 if d2 is not None else d

def health():
    try:
        return _req("/health", timeout=10)
    except Exception as e:
        return {"ok": False, "err": str(e)}

def adb_reconnect():
    dev = CFG["device"]
    subprocess.run(["adb", "disconnect", dev], capture_output=True, timeout=15)
    r = subprocess.run(["adb", "connect", dev], capture_output=True, timeout=15)
    out = (r.stdout + r.stderr).decode(errors="ignore").strip()
    clog("adb_reconnect", out)
    return out

def recover_app(room):
    t0 = time.time()
    subprocess.run(["adb", "-s", CFG["device"], "shell", "am", "force-stop", "com.ss.android.ugc.aweme"],
                   capture_output=True, timeout=15)
    time.sleep(2)
    subprocess.run(["adb", "-s", CFG["device"], "shell", "monkey", "-p", "com.ss.android.ugc.aweme",
                    "-c", "android.intent.category.LAUNCHER", "1"], capture_output=True, timeout=20)
    time.sleep(8)
    alog(room, "通道断恢复", "强制停止抖音重开", t0)

DOUYIN_PKG = "com.ss.android.ugc.aweme"
def foreground_pkg():
    try:
        r = subprocess.run(["adb", "-s", CFG["device"], "shell",
                            "dumpsys window windows | grep -E 'mCurrentFocus|mFocusedApp'"],
                           capture_output=True, timeout=12)
        out = (r.stdout or b"").decode(errors="ignore")
        m = re.search(r"mCurrentFocus=Window\{[^}]*\s([\w.]+)/", out)
        if m: return m.group(1)
        m = re.search(r"mFocusedApp=.*?([\w.]+)/", out)
        return m.group(1) if m else None
    except Exception:
        return None

def parse_wakefulness(out):
    """纯函数可单测: dumpsys power输出→awake/asleep/None。
    2026-12-16实测华为输出 mWakefulness=Awake + Display Power: state=ON;
    stay_on_while_plugged_in=7仍息屏(充电电流0), 不能只靠设置, 必须代码自愈。"""
    if not out: return None
    m = re.search(r"mWakefulness=(\w+)", out)
    if m:
        return "awake" if m.group(1) == "Awake" else "asleep"
    m = re.search(r"Display Power: state=(\w+)", out)
    if m:
        return "awake" if m.group(1) == "ON" else "asleep"
    return None

def screen_state():
    try:
        r = subprocess.run(["adb", "-s", CFG["device"], "shell",
                            "dumpsys power | grep -E 'mWakefulness=|Display Power'"],
                           capture_output=True, timeout=12)
        return parse_wakefulness((r.stdout or b"").decode(errors="ignore"))
    except Exception:
        return None

def is_lock_screen(d):
    """锁屏密码页: 只认明确密码/PIN/图案字样, 认到停手不输入不乱滑。"""
    if not d: return False
    tx = " ".join(texts(d))
    return any(k in tx for k in ("输入密码", "请输入密码", "输入PIN", "请输入PIN",
                                  "绘制解锁图案", "图案解锁", "密码错误"))

def ensure_screen_awake(room="列表页"):
    """息屏自愈(2026-12-16 09:07实测: 手机息屏后识图空画面、回列表全失败、
    反复强停重开抖音, 错过秦磊09:12:44与陈三废09:16:06两轮)。
    亮屏直接返回True不按键; 息屏keyevent 224唤醒后读屏确认;
    锁屏密码页停下汇报, 绝不输入密码/PIN。返回是否已亮屏可读。"""
    st = screen_state()
    if st == "awake":
        return True
    if st is None:
        return False  # 读不到状态不乱按键, 交原回列表/通道恢复路径
    t0 = time.time()
    alog(room, "息屏唤醒", "发现息屏(mWakefulness非Awake), keyevent 224唤醒", t0)
    for _ in range(2):
        try:
            subprocess.run(["adb", "-s", CFG["device"], "shell", "input", "keyevent", "224"],
                           capture_output=True, timeout=15)
        except Exception as e:
            alog(room, "息屏唤醒", f"唤醒按键失败 {e}", t0)
            return False
        time.sleep(2)
        if screen_state() == "awake":
            break
    d = ocr_safe()
    if is_lock_screen(d):
        alog(room, "息屏唤醒", "唤醒后是锁屏密码页, 停下不输入密码/PIN, 等用户解锁", t0)
        return False
    if screen_state() == "awake" and d and d.get("lines"):
        alog(room, "息屏唤醒", f"唤醒成功, 读屏{len(d['lines'])}行, 继续回列表/查房", t0)
        return True
    if screen_state() == "awake":
        # 亮屏但读屏空: 可能是滑动解锁页, 上滑一次再确认(密码页上方已停手)
        try:
            subprocess.run(["adb", "-s", CFG["device"], "shell", "input", "swipe",
                            "360", "1200", "360", "500", "400"],
                           capture_output=True, timeout=15)
        except Exception:
            pass
        time.sleep(2)
        d = ocr_safe()
        if is_lock_screen(d):
            alog(room, "息屏唤醒", "上滑后是锁屏密码页, 停下不输入密码/PIN, 等用户解锁", t0)
            return False
        ok = bool(d and d.get("lines"))
        alog(room, "息屏唤醒", f"唤醒后读屏空, 上滑解锁{'成功读屏'+str(len(d['lines']))+'行' if ok else '仍读不到画面'}", t0)
        return ok
    alog(room, "息屏唤醒", "唤醒两次仍息屏, 交通道恢复路径处理", t0)
    return False

def ensure_douyin_foreground(room="列表页"):
    # 自愈兜底(2026-12-14 08:00): 抖音不在前台(通知页/桌面/别的App)时回列表点按全无效,
    # 先拉起抖音再走回列表; 只拉起不强停, 不打断已有页面状态
    pkg = foreground_pkg()
    if pkg is None or pkg == DOUYIN_PKG:
        # 识别不出前台时不乱拉起: monkey 拉已在前台的抖音可能把直播间顶回首页
        return False
    t0 = time.time()
    try:
        subprocess.run(["adb", "-s", CFG["device"], "shell", "monkey", "-p", DOUYIN_PKG,
                        "-c", "android.intent.category.LAUNCHER", "1"],
                       capture_output=True, timeout=20)
    except Exception as e:
        alog(room, "通道断恢复", f"非抖音页面(前台={pkg})拉起抖音失败 {e}", t0)
        return False
    time.sleep(6)
    alog(room, "通道断恢复", f"非抖音页面(前台={pkg})已拉起抖音, 前台复核={foreground_pkg()}", t0)
    return True

def is_live_list(d):
    tx = texts(d)
    return (any(l["text"] == "正在直播" and l["y"] < 150 for l in d.get("lines", []))
            and not any("我的关注" in t or "隐私设置" in t for t in tx)
            and not any("你关注的人暂未开播" in t for t in tx))

def is_login_page(d):
    # 账号退出登录(2026-12-15 11:56实测): 停在手机号登录页, 回列表点按/返回键全无效,
    # 反复强停重开只会打断用户手动登录; 认到就停手等待, 只读屏复查。
    if not d: return False
    tx = " ".join(texts(d))
    return "登录后，体验完整功能" in tx or ("请输入手机号" in tx and "验证并登录" in tx)

_nav_fail_streak = [0]
def _navigate_once_safe():
    # 2026-12-17 02:38实测: 空列表等60秒后navigate_to_list里ocr 502未捕获,
    # runner直接崩溃退出, 靠watchdog 121秒后拉起。回列表通道异常只记日志+重连,
    # 返回None交主循环继续, 绝不因一次识图502退出。
    try:
        return _navigate_once()
    except Exception as e:
        alog("列表页", "执行异常", f"回列表识图/通道异常,不退出主循环: {e}")
        try:
            h = health(); clog("health_after_ocr_fail", str(h))
            if not h.get("ok"):
                adb_reconnect()
        except Exception:
            pass
        time.sleep(5)
        return None

def navigate_to_list():
    while True:
        d = _navigate_once_safe()
        while d is not None and is_login_page(d):
            _nav_fail_streak[0] = 0
            alog("列表页", "等待登录", "抖音已退出登录,停在手机号登录页;不点按不按返回键不强停,等用户在华为手机上重新登录,45秒后只读屏复查")
            time.sleep(45)
            d = ocr_safe()
            if d is not None and not is_login_page(d):
                alog("列表页", "等待登录", "已离开登录页,恢复回直播列表")
                d = _navigate_once_safe()
        while d is not None and is_lock_screen(d):
            _nav_fail_streak[0] = 0
            alog("列表页", "等待解锁", "锁屏密码页,停下不输入密码/PIN不乱滑,等用户在华为手机上解锁,45秒后只读屏复查")
            time.sleep(45)
            d = ocr_safe()
            if d is not None and not is_lock_screen(d):
                alog("列表页", "等待解锁", "已离开锁屏页,恢复回直播列表")
                d = _navigate_once_safe()
        if d is not None:
            _nav_fail_streak[0] = 0
            return d
        _nav_fail_streak[0] += 1
        # 连续回列表失败3次(13:49无响应弹窗打转16分钟教训): 不再原地重试, 强制停止重开再走一次
        if _nav_fail_streak[0] >= 3:
            alog("列表页", "通道断恢复", f"连续回列表失败{_nav_fail_streak[0]}次, 强制停止抖音重开")
            _nav_fail_streak[0] = 0
            recover_app("列表页")
            continue
        return None

def _navigate_once():
    ensure_screen_awake()  # 息屏先唤醒再回列表, 否则点按/强停全无效(2026-12-16实测)
    ensure_douyin_foreground()
    for attempt in range(5):
        d = ocr()
        if is_lock_screen(d): return d  # 交navigate_to_list停手等待解锁, 不输入密码
        if popup_kind(" ".join(texts(d))):
            d = close_popup("列表页", d, allow_back=True)
        tx = texts(d)
        if is_login_page(d): return d  # 交navigate_to_list停手等待登录, 不点按不按返回键
        if attempt == 2 and not is_live_list(d):
            # 两轮点按仍回不了列表: 可能抖音被切到后台/通知页, 再拉起一次
            if ensure_douyin_foreground():
                continue
        if any("通知消息" in t or "超级福袋助手" in t for t in tx):
            key(4); time.sleep(1); continue
        if any("分享给" in t or "分享此刻" in t for t in tx):
            key(4); time.sleep(1); continue
        if any(t.startswith("作品") for t in tx) and any("橱窗" in t for t in tx):
            key(4); time.sleep(1); continue
        if is_live_list(d): return d
        if any("隐私设置" in t for t in tx):
            key(4); time.sleep(1); continue
        if any("打开看看" in t or "复制的口令" in t for t in tx):
            key(4); time.sleep(1); continue
        if any("直播已结束" in t for t in tx):
            hit = [l for l in d["lines"] if "去关注频道" in l["text"]]
            if hit: tap(hit[0]["x"], hit[0]["y"])
            else: key(4)
            time.sleep(3); continue
        hit = [l for l in d["lines"] if l["text"] == "直播" and l["y"] < 220 and l["x"] < 420]
        if hit:
            tap(hit[0]["x"], hit[0]["y"]); time.sleep(1.5); continue
        hit = [l for l in d["lines"] if l["text"].startswith("直播") and 300 < l["y"] < 460 and l["x"] < 420]
        if hit:
            tap(hit[0]["x"], hit[0]["y"]); time.sleep(1.5); continue
        hit = [l for l in d["lines"] if l["text"] == "关注" and 450 < l["y"] < 650]
        if hit:
            tap(hit[0]["x"], hit[0]["y"]); time.sleep(1.5); continue
        hit = [l for l in d["lines"] if l["text"] == "我" and l["y"] > 1350 and l["x"] > 550]
        if hit:
            tap(hit[0]["x"], hit[0]["y"]); time.sleep(1.5); continue
        if any("你关注的人暂未开播" in t for t in tx):
            return d
        key(4); time.sleep(2)
    d = ocr()
    if is_login_page(d): return d
    return d if is_live_list(d) else None

def list_rooms():
    d = ocr()
    if any("你关注的人暂未开播" in t for t in texts(d)):
        return [], d
    if not is_live_list(d) or any("分享给" in t for t in texts(d)):
        d = navigate_to_list()
        if d is None: return [], ocr()
        if any("你关注的人暂未开播" in t for t in texts(d)): return [], d
    rooms = []
    for l in d["lines"]:
        if (l["y"] >= 500 and l["text"] not in ("红包", "卖货") and 2 <= len(l["text"]) <= 12
                and not re.search(r"卖货|直播间|万人|热销|消费券|大促|欢迎|商品|推荐|直播中|正在直播|10万|收官|决赛|来也|大舞台|正在|我的关注|综合排序|全部|已关注|群聊|作品未看|店铺|橱窗|隐私|暂时没有更多|没有更多了|暂无更多", l["text"])):
            ax = 65 if l["x"] < 360 else 405
            rooms.append((l["text"], ax, l["y"]))
    alog("列表页", "查房发现", f"列表房间{[r[0] for r in rooms]}")
    rooms = [r for r in rooms if not is_pseudo_room(r[0])]  # 伪房名不进候选/找房, 防绕冷却进真房
    return rooms, d

def exit_room(room):
    t0 = time.time()
    for i in range(2):
        tap(675, 100); time.sleep(1.2); d = ocr_safe()
        if d is not None and is_live_list(d):
            alog(room, "退房", f"点退房X(675,100)第{i+1}次回列表", t0, tap={"x": 675, "y": 100}); return d
        if d is not None and any("我的关注" in t for t in texts(d)): break
    key(4); time.sleep(2); d = ocr_safe()
    if d is not None and is_live_list(d):
        alog(room, "退房", "X两次无反应，按系统返回键回列表", t0); return d
    d = navigate_to_list()
    if d is not None:
        alog(room, "退房", "返回键后经我→关注→直播回列表", t0); return d
    alog(room, "退房", "返回键也无效，强制停止抖音重开", t0)
    recover_app(room); d = navigate_to_list()
    if d is not None:
        alog(room, "退房", "强停重开后回列表", t0); return d
    alog(room, "退房", "强停重开后仍未能回列表", t0); return ocr()

def page_stable(d):
    """页面是否已加载成直播间(区分真无图标与未加载完整): 有直播间标志文字才算稳定。"""
    if not d or len(d.get("lines", [])) < 5: return False
    txt = " ".join(texts(d))
    if any(k in txt for k in ("加载中", "正在加载", "网络异常", "点击重试")): return False
    if is_live_list(d): return False  # 仍停直播列表不算进房稳定(Codex三轮: 列表页含直播/关注曾被算完整观察无图标)
    return any(k in txt for k in ("关注", "粉丝", "直播", "评论", "说点什么", "购物", "福袋", "红包"))
def maybe_wake_in_wait(room, empty_streak, wake_tries):
    """等图标途中息屏唤醒(2026-12-16四家审查唯一证据硬小改): 连续2次读屏空/超时
    才查息屏, 确认息屏才唤醒, 亮屏绝不按键; 每轮等图标最多唤醒2次防死循环。
    返回 (wake_tries, lock_stop): lock_stop=True表示唤醒后锁屏密码页, 停手退出等待。"""
    if empty_streak < 2 or wake_tries >= 2:
        return wake_tries, False
    if screen_state() != "asleep":
        return wake_tries, False
    wake_tries += 1
    alog(room, "等图标", f"途中连续{empty_streak}次读屏空且确认息屏, 立刻唤醒(第{wake_tries}次)", time.time())
    ensure_screen_awake(room)
    d = ocr_safe()
    if is_lock_screen(d):
        alog(room, "等图标", "唤醒后锁屏密码页, 停手不输入密码, 退出等图标", time.time())
        return wake_tries, True
    return wake_tries, False

def wait_icon(room, wait=30):
    """返回 (hits, d, meta): meta含icon_first_seen_s(首次可见秒数, 供50次样本校准)、
    complete(完整观察且页面稳定, 无图标才可计数)、ui_unresolved(页面未加载完整)。"""
    ensure_screen_awake(room)
    t0 = time.time(); last_d = None; stable_reads = 0; last_kind = "unknown"
    empty_streak = 0; wake_tries = 0; _poll = 0; _poll_ms = []
    # 2026-12-17实测: 华为图标首次可见中位08时20.6秒->11时31.7秒, 12时26次等图标只发现1次;
    # 同房探针区域识图06:20命中、全屏命中, 裁剪没坏, 是图标渲染晚于30/32秒窗口。
    # 读到福袋卡片(福袋里有/福袋免费抢/左上角福袋)证明本房有福袋、倒计时未渲染时延长到65秒,
    # 真无福袋房不延长、不拖巡房。
    deadline = t0 + wait; _extended = False
    while time.time() < deadline:
        _poll += 1; _pt = time.time(); _full = (_poll == 1 or _poll % 5 == 0)
        d = ocr_safe() if _full else ocr_region_safe((0, 170, 360, 260))
        _poll_ms.append(int((time.time() - _pt) * 1000))
        if d is None or (_full and not d.get("lines")):
            empty_streak += 1
            if d is None:
                alog(room, "等图标", "读屏超时，不盲点，等待重试", t0)
            wake_tries, lock_stop = maybe_wake_in_wait(room, empty_streak, wake_tries)
            if lock_stop:
                return None, last_d, {"icon_first_seen_s": None, "complete": False, "ui_unresolved": True}
            if wake_tries and empty_streak >= 2:
                empty_streak = 0
            time.sleep(3 if d is None else 0.5); continue
        empty_streak = 0
        if _full: last_d = d
        if _full:
            last_kind = "list_page" if is_live_list(d) else ("loading" if any(k in " ".join(texts(d)) for k in ("加载中", "正在加载", "网络异常", "点击重试")) else ("in_room" if page_stable(d) else "unknown"))
            if page_stable(d): stable_reads += 1
        if not _extended and any(re.search(r"福袋.{0,3}有|福袋免费抢|左上角福袋", l["text"]) for l in d.get("lines", [])):
            _ext = float(CFG.get("icon_wait_extend_s", 0) or 0)
            if t0 + _ext > deadline:
                deadline = t0 + _ext; _extended = True
                alog(room, "等图标", f"已读到福袋卡片但倒计时未渲染, 等图标延长到{int(_ext)}秒", t0)
        if _full:
            if popup_kind(" ".join(texts(d))):
                close_popup(room, d); continue
        # y收窄240-320: 2026-12-15 17:01陈三废返房把时钟17:01(y225)误认倒计时点错丢iPhone轮;
        # 当天303次图标命中302次y264-276, 唯一y225即误认。时钟/时间叠字在y225一带, 不得当福袋图标。
        hits = [l for l in d["lines"] if 240 < l["y"] < 320 and l["x"] < 300 and
                ("待参与" in l["text"] or "红包" in l["text"] or re.fullmatch(r"[7]?\d{1,2}[:：]\d{2}", l["text"].strip()))]
        if hits:
            first_seen_s = round(time.time() - t0, 1)
            if is_redpacket(room):
                # 三人房左上角有三个图标(会员红包/福袋/红包), 渲染时间不同;
                # 只读到一个就点常点到会员红包页(2026-12-14 22:54陈伯实测)。
                # 先收集最多15秒/凑齐3个位置再点, 逐个试, 误开会员页关掉换下一个。
                seen = {round(h["x"] / 40): h for h in hits}
                collect_until = min(t0 + wait, time.time() + 15)
                no_new = 0
                while len(seen) < 3 and time.time() < collect_until and no_new < 2:
                    time.sleep(2); d2 = ocr_safe()
                    if d2 is None: continue
                    d = d2; before = len(seen)
                    for h in icon_hits(d):
                        seen[round(h["x"] / 40)] = h
                    no_new = no_new + 1 if len(seen) == before else 0
                hits = list(seen.values())
            hits = sorted(hits, key=lambda h: 0 if h["x"] > 100 else 1)
            alog(room, "等图标", f"发现{[(h['text'], h['x'], h['y']) for h in hits]}，优先点右图标，图标首次可见{first_seen_s}秒(窗口{wait}秒)", t0,
                 ocr_ms=d.get("ocr_ms"), shot_ms=d.get("shot_ms"),
                 icon_first_seen_s=first_seen_s, icon_wait_s=wait, poll_n=_poll, poll_ms_median=sorted(_poll_ms)[len(_poll_ms)//2] if _poll_ms else None)
            return hits, d, {"icon_first_seen_s": first_seen_s, "complete": True, "ui_unresolved": False}
        time.sleep(0.2)
    # 真实失败原因分开记(Codex三轮): 直播间内无图标才计完整观察; 仍在列表/加载/未知不计
    complete = stable_reads >= 1 and last_kind == "in_room"
    reason = "in_room_no_icon" if complete else last_kind
    _waited = round(deadline - t0)
    _msg = {"in_room_no_icon": f"等{_waited}秒直播间内无福袋图标(完整观察)",
            "list_page": f"等{_waited}秒仍在直播列表未进房, 不计无图标",
            "loading": f"等{_waited}秒页面加载未完成, 不计无图标"}.get(reason, f"等{_waited}秒页面状态未知未识别到图标, 不计无图标")
    alog(room, "等图标", _msg, t0, icon_wait_s=_waited, icon_complete=complete, icon_reason=reason)
    return None, last_d, {"icon_first_seen_s": None, "complete": complete, "ui_unresolved": not complete, "reason": reason}

def icon_candidates(hits):
    """点图标候选(纯函数可单测): 右图标优先(hit倒计时文本上方38px), 左(60,255)兜底;
    同侧只留一个, 避免同侧换坐标重复误开券。2026-12-14实测: 左(60,255)误开券208/打开71,
    右(~142,235)打开率明显高; 误开券后同坐标重试131次仍误开券。"""
    cands = []
    for h in sorted(hits, key=lambda h: 0 if h["x"] > 100 else 1):
        c = (h["x"], h["y"] - 38)
        if all(abs(c[0] - u[0]) >= 40 for u in cands):
            cands.append(c)
    for c in ((60, 255),):  # 删(140,255)盲点: 只用OCR图标位置, 左坐标仅兜底
        if all(abs(c[0] - u[0]) >= 40 for u in cands):
            cands.append(c)
    return cands

def icon_hits(d):
    return [l for l in d.get("lines", []) if 240 < l["y"] < 320 and l["x"] < 300 and
            ("待参与" in l["text"] or "红包" in l["text"] or "参与" in l["text"] or
             re.fullmatch(r"[7]?\d{1,2}[:：]\d{2}", l["text"].strip()))]

def open_panel(room, hit, prefer_slot=None):
    # 点一次先读状态再决定下一次点哪边(2026-12-14 GPT损耗结论简单先做):
    # 打开->返回; 误开券->关券后复核图标位置并换边, 不重复同坐标/同侧;
    # 未打开->换边一次。最多3次, 两边都试过就停, 不原地循环误开券。
    hits = hit if isinstance(hit, list) else [hit]
    if is_redpacket(room):
        # 三人房福袋约10分钟一轮, 红包/会员图标倒计时不到1分钟;
        # 先点倒计时最长的图标(2026-12-14 23:05陈伯: 福袋09:52, 红包00:29/00:48)
        def _secs(h):
            m = re.fullmatch(r"(\d{1,2})[:：](\d{2})", str(h.get("text", "")).strip())
            return int(m.group(1)) * 60 + int(m.group(2)) if m else -1
        hits = sorted(hits, key=_secs, reverse=True)
        cands = []
        for h in hits:
            c = (h["x"], h["y"] - 38)
            if all(abs(c[0] - u[0]) >= 40 for u in cands):
                cands.append(c)
        # 三人房三图标槽位已多次OCR实测(x=59/144/229,y=235); 只读到一个倒计时时
        # 误开红包页后必须还能换其他槽位(2026-12-17 01:06/01:08陈伯只读到x=59,
        # 误开会员红包页后无候选panelfail, 又被120秒查房间隔挡住, 丢轮)。
        # 仅限已确认在三人房内、且排在OCR最长倒计时之后, 不是未知页面盲点。
        for c in ((144, 235), (229, 235), (59, 235)):
            if all(abs(c[0] - u[0]) >= 40 for u in cands):
                cands.append(c)
        if prefer_slot:  # 核验重开: 先点刚才打开面板的同一槽位, 不先试优惠券/人气红包槽位
            cands = [prefer_slot] + [c for c in cands if abs(c[0] - prefer_slot[0]) >= 40]
    else:
        cands = icon_candidates(hits)
        if prefer_slot:  # 普通房核验也优先本轮刚成功位置(Codex五轮: 陈三废成功(140,235)核验先点(60,255)耗14秒)
            cands = [prefer_slot] + [c for c in cands if abs(c[0] - prefer_slot[0]) >= 40]
    tried = []
    while cands and len(tried) < 6:
        cx, cy = cands.pop(0)
        if any(abs(cx - tx) < 40 for tx, _ in tried):
            continue  # 同侧/同坐标不重复点
        tried.append((cx, cy))
        t0 = time.time()
        tap(cx, cy); method = "tap"  # 去长按(四家P0, 实测长按打开0次), 全部普通点按
        time.sleep(1.2); d = ocr(); txt, _ = panel(d)
        alltxt = " ".join(texts(d))
        if is_live_list(d):
            alog(room, "点图标", f"{method}({cx},{cy})后已回直播列表，停止点图标防进错房", t0,
                 tap={"x": cx, "y": cy, "method": method})
            return None
        if popup_kind(alltxt):
            kind = popup_kind(alltxt)
            alog(room, "点图标", f"{method}({cx},{cy})误开{kind}弹窗，按X关闭不领取，关后换边", t0,
                 tap={"x": cx, "y": cy, "method": method})
            d2 = close_popup(room, d)  # 房内不用返回键, 会退房; 返回关后复读屏
            if d2 is None or popup_kind(" ".join(texts(d2))):
                alog(room, "点图标", "关弹窗后复读仍有弹窗/读不到, 停止点图标不盲点", t0)
                return None
            if not is_live_list(d2):
                # 关券后复核图标位置: 用复读屏的图标位置重排候选, 已试同侧剔除
                fresh = icon_candidates(icon_hits(d2))
                cands = [c for c in fresh if all(abs(c[0] - tx) >= 40 for tx, _ in tried)]
            continue
        ok = any(k in txt for k in ("超级福袋", "一键发表评论", "去发表评论", "人已参加", "参与条件",
                                    "任务已完成", "福袋奖品", "发送评论", "等待开奖", "会员红包",
                                    "抽奖任务", "参与抽奖", "参与任务抽奖"))
        if not ok:
            # 陈伯房实测(2026-12-14 22:52截图): 点(144,235)后1.5秒页面还没打开,
            # 稍后读屏页面已打开(福袋/去发表评论); 旧逻辑2秒判未打开就点下一个图标,
            # 把刚打开的页面点关, 三个图标轮流点永远打不开。判未打开前等3秒复读一次。
            time.sleep(3); d = ocr(); txt, _ = panel(d)
            if popup_kind(" ".join(texts(d))):
                kind = popup_kind(" ".join(texts(d)))
                alog(room, "点图标", f"{method}({cx},{cy})复读误开{kind}弹窗，按X关闭不领取，关后换边", t0,
                     tap={"x": cx, "y": cy, "method": method})
                d2 = close_popup(room, d)
                if d2 is None or popup_kind(" ".join(texts(d2))):
                    return None
                fresh = icon_candidates(icon_hits(d2))
                cands = [c for c in fresh if all(abs(c[0] - tx) >= 40 for tx, _ in tried)]
                continue
            ok = any(k in txt for k in ("超级福袋", "一键发表评论", "去发表评论", "人已参加", "参与条件",
                                        "任务已完成", "福袋奖品", "发送评论", "等待开奖", "会员红包",
                                        "抽奖任务", "参与抽奖", "参与任务抽奖"))
        alog(room, "点图标", f"{method}图标中心({cx},{cy})，页面{'打开' if ok else '未打开'}", t0,
             tap={"x": cx, "y": cy, "method": method}, ocr_ms=d.get("ocr_ms"), shot_ms=d.get("shot_ms"))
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

def diamond_fee(tx