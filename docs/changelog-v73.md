
## V7.3（2026-12-20 白天 08:00–15:00 及中间时段部署，小版本）

- 白天实测：华为单台守房 13 台次（全 iPhone）、核验确认 5、状态不明 8、
中奖 0、弹窗未中 9、待查 4；小米全天拔电 0 轮。逐小时 08时1/09时5/
10时3/11时2/12时1/13时1。用户 14:07 提前结束黄金时段，14:00 起中间
时段停抽待命（early deploy 临时 gap_start=14:00），15:00 已恢复
gap_start=15:00 并读回（config 哈希 cfc37ae5，与备份一致、无 BOM，
华为 runner 仓库工作区干净），时段规则未改。
- 整理待命心跳修复（03:26–03:31）：runner 整理分支每 30 秒刷新 write_status，
code a8a9f845→34627821，华为 git bd6469f/小米 6609cf8/GitHub 5e6d84d
读回一致；小米落盘未加载。03:01 华为抖音每日重启完成（不清缓存，
登录正常关注 53）。
- 云端看板口径修复（02:12）：refreshBoard today* 按 actions_date 归属整份保留，
跨午夜 23:59 轮次不再被 stale 丢弃。14:34 假中奖修复：merge_and_score
won 判定排除「需核实」（「弹窗含中奖字样需核实」是优惠券弹窗待查），
Windows board_preprocess（491a2511）与云端 board_poller（3ba85431）同口径，
board_guard（dde752f5）重算同口径并加断言「含需核实不得计 won」，
部署前用旧数据实测能抓 won2；部署后 Windows board-data 与云端快照
均读回 joined14/confirmed6/unknown8/won0/lost10/pending4。
- 候选审查与合并（上午）：dot 三批与 Astra P0 三件均离线写完、两套不能原样
部署；合并版以 Astra 为底修名片判定/同批次调度两硬伤，移植 dot 返房截止、
核验重开证明链、奖品点击前复核，离线测试 Astra 32/32、dot 适配 4/4、
合并新增 13/13（部署前复跑 13/13），原始帧回放华为 92.6%/小米 92.5%。
参数未改：华为 180/180、小米 120/120 试测、等图标 30/32/42 延长 0、
all_prizes=false、双台 low_value_gate=true。
- Gemini 三件：旧备份归档已落地 C:\fudai-archive\20261220-gemini-cleanup\
（90 文件 SHA256 一致未删除，活 state.bak 与两个在用 GitHub 克隆未动）；
修重复日志（log_throttle 15694d9a，同类 60 秒合并、关键动作不节流、
被节流仍更新心跳，回放 48,810→499 行，单测 5/5）与看板发布前自查
（board_guard，单测 7/7，errors 不发布保留旧数据）均已随批落地，
不是只写 GitHub：华为 runner 实载、看板预处理实载 GUARD ok、
云端 poller 实载。核验降抽样建议不采纳，每轮核验不变。
- 频率巡房策略：dot 量化不值得上线（当天确认可省 0 秒、历史约 7.7 秒/小时），
只影子验证，未改规则未部署。
- 部署（中间时段提前执行）：14:23 华为先加载合并版 code_ver 78aede61
（双台五核心文件哈希一致：coord 1c0d4232/watchdog eadd47d7/
device_lock 06aad564/maint 33b64584），叠日志节流后 04173a1b，
叠 period_skip 业务告警抑制后 3b0bb20f（14:34 实载，中间停抽待命、
guard=null、队列空）；小米同批文件落盘（哈希与华为逐文件一致）、
拔电未加载，插电后须读回 code_ver 并补关注 17 间/查待查 16。
注：日志节流改 runner alog，最终 code_ver 不是 78aede61，78aede61
为叠节流前中间实测值。
- 告警送达联调（真实链路，非模拟结论）：云端探活 probe.py 更新
fa395216 并部署 hook；14:25 探活自然 wake 5 个真实事件；
14:26 用部署版 watchdog outage_tick 在 live 状态生成 incident
device-c688314e8bf34e2798979d648761d7d4（adb_outage/alerts/escalation
落盘→探活 SSH 读→WAKE→hook wake worker aec34ed4→worker 处理），
worker 14:32 记录到当日 memory 确认收到 test 事件、未操作手机，
收件端回执确认；联调后 live outage/escalation 已恢复原状。
断档恢复事件（adb_outage_recovered）自然样本仍未实证。
- 部署中发现并修：early-gap 改写 config 带 BOM 使 watchdog cfg 解析失败、
bridge 地址为空误报 channel（14:17–14:27，bridge 本身健康）；剥 BOM 并
watchdog cfg 改 utf-8-sig（832b9a06 双台），14:27 后 probe adb/bridge
均通、探活恢复 silent。业务告警未排除 period_skip 误报（潮爸老刘
拍立得本时段跳过 seen_1h=115）已修：biz_alert_check 跳过 period_skip。
- Excel 参与表脚本第一次自动更新（14:31 提前首跑）：汇总新增 12-20 行
13/5/0/9/8/4 读回一致，合计 855/651/0/647/86/53；首跑修脚本六处，
备份 抖音福袋记录-20261220-自动更新前备份.xlsx。
- git/GitHub：华为 runner 77d4e74、小米 327f50a、看板 c05335a（board
分支已推 origin/board 读回一致，原 ahead 15 已清）、GitHub main
e9c2a77 ls-remote 读回一致；双台核心代码逐文件同哈希、只 config
分台（一套方案不同手机小补丁）。未统一项：华为/小米本地仓库与
github-repo 是平行历史、靠同步拷贝对齐（哈希已逐文件核一致），
看板 result_overrides.json 本地未提交改动与 overrides-new 文件未入库，
后续往单克隆部署靠拢，不在本批强行重构。
- 原则核对（用户 14:52）：不搞一大堆门禁——看板自查只在发布前
20 秒周期内校验（预处理整轮约 19ms）、日志节流反而减负，合并版
门禁为防误点/误付/误释放的正确率底线；先直接收益——节流、假中奖、
period_skip、BOM 四件均为已实测问题；落地执行——华为/看板/云端/
探活均实载读回，小米拔电只落盘如实标注；git 统一与一套方案见上。
- 未实证：合并版自然黄金时段样本（20:00 恢复后看 room_blocked 率/
核验确认率/红米点击前拦截/返房准时/断档误报）、小米新版加载与
补关注 17 间/待查 16、断档恢复事件自然送达。回滚点 bd6469f / 34627821，
部署前备份 C:\fudai-archive\20261220-early-deploy-backup\。
