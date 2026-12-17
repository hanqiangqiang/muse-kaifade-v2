# Codex 第二轮增量审查（2026-12-17）

部署：2026-12-17 11:57:54 安全空档合批（双台无守房、队列最近475秒），
11:58 双台 live；12:09:34 第二批（真机发现 huawei_first_queue 双漏后删除）。
华为 git 477dcef -> 562d484，code_ver 5deed018；小米 git e18e6b9 -> 3c0d45f，
code_ver e704e5d2。effective_config 双台读回 live/run10080/max9999/
all_prizes=false/join180/return180/skip森觅美学，无 stop 残留，四任务 Running。
华为 BOM 修复（3509fc9）随本次重启加载；小米 config.json 已补提交。

## 逐项结论

| 核查项 | 是否属实 | 处理 |
|---|---|---|
| 1 重复认领自拦 | 属实。return_to 认领后 handle_panel 再认领被 already_claimed_same_account 拒绝；且 return_to 在 retain 判断前认领，未到期轮认领后 retain、重选自拦删轮 | 同账号同批次重复认领改复用返回 True；删 JOIN_CLAIMED；return_to 先 retain 判断后认领。离线完整返房->参加 join_panel 调用 0->1 |
| 2 关注精确匹配 | 属实。room_key 前缀归一使国岳同款店/孙铱同款/巴图同款店/琦儿同款店全部 is_followed=True | coord 新增 strict_room_key（只剥日期/标点/人数/号数尾巴+实测账号别名：宜婴红山茶花=孙铱、巴图&博谷、刘媛媛·媛之有物及截断刘媛媛·媛、陈三废姐弟、遥发服装降温标题），参加资格只用严格键；room_key 只做巡房去重/冷却 |
| 3 认领后找房失败释放 | 属实。原版无 release 函数，无效认领占到过期 | 新增 release_join_claim；return_to/handle_panel 明确未点参加（找房失败/撞时间让位/记队列/join 失败）立即释放；可能已参加（possibly_joined 未开奖同批次）与守房中绝不释放。双向离线验证+真机 12:14 小米琦儿找房失败释放、华为影子接管 |
| 顺1 skip_claimed 丢轮/COORD_SEEN | 属实。skip_claimed 被当完成删条目；coord_sync 把本机队列塞 COORD_SEEN，条目删后影子永不重生成 | skip_claimed 保留条目+20秒重试窗（期间巡别的房）；不再把本机队列塞 COORD_SEEN，条目处理完删除时才记 SEEN 防影子重复生成 |
| 顺2 双台重复巡房 | 部分属实。巡房有 scan claim，但 return_to 不查对方 scan claim，可与对方巡查同房重复进 | try_join_claim 查对方 60 秒内 scan claim 拒绝（peer_scan_claim，保留条目重试）；真机 12:03 生效。skip_claimed 巡房不占 visited 间隔 |
| 顺3 房外干等 175 vs 345 | 属实（新形态）。阻塞 sleep 已删，但 pick_divided/pick_queue 候选含未到期轮，175普通 vs 345 iPhone 选345后 retain+认领自拦丢轮 | 选轮只选已到期（<=180）轮；离线复现修复。180/180 不变 |
| 顺4 付费累计 | 属实。join_panel 每任务各判 <=1，无累计 | paid_total 累计，预判与确认框都按累计 >1 停付（已点守房）。离线双任务各1钻第二次停付 |
| 顺5 守房恢复 1-25秒 | 属实。pj 剩余 1-25 秒走 else 清除状态提前退出 | 抽 recover_possibly_joined：>25秒记队列返房；1-25秒原地 stay 守到开奖不清除；已过才清除。离线三分支验证 |
| 顺6 巡房覆盖孙铱/孙坚/巴图 | 部分属实。华为 followed 含三人、孙铱在 focus；FOCUS_ORDER 硬编码无孙坚/巴图；小米账号只关注10人（孙坚/巴图不在其名单，正确不加） | FOCUS_ORDER 补孙坚、巴图（孙铱后）；严格键别名覆盖巴图&博谷/宜婴红山茶花。真机部署后孙坚、孙铱均被巡到/返房（图标未出现是另一问题） |
| 顺7 小米归还 | 已有门禁，未发现新问题 | gate_check（家里WiFi+充电+无人用+adb）+ watchdog maybe_restore_original + display_profile 测试全过，未改 |
| 合批：刷视频逾期 | 属实。队列门槛 >480 秒致逾期饿死 | 门槛改 >300 秒（刷约90秒+返房180仍安全），不单独重启随批部署 |
| 真机新发现 huawei_first_queue | 12:03 小米已在陈三废房内读到面板（剩154秒）被华为队列同轮挡住，华为随后无图标，双漏 | 删除 prefer_peer/huawei_first_queue，先到先认领（对方已认领/已守仍拦）。12:09 部署 |

## 未改/保留及原因
- 180/180、图标等待 30/32/42、冷却退避：按指令积累数据，不动。
- 双守：pick_divided 对方已认领全部到期轮时返回 None 巡别的房（不再重复返房）；
  已进房 decide 路径的双账号同守保留。
- 付费跨重启累计：possibly_joined 不存已付金额，极低概率，未加字段拖慢正常流程。
- 统计口径：现有 actions 日志已有 claim_attempt/claim_release/参加剩余/守房/错过，
  每小时对账可直接统计，未新增定时任务、未加实时监控字段。

## 离线证据
test_codex_round2.py（双台同构）：严格关注仿冒/别名/截断、175vs345选轮、
认领复用+释放双向接管+peer_scan、完整返房->参加调用1次、巡房直接参加1次、
找房失败释放接管、retain不占认领、可能已参加不释放、守房恢复1-25秒、
付费累计、先到先认领。另 test_coord/test_coord_patrol/test_join_decision/
test_rules（华为，修3条过期断言）/test_display_profile（小米）全过，
部署脚本在 Windows 上复跑 test_codex_round2+test_coord 双台 PASS 后才启动。

## 部署后真实效果（11:58-12:18，如实）
- 确认参加 1 轮：小米刘媛媛·媛之有物 iPhone17，12:05:37 点击（剩余158秒），
  再点开核验、参加成功守房，12:08:16 开奖未中。中奖 0。
- 华为确认参加 0 轮：陈三废/孙坚x2/琦儿/国岳返房均图标未出现记错过并释放认领；
  图标不出现是当前主要漏轮原因，与认领逻辑无关，未在本轮改图标等待。
- 认领释放真机生效：12:04:49、12:06:02、12:11:38、12:13:11、12:15:57、
  12:17:42 华为释放；12:14:13/12:14:46 小米释放后华为影子接管琦儿轮。
- skip_claimed 保留真机生效：12:03:05 华为 peer_scan_claim 保留条目后重试认领成功。
- 尝试次数不等于成功：本时段双台确认参加合计 1 轮，远低于 30 轮/小时目标，
  主因供给与图标未出现，不把尝试写成成功。

## 仍保留风险
- 图标未出现频发（华为返房 5 次全无图标）：需后续按实测排查，不在本轮盲改等待时长。
- peer_scan_claim 60 秒窗可能延迟返房（12:03 华为被延迟约47秒，含巡别的房时间）；
  已删 huawei_first_queue 后对方巡查者可直接参加，观察后续日志再定是否保留。
- 严格关注键对未见过的账号全称/标题后缀可能误拒（如新标题形态），
  误拒表现为不进房，日志可查；新增别名须有实测样本。
