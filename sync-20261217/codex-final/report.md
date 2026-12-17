# Codex 收尾修复与 24 小时冻结记录 (2026-12-17)

用户 18:04 定: 五轮审查结束, 最后只处理已点参加后通信异常统一出口 + 部署脚本进程匹配, 其余冻结 24 小时。

## 冻结版本
- 华为: git a2e6b56, code_ver 2b40d26d, 18:08:18 部署完成并换新进程 (pid 17400, 命令行 C:/fudai\runner\runner.py)
- 小米: git 2d334ba, 文件 code_ver 8e1199dc; 17:41 拔电停抽归还中, 只更新代码文件 git 存档, 未启动未抢手机, 下次四条件 (家里WiFi+充电+没人用+Windows连通) 启动时加载; status-now 仍为 17:42 旧版 93286004, 不代表文件版本
- effective 双台 config: live / return_lead 180 / join_at 180 / icon_wait 30/32/42 / extend 0 / all_prizes=false; 华为 runner_start 日志 18:08:20 读回同值, health ok
- 冻结起止: 2026-12-17 18:08:18 CST 起 24 小时, 至 2026-12-18 18:08:18 CST
- 部署后: 华为状态推进 (18:08:20 启动补刷逾期视频 1 个, 18:09:06 完成), 无 stop, FudaiRunner/FudaiWatchdog Running, 小米 FudaiXiaomiRunner Ready (未启动)/Watchdog Running
- 部署插曲如实记: 首跑 deploy_final 18:07:44 安全空档停华为后, 打印测试输出时 gbk 编码崩溃, 华为停约 30 秒; 修复 stdout utf-8 + 不再打印全进程 JSON 后重跑, 18:08:18 恢复。期间未守房、无 pj、队列空, 无轮次丢失证据 (队列当时为空)

## 1. 已点参加后通信异常统一出口
盘点已点/可能已参加后真实异常路径:
- 已有守房出口: 点击后 ocr_safe None、核验重开失败/重开内 ocr 超时、超 1 钻停付、付费额度落盘失败、多次未确认、陈泽手动评论异常
- 原先会冒泡到 check_room/main 回列表 (本次收敛): 点参加 tap 本身抛错 (bridge 超时/adb 断)、评论发送 tap 抛错、付费确认 tap 抛错、核验关面板 tap 抛错、stay/stay_unknown 开奖后关结果弹窗 tap 抛错
改法 (不逐个按钮叠加, 不加重试/截图/等待):
- join_panel 改内层 _join_panel_inner + 统一外层出口: 异常时以点击前已落盘的 possibly_joined 为准 (同房、未过期) 接状态不明守房: stay 到开奖、零回列表、零退房、不补记成功 (confirmed 只认 pj state=joined)、不重复点参加; 无未过期 pj (未点参加) 异常原样上抛, 不误守
- stay/stay_unknown 内关结果弹窗异常就地记日志不外抛 (已开奖记未中奖)
离线注入 (test_codex_final, 双台同构全过): 点参加 tap 抛错/点击后读屏 None/核验关面板 tap 抛错/重开 ocr 502/评论发送 tap 抛错/付费确认 tap 抛错, 每例守房 1、回列表 0、退房 0、参加 tap 只 1 次、confirmed=False; 付费例 paid_total=1 已落盘不重复付; stay 关弹窗抛错真实 stay 返回未中奖; 未点异常 stay 0 上抛。Windows 双台复跑 test_codex_final/round5/round4/round3/coord_patrol 全过 (小米另 display_profile 全过)。

## 2. 部署脚本进程匹配
deploy_final.py is_runner_process 纯函数: 进程名须 python/pythonw(.exe), 命令行 token 归一化正反斜杠+大小写+引号后须恰为 <root>\runner\(runner|watchdog|launch_runner).py; 按 PID 逐个 Stop-Process, 无模糊批量杀。离线样本正例 5 (含 C:/fudai\runner\runner.py、全大写、pythonw、小米 watchdog/launch) 全匹配, 反例 6 (runner_patrol_new.py、check 脚本、他目录 runner.py、notepad、test 脚本、空) 全不匹配; 只停华为 roots 时不匹配小米。本次部署实证: 精确杀华为旧 runner pid 3208 (正斜杠命令行), 未误杀小米 watchdog pid 1364。

## 现有任务与冻结冲突核查 (只报告, 未改任务)
以下启用中任务正文含改代码/部署闭环, 与 24 小时冻结冲突, 需协调者上报主 agent 决定是否改正文/暂停:
- douyin-fudai-heartbeat-10m (每10分钟): 异常须查明→修改修复→部署验证
- douyin-fudai-win-hourly-check (每小时): 漏执行须修改代码/配置/任务并部署
- douyin-fudai-phone-optimize-thinking (每2小时): 能安全小改直接做并部署
- douyin-fudai-nightly-four-ai-review (01:40) / daytime (15:30): 结论落地部署
- douyin-fudai-douyin-daily-restart (每6小时): 安全空档重启抖音 (不改代码, 但会暂停抽奖, 冻结期内是否照常需定)
其余查通知/收尾/统计/保活任务正文为只读或恢复类, 未见改代码部署授权。另有 12-18 凌晨 DeepSeek/Gemini 重读 runonce 三条 (只读分析, 正文已写不要部署)。
未新增任何后台/定时任务。

## 保留风险
- 统一出口依赖点击前 pj 落盘; 落盘失败时内层已不点参加 (既有 P0), 不在此列
- stay 本体若在开奖前抛非通信异常, 外层只接一次 stay, 第二次抛错仍上抛 (stay 内通信路径已逐项安全化: write_status/shot/ensure_screen/ocr_safe/close_popup 均不外抛)
- 小米新版未真机启动验证, 下次四条件启动时须读回 code_ver 8e1199dc 与 effective
- 异常统一出口未自然触发, 不称实证; 华为图标不出现仍是主漏因 (冻结期内不动)
