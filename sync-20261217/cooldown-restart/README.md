# 冷却重启丢失 — GPT 深度思考材料包（2026-12-17）

## 问题一句话
非目标奖品冷却（15/30/45 分钟）与重点房退避在 runner 重启后丢失：
重启前刚记的冷却，重启后立刻再进同一房，连续计数也重置。
代码里明明有 `room_state.json` 落盘（2026-12-15 起），请找根因并给最小修复。

## 实测证据（原始日志见 logs/，三段窗口 16:19–16:24 / 16:35–16:41 / 16:46–16:53）
华为，2026-12-17：
1. 16:21:01 孙铱读到非目标奖品，记「统一冷却45分钟(连续7批)」，code_ver=93d78f24；16:21:08 查房结果 skip。
2. 16:21:32 runner exit_code=1（部署重启）；16:21:36 新进程启动；16:21:52 runner启动日志 code_ver=8e747828（V3）。
3. **16:21:54（记冷却后 53 秒）立刻再进孙铱**；16:22:35 再次读到非目标，记「统一冷却15分钟(连续1批)」——计数从 7 重置为 1。
4. 16:37:48 又进孙铱（距 16:22 记的 15 分钟冷却只过约 15 分钟边界，16:38:32 记冷却30分钟/连续2批）。
5. 16:48:20 V4 部署重启 code_ver=813634b8；**16:49:40 再进孙铱**（距 16:38 记的 30 分钟冷却仅约 11 分钟）；16:50:19 记「统一冷却15分钟(连续1批)」计数再次重置。

对照：同日 18:29 华为进孙铱时冷却已自然到期，不算复现。stdout 节选无 STATE_WRITE_FAILED。

## 四个业务语义（已确认，请按此设计，不要改语义）
1. **冷却归属本台**：冷却/退避是本台本账号的状态（华为 C:\fudai\state\room_state.json、小米 C:\fudai-xiaomi\state\room_state.json 各一份），不跨台共享、不写进共享 state.json；对方查过只走 coord 查房去重（120/300 秒），不等于本台冷却。
2. **范围：非目标 + 退避**：要跨重启保留的是两类——非目标奖品冷却 15/30/45 分钟（含连续批数 non_target_streak）；重点房无图标退避（有产出 5/10/20/30、零产出 10/30/60，含 consecutive_no_icon）。普通房无图标 480/900 秒同属 room_state.next_scan_at，一并保留。
3. **重启按绝对到期时间**：状态存绝对时间戳 next_scan_at（epoch 秒），重启后与当前时间比较，未到期继续等、已到期正常查；不许重启后重新计满冷却，也不许把剩余时间清零。连续计数（streak/consecutive）同样跨重启保留。
4. **队列符合轮优先于冷却**：队列里已确认的目标轮（手机/iPad/MacBook，真实倒计时）到返房时间时，返房参加不受冷却/退避阻挡；冷却只挡巡房查房（scan 候选与 trio 翻屏）。已参加/可能已参加守房更不受影响。

## 现行版本（材料即现行代码，脱敏副本）
- V6 冻结版：华为 git a2e6b56 / runner sha256 前8位 2b40d26d；小米 git 2d334ba / 8e1199dc。2026-12-17 18:08 部署，冻结 24 小时。
- 参数双台：live、all_prizes=false、return_lead/join_at=180/180、icon_wait 30/32/42、extend=0、非目标冷却 15/30/45、重点退避见上。
- 脱敏：config 的 device/bridge、代码与日志中的局域网/Tailscale IP、手机号、家庭 WiFi 名已替换为 REDACTED；其余原文。小米 runner 目录的 token.txt 未收录。

## 文件索引
- `huawei/` `xiaomi/`：现行 runner.py、coord.py、watchdog.py、launch_runner.py、deploy_final.py、test_codex_final.py、config.redacted.json（小米另 display_profile.py）。
- `chunks/`：双台 runner.py 各 5 片（每片约 28KB 字符，顺序拼接 = 对应 runner.py），供逐片读全。
- `deploy/`：deploy_r3.py（16:21 V3 部署）、deploy_r4.py（16:48 V4 部署）、deploy_r5.py、deploy_final.py（V6）。
- `state-samples/`：2026-12-17 约 18:36 实测样本——双台 room_state.json / queue.json / status-now.json + 共享 shared-state.json。注意样本里华为孙铱 next_scan_at 与 last_visit 差 120 秒（list_page 未进房 2 分钟复查覆盖），请一并判断是否覆盖了更长冷却。
- `logs/`：双台 actions JSONL 与 runner-stdout 三段窗口原始节选（未改内容，仅脱敏）。

## 请 GPT 回答
1. 根因定位到具体函数/行：为什么落盘了却重启丢失？（候选方向不限：load_room_state 合并/伪房名过滤、_atomic_json 的 .bak 轮换与进程被杀时机、部署脚本停进程方式、新旧进程双写、STATE_DIR 路径、visited_at 内存间隔与 room_next_scan 的关系、list_page 2 分钟复查覆盖 next_scan_at。）
2. 最小修复方案：改哪些函数、状态格式是否要变、旧状态文件如何兼容；不加正常流程截图/识图/等待，不改 180/180 与 30/32/42。
3. 验证方法：离线单测用例（重启模拟）+ 真机自然触发观察点；如何证明队列目标轮不被冷却误挡。
4. 明确说清哪些材料你实际读完了、哪些没读完，不要假装读全。
