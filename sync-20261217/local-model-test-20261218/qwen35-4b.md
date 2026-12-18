# Qwen3.5-4B 文字版 GGUF 实测（2026-12-18）

## 结论

**不值得在 GTX 1650 4GB 上替换现有 Qwen3-4B 作为默认文字整理模型。**

Qwen3.5-4B 的时间线顺序和主语明显比 Qwen3-4B 已知粗筛结果稳，问题清单也能输出；但它更慢、文件更大、显存更紧，而且不认 Qwen3 的 `/no_think`，必须额外加 `--reasoning-budget 0`。即使关思考，长输出仍在 1536 tokens 上限处截断，并漏掉“房名变体匹配”这一关键机制点，还会把共享状态差异过度解释成同步/协议问题。适合留作可选第二意见，不适合直接替换。

## 下载与校验

- 来源：Hugging Face `unsloth/Qwen3.5-4B-GGUF`
- 文件：`Qwen3.5-4B-Q4_K_M.gguf`
- URL：https://huggingface.co/unsloth/Qwen3.5-4B-GGUF/resolve/main/Qwen3.5-4B-Q4_K_M.gguf
- Windows 路径：`C:\llm\models\qwen35-4b\Qwen3.5-4B-Q4_K_M.gguf`
- 下载方式：Windows Clash 代理 `127.0.0.1:7897`，`curl -L --fail -C - --retry 3`，BelowNormal 低优先级后台任务；未碰抽奖进程。
- HEAD 核验：HTTP 200，`Content-Length` 与 `X-Linked-Size` 均为 **2,740,937,888 bytes（2.553 GiB）**；`X-Linked-ETag` 为下方 SHA-256。
- 下载耗时：14:03:25–14:18:27，共 **902.4 秒**，平均 **3.04 MB/s**（期间与另一模型下载共享带宽）。
- 本地大小：**2,740,937,888 bytes**，与源一致。
- SHA-256：`00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4`，与源 `X-Linked-ETag` 一致。
- 对比现有 Qwen3-4B：2,497,280,256 bytes（2.326 GiB）；Qwen3.5-4B 大 **232.4 MiB**。

## 测试条件

- 机器：家里 Windows，GTX 1650 4GB。
- llama.cpp：b13408，commit `7dcd1aff8`，Vulkan。
- 固定参数：`-ngl 99 -c 4096 -t 4 --prio -1`。
- 为可复现另加：`--single-turn --temp 0 --seed 42`。
- 显存：测试期间每约 0.5 秒用 `nvidia-smi` 采样整卡已用显存；峰值包含桌面等既有占用。
- 长材料口径说明：`facts-excerpt.txt` 原文 72,546 bytes、339 行。Qwen3-4B 基线记录中，第一次长输入约 1.5 万 tokens、已超 8192 上下文；因此在本次指定的 `-c 4096` 下无法原样塞入全文。本次长测使用从该文件摘出的关键事实，提示词实测 **945 tokens**，与 Qwen3-4B 第三次“精简关键事实后 20.5 tok/s”的口径接近。不能把本次结果说成完整原文长上下文测试。

## 速度与显存

| 测试 | 提示 tokens | 生成 tokens | Prompt tok/s | Generation tok/s | 总耗时 | 整卡显存峰值 |
|---|---:|---:|---:|---:|---:|---:|
| 短生成，沿用 `/no_think`，首跑 | 45 | 256 | 4.8 | 12.9 | 44.6s | 3675 MiB |
| 短生成，`--reasoning-budget 0`，热机复测 | 45 | 256 | 23.6 | **17.2** | 23.8s | 3714 MiB |
| 长整理，沿用 `/no_think` | 945 | 1536 | 74.9 | 16.3 | 114.2s | 3726 MiB |
| 长整理，`--reasoning-budget 0` | 945 | 1536 | 148.8 | **15.8** | 111.3s | **3822 MiB** |

说明：

- Qwen3.5-4B 不认提示词里的 `/no_think`。首轮短测和长测都输出英文 thinking；长测 1536 tokens 全部耗在 thinking，**没有最终时间线和问题清单**。
- 加 `--reasoning-budget 0` 后才直接输出中文正文。后续若使用，必须把这个参数写进调用方式，不能沿用 Qwen3 的 `/no_think` 习惯。
- 热机短生成 **17.2 tok/s**，约为 Qwen3-4B 基线短测 42 tok/s 的 **41%**。
- 长整理生成 **15.8–16.3 tok/s**，比 Qwen3-4B 精简材料基线 20.5 tok/s 慢约 **20%–23%**。
- 长整理关思考时整卡显存峰值 **3822 / 4096 MiB**，只剩约 274 MiB；测试前为 1166 MiB，峰值增量约 2656 MiB。
- llama.cpp 日志有 `common_fit_params: failed to fit params to free device memory: n_gpu_layers already set by user to 99, abort`。模型能加载运行，但显存余量很紧；桌面或其他 GPU 任务多占一点就可能进一步挤压或失败。

## 长整理质量

关思考后的输出包含完整时间线、5 条矛盾/缺口和部分待核实项，但在待核实第 4 条中途被 1536 tokens 上限截断。最终正文约 2148 字，超过提示要求的 1600 字。

### 比 Qwen3-4B 已知问题好的地方

- **顺序**：华为组、小米组内部均严格按时间升序；没有重现 Qwen3-4B 把 12:56:51 共享状态排到 12:57:51 之后的问题。
- **主语**：没有把“小米未进贾乃亮直播间”误写成“贾乃亮未进房间”；主体基本保持为小米/华为程序。
- **完成度**：Qwen3-4B 第三次在问题清单标题处截断；Qwen3.5-4B 至少输出了问题清单和前 3 条完整待核实项。
- **机制意识**：指出了两次 `yield_peer_iphone` 后没有主动检查/重试贾乃亮房间，这是有效问题点。

### 仍然存在的问题

- **仍截断**：1536 tokens 上限处停在待核实第 4 条中途，且没有遵守 1600 字限制。
- **漏关键点**：没有明确指出小米列表房名“贾乃亮12.18早.”与华为“贾乃亮12.1...”的变体匹配、followed/focus 识别问题。
- **漏双账号规则与认领排他的冲突**：没有明确指出华为 `owner=huawei` 的 join claim 可能挡住小米同轮参加，与 12:56 双账号规则相冲突。
- **过度推断**：把 `recent_checks` 差异解释成小米未收到华为 claim、网络同步或协议过滤；材料不足以支持这个结论。
- **个别问题不成立**：称彩虹夫妇尝试后“未清理无效尝试记录”，与小米队列保留刘媛媛轮次没有因果关系。
- **规则时间逻辑含糊**：把 12:53 两次让位与 12:56 新规则写成直接冲突；更准确的问题是新规则生效后、12:57:33 开奖前，小米仍未转去贾乃亮房间。

## 是否替换

**不替换。**

- 速度：短测和长测都慢于 Qwen3-4B。
- 显存：峰值 3822 MiB，余量明显更小。
- 调用兼容：必须改用 `--reasoning-budget 0`，否则长任务可能只输出 thinking 并截断。
- 质量：顺序、主语和完成度有改善，但仍截断、漏关键机制、会过度推断，达不到免核对使用。
- 保留价值：可作为离线第二意见或时间线初稿模型；使用时限制提示词和输出长度，并由 Muse 核对后再进入审查材料。

## 原始结果位置

Windows `C:\llm\models\qwen35-4b\` 下保留：

- `short.out.txt` / `short.err.txt` / `short.meta.txt`
- `long.out.txt` / `long.err.txt` / `long.meta.txt`
- `short-nothink.out.txt` / `short-nothink.err.txt` / `short-nothink.meta.txt`
- `long-nothink.out.txt` / `long-nothink.err.txt` / `long-nothink.meta.txt`
- `download.status.txt`、`test.status.txt`、`test2.status.txt`

临时下载/测试计划任务已删除；测试结束后未留下本任务的 llama 进程。
