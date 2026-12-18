# 本地模型实测记录 2026-12-18（讨论材料，非正式项目代码）

用户批准三件都装实测，冻结期离线测、未部署替换现行识图/抽奖。模型文件不入库，只记来源。

## 基线（现行）
- RapidOCR PP-OCRv4 CPU：识字P50约1.36s（12-18日志n=2658，P95 2.41s）；截图+识字整趟约3.0-3.3s（华为），截图占大头。502主因adb设备连接非识图模型。详见 baseline.md。
- Qwen3-4B Q4_K_M：短测42 tok/s，长整理低优先级20.5 tok/s，质量粗筛（顺序错/主语误读/截断）。

## Qwen3.5-2B 多模态（ggufvault，Q4_K_M 1.479GB + mmproj Q8_0 0.365GB，C:\llm\models\qwen35-2b\）
- 真实参加截图8/8四项全对（页面类型/奖品/倒计时/参加状态），样本全同类型页面。
- 单张含加载15-57s中位30s，视觉编码3.4-7.8s；显存峰值3647-3762/4096MiB余量紧。纯文本38.7 tok/s。
- 结论：离线复核/兜底可用，不进实时参加决策。详见 qwen35-2b.md。

## PP-OCRv6（rapidocr 3.10.1独立venv C:\llm\ocr-test，未部署）
- 同10图P50/P95：v4 CPU 2.03/2.88s；v6 small CPU 1.10/1.51s（1.8x）；v6 small DirectML 0.40/0.88s（5.0x）；v6 medium CPU 12.48s不可用；medium DirectML 0.72/1.00s。
- 奖品/参加状态三档10/10；倒计时精确 v4 8/10、v6 small 8/10、medium 9/10。
- 结论：首选v6 small+DirectML，保守v6 small CPU；上线前生产尺寸复测+双台并发GPU吞吐+长稳+解析兼容。详见 ppocrv6.md。

## Qwen3.5-4B 文字（unsloth，Q4_K_M 2.741GB，SHA256 00fe7986...，C:\llm\models\qwen35-4b\）
- 短生成17.2 tok/s（Qwen3-4B 42），长整理15.8 tok/s（基线20.5）；不认/no_think须--reasoning-budget 0；显存峰值3822/4096MiB。
- 质量顺序/主语更稳，仍截断漏关键机制。结论：不替换Qwen3-4B默认，留作第二意见。详见 qwen35-4b.md。

## 电费
模型均按需调用不常驻；GPU满载多耗约75W，每天跑1h约每月多2.3度/两三元。识图v6 small DirectML单次0.4s，电费可忽略。主机全天抽奖约36元/月（二档）不变。

## 回滚/删除
删 C:\llm\models\qwen35-2b、C:\llm\models\qwen35-4b、C:\llm\ocr-test 即完全移除；现行Qwen3-4B与PP-OCRv4未改动。
