# PP-OCRv6 离线实测（家里 Windows，2026-12-18）

结论先行：**PP-OCRv6 small + DirectML（GTX 1650）最值得换**——同批图 P50 0.40s，约为现行 v4 CPU（2.03s）的 1/5；奖品名、参加状态 10/10 全对，倒计时精确读出 8/10（与 v4 相同，失败形态更软）。只用 CPU 也有收益：v6 small CPU P50 1.10s，约为 v4 的 1/1.8。**medium CPU 绝对不能用（P50 12.48s）**；medium + DirectML P50 0.72s、倒计时 9/10，精度略好但比 small+DML 慢 1.8 倍，性价比不如 small。本次只离线实测，未部署、未替换现行识图、未碰抽奖程序/bridge（8765/8766）。

## 环境与装包

- 机器：家里 Windows（i5-11400F + GTX 1650 4GB，驱动 617.42），Python 3.12.10。抽奖程序当时照常运行，本测试全部进程设为低于正常优先级（BELOW_NORMAL），与抽奖并发——所以绝对耗时含并发竞争，相对对比有效。
- 独立 venv：`C:\llm\ocr-test\venv`，pip 走 Clash 代理 `127.0.0.1:7897`。
- `pip install rapidocr` → **rapidocr 3.10.1**。注意：它不带 onnxruntime 依赖，需另装。
  - 默认配置即 PP-OCRv6 small（Det/Rec 均为 PP-OCRv6 small，Cls 仍是 PP-OCRv4 mobile），small 模型自带在包里：det 9.9MB + rec 21.2MB ≈ 31MB。
  - medium 首次运行自动从 ModelScope 下载（`default_models.yaml` 路由）：det 62.1MB + rec 76.6MB ≈ 138.7MB，落到 venv 的 `rapidocr\models\`，下载成功（设了 HTTP/HTTPS_PROXY 环境变量）。
  - 参数写法：`RapidOCR(params={"Det.model_type": ModelType.MEDIUM, "Rec.model_type": ModelType.MEDIUM, "EngineConfig.onnxruntime.use_dml": True})`；model_type 必须传枚举 `rapidocr.utils.typings.ModelType`，传字符串报错。
- CPU 档：venv 装 `onnxruntime 1.32.0`（与现行系统包同版本，对比公平）。
- GPU 档：卸掉 onnxruntime，装 `onnxruntime-directml 1.24.4`（注意 DirectML 包版本落后于 CPU 包 1.32.0），providers = `[DmlExecutionProvider, CPUExecutionProvider]`。
- CUDA 包大且 DirectML 已能在 GTX 1650 上跑通，按任务说明跳过 CUDA。
- 现行对照：系统 Python 只读调用 `rapidocr-onnxruntime 1.4.4`（PP-OCRv4）+ onnxruntime 1.32.0 CPU，未改系统环境。
- 坑：Windows 控制台默认 GBK，OCR 文本含 ¥ 等字符会 UnicodeEncodeError，脚本须 `sys.stdout.reconfigure(encoding="utf-8")`。

## 样本与方法

- 真实截图 10 张：`board-shots/*-large.jpg`，华为 5 + 小米 5，均为 720×1600（看板缩略大图，**不是生产原图分辨率/裁剪**），scp 到 `C:\llm\ocr-test\imgs\`。人工逐张看图记真值（奖品/倒计时/状态）。
- 每档：预热 2 次（首图，不计）→ 10 图 × 2 遍 = 20 个样本，记整图端到端耗时（含检测+分类+识别）与全部识别文本。P95 为最近秩（20 个样本第 19 个）。
- 关键字段判定：奖品名含正确型号（iPhone 18 Pro / iPhone 17 / 红米·Redmi 14C）；倒计时精确 MM:SS（允许相邻文本框拼接，如 `01 :`+`13`）；状态词（已完成档须同时读到「任务已完成」+「等待开奖」，未达成档须读到「参与任务抽奖」+「未达成」且不误报已完成）。

真值表：

| 图 | 奖品 | 倒计时 | 状态 |
|---|---|---|---|
| huawei-120058 | iPhone 17 | 00:39 | 任务已完成 等待开奖 |
| huawei-124541 | iPhone 17 | 01:13 | 任务已完成 等待开奖 |
| huawei-130615 | iPhone 18 Pro | 01:15 | 任务已完成 等待开奖 |
| huawei-133047 | iPhone 17 | 01:14 | 任务已完成 等待开奖 |
| huawei-135625 | iPhone 18 Pro | 01:24 | 任务已完成 等待开奖 |
| xiaomi-095636 | iPhone 17 手机 256G | 02:02 | 抽奖任务已完成，等待开奖中 |
| xiaomi-105212 | iPhone 17 256G | 01:49 | 抽奖任务已完成，等待开奖中 |
| xiaomi-114459 | iPhone 17 手机 256G | 01:35 | 参与任务抽奖 (0/2) 未达成 |
| xiaomi-123848 | 红米/Redmi 14C 智能手机 | 00:47 | 抽奖任务已完成，等待开奖中 |
| xiaomi-130853 | 红米/Redmi 14C 智能手机 | 00:54 | 抽奖任务已完成，等待开奖中 |

## 耗时结果（秒，20 样本/档）

| 档位 | 引擎 | P50 | P95 | min | max | mean | 初始化 | 相对 v4 P50 |
|---|---|---|---|---|---|---|---|---|
| 现行 PP-OCRv4 | CPU (ort 1.32.0) | 2.03 | 2.88 | 1.28 | 3.05 | 2.04 | 0.42s | 1× |
| PP-OCRv6 small | CPU (ort 1.32.0) | 1.10 | 1.51 | 0.85 | 1.52 | 1.13 | 0.76s | 快 1.8× |
| PP-OCRv6 small | DirectML (ort-dml 1.24.4) | **0.40** | **0.88** | 0.34 | 0.93 | 0.48 | 0.61s | 快 5.0× |
| PP-OCRv6 medium | CPU (ort 1.32.0) | 12.48 | 16.18 | 10.84 | 16.20 | 13.24 | 0.62s | 慢 6.1× |
| PP-OCRv6 medium | DirectML (ort-dml 1.24.4) | 0.72 | 1.00 | 0.64 | 1.17 | 0.79 | 0.61s | 快 2.8× |

- DirectML 首图预热慢（small 4.82s、medium 3.18s，着色器编译），第二遍即正常（small 0.38s、medium 0.69s）；生产若用 DML，进程启动后须先预热一图再接活，进程别频繁重启。
- CPU vs DirectML：small 快 2.7×，medium 快 17×（medium 在 CPU 上完全不可用，上 GPU 才成立）。DML 与 CPU 同档识别文本 20/20 逐字一致，换 provider 不改结果。
- 注意口径差：本测 v4 P50 2.03s 高于背景所说生产 P50 约 1.36s——本测是 720×1600 整图、低于正常优先级、与抽奖并发；生产可能有裁剪/正常优先级。**绝对值不能直接当生产预期，档位间相对倍数可参考**，上线前须用生产原图尺寸/裁剪复测。

每图第一遍耗时（秒）：

| 图 | v4 CPU | v6 small CPU | v6 small DML | v6 medium CPU | v6 medium DML |
|---|---|---|---|---|---|
| huawei-120058 | 1.40 | 0.85 | 0.35 | 10.95 | 0.83 |
| huawei-124541 | 2.45 | 0.90 | 0.36 | 11.57 | 0.72 |
| huawei-130615 | 2.88 | 1.01 | 0.40 | 12.74 | 0.72 |
| huawei-133047 | 1.72 | 0.95 | 0.36 | 12.23 | 0.65 |
| huawei-135625 | 2.03 | 1.21 | 0.43 | 13.59 | 0.72 |
| xiaomi-095636 | 3.05 | 1.51 | 0.58 | 11.65 | 0.69 |
| xiaomi-105212 | 2.87 | 1.52 | 0.70 | 16.18 | 0.88 |
| xiaomi-114459 | 1.81 | 0.92 | 0.36 | 11.49 | 0.71 |
| xiaomi-123848 | 2.39 | 1.15 | 0.51 | 15.34 | 0.90 |
| xiaomi-130853 | 2.76 | 1.24 | 0.51 | 16.20 | 1.17 |

## 关键字段准确率（每档 10 图，两遍结果一致）

| 档位 | 奖品名 | 倒计时精确 MM:SS | 参加状态词 |
|---|---|---|---|
| 现行 v4 CPU | 10/10 | 8/10 | 10/10 |
| v6 small（CPU/DML 相同） | 10/10 | 8/10 | 10/10 |
| v6 medium（CPU/DML 相同） | 10/10 | 9/10 | 10/10 |

- 奖品：iPhone 18 Pro、iPhone 17、红米/Redmi 14C 三档全对（含华为面板截断的「iPhone 17 手」也能读出型号）。
- 状态：9 张已完成全对；唯一未达成图（xiaomi-114459）三档都正确读到「参与任务抽奖/未达成」，无误报已完成。
- 倒计时失败全在华为深色面板的白底红字数字框（小米红色面板 5/5 全对，三档一致）：
  - v4：huawei-133047 只读到 `01`（秒丢了）；huawei-135625 倒计时整段没读到。失败即无数字可用。
  - v6 small：huawei-120058 读成 `⑩0：39`（秒对、分乱码）；huawei-133047 读成 `1` + `:14`（值可宽松解析为 1:14）。失败形态比 v4 软，秒数都还在。
  - v6 medium：仅 huawei-133047 读成 `01:` + `:14`（多一个冒号，值可恢复）；其余 9 张精确。
- 样本只有 10 张且多为同一类面板，准确率只能看量级，不能当生产准确率；倒计时解析层若容忍 `1:14`、`01::14` 这类形态，v6 两档实际可用率更高。

## 结论与上线前待验（本次未部署）

1. **首选 v6 small + DirectML**：速度 5× 于现行（本测口径），字段准确率不输 v4；GPU 空闲（显示器关、显卡利用率近 0），不抢抽奖 CPU。代价：引入 GPU 依赖，onnxruntime-directml 版本（1.24.4）落后 CPU 包（1.32.0），DML 失败时要有 CPU 回退（回退到 v6 small CPU 仍比 v4 快 1.8×）。
2. **保守选 v6 small CPU**：零新硬件依赖，1.8× 提速，准确率同上。
3. medium 只在「倒计时精度优先且上 GPU」时考虑（9/10、0.72s）；medium CPU 直接排除。
4. 上线前必须复测：①生产原图分辨率/实际裁剪下的耗时与倒计时准确率（本测 720 宽缩略图）；②双台并发识图排队时单 GPU 吞吐；③长时间运行稳定性/显存；④DML 首图预热与进程重启策略；⑤与现行解析规则（倒计时、奖品判定）的兼容，尤其 v6 文本分框方式与 v4 不同（如倒计时常与「成功参与/」同框、空格位置不同）。

## 产物与残留

- 原始结果 JSON（每档 20 样本耗时+全部文本）：`results/results-{v4-current-cpu,v6-small-cpu,v6-small-dml,v6-medium-cpu,v6-medium-dml}.json`（同目录下其他文件为并行任务产物，非本测试）。
- 基准脚本：`ppocrv6-bench-new.py`（v6）、`ppocrv6-bench-v4.py`（现行对照）。
- Windows 残留：`C:\llm\ocr-test\`（venv，内含 rapidocr 3.10.1 + onnxruntime-directml 1.24.4 + small/medium 模型约 170MB，及 imgs/、results-*.json）。系统 Python 与抽奖程序未动；如不再需要可整目录删除。
- 过程中 SSH 隧道短暂重置两次，自动恢复，未影响结果完整性（五档均 20/20 样本落盘）。
