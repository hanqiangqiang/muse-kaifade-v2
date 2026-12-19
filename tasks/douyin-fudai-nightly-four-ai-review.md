---
id: douyin-fudai-nightly-four-ai-review
title: 抖音福袋凌晨四家AI复盘
enabled: true
owner: goal:douyin-lucky-bag-drawing
mode: task
schedule:
  kind: interval
  timezone: Asia/Shanghai
  at: 2026-12-21T01:40:00
  every: 48h
timeout_secs: 14400
delivery:
  - chat_id: f37f7ba7-0cb4-48e5-92f5-1d2ffbecb99f
metadata:
  tags: [cron:exact-time]
  originating_chat_context_json: '{"chat_id":"6995358b-e77d-4c01-82b3-7ef4b52440b5","origin_provider":"main","chat_kind":"direct","event_kind":"message","require_mention":false,"device_id":"0da71240-a1a4-45a3-a490-8b601844c4af"}'
  presentation_locale: zh-CN
---
【现行规则】执行前先读 ~/workspace/douyin-fudai/unified-rules-20261218.md 第七节（2026-12-19 更新，覆盖上文冲突）。不要主动汇报：后台做和记录，只在中奖/需用户本人处理/用户主动问/小米插电开始抽时发。时段：黄金08:00–15:00、20:00–次日01:30；中间15:00–20:00不抽、心跳关闭、华为每半小时刷3个短视频看评论；01:30–03:00不抽待命（2026-12-19用户定，华为每半小时刷3个短视频看评论，01:30前已参加守到开奖）；整理03:00–08:00停抽08:00恢复。确认暂停心跳关闭、恢复再开。参数基线：华为 180/180、小米 120/120 试测、等图标 30/32/42 延长 0、冷却 15/30/45、all_prizes=false（手机/iPad/MacBook，绝不跳 iPad、绝不改 all_prizes=true、按时段外绝不擅自停抽）。小米四条件才抽。华为无无线调试开关，5555 失效须 USB adb tcpip 5555；绝不清抖音缓存。暂停中的 Grok/GPT 旧代码线不恢复。

【各家状态】Gemini 停用（12-18 晚用户定）：不要打开 Gemini、不要换账号、不要替用户申诉，如实标缺席，等用户说恢复再改。Grok 走家里 Windows Chrome（已登录），云端被拦先试 Windows Chrome。ChatGPT、DeepSeek 开思考模式，Grok 免费模式，标明模式差距不付费。云电脑 Codex 停用，最后 Win Codex 独立审查（思考高、每事单独对话、后台运行、记 session id/模型/结果位置）。GPT 不上传文件，用 GitHub 链接。Codex 三件审查已答、待部署清单在本复盘跟踪（原每小时重试任务已删）。

每2天凌晨 01:40 复盘（2026-12-19用户定：四家复盘改每2天一次、材料打包改脚本；上次2026-12-19 01:40已跑，下次2026-12-21 01:40，12-20凌晨不跑，材料覆盖最近2天。与01:35优化思考重叠，两边只读、写台账前重读最新版防覆盖）：
1) 先跑打包脚本：python3 ~/workspace/douyin-fudai/pack_review_materials.py --days 2 --push。脚本自动打包覆盖最近2天：台账当天段、双台原始日志摘要与问题行、预计算指标、代码版本与git/GitHub提交、现行统一规则，存 ~/workspace/douyin-fudai/evidence-YYYYMMDD-nightly/ 并同步 GitHub hanqiangqiang/muse-kaifade-v2 reviews/YYYY-MM-DD-four-ai-pack/（讨论材料标注），输出清单与链接。读 manifest.json 核对不漏、密钥扫描无命中；脚本失败才手动补齐并记录卡点。台账当天段另同步 ledger/YYYY-MM-DD.md 推送验证后给 GPT 链接。简报事实清单在打包材料基础上补，只事实不结论、标证据位置。
2) 本地模型（原每 6 小时任务并入此处）：脚本先复算双台拆分；只有口径对不上、同一原因反复、状态不明成批才挑疑难上限 5 个给 Qwen3-4B 打标签，逐条回原始日志验证词表外丢弃；PP-OCRv6 影子对比截图上限 20 张只记录；房名变体候选须确定性校验经 Muse 批准才进别名表；用量记 C:\llm\usage-log.jsonl。无疑难不跑。低优先级单实例串行超时硬杀、算术不采信、Muse 终核、不进实时回路。
3) 四家讨论一个旁聊窗口集中：简报只给原始事实不给 Muse 看法/归因/修法，问题开放不框定包括质疑架构规则；提问前本地模型核实代码表达。第一轮并行盲问，第一个 brief 给用户看；缺席明说。登录走云端例外（四家 AI），Grok 走 Windows Chrome。
4) 每家新开窗口质疑自己；再全文互传互相质疑挑错补漏。
5) 汇总：问题根源、优化优先级、采纳/不采纳及理由（与实测冲突标注）；更新规则台账同步 GitHub（STRATEGY/CHANGELOG/TESTS 追加、旧策略标作废）。部署须用户拍板或真实故障、安全空档、git 存档、配置读回，简单修复优先不堆机制。本地git与GitHub同一次完成、推完读回一致（2026-12-19用户定）。
6) 结论后台记录：问题清单、共识分歧、已落地、待用户决定；分时段逐小时、先汇总再分双台、不报累计。用户问时再发。
硬恢复：部署暂停先记原状态与硬截止、安全空档；结束/失败/超时删 stop、启 watchdog+runner、放锁、验日志推进与 config；验证不了记录卡点已停时长。整理阶段只恢复整理待命不拉起抽奖。
