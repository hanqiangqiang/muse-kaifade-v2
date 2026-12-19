# Windows 本地路径清单（dot 直接读）

实查时间：2026-12-19 19:32–19:35（Asia/Shanghai），主机 `PC-HOME`，用户 `18501`，经 SSH 只读列目录/读代码引用/查进程与计划任务。文件数与大小不含 `.git` 内部文件；时间为 Windows 本地修改时间。查不到的标「无/缺失」，不推测补齐。临时扫描脚本已从 Windows 删除。

密钥注意：`C:\fudai-xiaomi\runner\token.txt`（32 B，2026-12-16 11:21:58）与两个 `start-bridge.ps1` 内含 bridge token，本清单只记路径、不记内容，勿外传/勿贴进讨论材料。

## 0. 速览

| 路径 | 用途 | 文件数 | 大小 | 最新文件（实查时） |
|---|---|---:|---:|---|
| `C:\fudai` | 华为执行根（runner/logs/state/shots）+ 旧 GitHub 克隆 `github-repo` | 2130 | 1.01 GB | `state\status-now.json` 19:33:00 |
| `C:\fudai-xiaomi` | 小米执行根（同构）+ 小米 bridge | 284 | 199.5 MB | `logs\channel-20261219.jsonl` 19:32:57 |
| `C:\fudai-shared` | 双台共享状态（只有 2 个文件） | 2 | 1.5 KB | `state.json` 19:32:20 |
| `C:\fudai-board` | Windows 本地看板（预处理+网页服务） | 39 | 1.6 MB | `board-data.json`/`preprocess.log` 19:32:41 |
| `C:\fudai-iphone` | iPhone 11 执行根（含 venv 16296 文件/265.6 MB） | 16394 | 330.8 MB | `.gitignore` 16:29:24（业务文件最新约 08:17） |
| `C:\fudai-review-push` | GitHub 正式仓库克隆（台账/审查/同步材料） | 846 | 48.3 MB | `tasks\iphone-fudai-kanban-refresh.md` 19:19:51 |
| `C:\llm` | 本地模型 + OCR 生产 venv + 巡逻/摘要材料 | 8012 | 4.58 GB | `pdigest\group1.out.txt` 18:34:29 |
| `C:\fudai-bridge` | 华为 bridge（识图/点按 HTTP 服务，8765） | 18 | 10.1 MB | `bridge.jsonl` 19:33:34 |
| `C:\fudai-archive` | 归档（仅 `20261219-temp-cleanup`） | 183 | 3.4 MB | `20261219-temp-cleanup\MANIFEST.txt` 16:29:24 |
| `C:\fudai-fix-0817` | 12-17 旧修复包（非现行） | 11 | 602.8 KB | `add-sunyi-config.py` 2026-12-17 09:00:28 |
| `C:\iphone-wda` | WDA/IPA/iTunes 安装包与崩溃日志（非执行根） | 560 | 1.01 GB | `pip-pmd3.log` 2026-12-18 23:59:47 |
| `C:\platform-tools` | adb 本体（server 进程从这里起） | 13 | 17.0 MB | `sqlite3.exe` 2026-12-11 |

C 盘顶层另有 `C:\leidian`（模拟器，未查内部）、`C:\temp-r2`、`C:\usb_driver`、`C:\inetpub`，与福袋路径无直接关系，未展开。

## 1. 华为 `C:\fudai`

顶层主要目录：`runner\`（113 文件/5.0 MB）、`logs\`（125 文件/85.1 MB，含子目录）、`state\`（23 文件/36.1 KB）、`shots\`（682 文件/702.3 MB，最新 `王一楠19号-151643.png` 15:16:45，最旧 2026-12-13）、`speedup-shots\`（42/49.6 MB，12-16 旧测速图）、`github-repo\`（892/51.2 MB，旧克隆，见 §8）、`boot-recovery\`（9/19.5 KB）、`audit-1218-2217\`、`audit-1218-2219\`、`audit-1219-0710\`（各约 13–14 文件/0.5 MB 审计快照）。顶层另有大量一次性 `hb*.py`/`check*.py` 临时脚本与 `Git-2.56.1.2-64-bit.exe`（71.8 MB），未逐个列，不属现行执行路径。

### 1.1 代码 `C:\fudai\runner\`

| 文件 | 大小 | 修改时间 | 说明 |
|---|---:|---|---|
| `runner.py` | 207.1 KB | 2026-12-19 17:02:39 | 主循环；与小米同哈希 `A8A9F8452257`（sha256 前 12 位） |
| `coord.py` | 26.3 KB | 17:02:47 | 双台协同；与小米同哈希 `438EE3E2D2B0` |
| `watchdog.py` | 34.5 KB | 16:41:47 | 看门狗；与小米同哈希 `EABC35BAFB64` |
| `device_lock.py` | 8.7 KB | 16:32:15 | 设备唯一操作权锁；与小米同哈希 `D960C5F1CAE1` |
| `maint.py` | 7.1 KB | 2026-12-18 15:45:33 | 维护暂停/恢复；与小米同哈希 `B12CF0F44E31` |
| `launch_runner.py` | 1.5 KB | 2025-12-15 22:45:43* | 启动器，写 `logs\runner-stdout-YYYYMMDD.log`；`ROOT` 写死 `C:/fudai` |
| `config.json` | 1.7 KB | 17:02:55 | 华为配置（哈希 `CFC37AE5C312`，与小米不同） |
| `browse.py` | 6.2 KB | 2025-12-15 22:45:43* | 刷视频，bridge 写死 `http://127.0.0.1:8765`；仅华为有此文件 |
| `stats_coverage.py` | 42.4 KB | 2025-12-15 22:45:43* | 统计覆盖；仅华为有 |
| `ocrpage.py` | 370 B | 2025-12-15 22:45:43* | 仅华为有 |
| `deploy_final.py` / `deploy_v7.py` | 4.9 / 5.9 KB | 2026-12-17 | 旧部署脚本 |
| `test_*.py`（约 11 个） | — | 12-15～12-19 | `test_rules.py` 35.9 KB、`test_organize_window.py` 6.5 KB 等 |
| `backup-20261219-170255\` | — | 17:02:55 | 本次部署前备份（config/coord/runner） |
| `stage-final\`、`stage-r3\`～`stage-r5\`、`stage-v7\`、`patrol_test\` | — | 16:29:23 | 历史 stage 目录，非现行入口 |
| `*.bak-*`（约 30 个） | — | 12-13～12-19 | runner/watchdog/config 历史备份 |

*多个文件 mtime 同为 2025-12-15 22:45:43，疑似批量同步时保留/重置的时间戳，照实记录。

华为 `runner\` 内**无** `display_profile.py`（只有小米有）；共享 `runner.py` 对它做 try-import，华为侧为 `None`。

`config.json` 顶层键（只列键名）：`mode, run_minutes, max_joins, all_prizes, device, bridge, return_lead_s, join_at_s, icon_wait_s, skip_rooms, browse_interval_s, focus_rooms, followed_rooms, icon_wait_ordinary_s, icon_wait_focus_s, icon_wait_trio_s, icon_wait_extend_s, organize_start, organize_end, gap_start, gap_end, device_id, bridge_token_script, low_value_gate, four_conditions, display_profile, gap_browse, prefer_peer, bridge_task, runner_task, geometry, browse_task`。小米 config 键集完全相同、值不同（哈希 `E70857D2FC8E`）。

### 1.2 状态 `C:\fudai\state\`（19:34 快照）

| 文件 | 大小 | 修改时间 |
|---|---:|---|
| `status-now.json` | 419 B | 19:34:21（持续刷新） |
| `queue.json`（+`.bak`） | 2 B | 19:34:21 |
| `device_lock.json` | 234 B | 19:34:21 |
| `browse_state.json` / `gap_browse_state.json` | 42 / 158 B | 19:30:56 / 19:31:40 |
| `room_state.json`（+`.bak`） | 7.5 KB | 17:04:41 |
| `qualification.json` | 1.9 KB | 17:04:42 |
| `runner.lock` | 5 B | 17:04:41 |
| `user_queue.json`（+`.bak` 301 B） | 2 B | 13:23:20 |
| `escalation.json` | 266 B | 10:44:59 |
| `douyin_restart.json` | 963 B | 2026-12-18 11:04:29 |
| `notify_holder.py` / `notify-holder.log` / `notify-release` | 1.6 KB / 4.8 KB / 0 B | 12-17～12-19 03:48 |
| `possibly_joined.json` | **无（缺失）** | 代码路径存在，当前无文件 |
| `stop` | **无（缺失）** | — |

`status-now.json` 键：`ts, room, doing, last, guard, queue_next, queue, shadow_queue, stats, mode, code_ver`（三台同构）。

### 1.3 日志 `C:\fudai\logs\`（顶层 119 文件）

按日命名：`actions-YYYYMMDD.jsonl`（动作/轮次主记录）、`ocr-raw-YYYYMMDD.jsonl`（识图原始）、`channel-YYYYMMDD.jsonl`（通道/watchdog）、`alerts-YYYYMMDD.jsonl`、`env-YYYYMMDD.jsonl`、`runner-stdout-YYYYMMDD.log`（启动器归档 stdout）。当日：`actions-20261219.jsonl` 1.6 MB 19:31:40、`ocr-raw-20261219.jsonl` 8.7 MB 19:31:40、`channel-20261219.jsonl` 49.2 KB 19:31:33、`runner-stdout-20261219.log` 714.2 KB 17:03:03（runner 17:04 重启后未再写此文件，与状态文件仍在刷新并存，照实记录）、`alerts-20261219.jsonl` 6.6 KB 16:27:21、`env-20261219.jsonl` 4.7 KB 17:04:42。`logs\` 内还混有少量一次性脚本（`tail_hw.py` 等）。

### 1.4 其他

- `boot-recovery\boot_recovery.ps1`（8.1 KB，2026-12-18 16:50:31）+ `README.txt`：开机恢复，查双台 `runner.lock`/`device_lock.json`、bridge 8765/8766、计划任务。
- `shots\` 子目录：`heartbeat-20261218-2106\`、`maint-20261215\`、`probe-20261214-1635\`。

## 2. 小米 `C:\fudai-xiaomi`

与华为同构：`runner\`（55 文件/3.2 MB）、`logs\`（24/26.5 MB）、`state\`（13/12.0 KB）、`shots\`（185/167.8 MB，最新 `琦儿12月19号-133339.png` 13:33:40）、`bridge\`（6/2.0 MB）、`.git\`（仓库根就在此目录，见 §8）。**无** `github-repo\`、`boot-recovery\`、`audit-*\`、`speedup-shots\`。

代码差异（其余核心文件与华为同哈希，见 §1.1）：`runner\display_profile.py`（11.7 KB，2026-12-17 16:51:28，仅小米）、`runner\config.json`（1.6 KB，16:32:36）、`runner\launch_runner.py`（1.5 KB，`ROOT` 写死 `C:/fudai-xiaomi`，哈希 `A7EFA1EBD592`）、`runner\token.txt`（32 B，密钥勿读勿传）、`runner\test_display_profile.py`（6.8 KB）。**无** `browse.py`/`stats_coverage.py`/`ocrpage.py`。

状态 `state\`（停在 14:34，runner 当时未跑）：`status-now.json` 1.0 KB 14:34:22、`display_profile.json` 644 B 14:34:22（仅小米）、`queue.json` 180 B 14:32:59、`room_state.json` 3.3 KB 14:30:55、`qualification.json` 1.5 KB 14:16:40、`browse_state.json` 43 B 13:37:20、`user_queue.json` 2 B 13:25:38、`escalation.json` 257 B 05:47:46。**无** `device_lock.json`、`runner.lock`、`possibly_joined.json`、`stop`、`gap_browse_state.json`。

日志 `logs\`：同华为命名。当日 `channel-20261219.jsonl` 836.5 KB 19:34:28（watchdog 仍在写）、`actions-20261219.jsonl` 415.4 KB 14:34:22、`ocr-raw-20261219.jsonl` 1.6 MB 14:34:10、`runner-stdout-20261219.log` 252.9 KB 14:34:23、`alerts-20261219.jsonl` 77.9 KB 14:21:48。

小米 bridge `bridge\`：`bridge.py` 15.4 KB（2026-12-18 15:48:42，哈希 `B2782A8DE127`）、`start-bridge.ps1` 281 B（含 token，设 `BRIDGE_PORT=8766`、`ADB_SERIAL=DEVICE_ADDR:5555`、`OCR_ENGINE=v6dml`）、`bridge.jsonl` 2.0 MB 19:34:28（持续写）。

## 3. 共享 `C:\fudai-shared`

只有两个文件：`state.json`（1.5 KB，19:32:20 持续刷新；键 `huawei, xiaomi, scan_claims, join_claims, iphone`）与 `state.lock`（0 B，2026-12-16 12:37:03，文件锁载体）。无 git、无日志、无其他状态文件。

## 4. 看板 `C:\fudai-board`

| 文件 | 大小 | 修改时间 | 说明 |
|---|---:|---|---|
| `board_server.py` | 77.6 KB | 15:09:35 | 网页服务，`PORT=8770`，只读 |
| `board_preprocess.py` | 33.9 KB | 15:59:18 | 预处理，`INTERVAL=20` 秒一轮 |
| `board-data.json` | 31.6 KB | 19:32:41 | 预处理产物（键 `schema, generated_at, date, devices, prize_situation, valid_rooms, history_calendar, qwen_suggestions_used`） |
| `preprocess.log` | 424.0 KB | 19:32:41 | 预处理日志 |
| `board.log` | 1.6 KB | 15:10:04 | 服务日志 |
| `result_overrides.json` | 5.0 KB | 15:59:25 | 查通知定性覆盖（外部任务写，预处理读） |
| `history-cache.json` | 1.3 KB | 15:22:49 | 历史战绩缓存 |
| `qwen_suggest.py` / `qwen_suggestions.json` | 3.0 KB / 69 B | 2026-12-18 | 本地模型文字归一建议，6 小时一轮 |
| `mktasks.ps1` / `README.md` | 1.1 / 1.9 KB | 2026-12-18 | 建计划任务脚本/说明 |
| `*.bak-*`（约 20 个） | — | 12-17～12-19 | 两主文件历史备份 |

无 `shots\`（截图直接引用三台各自 `shots\`）。`DEVICES` 写死三台根：`C:\fudai`、`C:\fudai-xiaomi`、`C:\fudai-iphone`（server 与 preprocess 相同）。

## 5. iPhone `C:\fudai-iphone`

顶层：`runner\iphone_runner.py`（64.6 KB，08:16:57，唯一执行器，哈希 `26E738526128`）、`watchdog.py`（6.3 KB，07:14:25）、`config.json`（826 B，07:14:25，键集为双台 config 子集）、`runner.py`（326 B，已退役桩，运行即退出防双操作者）、`venv\`（16296 文件/265.6 MB，含 pymobiledevice3/tidevice）、`tools\go-ios\ios.exe`（22.6 MB）、`shots\`（54/27.5 MB，最新 `tidevice-shot.png` 08:05:26）、`logs\`（12/5.3 MB）、`state\`（6/787 B）、`offline-prep-20261219\`（10/9.6 MB，离线准备材料含 `coord_3device_patched.py` 25.7 KB）、`list\`（空目录）、探针脚本 `probe*.py`/`reuse20.py`。

状态 `state\`：`stop`（0 B，08:14:36，**存在**）、`operator-lock.json` 190 B 08:04:49、`status-now.json` 407 B 08:06:25、`queue.json` 2 B 07:31:53、`runner-state.json` 106 B 2026-12-18 22:54:46、`brightness-done.json` 82 B。**无** `possibly_joined.json`（代码路径 `state\possibly_joined.json` 存在，当前无文件）、无 `user_queue.json`、无 `room_state.json`。

日志 `logs\`：`actions-20261219.jsonl` 2.5 MB 08:06:25、`wdaproxy.log` 1.4 MB 08:09:56、`runner.log` 1.3 MB 07:31:53、`watchdog.log` 3.2 KB 07:39:34、`wdaproxy-watchdog.log` 35.8 KB 2026-12-18。

相关外部路径：`C:\iphone-wda\WDA-4.15.1-ios14.ipa`（Sideloadly 进程命令行实证）、`C:\iphone-wda\crash\`（293 文件/15.7 MB 崩溃日志）、`C:\fudai-iphone\venv\Scripts\python.exe`（watchdog 拉 tidevice 用）。

## 6. 审查/台账 `C:\fudai-review-push`

GitHub 正式仓库克隆（见 §8）。顶层：`ledger\`（6/328.7 KB，最新 `2026-12-19.md` 15:34:21）、`ledger.md`（1.5 MB，12-17 旧总台账）、`docs\`（8/46.9 KB，含 `RULES.md` 19:19:51）、`reviews\`（178/30.6 MB，含 `2026-12-20-four-ai-pack\`）、`scripts\`（33/539.4 KB，含 `pack_review_materials.py`）、`sync-20261217\`（222/7.7 MB）、`sync-20261218\`（51/414.5 KB）、`sync-20261219\`、`tasks\`、`archive\`（161/3.6 MB）、`review-20261217\`（60/1.8 MB）、`transcripts\`、`windows-bridge\`、`runner-git\`（7/98.8 KB）、`tests\`、`evidence\`；根文件 `README.md` 44.6 KB、`MIGRATION-MAP.md` 33.7 KB、`STRATEGY.md` 15.2 KB、`CHANGELOG.md` 12.3 KB、`TESTS.md` 12.4 KB、`VERSION.md` 4.5 KB、`AGENTS.md` 4.4 KB、`status-now.md` 943 B（均为 19:19:51 或 12-17）。此目录是材料/存档，不被执行代码读取（代码引用 grep 未见指向此路径的现行入口）。

## 7. 本地模型与 OCR `C:\llm`

| 路径 | 大小 | 说明 |
|---|---:|---|
| `models\Qwen3-4B-Q4_K_M.gguf` | 2.33 GB | 文本模型（2026-12-18 12:01:30） |
| `models\qwen35-2b\Qwen3.5-2B-Q4_K_M.gguf` | 1.38 GB | 看图模型 |
| `models\qwen35-2b\mmproj-Qwen3.5-2B-Q8_0.gguf` | 347.8 MB | 看图投影 |
| `ocr-test\`（7683 文件/529.7 MB） | — | **生产 OCR 环境**：`ocr-test\venv\Scripts\python.exe` 是双台 bridge 的实际解释器；另含 `imgs\`、`prod-retest\` 测试材料 |
| `patrol-20261218-*\`、`patrol-20261219-*\` | 各 7–30 文件 | 历次巡逻材料包 |
| `digest10\`、`pdigest\` | 93.7 / 95.2 KB | 12-19 摘要材料（最新活动） |
| `code-sync-review-20261219\`、`daytime-review-20261218\`、`retest-20261219\` 等 | — | 审查/复测材料 |
| `usage-log.jsonl` | 8.5 KB | 本地模型使用记录，15:33:24 |
| 顶层大量 `*-prompt.txt`/`*-out.txt` | — | 一次性提问材料 |

无 git。llama 本体不在 `C:\llm`：`llama-cli`/`llama-server` 在 PATH 的 WinGet 包 `C:\Users\18501\AppData\Local\Microsoft\WinGet\Packages\ggml.llamacpp_Microsoft.Winget.Source_8wekyb3d8bbwe\`。OCR 模型文件未单独定位：bridge 经 `rapidocr` 包（`OCR_ENGINE=v6dml` 时 PP-OCRv6 small）从 `ocr-test\venv` 内加载，无独立模型目录路径写在代码里。系统 Python：`C:\Users\18501\AppData\Local\Programs\Python\Python312\python.exe`。adb 双份：server 进程为 `C:\platform-tools\adb.exe`（5037），但 PATH 中 `adb` 指向 WinGet 版 `...\Google.PlatformTools_...\platform-tools\adb.exe`，runner/bridge 代码里裸写 `adb` 走 PATH 版。

## 8. Git 仓库

| 仓库路径 | 分支 | 最新提交 | remote | 工作区 |
|---|---|---|---|---|
| `C:\fudai\runner` | main | `18467e0` 17:04:53 batch 2026-12-19… | `git@github.com:hanqiangqiang/muse-kaifade-v2.git` | dirty 1 文件 |
| `C:\fudai-xiaomi`（根） | master | `dd7a95e` 17:04:53（同批） | **无 remote** | dirty 1 文件 |
| `C:\fudai-board` | board | `28afe26` 16:29:24 | 同上 GitHub 仓库 | 干净 |
| `C:\fudai-iphone` | master | `2a668f9` 16:29:24 | **无 remote** | 干净 |
| `C:\fudai-review-push` | main | `b6d2235` 19:19:51 | 同上 GitHub 仓库 | 干净 |
| `C:\fudai\github-repo` | main | `6293a34` 17:10:21（落后 review-push，仍含 bridge 临时材料） | 同上 GitHub 仓库 | 干净 |
| `C:\iphone-wda` | — | 未查提交 | — | 有 `.git` |
| `C:\fudai-shared`、`C:\llm`、`C:\fudai-bridge`、`C:\fudai`（根） | — | — | — | **无 .git**（华为 git 在 `runner\` 子目录） |

## 9. 谁调用谁（据代码导入/计划任务/实查进程，19:34 快照）

```
计划任务(开机/登录)
├─ FudaiBridge        → powershell C:\fudai-bridge\start-bridge.ps1
│                        → C:\llm\ocr-test\venv\Scripts\python.exe C:\fudai-bridge\bridge.py (8765, 华为 DEVICE_ADDR:5555)
├─ FudaiXiaomiBridge  → powershell C:\fudai-xiaomi\bridge\start-bridge.ps1
│                        → 同一 venv python C:\fudai-xiaomi\bridge\bridge.py (8766, 小米 DEVICE_ADDR:5555)
├─ FudaiRunner        → C:\fudai\runner\launch_runner.py → 子进程 C:\fudai\runner\runner.py
├─ FudaiXiaomiRunner  → C:\fudai-xiaomi\runner\launch_runner.py C:\fudai-xiaomi\runner\runner.py（任务 Ready，runner 当时未跑）
├─ FudaiWatchdog      → C:\fudai\runner\watchdog.py
├─ FudaiXiaomiWatchdog→ C:\fudai-xiaomi\runner\watchdog.py
├─ FudaiBoard         → pythonw C:\fudai-board\board_server.py (0.0.0.0:8770)
├─ FudaiBoardPreprocess→ C:\fudai-board\board_preprocess.py（常驻，20 秒一轮）
├─ FudaiBoardQwenSuggest→ C:\fudai-board\qwen_suggest.py（每 6 小时，Ready）
├─ FudaiBootRecovery  → powershell C:\fudai\boot-recovery\boot_recovery.ps1（开机/登录）
├─ FudaiIphoneWatchdog→ pythonw C:\fudai-iphone\watchdog.py（Ready，当时无进程）
└─ FudaiMaintResume-* → 双台 runner\maint.py resume（一次性恢复任务，十余个残留 Ready）
   FudaiBrowse（browse.py）已 Disabled；FudaiNotifyHolder/FudaiStart0800 为旧一次性任务

runner.py（双台同一份代码，ROOT=runner 的父目录决定本台路径）
├─ import coord（同目录）→ 读写 C:\fudai-shared\state.json
├─ import device_lock（同目录）→ 本台 state\device_lock.json
├─ try-import display_profile（仅小米目录有）→ state\display_profile.json
├─ HTTP 调本台 bridge（config.bridge；token 从 config.bridge_token_script 指向的
│   start-bridge.ps1 里解析，不落日志）
└─ subprocess 调 adb（PATH 版）做 shell 操作

watchdog.py → 读本台 config/status-now/possibly_joined；schtasks 拉起 bridge/runner/browse 任务；
              写 channel/alerts 日志与 escalation.json
board_preprocess.py → 只读三台 status-now/actions/room_state/queue/shots + 小米 display_profile
                      + result_overrides/qwen_suggestions → 写 board-data.json/history-cache.json
board_server.py → 读 board-data.json + 直读三台 status-now/actions/room_state/queue/shots/
                  display_profile → 8770 网页（只读，不操作手机）
qwen_suggest.py → 读 board-data.json → llama-cli(PATH) + C:\llm\models\Qwen3-4B-Q4_K_M.gguf
                  → 写 qwen_suggestions.json
iphone watchdog.py → venv python -m tidevice 查 USB → 拉 WDA 代理 + runner\iphone_runner.py
maint.py → 读 status-now/queue/config，schtasks 建 FudaiMaintResume-* 并拉 runner/watchdog 任务
boot_recovery.ps1 → 查双台 runner.lock/device_lock.json、8765/8766、计划任务，清理过期锁
```

实查进程（19:34）：华为 runner 在跑（launch_runner PID 29912 → runner PID 20856，17:04:41 起）；双台 watchdog 在跑（华为 16:42:27、小米 16:36:01 起）；双台 bridge 在跑（12-18 起，venv python 外壳 + 系统 Python 子进程各一对）；board_server（15:10:04 起）与 board_preprocess（15:59:40 起）在跑；adb server `C:\platform-tools\adb.exe` 5037；监听端口 8765/8766/8770/5037。小米 runner、iPhone watchdog/runner、llama 均**无进程**。

## 10. 状态文件谁读写（据代码 grep）

| 文件 | 写 | 读 |
|---|---|---|
| `C:\fudai-shared\state.json`（+`state.lock`） | 双台 runner 经 `coord.publish/publish_claim/try_scan_claim/try_join_claim` | 双台 runner 经 `coord.read_state/peer_of` |
| `<台>\state\status-now.json` | 本台 runner（iphone 为 iphone_runner） | 本台 watchdog、maint、device_lock、board 双脚本 |
| `<台>\state\queue.json` | 本台 runner | 本台 runner（重启恢复）、maint、board 双脚本 |
| `<台>\state\user_queue.json` | **外部**（用户提醒入口，人工/云端写） | 本台 runner `import_user_queue` 导入合并 |
| `<台>\state\room_state.json` | 本台 runner | 本台 runner、board 双脚本（奖品情况/合并队列） |
| `<台>\state\possibly_joined.json` | 本台 runner（参加尝试即落盘，开奖后清除；当前三台均无文件） | 本台 runner（重启续守）、watchdog（守房判定） |
| `<台>\state\browse_state.json` / `gap_browse_state.json` | 本台 runner | 本台 runner |
| `<台>\state\qualification.json` | 本台 runner | 代码内生成表（外部读者未查到） |
| `<台>\state\escalation.json` | 本台 watchdog | 外部告警读取（代码内读者未查到） |
| `<台>\state\device_lock.json` | device_lock 持锁者（runner/browse/维护） | device_lock、boot_recovery |
| `<台>\state\runner.lock` | 本台 runner（华为现存；小米当前无） | boot_recovery |
| `<台>\state\stop` | 外部/维护写（iPhone 现存；双台当前无） | watchdog/runner 停抽判定 |
| `C:\fudai-xiaomi\state\display_profile.json` | display_profile（runner/watchdog 调用） | watchdog、board 双脚本 |
| `C:\fudai-iphone\state\operator-lock.json` | iphone_runner | iphone watchdog |
| `<台>\logs\actions-*.jsonl` | 本台 runner alog | board 双脚本、watchdog（存活判定）、runner（刷视频计时回溯） |
| `<台>\logs\channel-*.jsonl` / `alerts-*.jsonl` | watchdog clog / runner | 外部排查（代码内读者未查到） |
| `<台>\logs\ocr-raw-*.jsonl` / `env-*.jsonl` | 本台 runner | 外部排查 |
| `<台>\logs\runner-stdout-*.log` | launch_runner | 外部排查 |
| `<台>\shots\*.png` | 本台 runner 截图 | board 双脚本按房名+开奖时间匹配贴图 |
| `C:\fudai-bridge\bridge.jsonl` / `C:\fudai-xiaomi\bridge\bridge.jsonl` | 各自 bridge.py | 外部排查 |
| `C:\fudai-board\board-data.json` | board_preprocess（原子写） | board_server、qwen_suggest |
| `C:\fudai-board\result_overrides.json` | 外部查通知任务 | board_preprocess |
| `C:\fudai-board\qwen_suggestions.json` | qwen_suggest | board_preprocess（校验后采用） |
| `C:\fudai-board\history-cache.json` | board_preprocess | board_preprocess |
| `<台>\runner\config.json` | 外部部署/人工改 | runner（每轮重读）、watchdog、maint |

## 11. 缺失/无清单（实查确认）

- `possibly_joined.json`：三台 state 下当前均无文件（代码路径在，清除后不留空文件）。
- 小米 `state\device_lock.json`、`state\runner.lock`：无（runner 未跑）。
- 华为/小米 `state\stop`：无；iPhone `state\stop`：有。
- 华为 `runner\display_profile.py`：无（小米有）；小米 `runner\browse.py`：无（华为有）。
- `C:\fudai-shared`、`C:\llm`、`C:\fudai-bridge`、`C:\fudai` 根：无 git。
- 小米/iPhone 仓库：无 git remote。
- `C:\llm` 内无 llama 本体（在 WinGet 包）、无独立 OCR 模型目录（在 ocr-test venv 包内）。
- 看板目录无 `shots\`、无 config 文件（路径写死在代码 `DEVICES`）。
