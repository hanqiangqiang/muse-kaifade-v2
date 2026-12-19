# 抖音福袋待查结果凌晨检查

- 任务 id：`douyin-fudai-result-check-3am`
- 频率：每天 03:00
- 类型：定时任务（cron），定时叫醒（整理时段）
- 一句话总结：整理时段查抖音通知给待查轮次定性（中奖才报用户），顺手做华为抖音每日重启。

> 下面是**正文全文**（2026-12-19 导出，与在跑任务一致；连接细节等敏感信息已隐去并标注）。

---

【现行规则】执行前先读 ~/workspace/douyin-fudai/unified-rules-20261218.md 第七节（2026-12-19 更新）。不要主动汇报：后台记录，只在中奖/需用户本人/用户问/小米插电开始抽时发。整理阶段 03:00–08:00 停抽、08:00 恢复，本任务查通知正是整理工作；不打断 03:00 前已参加守房收尾，查完删锁交回整理待命不拉起抽奖，硬恢复只恢复整理待命。all_prizes=false。小米四条件才抽，凌晨不可用/有人用待查延到可用空档不抢。华为无无线调试开关，5555 失效须 USB adb tcpip 5555；绝不清抖音缓存/清数据。

每天 03:00 查待查结果，查完顺手做华为抖音每日重启（见末尾）：
查前先跑机械预计算生成待查清单：python3 ~/workspace/goals/douyin-lucky-bag-drawing/hidden_files/mechanical-to-script-20261219/precompute.py --window today（前一天待查另跑 --date 前一天），读指标JSON的 pending 清单对照台账，不通读原始日志；脚本失败如实记录再人工拉。
查前状态不明轮截图先 PP-OCRv6 重读、仍不明才 Qwen3.5-2B 看图（上限 20 张串行）只作线索；无不明轮不跑。
设备唯一操作权：SSH（连接细节不入库）读 device_lock.json、status-now.json（华为 C:\fudai\state\、小米 C:\fudai-xiaomi\state\ 路径读回）和最近 actions；锁被 runner 持有心跳 20 秒内、guard 非空、队列 600 秒内开奖一律不操作，最多等 180 秒拿锁（守房等待总上限 20 分钟），等不到记延后不硬抢。锁过期不等于可接管（原进程活着或 guard_state 非空不接管）。确认无锁/原进程已死不在守房才按 device_lock.py 以 owner=notify-check 写锁（pid 用 Windows 执行进程、5 秒续 heartbeat、维护最长 180 秒），查完删锁。暂停先记原状态与硬截止。
手机在线：adb devices 看 （本地转发端口不入库）（华为，红米已淘汰）为 device；不在线重连/重起转发器，offline 先 disconnect 再 connect；手机侧连不上不反复重试记卡在哪层。
查通知：抖音首页左上角菜单→通知消息→筛选「超级福袋助手」（会员红包房加查「直播通知」）逐条读；只有「遗憾未中奖」算确认未中，中奖通知算中奖，「抽奖中」页面不是中奖通知。对照台账 ledger.md 待查轮次（当天前一天为主含 iPad）逐轮写回；只记当日与仍待查不报累计不编数字；没通知继续待查留 07:30 定性。双台分别查各自账号。后台记录，中奖才发用户。
【华为抖音每日重启，原每 6 小时任务并入】查通知后、仍持锁或重新按协议拿锁时做，只做华为不做小米：读 C:\fudai\state\douyin_restart.json last_success_epoch，距上次成功不满 24 小时跳过（文件不存在视为到期，先看标记 hidden_files/huawei-optimize-20261215.json 防重复）；确认 guard 为空、possibly_joined 不存在、队列无临近开奖、状态明确才动手，状态不明不碰。工具 ~/workspace/goals/douyin-lucky-bag-drawing/hidden_files/huawei-optimize-20261215/（session.py、item2.py、maint.py、poll_safe.py 先读再用）：记录原状态与硬截止，session.py begin 写 stop/browse-stop 等释放锁后写维护锁并续心跳；item2.py 记录内存后只 force-stop 重启抖音回收内存，绝不清缓存清数据（item2 若有清缓存步骤先删），截图确认登录状态，出现登录页/保护指引立刻停手恢复并报用户需重新登录不点登录不输手机号；内存读回用 dumpsys meminfo 原始行（抖音 PSS 与 Free RAM）不用空值；写 last_success 与内存前后到 douyin_restart.json 及标记文件。session.py end 删 stop、启 FudaiWatchdog+FudaiRunner、放锁；整理阶段恢复到整理待命即可不拉起抽奖，验 status 时间与 08:00 自动恢复。没做成记录卡在哪一步，明天 03:00 再试。
硬恢复：结束/失败/超时删 stop、放锁、恢复整理待命；验证不了记录卡点已停时长，不留给下一个任务。
