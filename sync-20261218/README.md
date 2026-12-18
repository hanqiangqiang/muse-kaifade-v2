# 2026-12-18 当日同步（讨论材料，非正式部署代码）

正式代码不在本目录：抽奖正式版见 `sync-20261217/project/code/` 与 VERSIONS；看板代码在 `board` 分支（C:\fudai-board）；华为/小米 runner 各自本地 git 存档（华为 01111d5 贾乃亮 focus、ede458f 陈伯别名；小米 8efff00 关注贾乃亮、15f938b 120/120 试测、fe28ae7 陈伯别名）。冻结至 2026-12-18 18:08:18，本目录只存档不部署。

## 内容
- `unified-rules-20261218.md` 今日统一口径清单（主聊+38 旁聊，冲突裁决）
- `post-freeze-fix-package-20261218.md` 解冻后修复包 A–F（待拍板，勿直接部署）
- `xiaomi120-pending-20261218.md` 小米 120/120 试测进度（累计 78 分 19 秒，未满 2h）
- `iphone-wda-user-checklist.md` iPhone WDA 待插线清单
- `local-model-test/` 本地新模型离线实测：PP-OCRv6（small+DirectML P50 0.40s，约现行 1/5）、Qwen3.5-2B 看图（8/8 对、15–57s/张、显存约 3.7GB，只事后核对）、现行基线更正、基准脚本与结果 JSON。Qwen3.5-4B 文字版对比收尾后另补。
- `reviews/` 审查材料：project-summary（项目运行总结+Gemini/Codex 回复）、jianailiang-xiaomi-miss（贾乃亮漏轮根因与最小修复）、failure-review（失败审查终版）、follow-speed（关注速度四家终版）、local-model-review（本地模型讨论）

## 未入库
模型文件（gguf 数 GB，C:\llm\models）、参加截图、原始日志/actions、windows-performance-review 私有 zip（63MB 含日志）、runner 未跟踪的 stage-*/deploy_* 暂存脚本（讨论残留，非正式版）、凭据/账号信息。
- `deployment-20261218-afternoon.md` 15:33停抽合批A-E部署及下午追加记录（本地git提交号/验证/未完）
