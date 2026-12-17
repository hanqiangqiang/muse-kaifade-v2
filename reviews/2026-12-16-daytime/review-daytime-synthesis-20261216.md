# 2026-12-16 白天段四家复盘汇总

材料包 evidence-20261216-daytime/（台账白天段原文、当日总结、data-recalc 复算、双台原始日志至 14:06、本地 runner/watchdog 全文+版本差标注、规则全文、Windows 失联诊断、code-issues 根因与离线补丁）。台账当天段已同步 GitHub hanqiangqiang/muse-kaifade-v2 ledger/2026-12-16.md 并读回验证（SHA bf257d3）。
模式与材料差距：ChatGPT 思考模式（零上传、只给 GitHub 链接，自报台账 25 行读到，原始日志/代码未读，代码级结论最弱）；DeepSeek 深度思考（12/12 附件，自报仅读前 3%、runner 前约 42% 无协同版、watchdog 未读）；Gemini 免费自动（附件上限 10，未附 rules/当日总结，自报 7/10 进上下文、华为日志截到约 09:01）；Grok 免费 Fast（根路径 "Your request was blocked."，改走 /chat 成功，12/12 附件但大日志截断/抽样）。四家均未缺席。
执行偏差：第二、三轮因长度限制用要点+关键原句版（非逐字全文）并已标注，未做到逐字全文互传。
对话：ChatGPT R1 https://chatgpt.com/c/6b2240b1-4630-83e9-b80d-6a189c9e2699 R2 https://chatgpt.com/c/6b2241b6-348c-83ea-aa66-caca6a2953bc R3 https://chatgpt.com/c/6b224255-c1cc-83e9-b53b-04b033dd6485 ；DeepSeek R1 https://chat.deepseek.com/a/chat/s/39314e4d-ebe0-410f-9c17-3ba3978efc9a R2 https://chat.deepseek.com/a/chat/s/fd3928d2-0410-40d8-bf39-5333dd143e68 R3 https://chat.deepseek.com/a/chat/s/848f6bed-6357-4e52-adaf-24ee798599da ；Gemini R1 https://gemini.google.com/app/58dc27460d056b9b R2 https://gemini.google.com/app/670acae47712a129 R3 https://gemini.google.com/app/bdeff7fa608a70c5 ；Grok R1 https://grok.com/c/862fe48b-c534-43a6-a137-8b3b85e45cb9 R2 https://grok.com/c/9a6b29f0-2f75-4432-a7e0-1c7a09c56483 R3 https://grok.com/c/834dbae8-23b5-47f2-b42c-d9c869c525d4

## 白天问题（08:00–15:00，复算口径，14:26 后未知）
汇总：尝试≥56（确认 53+未确认 3），未中 54、中奖 0、待查 1（小米 13:19:39）、小米四火 14:26:49 结果未知；已知错过 20。逐小时确认：09 时 4、10 时 7、11 时 9、12 时 10、13 时 14（另未确认 1）、14 时已知下限（当日总结口径 2、复算含 14:08/14:17/14:26 轮）。分台：华为尝试≥37（确认 36+未确认 1，全未中）、小米≥19（确认 17+未确认 2，未中 17、待查 1、结果未知 1）。奖品：iPhone 18、红米 19、琦儿专属 19（截断未逐轮读清）、iPad/MacBook 0；看板只看 iPhone 口径华为 12/小米 5 已开奖，不当总数。
供给约 4–5 间、iPhone 房只有四火；陈泽/陈伯/旭旭宝宝/彩虹夫妇/高芋芋未出现不能断没开播。损耗：凌晨离线至 08:53、回列表卡死丢 2、提速测试停机、小米返房连丢 3（已修）、共享队列碎片紧循环 1689（已修）、查通知/维护暂停三次忘恢复（华为停 15.5 分钟）、约 14:26 Windows 失联至今未恢复、本地抽奖不能证实还在跑。

## 共识（三轮收敛）
1. Windows 恢复后先现场保护+对账：不先删 stop、不退房，查进程/adb/版本/14:25 后结果，补拉双台日志补齐 14:26 后轮次，再谈部署。
2. 双端可审计决策日志：按 device/account/room/round/action/decision/owner/result 记录，区分双账号同房两份资格、同账号重复、抢操作权；协同分工至今决策日志 0 条、不能验收。
3. stop 改 TTL 租约+watchdog 过期自动恢复（恢复服从守房；TTL 秒数证据不足，不拿现有参数充当）。
4. 房名归一化+碎片名不发布/不触发参加，身份不明保持当前房；秦磊变体冷却专项，保持冷却 15/30/45 分钟基线。
5. 参加确认与开奖结果拆分（join_status/draw_result），未确认 3 轮不强行归未中/错过。
6. 等图标 30/32/42 秒暂不调参，先分层统计首次可见分布。
撤回：供给第一损耗降为外部约束、精确损耗排序、分钟换算轮次、代码级根因（材料截断）、双机同守必然浪费。
分歧：stop TTL 时长未定；先对账还是先部署三补丁（主流先对账+只读日志再分批）；双机同守浪费 vs 双账号双倍机会（主流按 account+round 区分）。
不采纳标注：ChatGPT 第三轮把冷却写成 15/30/45 秒（应为分钟，口误不采纳）；DeepSeek/Grok 把「秦磊约 8 分钟」误读为评分；Grok 自称约束基准证据不足；一切改 all_prizes、推算开奖、状态不明退房、按房名去重双账号、分钟换轮次的建议均与硬规则/实测冲突，不采纳。

## 落地（本轮只读，未部署、未停抽、未改配置）
Windows 约 14:26 失联、15:52 复试 SSH 仍超时，无法部署、无法读回有效配置；最后可证实配置（13:37 台账）双机 all_prizes=false、run_minutes=10080、join_at_s=180、return_lead_s=300、skip 森觅美学，未被本轮改动。离线补丁（房名归一/共享校验/stop TTL，code-issues.md）已备，部署前必须先拉 Windows 在跑版（华为 c63c369a/小米 3116f2e7）rebase、git 存档、不守房安全空档、硬恢复时限+验证日志推进与 config 读回。规则口径不变：全天抽手机/iPad/MacBook、冷却 15/30/45 分钟、返房 300 秒、参加≤180 秒、等图标 30/32/42 秒。
待用户最小一步：看家里 Windows 电源/屏幕/Tailscale 图标，睡着唤醒、关机开机；电脑上线后自动恢复通道，再补拉日志对账。
