# 部署记录与回滚规范

## 规范（2026-12-15 起）
1. 代码与配置只用 git 版本管理，不再自造备份命名；.bak 只作部署前即时保险，事后必须补提交。
2. 每次修改：先提交改动（说明写清原因）→ 非守房空档部署到 Windows `C:\fudai\runner\` → 核对 MD5 与仓库一致 → 打标记 `deployed-YYYYMMDD-HHMM` → 本表补一行。
3. 配置改动同样提交；部署后读回 config.json 核对全文（防编码写空），确认 all_prizes=false、run_minutes=10080、max_joins=9999。
4. 回滚：`git checkout <标记或提交> -- runner.py watchdog.py browse.py config.json`，拷到 Windows 对应目录，核对 MD5，非守房时重启 FudaiRunner/FudaiWatchdog。或 `git show <提交>:runner.py > runner.py` 取单文件任意版本。
5. 查看历史：`git log --oneline`；看某次改动：`git show <提交>`；看标记：`git tag`。
6. Windows 本地仓库待装 git 后在 `C:\fudai` 初始化并与本仓库同步（安装需用户批准，未装）。

## 部署记录
| 时间 | 文件 | 旧版备份 | 新版校验(MD5) | 原因 | 回滚 |
|---|---|---|---|---|---|
| 2026-12-15 09:15 | watchdog.py | Windows `watchdog.py.bak-20261215-0859` | 362c56703395954bbba04523272648e5 | 08:59 程序硬死后旧“守房”状态挡自动拉起约9分钟错过3轮；改旧状态不挡、停更120秒拉起，09:15:50实测自动拉起 | checkout 上一提交 watchdog.py 拷回重启看门狗 |
| 2026-12-15 09:33 | runner/watchdog/browse/config | — | runner b9f7307821487d713f70b6c1950865c7 / watchdog 362c5670… / browse 805eccba6efedbd3e4e3baff3af17dbc / config b042f31088a7ccec8dd45ee79cde8fdd | 从 Windows 拉取实际运行版建 git 基线，标记 deployed-20261215-0933 | checkout 该标记 |
| 待部署 2026-12-15 16:30 | runner.py 等（本地新版，分支 pending-20261215-1630） | 部署前先在 Windows 备份现行版并提交 | 本地 runner c2132d7fbfab651c24397d557e74db54 | 翻屏找陈泽/陈伯/旭旭宝宝修复等，16:30 非守房空档部署、22:00 前完成，部署前重跑模拟、核对 config 全文 | checkout deployed-20261215-0933 拷回 |

## 历史备份盘点（2026-12-15）
- 本地 `~/workspace/douyin-fudai/win-runner/`：27 个 .bak（12-13~12-15），已按文件时间补提交进本仓库。
- Windows `C:\fudai\runner\`：17 个 .bak（12-13~12-15，含 watchdog.py.bak-20261215-0859）。
- GitHub hanqiangqiang/muse-kaifade-v2：已有审查材料提交（如 34f9929 规则与源代码、9061989 复盘），但此前不是代码版本仓库；本仓库快照同步到该仓库 `runner-git/` 目录。
