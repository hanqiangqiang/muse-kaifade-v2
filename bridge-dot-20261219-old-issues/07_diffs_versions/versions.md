# 版本读回与事发时版本（dot 审查材料补充）

读取时间：2026-12-19 19:37–19:40 +08:00，Windows 只读（SSH `git log/show/grep`、进程列表、`certutil -hashfile`、`type` status/env 日志），未改任何进程/配置/代码。
仓库：华为 `C:\fudai\runner`（branch main），小米 `C:\fudai-xiaomi`（branch master，代码在 `runner\` 子目录）。
脱敏：局域网 IP 已替换为 `<huawei-lan-ip>` / `<xiaomi-lan-ip>`；diff 中只有读取 bridge token 的代码行与脚本路径，无凭据值；config 只记哈希/大小/时间，内容变化见 commit diff（已脱敏）。

`code_ver` 定义（runner.py `code_ver()`）：`sha256(runner.py 文件字节)[:8]`。下表映射已逐个验证：对所列 commit 执行 `git show <commit>:runner.py`（小米为 `runner/runner.py`）后算 sha256[:8]，与 env 日志 `code_ver` 一致（个别版本落盘为 CRLF、git blob 为 LF 或反之，按落盘字节计一致）。env 日志为 runner 启动记录（`logs\env-YYYYMMDD.jsonl`），只证明该时刻启动加载的 runner.py，不覆盖 coord.py/watchdog.py/config 的版本。

## 当前状态（2026-12-19 19:38 读回）

| 项 | 华为 | 小米 |
|---|---|---|
| git HEAD | `18467e0b81ff1ad4b71b8c57f76e399d74d09ea2` 2026-12-19 17:04:53 | `dd7a95e27944733e87183e9a86684ed02648ae1d` 2026-12-19 17:04:53 |
| 工作区（已跟踪文件） | 干净 | 干净 |
| runner 进程 | pid 20856，启动 2026-12-19 17:04:41，`C:/fudai\runner\runner.py`；launcher pid 29912 同刻启动 | 无 runner 进程 |
| watchdog 进程 | pid 9776，启动 2026-12-19 16:42:27 | pid 19596，启动 2026-12-19 16:36:01 |
| runner.py | 212105 B，mtime 17:02，sha256 `a8a9f84522576554…b69b9d4`，code_ver=`a8a9f845` | 同左（文件一致），code_ver=`a8a9f845`，但未加载（见下） |
| coord.py | 26954 B，mtime 17:02，sha256 `438ee3e2d2b0662e…dda720e` | 同左 |
| watchdog.py | 35316 B，mtime 16:41，sha256 `eabc35bafb64a5cf…157a9c9` | 同左 |
| config.json | 1715 B，mtime 17:02，sha256 `cfc37ae5c312946a…3b7c016f` | 1650 B，mtime 16:32，sha256 `e70857d2fc8e52a1…4f5b6` |
| status-now.json | ts 19:38:41，code_ver=`a8a9f845`，mode=live，guard=null | ts 14:34:22（停更），code_ver=`12df712c`，doing=runner结束 |

完整哈希与进程行见 `diffs/current-state-20261219-1938.txt`。

## 事发时版本（仅日志/git 能证实者；无证据写无）

### 2026-12-17 晚
- 华为：env 18:54:47 启动 code_ver=`5cccda43` = commit `88a2d81`（18:54:30，V7 cooldown restart loss fix）；env 当日最后记录 21:39:14 仍为 `5cccda43`。此前 18:08:18 为 `2b40d26d`=`a2e6b56`（codex final），17:51:31 为 `82f1d2ad`=`fa7a84c`（codex round5）。
- 小米：env 最后记录 17:42:00，code_ver=`93286004` = commit `1dd9b67`（17:39:28，codex round5），17:39:30 启动。此后当晚无 env 记录；小米当晚提交 `2d334ba`（18:08:17，runner 哈希 `8e1199dc`）与 `9ea9d12`（18:54:31，V7，runner 哈希 `35acdb47`）在 env 中无加载记录。17:42 之后小米实际运行版本：无（日志无记录，不推断）。
- 双台当晚 code_ver 不同（华为 `5cccda43` / 小米 `93286004`），为两份分别演进的代码。

### 2026-12-19 上午
- 华为：env 07:35:25 code_ver=`6b1f291c` = `540f8ce`（07:15:30，organize window 03:00-08:00）；env 09:55:07 code_ver=`0dc62509` = `5992372`（10:04:13 提交，user reminder queue import；加载时刻早于提交时刻约 9 分钟）/`653396b`（10:29:00，config 改动，runner.py 与 `5992372` 相同）。上午其余时段无新 env，即上午运行版本为上述两版。
- 小米：上午无 env 记录（当日首条 env 12:13:02，code_ver=`52e41599`，对应 commit 未核对）。小米上午运行版本：无。

### 2026-12-19 13:17
- 小米：env 13:17:06 启动 code_ver=`272d6fd4` = `165ace2`（13:17:48 提交，xiaomi user_queue import + patrol urgent interrupt + user round double；加载早于提交约 42 秒）/`10bb693`（13:26:32，config followed/focus，runner.py 相同）。
- 华为：13:17 时运行版为 env 12:47:17 的 code_ver=`fe994582` = `7b896de`（12:47:17，dual-info-sharing）；下一版 env 13:34:59 `a8dd0e43`=`aa79750`。

### 2026-12-19 13:49 小米
- 小米：env 13:49:35 启动 code_ver=`5bd5100a` = `ad91857`（13:42:49，xiaomi low-value gate 红米门禁，diff 见 `diffs/diff-xiaomi-ad91857-low-value-gate.patch`）。此前 13:35:48 为 `597ef149`=`7b05220`（patrol-stop-swipe）。
- 华为同刻（供对照）：env 13:34:59 code_ver=`a8dd0e43`=`aa79750`（13:32:19，patrol-stop-swipe），无红米门禁（华为门禁 17:04 合批才加）。

### 2026-12-19 17:04 华为
- 华为：env 17:04:41 启动 code_ver=`a8a9f845` = `18467e0`（17:04:53 提交，合批：双台低价值门禁、find_cd 上限 3600、claim-release 误报修正、巡房返房截止、核验重开）；runner 进程 pid 20856 启动时刻同为 17:04:41，status-now 19:38 仍 `a8a9f845`。加载早于提交时刻约 12 秒。
- 小米同刻：文件已落盘为 `dd7a95e` 版（runner.py 哈希与华为一致 `a8a9f845`），但无 runner 进程、env 最后记录 14:34:22 code_ver=`12df712c`=`2994f10`（14:08:38，prize-classify-audit），即合批版与合并版均未在小米加载。小米下次启动加载版本：无（未发生，不推断）。

### 合并版与合批 A–E 的加载证据
- 合并版 `b13ee9d`（华为 16:33:22）/`ea07e28`（小米 16:33:48）runner.py 哈希同为 `e5b51d90`；华为 env 16:34:56 启动 `e5b51d90`（已加载），17:04:41 被合批版取代；小米无 `e5b51d90` env 记录（未加载）。
- 12-18 合批 A–E：华为 env 2026-12-18 15:43:27 code_ver=`56059794`=`09685a6`（batchE 的 runner.py）；小米 env 15:45:45 code_ver=`4dae3d57`=`4205745`（batchE）。A–D 各提交（15:39–15:41）无单独 env 加载记录，只有 E 版加载证据；同日后续 maint/test/ocrv6-findcd 提交后，华为 env 16:08:59 `2cb54cdb`、17:59:37 `3980917a`=`6dfeedc`、22:41:35 `449b4299`=`d2a5047`；小米 env 15:50:43 `ce562576`、16:50:53 `ed929d4a`、16:53:55 `936bccae`、17:56:35 `a60a374d`（后三者对应 commit 未逐一核对）。
- 事发时 config/coord/watchdog 哈希：无（env 与 status 只记 runner code_ver；当前哈希见上表，config 变更见各 commit diff）。

## 提交与 diff 清单（diffs/）

| 文件 | 内容 |
|---|---|
| `git-log-huawei-20.txt` / `git-log-xiaomi-20.txt` | 双台 git log 近 20（19:37 读回，HEAD 分别 18467e0/dd7a95e） |
| `git-log-20261217-19-both.txt` | 双台 12-17 至 12-19 全部提交（--all，含侧分支）+ 分支列表 + claim/release grep |
| `diff-huawei-18467e0-batch20261219.patch` | 合批华为：config.json 176 行、coord.py 19、runner.py 131（218+/108-） |
| `diff-xiaomi-dd7a95e-batch20261219.patch` | 合批小米：runner/coord.py 19、runner/runner.py 131（130+/20-，无 config） |
| `diff-huawei-b13ee9d-shared-merge.patch` | 合并版华为：config 13、coord 6、device_lock 49、runner 531、watchdog 172（594+/177-） |
| `diff-xiaomi-ea07e28-shared-merge.patch` | 合并版小米：config 45、device_lock 2、runner 278、watchdog 61（291+/95-） |
| `batchAE-20261218-commits-diffstat.txt` | 12-18 合批 A–E 双台提交与 diffstat + 同日后续提交 + 区间 diffstat（见下） |
| `diff-huawei-3611a8a-claim-release-repair-undeployed.patch` | 12-18 未部署侧分支修正版全 diff（见 claim 节） |
| `diff-huawei-dfe9b6c-repair-followup-undeployed.patch` | 同侧分支后续提交全 diff（无 claim 行） |
| `claim-release-search-evidence.md` | claim-release 搜索方法与证据 |
| `diff-xiaomi-ad91857-low-value-gate.patch` | 小米红米门禁：runner/runner.py +59 行 |
| `find-cd-3600-diff.patch` | find_cd 上限 1200→3600 双台 hunk（从合批 diff 提取） |
| `env-code-ver-transitions.txt` | 双台 env code_ver 变更点（12-17/18/19，设备 IP 省略） |
| `current-state-20261219-1938.txt` | 当前进程启动时间/code_ver/文件哈希/status 摘要 |

合批 A–E 提交对照（华为/小米，2026-12-18 15:39–15:41）：
A `1c07de1`/`f7545c1`、B `610db3e`/`ba592ed`、C `40e1dba`/`a7c268f`、D `78f0530`/`2021796`、E `09685a6`/`4205745`。
区间 diffstat：华为 `01111d5..09685a6` 5 文件 880+/464-（其中 watchdog.py 866 行变更）；小米 `8efff00..4205745` 5 文件 462+/50-（watchdog.py 36 行）。同日后续：test `2987f5d`（仅华为）、maint 三连 `5c452e1`/`52929ec`/`ddd4230`（小米 `1c202e3`/`79cc36a`/`4e17a61`）、ocrv6-findcd `932da19`/`ae1291a`。

find_cd 3600：合批双台同一 runner.py hunk，find_cd 三处返回上限 1200→3600，无冒号形态分上限 20→60 且总秒数 ≤3600（注释：琦儿长倒计时 24–27 分钟）。

## 12-18 claim-release 修正版（未部署）结论

- 双台主线 12-18 无 claim/release 提交；claim 提交只有 12-17 系列与 12-19 17:04 合批。
- 12-18 唯一改 `_release_claim` 的提交是侧分支 `repair/huawei-incident-1218` 的 `3611a8a`（22:17:01，父 `6dfeedc`，4 文件 480+/238-）：handle_panel 在参加前捕获 `_draw` 与 `before_rounds`，失败时仅当未记轮次才 `_release_claim(room, _draw)`，替代原 `_release_claim(room, time.time() + secs)`。后续 `dfe9b6c`（22:19:25）无 claim 行；`5f11877`（12-19 07:13:22，另一侧分支）重复同一 hunk。
- 三者均非 main 祖先（merge-base --is-ancestor 均为否），stash 双台为空。
- 该 hunk 至今未进主线：HEAD `18467e0` runner.py L2514 仍为 `_release_claim(room, time.time() + secs)`（`6dfeedc` L1919、`d2a5047` L1955 同形）。12-19 合批修的是 coord.py release_join_claim（旧批次不释放、只删本机同房 ±45 秒、没删到返回 False）与 _release_claim 守卫（已过开奖/守房批次不释放不记日志），未包含 3611a8a 的参加前 draw/before_rounds 改法。
- 从未加载：`3611a8a` runner.py 哈希 `e69e1715` 不在华为 12-18 env 变更点中。小米无对应侧分支/提交。
