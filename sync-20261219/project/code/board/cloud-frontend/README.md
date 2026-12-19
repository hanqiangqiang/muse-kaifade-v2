# 云端看板前端代码（iphone-fu-dai-kan-ban）

正式项目代码，与采集（board_poller.py）、探活（scripts/fudai-probe.py）同结构标注。
三处一致口径：云端在跑版本 = 本地 git = GitHub，整体与细节一致（2026-12-19 用户定）。

## 内容
- `client/src/`：看板前端（App.tsx、Widget.tsx、api.ts、boardRefresh.ts、freshness.ts、sharedRounds.ts 等）
- `client/index.html`、`client/build.mjs`、`client/tsconfig.json`
- `server/src/`：看板服务端 actions/schema
- `drizzle/`：数据库迁移 SQL
- `package.json`、`space.json`、`tsconfig.base.json`、`bunfig.toml`

## 排除（不入库）
数据快照 board-snapshot.json、app.db、截图 board-shots、node_modules、dist 构建产物、密钥。

## 同步规矩
看板每次改动（前端/服务端/采集/探活）同一次完成：部署云端 + 本地 git 存档 + 推 GitHub + 读回验证一致。
黄金时段后优化思考版本记录时核对本目录与云端在跑代码哈希一致，不一致当场同步。
