# 福袋项目同步 2026-12-17

用户要求：项目全部运转逻辑+代码+台账更新至 GitHub；今日全部讨论分 session 同步；后续 Codex 访问本仓库重走今天所有 session。

## 目录
- `project/` 项目总览、运转逻辑、规则、看板、定时任务、台账说明、ledger.md 全台账（脱敏）
- `project/code/huawei/` 华为当前 runner/coord/watchdog/config/测试
- `project/code/xiaomi/` 小米当前 runner/coord/watchdog/config/测试
- `sessions/2026-12-17/` 今日每 session 一文件：主聊、提速、没遵守规则、提前干等、重复巡房、Claude、看板美感

## Codex 阅读顺序
1. project/README.md → 运转逻辑.md → 规则.md
2. sessions/2026-12-17/main-chat.md
3. 其余 session 按提速→规则→干等→重复巡房→Claude→看板美感
4. code 双台对照，ledger 查轮次

材料完整度降权在各 session 文件内明说，未读完不凑结论。

## 正式项目与讨论材料（分清，勿混）

- **正式项目**：`project/`（正式代码/规则，当前 V7，华为 git `88a2d81`/code `5cccda43`，小米 git `9ea9d12`/code `35acdb47`）+ `VERSIONS-20261217.md`（正式版本记录）。以 Windows 双台运行版为准。
- **讨论材料包**（给 GPT/Codex/四家审查用，不是正式项目、不能直接部署）：`codex-round2/`~`codex-round5/`、`codex-final/`、`cooldown-restart/`、`sessions/`、`transcripts/`。材料里的代码是审查时快照，与正式项目不一致时以正式项目为准。
