# Grok 全网搜索：AI 接手仓库最佳实践（2026-12-13 20:19）
对话：https://grok.com/c/3dba45d8-fbd1-4952-bfdc-2ac14ed39eef 免费 Fast 模式，回答显示 94 个来源（GitHub Blog、agentsmd 等）。
结论要点：AGENTS.md 是最核心的 AI 入口标准（README for agents，Codex/Cursor/Copilot 等原生读取），CLAUDE.md 只做薄指针；短入口+渐进披露，根入口 ≤150-200 行；llms.txt 对编码仓库用处有限、机器可读 manifest 非必需；ADR 决策记录防重做已否决决策；大文件台账只追加正确，但禁止通读，用摘要层+搜索+最近窗口；历史/日志进 archive 并在入口写明不要通读；入口写清阅读顺序、目录地图、硬边界、现行vs作废优先级、下一步。
落地：新增 AGENTS.md（57 行）+ CLAUDE.md 指针、reviews/INDEX.md、scripts/draw-oneoff/README.md 过期标注、status-now.md 更新为当前状态+下一步、README 顶部指向 AGENTS.md。
