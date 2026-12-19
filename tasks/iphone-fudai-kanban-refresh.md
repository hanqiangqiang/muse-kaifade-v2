# 手机抽奖看板刷新

- 任务 id：`iphone-fudai-kanban-refresh`
- 频率：黄金时段（08:00–15:00、20:00–01:30）每 2 分钟；时段外禁用不触发（hook `board-refresh-window` 边界开关），手动「重新获取」不受影响
- 类型：定时任务（cron），脚本定时（不叫醒 AI，基本不费 token）
- 一句话总结：脚本刷新云端手机抽奖看板数据，不操作手机。

> 下面是**正文全文**（2026-12-19 导出，与在跑任务一致；连接细节等敏感信息已隐去并标注）。

---

Invoke the web artifact's published scheduled action and retain its run history.
