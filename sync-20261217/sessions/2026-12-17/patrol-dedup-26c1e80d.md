# 双台重复巡房四家审查-20261217

- Session：26c1e80d-92df-4724-95d5-28ad9ec5de03
- 日期：2026-12-17
- 记录目录：`~/workspace/douyin-fudai/patrol-dedup-review-20261217/`（final-conclusion.md、status.md、round1/2/3）
- 模式：ChatGPT/DeepSeek 开思考，Gemini/Grok 免费普通模式，未付费。

## 沟通内容
- 09:08 用户：双台重复查房、同一已发现轮次双台都排，单开窗口找御四家。截图 09:06 显示华为在国岳房查房、小米在刘媛媛房等图标，两台最近队列均为国岳 iPhone 18 Pro 09:15:42/43；仅凭截图不能断定小米也进了国岳，须查原始日志。
- 第一轮并行发出，材料 GitHub review-20261217/chunks 逐块原始记录，要求逐块读完列证据、没读完重开。结果：ChatGPT/Gemini 自报读 0 块无法访问 chunks；DeepSeek 额度上限无回答（17:00 恢复）；Grok 部分读代码与 08:xx 日志，未通读双台 runner 全部和 watchdog，无 09:xx 日志。
- Grok 部分读取先指出：peer_recently_checked 固定 within=120 秒未按重点区分 300 秒，is_redpacket 房被排除，COORD_RECENT 存原始名比较用 room_key，publish ≥10 秒节流，coord_sync 非每次选房前强制——与此前「非重点 300/重点 120 已部署」说法不一致，须本地核对在跑代码。
- 重读：ChatGPT 新开打开 19 个 raw 链接核对末端行，但返回分段窗口不能称逐字通读；Gemini 两次 GitHub 均 0/19（第二次全 PERMISSION_DENIED），改贴关键代码原文才作答；Grok 补读双台 runner part02/part03 与 watchdog 共 6 文件；DeepSeek 仍额度缺席。
- ChatGPT 读代码+08:05–08:16 日志实证主因：共享队列复制成双台可执行队列，08:16 小米发现刘媛媛 08:20:56 轮返房，华为 coord_sync 导入后也 return_to 同房；import_peer_queue 无跨设备 owner/原子认领。08:36 漏孙坚与 09:06 国岳/刘媛媛完整过程不在本批日志，未实证。
- 第二轮三家互质疑：ChatGPT/Gemini 主张共享队列只读影子+原子认领、扫描租约与参与认领分离、参与键轮次+账号保留双守、旁路入口统一；Grok 反对单调度器/SQLite/纯只读影子，主张选房前强制 sync、进房 force publish 节流 2–3 秒、within 300/120、统一 room_key。分歧核心：更快同步能否防双执行，还是必须原子认领。
- 三轮完成，最终结论写回 final-conclusion.md 同步主聊；本窗口不重复部署，主聊已安排部署。DeepSeek 补读设定时任务今日约 17:20（避开 17:05/17:10 两项），读完核对三家结论写回 deepseek-reread.md 同步主聊。
- 主聊部署实测（09:40–09:57）：共享队列只读影子、文件锁原子扫描/参加认领、所有进房入口先认领、关键事件立刻发布；陈三废小米 return_to 被拒转巡、国岳 10:00 小米认领参加华为被拒转孙铱，重复 return_to 成功=0；国岳房名变体双返后补前缀归一。后续心跳仍见同轮双条目/变体与认领未挡个别双守，见主聊。

## 结论（三家，DeepSeek 缺席）
为什么去重没生效：
1. 主因共享队列复制双执行：coord_sync 把对方队列 import 进本机可执行 queue，同步复制了执行权不只是信息（08:16 刘媛媛实证）。
2. within 写死 120 秒调用未传参，非重点 300/重点 120 没落地。
3. 旁路：is_redpacket 三人房排除去重，scan_for_trio 只看本机 visited，return_to 不查 peer。
4. 发布太晚：check_room 写 COORD_RECENT 后等图标 30–42 秒，coord_publish 只主循环顶+10 秒节流，选房用旧快照。
5. 次要：COORD_RECENT 内存字典重启清零，原始名存 room_key 比，OCR 变体可漏。

改法（不上 SQLite/大单调度器）：
- P0-1 共享队列只读影子，不进可执行 queue；离线接管与无其他轮双守靠认领生成。
- P0-2 现有 state.json 文件锁内原子认领：锁内重读→查→写 owner→os.replace，锁超时/读失败/replace 失败一律不算成功；所有写 state 同一把锁；锁内不做 OCR/ADB/等待。
- P0-3 扫描认领按房（可过期接管），参加认领按（轮次,账号）（同账号唯一、不同账号可双守、守房不随扫描过期释放）。
- P0-4 所有进房入口统一先认领：普通选房、scan_for_trio、return_to、is_redpacket；within 显式非重点 300 重点 120。
- P0-5 关键事件立刻发布，普通心跳保留 10 秒节流。P0-6 日志记 claim_attempt/result、skip 原因、peer_age、within_used、owner，每小时算重复查房/返房率与覆盖率。
- 先不做：SQLite、大单调度器、名单硬分片、publish 全降 2–3 秒、唯一 round_owner 锁死双守。
- 验证：双进程同轮同账号抢 100 次只成功 1 次，双账号同轮都能认领，日志出现被拒转别房，同一 room_key 双台间隔 ≥within 占比 >90%，重复 return_to=0，守房打断=0。部署双台同版本安全空档一起切，不混跑新旧，git 可回滚。

## 材料完整度与降权
- DeepSeek 深度思考额度上限 17:00 恢复，本轮缺席，结论按三家计明说，17:20 补读后核对。
- ChatGPT 重开读 19 块关键路径非逐字通读；Grok 关键段+补读 6 块；Gemini 两次 GitHub 0 块、第三次贴代码原文审计（非全文）。材料无 09:xx 原始日志，09:06 重复完整根因靠代码+08:16 实证推定，后续心跳日志继续验证。
- 对话入口：ChatGPT 重读 https://chatgpt.com/c/6b233745-3770-83ea-83f5-435d5407067f ；Gemini 贴代码 https://gemini.google.com/app/985a741f12cc9e79 ；Grok 补读 https://grok.com/c/26814562-eac9-4d09-950a-5e0e844e5e20 。第二轮入口见当日记录。
