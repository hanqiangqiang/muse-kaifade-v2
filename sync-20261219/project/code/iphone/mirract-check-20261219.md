# Mirract 蓝牙辅助触控路线核查 2026-12-19 07:38-07:40

## 结论
家里 Windows 无蓝牙硬件，Mirract BLE HID 路线当前不可用，未下载、未安装、未装驱动。

## 实测证据
- Get-PnpDevice -Class Bluetooth：无任何设备。
- 全 PnP 搜索 Bluetooth/蓝牙：无匹配。
- 网卡只有 Realtek 8812AE Wireless LAN 802.11ac（纯 WiFi，无蓝牙）。
- 主板 ASUS PRIME H510M-K（无板载蓝牙）。
- bthserv 服务 Stopped/Manual（无适配器时正常）。
- Mirract 官方要求：Windows 10 1809+ 且蓝牙适配器+驱动支持 BLE Peripheral role，普通蓝牙连通不够；手机开 AssistiveTouch 配对 HID。USB/无线触控要求 iOS 17.4+，本机 iOS 14.3 只能走蓝牙路线。

## 恢复条件
插一个支持 BLE Peripheral 的 USB 蓝牙适配器（需核芯片/驱动，多数廉价 CSR 仿冒不支持外设角色），再下载官方 GitHub release 便携 ZIP 核 SHA256、配对实测。

## 同期 WDA 实测（对比口径）
- 电量 48% 充电中，适配器 3W/500mA，电流约 +26mA（暂停期回升，跑抖音预计净放电）。
- tidevice 连续截图 20/20，中位 1.56s（1.39-1.85s）。
- WDA /status ready=true，但 runner 拉抖音建会话挂死：07:32:07 启动后 6 分钟无新日志、停主屏，07:38:51 写 stop 停 runner。
- 修复提交 f08bae9（settings/home_screen 识别+强制 launch）、823f236（整理时段）、5d39941（手动 test-loop 入口）。
- GPT 审查 gpt-review-0712.md 截至 07:40 未回。
