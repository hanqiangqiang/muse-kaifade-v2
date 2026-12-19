# 预定任务总览（概述）

> 读这一页就够了解全部预定任务在干什么；要看某个任务的完整规矩，点对应文件，里面标明「正文全文」。
> 2026-12-19 用户定：任务正文全文入库并给总结概述；正文改动时同步更新全文文件与本概述，本地 git 与 GitHub 同一次完成。
> 已关停的任务不在此列（心跳10分钟、每小时对账、白天四家复盘、15:00统计、01:30整理、15:15查结果等，内容已并入黄金时段后优化思考）。系统任务（Feed 等）不入库。

## 一览

| 任务 | 频率 | 叫醒方式 | 一句话总结 | 正文 |
|---|---|---|---|---|
| 华为小米持续优化思考 | 每天 15:10 | 定时叫醒（黄金时段后） | 白天黄金时段（08:00–15:00）结束后的总归总：脚本预计算+逐小时对账、找问题、待查轮次定性并验证看板数字、记小版本推 GitHub。 | [douyin-fudai-phone-optimize-thinking.md](douyin-fudai-phone-optimize-thinking.md) |
| 华为小米持续优化思考（晚间黄金时段后） | 每天 01:35 | 定时叫醒（黄金时段后） | 晚间黄金时段（20:00–01:30）结束后的总归总：同白天版，待查定性后验证云端看板、记小版本推 GitHub。 | [douyin-fudai-phone-optimize-thinking-night.md](douyin-fudai-phone-optimize-thinking-night.md) |
| 抖音福袋凌晨四家AI复盘 | 每2天 01:40（下次2026-12-21） | 定时叫醒 | 凌晨把全天原始事实材料包给四家 AI 开放讨论找问题（Gemini 停用缺席），汇总优化结论；材料只给事实不给看法。 | [douyin-fudai-nightly-four-ai-review.md](douyin-fudai-nightly-four-ai-review.md) |
| 抖音福袋待查结果凌晨检查 | 每天 03:00 | 定时叫醒（整理时段） | 整理时段查抖音通知给待查轮次定性（中奖才报用户），顺手做华为抖音每日重启。 | [douyin-fudai-result-check-3am.md](douyin-fudai-result-check-3am.md) |
| 抖音福袋8点前收尾核对 | 每天 07:30 | 定时叫醒（整理时段） | 08:00 恢复抽奖前把前一天全天+当天凌晨轮次全部核对收尾，待查不许无期限留着，查不完写明剩什么卡在哪。 | [douyin-fudai-morning-wrapup-0730.md](douyin-fudai-morning-wrapup-0730.md) |
| 手机抽奖看板刷新 | 黄金时段每 2 分钟，时段外禁用不触发 | 脚本定时（不叫醒 AI，基本不费 token） | 脚本刷新云端手机抽奖看板数据，不操作手机。 | [iphone-fudai-kanban-refresh.md](iphone-fudai-kanban-refresh.md) |
| 每周 Gmail 摘要 | 每周一上午 | 定时叫醒 | 每周汇总过去 7 天 Gmail，去重后只报新增、变化或需处理事项。 | [weekly-gmail-summary.md](weekly-gmail-summary.md) |
| Muse 心跳 | 每 30 分钟 | 系统心跳（无正文） | Muse 系统心跳，无任务正文；福袋存活检查已改脚本探活 fudai-probe，不靠这个。 | [heartbeat.md](heartbeat.md) |
| 福袋脚本探活（hook） | 每 2 分钟脚本只读检查 | 异常才叫醒（正常安静不费 token） | 脚本查双台日志停更、stop 残留、恢复失败、看板数字不一致等，正常不叫醒，异常才叫醒按原心跳闭环处理。 | [hook-fudai-probe.md](hook-fudai-probe.md) |
| 转发器保活（hook） | 每 2 分钟脚本检查 | 异常才叫醒 | 脚本保活华为转发通道进程，死了先自己重启，起不来才叫醒。 | [hook-forwarder-keeper.md](hook-forwarder-keeper.md) |
| 看板采集守卫（hook） | 每 1 分钟脚本检查 | 异常才叫醒 | 看板快照超 3 分钟没更新时脚本先本地修复，修不好才叫醒只读排查。 | [hook-board-poller-watch.md](hook-board-poller-watch.md) |

## 节奏说明

- 黄金时段 08:00–15:00、20:00–次日 01:30 抽奖；中间 15:00–20:00 不抽刷视频；01:30–03:00 不抽待命；03:00–08:00 整理停抽。
- 机械活全是脚本：探活、看板刷新、归总预计算，正常不费 token，异常才叫醒。
- 定时叫醒的只有：黄金时段后优化思考 2 次、查结果 2 次、凌晨四家复盘每2天 1 次、每周 Gmail 1 次。
