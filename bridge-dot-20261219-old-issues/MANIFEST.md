# MANIFEST — bridge-dot-20261219-old-issues 临时审查材料（非正式项目，审查完删除）
文件总数含本清单: 67（不含清单 66）
日志时区: Asia/Shanghai (UTC+8)，原时间戳保留；删节: 日志按事件窗口截取、重叠合并，未删行重排（样本文件注明）；脱敏: 设备地址/WiFi/凭据替换，账号代号，无token值/密码/手机号。
来源版本: 代码快照2026-12-19 17:04-17:06双台合并+合批版；版本读回见07_diffs_versions/versions.md（事发时/当前/离线补丁/GitHub最新/正在跑分别标，历史无写无）。
本地路径清单: 09_local-paths-windows.md（Windows实查，dot可直接读本地文件）。

| 相对路径 | 字节 | 用途/来源 |
|---|---|---|
| 01_code/C01_runner.py | 212097 | 代码/config全文 |
| 01_code/C02_coord.py | 26954 | 代码/config全文 |
| 01_code/C03_watchdog.py | 35316 | 代码/config全文 |
| 01_code/C04_config-huawei.json | 1606 | 代码/config全文 |
| 01_code/C05_config-xiaomi.json | 1621 | 代码/config全文 |
| 01_code/C06_C07_C08_notes.txt | 1076 | 代码/config全文 |
| 01_code/C06_browse.py | 6388 | 代码/config全文 |
| 01_code/C06_device_lock.py | 8866 | 代码/config全文 |
| 01_code/C06_display_profile.py | 11951 | 代码/config全文 |
| 01_code/C06_maint.py | 7295 | 代码/config全文 |
| 01_code/C06_ocrpage.py | 370 | 代码/config全文 |
| 01_code/C06_stats_coverage.py | 43403 | 代码/config全文 |
| 01_code/C07_launch_runner.py | 1533 | 代码/config全文 |
| 02_logs/L01_1217-2209-xuxu-claim-release.jsonl | 109177 | 原始日志窗口 |
| 02_logs/L02_1218-claim-release-investigation.md | 841 | 原始日志窗口 |
| 02_logs/L02b_1218-0000-0200-actions.jsonl | 177450 | 原始日志窗口 |
| 02_logs/L03_1219-1029-shenye-claim-release.jsonl | 81344 | 原始日志窗口 |
| 02_logs/L04_1219-1227-claim-release.jsonl | 131981 | 原始日志窗口 |
| 02_logs/L05_1219-morning-patrol-missed-returns.jsonl | 468347 | 原始日志窗口 |
| 02_logs/L06_1219-1317-wangyinan-verify-reopen.jsonl | 246683 | 原始日志窗口 |
| 02_logs/L07_1219-morning-14-joins-verify.jsonl | 382864 | 原始日志窗口 |
| 02_logs/L08_1219-0806-qier-long-countdown.jsonl | 134844 | 原始日志窗口 |
| 02_logs/L09_findcd-3600-offline-test.md | 423 | 原始日志窗口 |
| 03_rules/R01_R05_R06_R07_unified-rules-20261218.md | 22516 | 现行规则 |
| 03_rules/R02_R03_R04_prize-priority.md | 675 | 现行规则 |
| 03_rules/R08_changes-1217-1219.md | 733 | 现行规则 |
| 03_rules/R09_config-rules-boundaries.md | 1343 | 现行规则 |
| 04_tests/T01_test_codex_final.py | 7046 | 测试源码/说明 |
| 04_tests/T01_test_codex_round2.py | 8614 | 测试源码/说明 |
| 04_tests/T01_test_codex_round3.py | 4882 | 测试源码/说明 |
| 04_tests/T01_test_codex_round4.py | 9404 | 测试源码/说明 |
| 04_tests/T01_test_codex_round5.py | 6935 | 测试源码/说明 |
| 04_tests/T01_test_codex_v7.py | 2867 | 测试源码/说明 |
| 04_tests/T01_test_coord.py | 4793 | 测试源码/说明 |
| 04_tests/T01_test_coord_patrol.py | 2109 | 测试源码/说明 |
| 04_tests/T01_test_deploy20261218.py | 6491 | 测试源码/说明 |
| 04_tests/T01_test_display_profile.py | 6942 | 测试源码/说明 |
| 04_tests/T01_test_join_decision.py | 764 | 测试源码/说明 |
| 04_tests/T01_test_organize_window.py | 6664 | 测试源码/说明 |
| 04_tests/T01_test_rules.py | 36811 | 测试源码/说明 |
| 04_tests/T01_test_screen_wake.py | 5692 | 测试源码/说明 |
| 04_tests/T02_T07_notes.txt | 592 | 测试源码/说明 |
| 04_tests/T08_test-outputs-note.md | 732 | 测试源码/说明 |
| 05_runtime/V01_V06_runtime-snapshot.txt | 937 | 运行快照 |
| 06_evidence/E01_E05_notes.txt | 263 | 截图证据说明 |
| 07_diffs_versions/batchAE-20261218-commits-diffstat.txt | 7687 | diff/版本读回 |
| 07_diffs_versions/claim-release-search-evidence.md | 2243 | diff/版本读回 |
| 07_diffs_versions/current-state-20261219-1938.txt | 2645 | diff/版本读回 |
| 07_diffs_versions/diff-huawei-18467e0-batch20261219.patch | 24262 | diff/版本读回 |
| 07_diffs_versions/diff-huawei-3611a8a-claim-release-repair-undeployed.patch | 64823 | diff/版本读回 |
| 07_diffs_versions/diff-huawei-b13ee9d-shared-merge.patch | 82592 | diff/版本读回 |
| 07_diffs_versions/diff-huawei-dfe9b6c-repair-followup-undeployed.patch | 6390 | diff/版本读回 |
| 07_diffs_versions/diff-xiaomi-ad91857-low-value-gate.patch | 6442 | diff/版本读回 |
| 07_diffs_versions/diff-xiaomi-dd7a95e-batch20261219.patch | 20709 | diff/版本读回 |
| 07_diffs_versions/diff-xiaomi-ea07e28-shared-merge.patch | 56995 | diff/版本读回 |
| 07_diffs_versions/env-code-ver-transitions.txt | 3898 | diff/版本读回 |
| 07_diffs_versions/find-cd-3600-diff.patch | 4618 | diff/版本读回 |
| 07_diffs_versions/git-log-20261217-19-both.txt | 21392 | diff/版本读回 |
| 07_diffs_versions/git-log-huawei-20.txt | 2285 | diff/版本读回 |
| 07_diffs_versions/git-log-xiaomi-20.txt | 2289 | diff/版本读回 |
| 07_diffs_versions/versions.md | 10093 | diff/版本读回 |
| 08_samples/00_INDEX.md | 1982 | 对照与决策样本 |
| 08_samples/S01_verify-success-control_deviceA-1219-1114.md | 16518 | 对照与决策样本 |
| 08_samples/S02_redmi-three-decisions_deviceA-1219-morning.md | 37250 | 对照与决策样本 |
| 08_samples/S03_claim-shared-state-snapshot_check.md | 4571 | 对照与决策样本 |
| 09_local-paths-windows.md | 23194 | 本地路径清单 |
| MANIFEST.md | (本文件) | 清单 |
