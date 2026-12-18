# 小米没去贾乃亮审查汇总（2026-12-18）

参与：ChatGPT思考模式（只收到简报粘贴，无附件/日志/代码）https://chatgpt.com/c/6b24c4c2-19a0-83ea-aad4-acb932fe7f32 ；Gemini免费自动模式（简报+千问整理稿+日志摘录）https://gemini.google.com/app/93b80daf9112b038 ；两家两轮互传质疑。Grok被grok.com拦截（Your request was blocked，两次处理未清）缺席，不是三家齐全。最后Windows Codex gpt-6.1-terra思考high只读新session裁决；其本地只读执行器启动失败读不到文件，Muse只读拉取小米runner.py/coord.py/config.json实测后把代码证据补进prompt，Codex据此裁决（未自读文件、无线号）。

## 根因（代码实测证实）
1. 房名匹配断裂：小米列表「贾乃亮12.18早.」strict_room_key归一为「贾乃亮1218早」，followed_known后缀允许字符不含「早」返回False，列表候选第二道is_followed门挡住；is_focus精确相等也不认。实测followed_known该变体=False、华为读法「贾乃亮12.1...」=True。15次读到从未进房由此解释。FOCUS_ORDER硬编码不含贾乃亮。
2. 让位无接管闭环：decide yield条件开奖差<180（本例168秒）触发，can_join用华为读法判True（没验证小米自己列表变体可进）；runner收到yield只记日志return skip，不把目标记本机队列（redirect_near才记）。12:53两次让位、11秒重进刘媛媛再让位，刘媛媛与贾乃亮双丢。
3. 100秒双账号规则未落地：小米config return/join=120/120，focus/followed含贾乃亮，无100秒/双账号配置；allow_double仅同批次对方已守且无其他轮时置True。12:56规则当时未生效，第二轮漏参加不能只怪调度没触发。

## 分歧裁决
- 认领键含account可容纳双账号，排他来自allow_double=False时peer_claimed谓词；Gemini改键建议不成立，ChatGPT对。
- TTL：within只约束scan_claims与recent_checks；peer_join_claim看draw>now、peer_guard看房名，peer_age仅记录。彩虹13:01距开奖21/13秒拦截可能合理，Gemini过期缺陷定性不成立。
- prize文案13:22与draw13:09:51、recent_checks残留、日志时序：证据不足，不为干净而改。

## 解冻后（18:08后）最小修复
1. 受限处理已验证的日期+「早」后缀变体，followed/focus身份解析一致，不宽泛模糊匹配绕关注；加相似房名不应匹配的单测。
2. yield闭环：先确认目标本机可执行（用本机列表身份验证）并建立接管任务才让位，不能建立不让位；让位后不立即重选刚释放轮；已参加/不明绝不退。
3. 指定房间双账号策略贯穿选房/返房/claim/peer_guard一致放行，普通轮排他不变；100秒为触发保障不推迟120秒正常动作、不推算下一轮。
不做：全局删peer_join_claim/peer_guard、shadow整表灌queue、3分钟造轮、本地模型实时决策、因peer_age超扫描窗清认领/守房。
验收：无目标让位=0、指定双账号被对方认领误挡=0、已参加/不明退房=0、普通轮不恢复双抽；离线回放两轮+168/180边界+两种房名。
冻结期内未改代码。

## 统一口径对齐（2026-12-18 14:18版）
已收到 unified-rules-20261218.md：本件三项修复列待解冻落地第1批，18:08解冻不等于自动部署，合批安全空档+git存档+读回验证；后续御三家/御四家同步本地模型先核实（本件千问已先整理、Muse核对标注）；Win Codex后台运行、记主题/session/模型/结果位置——本件Codex为gpt-6.1-terra思考high、session 01a287aa-beda-7283-b97a-51cae346a057，但当时用了ephemeral未保存（13:38保存模式规则同步到本窗口前执行），结果在Windows C:\Users\18501\codex-jianailiang-result.txt与本汇总，后续按保存模式+项目内每事单独对话执行。
