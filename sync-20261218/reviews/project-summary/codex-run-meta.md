# Codex 运行元信息（项目运行方式总结与效率优化，2026-12-18）

## 路径与落点
- 发送路径：后台 `codex exec` 新开保存 session（非 `--ephemeral`），不是固定对话 01a287bd-b401-75f0-8976-114d17439ba9，也没有 queue 进用户 14:12 在项目「Muse与GPT沟通」新建的对话——同一总结已先经 exec 发出，为避免重复烧额度未再 queue。用户 14:16–14:18 定：Win Codex 后台运行即可、看不到没关系，后面统一把对话拿到前面；本 session id 与主题已记在此，供后续搬运。
- session id：01a287c3-6692-7fd0-9bd5-7c8c9add935c（source=exec，桌面端列表不显示，用户在桌面端看不到这个对话，属预期）
- cwd：C:\fudai（发送时按原任务选能读代码库的位置；后续「cwd 改项目根目录」的更正到达时已发出，未重发）
- 主题：抖音福袋项目运行方式完整总结 + 各环节效率 + 优化思考

## 运行记录（以 codex exec 输出头与日志为准，非模型自述）
- codex.exe：C:\Program Files\WindowsApps\OpenAI.Codex_26.1215.2850.0_x64__2p2nqsd0c76g0\app\resources\codex.exe（OpenAI Codex v0.179.0-alpha.5.1；桌面端运行进程当时是旧版 26.1212.5555.0，本次调用的是新版目录，交互 SSH 会话 glob 定位最新版）
- model：gpt-6.3-astra
- reasoning effort：high
- sandbox：read-only；approval：on-request（非交互自动拒绝审批请求）
- 命令：codex exec --skip-git-repo-check --sandbox read-only --color never -m gpt-6.3-astra -c model_reasoning_effort="high" -o <TEMP>\codex-projsum-20261218-last.txt -C C:\fudai -（prompt 经 stdin UTF-8 字节直传）
- prompt：summary-and-codex-brief.md 原文，17,528 字节 / 7,946 字符，远端 MD5 与本地一致（2602a41a8fc1d191ce24bb7fc2585f8b），runner assert 校验词「抖音福袋项目运行方式完整总结」通过
- 环境：Windows 计划任务 CodexProjSum20261218 后台运行（python 与 codex.exe 完整路径，代理 HTTP/HTTPS/ALL_PROXY=http://127.0.0.1:7897），跑完已删计划任务并验证不存在
- 起止：2026-12-18 14:07:39–14:20:44（约 13 分 05 秒，Windows 本地时间）
- exit code：0
- tokens used：118,094（日志尾行）
- 回复：44,536 字节 / 1,274 行，stdout 与 -o 文件一致（仅末尾换行差），原文存同目录 codex-reply.md

## 它实际读了什么
- PowerShell 只读沙箱启动失败 3 次（orchestrator_helper_exit_nonzero / approval request failed），改用 node_repl/js 只读文件接口（日志中 28 次调用）读文件。
- 据其报告与日志中间消息：读了 C:\fudai\runner 与 C:\fudai-xiaomi\runner 正式代码/配置/Git 记录、双仓 coord.py、小米 bridge.py、12-17/18 双台 actions 与 OCR 原始文字日志、小米显示配置恢复记录。即兄弟目录 C:\fudai-xiaomi 实际读到了（经 node_repl，不受 cwd 限制）。
- 它声明未改任何文件、未部署、未调 ADB、未操作手机、未运行项目程序；未独立验证 GitHub 远端同步、云端 Muse 状态、Windows 计划任务全部外部配置。
- 正式 runner SHA256 前八位：华为 f838d264（最近提交 01111d55b4）、小米 de0422a9（最近提交 8efff00987），双仓 coord.py 内容相同——均为它报告的数值，未经 Muse 独立复核。

## 过程备注
- 第一次计划任务启动 14:06:54 失败：计划任务环境枚举不到 WindowsApps，glob 找不到 codex.exe，runner 断言退出，Codex 未被调用、未烧 tokens。改显式最新版路径优先、glob 兜底后 14:07:39 成功启动。共尝试 2 次，未换模型、未降思考档。
- 冻结期（至 18:08）内完成，只读，未改代码/配置，未碰正在跑的抽奖。
