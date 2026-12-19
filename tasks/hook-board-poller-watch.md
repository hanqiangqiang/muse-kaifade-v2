# 看板采集守卫（脚本探活 hook）

- 任务 id：`board-poller-watch`
- 频率：每 1 分钟脚本检查
- 类型：事件探活（hook），异常才叫醒
- 一句话总结：看板快照超 3 分钟没更新时脚本先本地修复，修不好才叫醒只读排查。
- 脚本本体在仓库同步目录/本地 hooks 脚本中，本文是异常叫醒后给处理者的**指令正文全文**（2026-12-19 导出；连接细节已隐去并标注）。

---

手机抽奖看板（华为/小米双台）快照的 fetched_at 超过 3 分钟没成功更新，hook 已先做确定性本地修复（补 unit/拉起服务/重启卡死采集）仍未恢复。只读修复看板，不操作手机、不改抽奖逻辑：1) 查 systemctl status fudai-board-poller、journalctl -u fudai-board-poller 最近日志（日志已脱敏，不要贴 SSH 命令或内部连接细节）。2) 分清三层时间：snapshot_at/last_attempt_at（采集有没有在尝试）、fetched_at/last_windows_success_at（最后成功读到 Windows）、devices.*.source_ts（每台记录自己的时间）。fetched_at 新但某台 source_ts 旧，只说明那台记录停更；只有 doing 明写抽奖程序结束才算停抽证据，停更不能断定拔电。3) 若采集进程活着且连续 timeout/连接重置，查本地转发端口与 channel_keeper 是否在跑，不要改抽奖通道配置；本地证据分不清 Windows 主机/SSH/Tailscale 时如实说分不清。4) 恢复标准：fetched_at 前进到 2 分钟内且至少一台 source_ts 前进；只看进程在跑或文件修改时间不算恢复。5) 总结故障层、做了什么、恢复时间、抽奖是否受影响及证据；修不好写清卡在哪。不要主动向用户汇报心跳类消息，按不要主动汇报规则后台记录，中奖/需用户本人处理/用户问时除外。
