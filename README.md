# 手机抽奖看板 Windows 本地版
- 服务文件：Windows `C:\fudai-board\board_server.py`（本目录是源码副本，改后需重新传到 Windows）
- 访问：http://100.72.116.52:8770/（手机装 Tailscale 登录同账号）
- 端口 8770（8765/8766 被占），绑 0.0.0.0，防火墙规则 FudaiBoard8770 只放行 100.64.0.0/10
- 自启：计划任务 FudaiBoard（开机+登录触发，S4U，失败每分钟重启）
- 只读本地 C:\fudai / C:\fudai-xiaomi 的 status-now.json 与 actions 日志；云端看板保留兜底
- 2026-12-17 10:20 部署验证通过
- 2026-12-18 预处理：Windows `C:\fudai-board\board_preprocess.py`（计划任务 FudaiBoardPreprocess，登录自启、BelowNormal、每20秒）只读整理双台记录→`board-data.json`（轮次去重、截图匹配含状态不明轮、名清洗、合并战绩、小米运行状态）；云端 board_poller 优先读它，读不到/过期>90秒自动回退直读。千问 `qwen_suggest.py`（计划任务 FudaiBoardQwenSuggest 每6小时）只做名归一建议、程序校验后采用；实测首跑问11条接受0条（输出未过校验），规则兜底中。回滚：停 FudaiBoardPreprocess 并删 board-data.json，云端自动回退；云端备份 board_poller.py.bak-20261218-preprocess。
- Git 存档（2026-12-18）：Windows `C:\fudai-board` 为正式仓库，推 GitHub `hanqiangqiang/muse-kaifade-v2` 的 `board` 分支（与抽奖主线 main 分开，不混正式抽奖代码）；本目录是云端副本、本地 git 存档。生成数据（board-data.json、qwen_suggestions.json、*.log、__pycache__）不入库。回滚：Windows 上 `git -C C:\fudai-board log --oneline` 查版本，`git -C C:\fudai-board checkout <提交> -- <文件>` 恢复单个脚本后重启对应计划任务；整目录回滚先停 FudaiBoard/FudaiBoardPreprocess/FudaiBoardQwenSuggest 再 checkout。archive/ 是旧备份、只存档不运行。
