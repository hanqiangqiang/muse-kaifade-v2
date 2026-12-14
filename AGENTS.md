# AGENTS.md — AI 接手入口（先读这一份）

抖音福袋自动化项目同步仓库。目标：提高符合条件福袋的参与成功率、缩短发现到参与成功的时间、持续高效巡房。正确率是底线。

## 阅读顺序（最小集合，不要通读仓库）

1. 本文件（AGENTS.md）
2. `status-now.md` — 现在在干什么、下一步、已知问题（易变，以时间戳为准）
3. `STRATEGY.md` 顶部「大前提」与「整体框架」— 现行规则及为什么
4. 按任务再读：`VERSION.md` 版本差异、`TESTS.md` 测试总账、`CHANGELOG.md` 调整时间线、`docs/` 现行说明

不要读（除非任务明确需要追溯）：`archive/` 全部、`reviews/` 旧审查、原始日志、`scripts/draw-oneoff/`（按时段一次性脚本，多数已过期）。
`ledger.md` 是 1.6MB+ 只追加台账、唯一数据真相源：禁止通读全文。用搜索按日期/房间/轮次定位，或只读尾部最近记录；统计口径看 `status-now.md` 与 `TESTS.md`。

## 冲突时以谁为准

`status-now.md`（最新时间戳）> 本文件 > `STRATEGY.md` > 最新 `CHANGELOG.md` > `TESTS.md` > `docs/` > `reviews/` > `archive/`（历史，勿照做）。
已知一处冲突：STRATEGY/README 大前提里「只抽 iPhone/MacBook」已被 2026-12-13 下午 Windows 持续抽配置取代——所有福袋都参加（观看时长来不及的跳过、森觅美学不监测），参加后守房到开奖，付费 1 钻石内直接付。以本条为准。

## 硬规则（Never）

- 参加福袋后绝不退出直播间，退出资格失效，必须守房到开奖；可能已参加也按已参加处理。
- 开奖时间只认福袋页面真实倒计时换算，绝不推算下一轮时间。
- 数据只记手机实测、二次核实过的，绝不编数字、不沿用旧数；每动作一行记录、立刻写台账，不攒批。
- 优惠券/转盘只点 X，绝不点领取或支付；付费超过 1 钻石停下汇报。
- 执行设备只有华为 Mate 20 Pro（红米已淘汰，archive 里红米资料是历史）。
- 秘密/口令/令牌绝不入库；截图、Excel 不入库（本地路径见 README）。
- 禁止往根目录丢新文件；台账只追加 `ledger.md`。例外（用户 2026-12-14 09:13 定）：`ledger/` 文件夹放按日期拆分的台账段（`ledger/YYYY-MM-DD.md`），供 GPT 等上传受限的 AI 通过链接读当天段；它是从 `ledger.md` 切出的副本，不是新台账，真相源仍是 `ledger.md`。

## 目录地图

- 根目录：入口与主台账（AGENTS/README/VERSION/STRATEGY/TESTS/CHANGELOG/status-now/ledger/MIGRATION-MAP）
- `docs/` 现行架构、规则、运维、排障说明
- `tests/` 实测、巡房、对照测试记录
- `reviews/YYYY-MM-DD-<主题>/` 多 AI 审查与复盘（简报/回答/互评/汇总同一文件夹；索引见 `reviews/INDEX.md`）
- `scripts/core/` 现行脚本；`scripts/stats/` 统计与 Excel；`scripts/tests/` 脚本测试；`scripts/draw-oneoff/` 过期一次性脚本
- `windows-bridge/` Windows 端运行代码的同步快照（真代码在 Windows 本地跑，不在仓库内直接执行）
- `ledger/` 按日期拆分的台账段，给 GPT 等上传受限的 AI 链接读取（只给当天/指定段，仍禁止通读整本）
- `archive/` 历史台账、聊天导出、历史审计、淘汰设备、原始日志——保留原始事实，非现行口径

## 架构一句话

Windows 当服务器本地执行（连手机、识图、点按、守房循环），Muse 做大脑（策略、调度、复盘、汇报）。Muse 断线不影响 Windows 继续抽。细节见 `docs/ARCHITECTURE.md` 与 STRATEGY 整体框架。

## 日常追加规则

- 台账：只追加 `ledger.md`，同步更新 `status-now.md` 摘要。
- 复盘/审查：新建 `reviews/YYYY-MM-DD-<主题>/`，更新 `reviews/INDEX.md` 一行。
- 新测试/新策略：同步改 STRATEGY + CHANGELOG + TESTS 三处，写清日期/目的/方法/实测数据/结论/状态/与旧策略对比；旧策略只改状态不删依据。
- 脚本：按 scripts 子目录落位；新增文件名统一 `YYYY-MM-DD-<主题>`，存量文件名不改名。
- 同步前：核对本地与远程差异清单，逐份确认再推；只推清单里明确要同步的文件。

## 常用核对

- 查某轮记录：在 `ledger.md` 里搜日期或直播间名，不要通读。
- 查某规则为什么定：STRATEGY 对应条目（带定版时间）→ CHANGELOG 时间线 → TESTS 对应测试。
- 查旧路径文件搬哪了：`MIGRATION-MAP.md`（旧→新对照带哈希）。
- 下一步做什么：看 `status-now.md`。
