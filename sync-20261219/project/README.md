# 2026-12-19 正式项目同步（V7.1）

三处一致口径（2026-12-19 用户定）：Muse执行版本 = 本地git版本 = GitHub版本，整体与细节都一致；不一致即问题，修到一致或写明卡点。

## 本目录 = 在跑版本快照
- `code/huawei/`：C:\fudai\runner 在跑 runner/coord/watchdog/config，本地git 26016fb
- `code/xiaomi/`：C:\fudai-xiaomi\runner 在跑同上，本地git c3948f4（小米拔电未加载最新版，下次插电读回）
- `code/board/`：C:\fudai-board 在跑 board_preprocess/board_server（本地git 41ce932）+ 云端采集 board_poller.py
- `scripts/fudai-probe.py`：脚本探活（替代10分钟心跳，异常才叫醒）
- `scripts/precompute.py`：黄金时段结束归总预计算
- `unified-rules-current.md`：现行统一规则（含第七节2026-12-19更新），与本地 ~/workspace/douyin-fudai/unified-rules-20261218.md 同一份

## 现行运作（与代码/任务一致）
- 时段：黄金08:00–15:00、20:00–01:30抽；中间15:00–20:00不抽、华为每半小时刷3视频看评论；整理03:00–08:00停抽；01:30–03:00口径待用户确认。
- 每天固定agent任务：优化思考15:10/01:35、查结果03:00/07:30、四家复盘01:40。已关：心跳10分钟（探活替代）、每小时对账、15:00统计、01:30整理、15:15查结果、白天四家复盘（均并入优化思考，定义保留）。
- 版本：大版本V7，2026-12-19调整记V7.1小版本；以后默认小版本，用户说大版本才记大版本；每黄金时段后记录并git+GitHub同步读回。
