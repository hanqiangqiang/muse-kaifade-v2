# Codex 第四轮增量修复（2026-12-17）

部署：2026-12-17 16:48:09 安全空档合批（双台无守房、队列最近约642秒）；
华为 git 438aa9a / code_ver 813634b8，16:48:20 启动；
小米 git 4cb4d9a / code_ver 44915e92，16:48:25 启动后前台未知停抽，
16:51:41 display_profile 前台来源修复（小米 git 4623567）后恢复查房。
effective 双台 live / join180 / return180 / icon_wait 30/32/42 extend0 /
all_prizes=false，四任务 Running、无 stop、状态推进。

## 修改清单
1. 对方已守/已认领不同轮不挡本机可参加轮：coord.decide 只对对方队列
   未认领且本机已关注能接的 iPhone/MacBook 轮让位（新增 can_join）；
   redirect_near 同过滤；pick_divided 挡路优先轮须未被对方认领且
   followed_known 非 False；runner conflict_top/pick_queue 同口径。
   同轮互斥与本机队列撞时间 iPhone 优先保留。
2. 重启最先原地续守：recover_possibly_joined 已参加/可能已参加未开奖
   默认原地 stay，不入普通返房队列、不导航、不重复参加、状态不明不补记
   成功；status-now 近期证据不在该房才返房恢复且已有条目标 _recover_guard。
3. 付费额度先落盘：确认付款点击前 save_possibly_joined(paid_total+dm)
   并读回核额度，保存失败不付、已点参加守房；累计≤1 钻不变。
4. 奖品段配件排除：is_target_prize 先剥配件短语（iPhone17手机壳/华为耳机），
   陈泽/旭旭宝宝会员红包只认会员红包标记、不整房放行（陈伯洗衣液跳过）；
   空关注名单/严格匹配模块缺失 fail-closed；新增关注按钮不点、
   无按钮不回落固定坐标。
5. 小米前台未知不开抽：gate_check 前台 None 返回不满足等下一次检查；
   已守房中前台未知不打断（runner 循环例外）；foreground_pkg 改读
   dumpsys window displays（实测 windows 段无 mCurrentFocus 致恒 None）。

## 测试
test_codex_round4 双台同构全过（含 16:28 日志回放：华为第一次就参加、
退房重找 0 次；续守零导航；付费确认后中断重启不再付；三例奖品；
前台未知）；test_codex_round3/round2/test_coord/test_coord_patrol/
test_join_decision/test_display_profile 全过（round2 续守期望、test_coord
空名单期望按四轮新规更新）。Windows 部署脚本在 runner 目录复跑全过后启动。

## 部署后真实数据（16:48–17:01，不完整时段）
确认参加 1 轮未中：小米刘媛媛红米，点击剩余143秒、核验剩余116秒、
17:00:34 开奖未中。状态不明 1 轮：华为陈三废红米点击剩余124秒、
核验重开失败冻结守房、开奖弹窗未中（不记确认成功）。中奖 0。
时段太短，不能说明 30/小时。

## 完整小时统计（今日日志，同房同轮去重，确认参加口径）
双台都覆盖的完整小时：09时15、10时13、11时6、12时6、15时11、16时10
（08时华为08:04起、14时小米13:09–14:11缺口，均不完整明说）。
点击事件去重约108、核验确认92、轮次汇总92（截至17:01）。
对方已守轮次不计双台漏轮。yield_peer_iphone 今日20次（部署前）。

## 文件
huawei/ xiaomi/ 双台最新完整代码/配置/测试（小米含 display_profile.py）；
post-deploy.txt 部署后日志；logs/huawei-ocr-five-trips-1158-1218.jsonl
三轮华为五趟已有全屏 OCR 文本片段（13条，脱敏不补拍）。
