# 第一轮 Grok 回复（免费 Fast 模式，2026-12-18 07:36-07:40）

对话：https://grok.com/c/8425a0a4-2af4-4753-9c06-cba5e346a5f7
附件3个均上传。Grok 自述：brief 全文；两个 jsonl 全文解析（680+420行）；GitHub 正式 huawei/runner.py 约2373行全文下载精读 room_key/is_focus/is_target_prize/prize_of/prize_segment/find_cd/handle_panel/join 段；华为 config 全文；trio README+result-check 全文。未读 optimize 三份、小米代码/coord/watchdog/VERSIONS、00:10 f838d264 diff、截图。

## 问题（逐条）
- P0-1 陈伯整晚进不了房：room_key 去标点「陈伯(全能王)」→「陈伯全能王」≠「陈伯」，is_focus 精确相等，ROOM_ALIAS 无此别名，focus/followed 配裸名。17晚只有查房发现无进房，00:12:16 后才进房。架构级：显示名带后缀+严格键+无别名=重点房消失。
- P0-2 is_target_prize 正则「苹果\s*(?:1[678]|Duo)」要求苹果后紧跟型号，OCR「苹果 05:41 18pro」「苹果 08:15 18pro」中间夹倒计时匹配失败判非目标+冷却15分钟；成功轮22:11「苹果 18pro」无中间时间戳才 join。Grok 用同正则复现四例真值表。
- P0-3 图标槽位频繁开会员红包/专区推广而非福袋页：陈泽21:41/22:31/22:47/22:52/23:00 面板无参加按钮状态不明；旭旭核验读会员页、倒计时None多；陈伯00:12-00:24连开红包页、00:26苹果轮返房仍开红包页、00:36后陈伯专区锦鲤奖品未读清。三槽位只有一个福袋，换槽+失败计数耗时间，find_cd 会员页 secs=None 比例高直接跳过。
- P1-4 非目标误判给重点房15分钟冷却放大P0-2（record_non_target 普通/重点共用15/30/45）。
- P1-5 参加后核验脆弱：点发送后重开常读会员页/任务未达成记状态不明守房；守房逻辑对，确认信号弱致待查多。
- P2-6 架构：严格房名键、奖品判定靠短正则+截断prize段、重点房冷却代价、单机等图标42s多槽试错吞吐不足。

## 优化
A 房名别名 ROOM_ALIAS 加「陈伯全能王→陈伯」并泛化后缀归一/startswith二次确认；验证列表串 is_focus=True、回放产生进房。
B is_target_prize 宽松路径：全文同时出现苹果/iPhone/iPad/MacBook 与型号允许中间插倒计时/空格/人数，或先抽型号再判；验证21:04/22:13/00:26样本 True、手机壳洗衣液仍 False。
C 模糊命中记不确定不 record_non_target，或 focus 非目标冷却缩短2-5分钟/仅同槽；验证注入样本不出现15分钟 next_scan_at。
D 福袋vs红包区分：含送你会员红包/V满xx钻/专区/锦鲤且无个福袋/参与条件/去发表评论立即关换槽，记上次成功槽优先/倒计时最长图标；验证陈伯回放红包比例下降。
E 倒计时解析容忍噪声，focus 房失败短等3-5s再读；验证 None 原文单测解出秒数。
次之：核验读会员页再点已知福袋槽二次确认；日志 prize 保留完整 seg/prize_raw 不截断垃圾串。
不要改：180/180、只抽已关注、付费1钻、守到开奖、all_prizes=false、双机claim（当晚小米下线非根因）。

## 还需材料
00:10 diff、完整非过滤 actions、问题时刻截图、optimize三份、find_cd/prize_segment 单测样本、列表页OCR原始行含坐标、小米停机前状态。

## 一句话结论
主因不是规则太严，而是(1)陈伯显示名对不上整晚0进房，(2)奖品正则吃不了「苹果+倒计时+18pro」把真iPhone当非目标冷却，叠加(3)图标常点会员红包/专区页。先修别名与 is_target_prize 并用当晚 jsonl 回放验证收益最大。
