# windows-bridge

Windows 端运行代码在本仓库的同步快照。真代码在 Windows 本地运行（连手机、识图、点按、守房），不在仓库内直接执行；仓库版本与 Windows 实际运行版本可能有时间差，以 Windows 本地和最新 CHANGELOG 为准。

2026-12-22 存档补齐：bridge.py 已更新为家里 Windows 华为桥在跑版本（C:\fudai-bridge\bridge.py，OCR v6，与小米桥只差默认端口/手机地址）。
start-bridge.example.ps1 是去掉口令的启动模板：在跑的 start-bridge.ps1 里有口令明文，不进仓库；部署模板前把口令放 C:\fudai-bridge\.token（只留本机）。
开机恢复脚本在 windows/boot-recovery/（boot_recovery.ps1 + README.txt，与 C:\fudai\boot-recovery 原样一致）；任务 XML 备份含本机用户标识，不进仓库。
