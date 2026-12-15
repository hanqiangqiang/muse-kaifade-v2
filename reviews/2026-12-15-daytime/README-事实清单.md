# 2026-12-15 白天段（08:00–15:00）原始材料包
整理：2026-12-15 15:26 后。只放原始事实。已扫：无口令/token 值（代码里只有读 token 文件/环境变量的写法，token 文件未入包）。
## 文件
- ledger-20261215-0800-1500.txt：台账白天段全部行原文（8 行逐小时对账，未删减；台账截至 14:36 对账，14:36–15:00 未入账）
- ledger-2026-12-15.md：台账当天全部行（22 行，已同步 GitHub hanqiangqiang/muse-kaifade-v2 ledger/2026-12-15.md，提交 1ca910f，链接已验证可打开）
- 当日总结-1500.md：15:00 统计（截至台账 14:36）
- brief-daytime-review-20261215.md：四家同一简报
- scripts/：白天用过的 runner/watchdog/browse 版本（.bak-20261215-*）+ 现行 runner.py/watchdog.py/browse.py/config.json/device_lock.py/launch_runner.py/test_rules.py/test_join_decision.py（15:28–15:31 从 Windows 拉回，现行 runner 15:19 版、watchdog 15:11 版，含 15:00 后三处修复）
- windows/：actions/alerts/channel/env/runner-stdout 原始日志（15:28 拉回，actions 至 15:27）、actions 白天段切片 2100 行、ocr-raw 原始识图返回（识图文字、坐标、耗时、报错；拉取超时截断，完整行至 13:33:35，白天段切片 1683 行，13:33 后识图原始行未拉回，缺口明示）、status-now.json/queue.json（15:29）
- rules-RULES.md / runner-rules-spec.md / directives.md：规则全文（与现行口径冲突处以简报现行口径为准）
## 事实（证据位置）
- 白天尝试 41 = 确认参加 30 + 状态不明 11（台账至 14:36），逐小时 08 时 8/7、09 时 6/6、10 时 6/3、11 时 4/2、12 时 3/3、13 时 8/6、14 时 6/3。证据：当日总结-1500.md
- 11:37–12:24 约 47 分钟隐私弹窗/退出登录故障零参加；08:59–09:08 硬死丢 3 轮；13:23 返房途中无声死亡丢 2 轮；14:05:08 轮确认误读提前约 102 秒退房待查。证据：台账 12:36/08:59/13:36/14:36 行
- actions 白天耗时（08:00–14:36 本地副本 2028 行复算）：守房/开奖 97.8 分钟、等图标 80.0、点图标 28.9（217 次、误开券 0）、退房 24.1、进房 14.4、刷视频 11.8。证据：windows/actions 白天段切片
- 琦儿多小时漏查根因列表底部 y>1380，14:26 修复、14:27 进房无图标；别名绕去重/冷却仍在。证据：台账 10:36–14:36 行
- config 实测 all_prizes=false、run_minutes=10080、max_joins=9999、focus_rooms 陈泽/陈伯/旭旭宝宝/彩虹夫妇/琦儿/陈三废/高芋芋。证据：scripts/config.json
- 白天 code_ver 至少 10 个版本频繁部署；15:00 后修复：维护锁等待、启动器路径、日志 PermissionError 不崩。证据：actions code_ver 计数、Windows git 记录（简报内）
